"""Virtual-stage ready listings with the OpenRouter image-edit model.

  python stage.py
  python stage.py --limit 10
  python stage.py --ids 1,2,3
  python stage.py --model black-forest-labs/flux-3-1-image
  python stage.py --seed 42
  python stage.py --force

Only leads with a usable agent contact are staged, one per agent, best score
first. Each render gets a before/after check and one retry with the reason.
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import pathlib
import random
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

import requests
from PIL import Image, ImageStat

import config
import db
import orclient
import targeting
import vision as vision_stage

FURN = {
    "living": "a clean-lined neutral sofa, one accent chair, a wood coffee table, a large low-pile area rug "
              "under the seating, a slim floor lamp, one simple framed artwork, one leafy potted plant",
    "bedroom": "a queen bed with an upholstered headboard, crisp white and soft neutral bedding, two matching "
               "nightstands with small lamps, a large area rug partly under the bed, one framed artwork",
    "dining": "a wood dining table with chairs sized to the space, a low centerpiece, a flat-weave rug under the table",
    "office": "a simple wood desk, a comfortable desk chair, a low bookshelf with a few books, a small rug, one plant",
}
TIER_STYLE = {
    "budget": "Fresh, simple, modern furniture in light neutrals. New-looking and affordable, never worn.",
    "mid": "Current transitional furniture in warm neutrals with natural wood and one muted accent color.",
    "luxury": "Tailored designer furniture with refined materials, generous scale and restrained styling.",
}
REJECT_HINTS = {
    "scale": "the furniture was the wrong size for the room; match it to the doors, windows and ceiling height",
    "structure": "the room itself was changed; keep every wall, window, door, floor and fixture exactly as in the photo",
    "style": "the furniture looked dated, cheap or artificial; use cleaner, more current pieces with realistic shadows",
}

QC_SYS = """You check virtual staging for a real-estate agent. Image 1 is the original empty room. Image 2 is the same photo
with furniture added. Adding furniture, rugs, lamps, art and plants is expected. Changing the house is not: that would
misrepresent the property. Go through image 1 from left to right and compare each fixed part with the same spot in image 2:
every built-in shelf or cabinet unit (count them), staircase or steps, door, sliding door, doorway or hall opening, window,
fireplace, island, column, half wall, wall corner, ceiling fan and hanging light. Ignore outlets, switches, wall plates,
vents and recessed lights. Reply with JSON only:
{"fixed":[{"item":"<name and position>","state":"same|covered|gone|changed","path":"clear|blocked|na"}],
 "same_room":true|false,"scale_ok":true|false,"realistic":true|false,"furnished":true|false,
 "problem":"<most serious problem in under 15 words, or none>"}
state: gone means plain wall, art or something else is now in that spot. covered means furniture stands in front and hides it.
changed means its shape, size, position, color or material is different.
path applies to doors, sliding doors, doorways, stairs and fireplaces: blocked means a sofa, chair, table or plant stands
directly in front of it or on it, so a person could not walk straight through. Otherwise na.
scale_ok: furniture size is believable next to the doors and windows.
realistic: nothing floats, warps or intersects, shadows match the room's light, and no art hangs over a window or opening."""

MAX_ATTEMPTS = 3
TRIES_PER_RUN = 2
DEFAULT_LIMIT = 12
ASPECT_TOLERANCE = 0.04
BRIGHTNESS_TOLERANCE = 40
UNIFORM_STDDEV = 8.0
FALLBACK_RATIOS = (
    "21:9", "2:1", "16:9", "3:2", "7:5", "4:3", "5:4", "1:1",
    "4:5", "3:4", "5:7", "2:3", "9:16", "1:2", "9:21",
)

_thread = threading.local()
_print_lock = threading.Lock()
_conn_lock = threading.Lock()
_open_conns: list[sqlite3.Connection] = []


def prompt(d: dict[str, Any], tier: str, fix: str | None = None) -> str:
    """Build the edit prompt. ``fix`` says what went wrong last time."""
    text = f"""Edit this photo of an empty {d['room']} by adding furniture only. Everything already in the photo stays exactly as it is.
KEEP UNCHANGED: camera position, lens, framing and crop; every window, door, opening, wall, ceiling line, baseboard, light fixture, outlet, built-in and view outside. Walls: {d['walls']}. Floor: {d['floor']}. Windows: {d.get('window', 'as shown')}. Doors: {d.get('door', 'as shown')}.
ADD: {FURN.get(d['room'], FURN['living'])}. Leave out any piece that does not fit comfortably.
STYLE: {TIER_STYLE.get(tier, TIER_STYLE['mid'])}
PLACEMENT: true-to-life scale against the doors and windows. Furniture rests flat on the floor in correct perspective. Keep doorways, closets, stairs, fireplaces and walking paths clear. Leave open floor visible so the room feels spacious.
NEVER replace or cover a built-in shelf, cabinet, staircase, column, half wall or wall corner with plain wall, art or furniture. Hang art only on wall that is already bare.
LIGHT: {d['light']}. Match its direction, softness and color temperature, with natural contact shadows.
RESULT: a sharp, current, professional MLS listing photo that a buyer would believe."""
    if fix:
        text += f"\nFIX FROM THE LAST ATTEMPT: {fix}."
    return text


NEG = ("text, watermark, logo, people, pets, extra doors, extra windows, changed flooring, changed wall color, "
       "floating or oversized furniture, worn or dated furniture, clutter, HDR halos, oversaturation, render look")


def parse_args() -> argparse.Namespace:
    """Parse the stage CLI. No flags preserves the original run-all behaviour."""
    parser = argparse.ArgumentParser(description="Stage ready listing photos.")
    parser.add_argument("--limit", type=int, default=DEFAULT_LIMIT, help="max leads, best score first")
    parser.add_argument("--ids", type=str, default=None, help="comma-separated target ids")
    parser.add_argument("--model", type=str, default=None, help="override STAGE_MODEL")
    parser.add_argument("--seed", type=int, default=None, help="fixed seed for reproducibility")
    parser.add_argument("--force", action="store_true", help="ignore the attempt limit and the one-per-agent rule")
    parser.add_argument("--extra", type=str, default=None, metavar="ID:N[,N]",
                        help="stage more photos for an interested lead, by photo number")
    return parser.parse_args()


def parse_ids(raw: str | None) -> list[int] | None:
    """Parse ``--ids 1,2,3`` into a list of integers."""
    if raw is None:
        return None
    ids: list[int] = []
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        ids.append(int(part))
    return ids


def thread_conn() -> sqlite3.Connection:
    """Return this thread's SQLite connection, opening it on first use."""
    conn = getattr(_thread, "conn", None)
    if conn is None:
        conn = db.conn()
        _thread.conn = conn
        with _conn_lock:
            _open_conns.append(conn)
    return conn


def close_thread_conn() -> None:
    """Close this thread's SQLite connection if it was opened."""
    conn = getattr(_thread, "conn", None)
    if conn is not None:
        conn.close()
        _thread.conn = None
        with _conn_lock:
            if conn in _open_conns:
                _open_conns.remove(conn)


def close_all_conns() -> None:
    """Close every worker connection opened during this run."""
    with _conn_lock:
        conns = list(_open_conns)
        _open_conns.clear()
    for conn in conns:
        try:
            conn.close()
        except sqlite3.Error:
            pass
    _thread.conn = None


def log_line(message: str) -> None:
    """Print one status line without interleaving worker output."""
    with _print_lock:
        print(message)


def output_path(row_id: int, version: int) -> pathlib.Path:
    """Return the file for one render. Versions are never reused."""
    return pathlib.Path(config.OUT) / f"{row_id}_v{version}.jpg"


def load_vision(row: sqlite3.Row) -> dict[str, Any]:
    """Load the stored description of the photo being staged."""
    raw = row["vision_json"]
    if not raw:
        raise ValueError("missing vision_json")
    payload = json.loads(raw)
    if not isinstance(payload, dict):
        raise ValueError("vision payload is not an object")
    return payload


def decode_image(data: bytes) -> Image.Image:
    """Decode image bytes with Pillow or raise if they are not an image."""
    image = Image.open(io.BytesIO(data))
    image.load()
    return image.convert("RGB")


def fetch_source(url: str) -> Image.Image:
    """Download the listing photo used as the edit reference and QC baseline."""
    response = requests.get(url, timeout=60)
    response.raise_for_status()
    return decode_image(response.content)


def data_url(image: Image.Image, width: int = 1280) -> str:
    """Encode an image as a JPEG data URL for the vision check."""
    copy = image.copy()
    copy.thumbnail((width, width))
    out = io.BytesIO()
    copy.save(out, "JPEG", quality=88)
    return "data:image/jpeg;base64," + base64.b64encode(out.getvalue()).decode()


def compare(source: Image.Image, render: Image.Image) -> str | None:
    """Ask a vision model whether the edit is honest and believable.

    Returns the problem, or None when it passes. A failed check is reported as
    a flag so a person looks closely; it never counts as a pass.
    """
    try:
        reply = orclient.describe(
            [data_url(source), data_url(render)], QC_SYS, "Compare the two images.",
            response_format="json_object", model=config.QC_MODEL,
        )
    except orclient.OpenRouterError as exc:
        return f"unchecked: {str(exc)[:80]}"
    fixed = [f for f in reply.get("fixed") or [] if isinstance(f, dict)]
    if not fixed:
        return "unchecked: the check listed no fixed parts"
    failed = [f"{f.get('item')} {f['state']}" for f in fixed if f.get("state") in ("gone", "changed")]
    failed += [f"{f.get('item')} blocked" for f in fixed if f.get("path") == "blocked"]
    failed += [label for name, label in (
        ("same_room", "different room"), ("scale_ok", "furniture scale"),
        ("realistic", "not realistic"), ("furnished", "not furnished"),
    ) if reply.get(name) is not True]
    return "; ".join(failed[:4]) or None


def parse_ratio(value: str) -> float | None:
    """Parse ``W:H`` into a float, or None if the token is unusable."""
    if ":" not in value:
        return None
    left, right = value.split(":", 1)
    try:
        width = float(left)
        height = float(right)
    except ValueError:
        return None
    if width <= 0 or height <= 0:
        return None
    return width / height


def ranked_aspect_ratios(image: Image.Image, model: str) -> list[str]:
    """Return supported ratios ordered by closeness to the source photo."""
    width, height = image.size
    if width <= 0 or height <= 0:
        raise ValueError("source has invalid dimensions")
    target = width / height
    advertised = orclient.supported_aspect_ratios(model)
    candidates = advertised or list(FALLBACK_RATIOS)
    scored: list[tuple[float, str]] = []
    for ratio in candidates:
        parsed = parse_ratio(ratio)
        if parsed is None:
            continue
        scored.append((abs(parsed - target), ratio))
    scored.sort(key=lambda item: item[0])
    ordered = [ratio for _, ratio in scored]
    if not ordered:
        return ["4:3"]
    return ordered


def generate_staged(
    prompt_text: str,
    photo: str,
    source: Image.Image,
    model: str,
    seed: int,
) -> bytes:
    """Call generate() with the nearest supported ratio, retrying 400 once."""
    ratios = ranked_aspect_ratios(source, model)
    resolution = config.STAGE_RESOLUTION
    last_error: Exception | None = None
    for index, ratio in enumerate(ratios[:2]):
        try:
            return orclient.generate(
                prompt_text,
                NEG,
                ref_url=photo,
                aspect_ratio=ratio,
                resolution=resolution,
                model=model,
                seed=seed,
            )
        except orclient.OpenRouterError as exc:
            last_error = exc
            if exc.status == 400 and index == 0 and len(ratios) > 1:
                log_line(
                    f"aspect {ratio} rejected; trying next-nearest {ratios[1]}"
                )
                continue
            raise
    if last_error is not None:
        raise last_error
    raise RuntimeError("generate failed without an error")


def qc_flag_for(source: Image.Image, render: Image.Image) -> str | None:
    """Return a QC failure reason, or None if the render passes."""
    sw, sh = source.size
    rw, rh = render.size
    if sw <= 0 or sh <= 0 or rw <= 0 or rh <= 0:
        return "source or render has invalid dimensions"
    source_ratio = sw / sh
    render_ratio = rw / rh
    if abs(render_ratio - source_ratio) / source_ratio > ASPECT_TOLERANCE:
        return (
            f"aspect ratio {render_ratio:.4f} differs from source "
            f"{source_ratio:.4f} by more than {ASPECT_TOLERANCE:.0%}"
        )

    source_mean = ImageStat.Stat(source.convert("L")).mean[0]
    render_mean = ImageStat.Stat(render.convert("L")).mean[0]
    if abs(render_mean - source_mean) > BRIGHTNESS_TOLERANCE:
        return (
            f"mean brightness {render_mean:.1f} differs from source "
            f"{source_mean:.1f} by more than {BRIGHTNESS_TOLERANCE}"
        )

    render_std = ImageStat.Stat(render.convert("L")).stddev[0]
    if render_std < UNIFORM_STDDEV:
        return f"render is near-uniform (stddev {render_std:.2f})"
    return None


def select_rows(conn: sqlite3.Connection, args: argparse.Namespace) -> list[sqlite3.Row]:
    """Select ready rows that still have staging attempts left."""
    clauses = ["status='ready'", "gone_at IS NULL", "exclude_reason IS NULL", "contact_ok=1"]
    params: list[Any] = []
    if not args.force:
        clauses.append("COALESCE(stage_attempts, 0) < ?")
        params.append(MAX_ATTEMPTS)
    ids = parse_ids(args.ids)
    if ids is not None:
        if not ids:
            return []
        clauses.append(f"id IN ({','.join('?' for _ in ids)})")
        params.extend(ids)
    rows = conn.execute(
        f"SELECT * FROM targets WHERE {' AND '.join(clauses)} ORDER BY score DESC, id", params
    ).fetchall()
    # One sample opens the conversation, so an agent's other listings wait.
    busy = set(targeting.held_agents(conn))
    busy |= {r["agent_key"] for r in conn.execute(
        "SELECT agent_key FROM targets WHERE status IN ('staged','approved') AND gone_at IS NULL")}
    kept: list[sqlite3.Row] = []
    for row in rows:
        key = row["agent_key"]
        if key and key in busy and not args.force:
            continue
        busy.add(key)
        kept.append(row)
    return kept[: args.limit] if args.limit is not None else kept


def mark_failure(conn: sqlite3.Connection, row_id: int, attempts: int, error: str) -> None:
    """Record a failed attempt. The third failure sets status='stage_failed'."""
    status = "stage_failed" if attempts >= MAX_ATTEMPTS else "ready"
    conn.execute(
        """UPDATE targets SET status=?, error=?, stage_attempts=?
           WHERE id=?""",
        (status, error, attempts, row_id),
    )
    conn.commit()


def process_row(
    row: sqlite3.Row,
    model: str,
    seed: int | None,
    stop: threading.Event,
) -> dict[str, Any]:
    """Stage one listing on this worker thread and write through its connection."""
    result = {
        "id": row["id"],
        "outcome": "failed",
        "path": None,
        "error": None,
        "qc_flag": None,
        "cost": 0.0,
    }
    if stop.is_set():
        result["outcome"] = "deferred"
        return result

    conn = thread_conn()
    attempts = int(row["stage_attempts"] or 0) + 1
    version = int(row["render_version"] or 0)
    cost = 0.0
    try:
        photo = row["stage_photo"]
        if not photo:
            raise ValueError("missing stage_photo; run vision.py --force --ids for this row")
        vision = load_vision(row)
        source = fetch_source(photo)
        source_path = pathlib.Path(config.OUT) / f"{row['id']}_before.jpg"
        source.save(source_path, quality=92)
        fix = REJECT_HINTS.get(row["reject_reason"] or "")
        for attempt in range(TRIES_PER_RUN):
            used_seed = seed if seed is not None else random.randint(0, 2**31 - 1)
            try:
                image_bytes = generate_staged(
                    prompt(vision, row["tier"], fix), photo, source, model, used_seed)
            except orclient.OpenRouterError:
                if attempt == 0:
                    raise
                break  # Keep the flagged first render for a person to judge.
            cost += orclient.last_cost()
            render = decode_image(image_bytes)
            version += 1
            path = output_path(row["id"], version)
            path.write_bytes(image_bytes)
            flag = qc_flag_for(source, render)
            if flag is None:
                flag = compare(source, render)
                cost += orclient.last_cost()
            conn.execute(
                """UPDATE targets SET status='staged', staged_path=?, source_path=?, stage_model=?,
                   stage_seed=?, stage_cost=COALESCE(?,0)+?, stage_attempts=?, render_version=?,
                   qc_flag=?, error=NULL WHERE id=?""",
                (str(path), str(source_path), model, used_seed, row["stage_cost"], cost,
                 attempts, version, flag, row["id"]),
            )
            conn.commit()
            result.update(outcome="staged", path=str(path), qc_flag=flag, cost=cost)
            if flag is None or flag.startswith("unchecked"):
                break
            log_line(f"{row['id']} v{version} failed check: {flag}")
            fix = flag
        return result
    except orclient.SpendCapExceeded as exc:
        stop.set()
        result["outcome"] = "deferred"
        result["error"] = str(exc)
        return result
    except Exception as exc:
        result["error"] = str(exc)
        try:
            mark_failure(conn, row["id"], attempts, str(exc))
        except Exception as write_exc:
            result["error"] = f"{exc}; write failed: {write_exc}"
        if orclient.spend_cap_reached():
            stop.set()
        return result


def stage_extras(spec: str, model: str) -> None:
    """Stage more photos of one listing after the agent shows interest."""
    lead, _, picks = spec.partition(":")
    conn = db.conn()
    try:
        row = conn.execute("SELECT * FROM targets WHERE id=?", (int(lead),)).fetchone()
        if row is None or row["status"] not in ("replied", "won"):
            raise SystemExit("extra photos are for leads where the agent has replied")
        photos = targeting.loads(row["photos_json"], [])
        for number in (int(p) for p in picks.split(",") if p.strip()):
            if not 1 <= number <= len(photos):
                print(f"photo {number} does not exist")
                continue
            url = photos[number - 1]
            payload, cost, error = vision_stage.classify_row(url)
            if payload is None or vision_stage.skip_reason(payload):
                print(f"photo {number} cannot be staged: {error or vision_stage.skip_reason(payload or {})}")
                continue
            source = fetch_source(url)
            count = conn.execute("SELECT COUNT(*) FROM extras WHERE target_id=?", (row["id"],)).fetchone()[0]
            base = pathlib.Path(config.OUT) / f"{row['id']}_x{count + 1}"
            before, after = f"{base}_before.jpg", f"{base}.jpg"
            source.save(before, quality=92)
            flag = fix = None
            for _ in range(TRIES_PER_RUN):
                data = generate_staged(prompt(payload, row["tier"], fix), url, source, model,
                                       random.randint(0, 2**31 - 1))
                cost += orclient.last_cost()
                pathlib.Path(after).write_bytes(data)
                render = decode_image(data)
                flag = qc_flag_for(source, render)
                if flag is None:
                    flag = compare(source, render)
                    cost += orclient.last_cost()
                if flag is None or flag.startswith("unchecked"):
                    break
                fix = flag
            conn.execute(
                """INSERT INTO extras(target_id, photo_url, room, before_path, staged_path, qc_flag, cost, created_at)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (row["id"], url, payload["room"], before, after, flag, cost, db.now()))
            conn.commit()
            print(f"staged extra photo {number} ({payload['room']})" + (f", check: {flag}" if flag else ""))
    finally:
        conn.close()


def worker_wrapper(
    row: sqlite3.Row,
    model: str,
    seed: int | None,
    stop: threading.Event,
) -> dict[str, Any]:
    """Run one row on a worker thread without closing the SQLite connection."""
    return process_row(row, model, seed, stop)


def main() -> None:
    """Stage the selected ready rows."""
    args = parse_args()
    model = args.model or config.STAGE_MODEL
    pathlib.Path(config.OUT).mkdir(parents=True, exist_ok=True)
    if args.extra:
        config.verify_startup(stage=True)
        stage_extras(args.extra, model)
        return
    start_spend = orclient.total_spend()

    listing = db.conn()
    try:
        targeting.rescore(listing)
        rows = select_rows(listing, args)
        waiting = listing.execute(
            """SELECT COUNT(*) FROM targets WHERE status='ready' AND contact_ok=0
               AND gone_at IS NULL AND exclude_reason IS NULL""").fetchone()[0]
    finally:
        listing.close()

    if waiting:
        print(f"{waiting} strong leads need a contact first: outreach.py lookup")
    if not rows:
        print("nothing to stage")
        return
    config.verify_startup(stage=True)
    stop = threading.Event()
    staged = failed = 0
    workers = max(1, int(config.CONCURRENCY))

    try:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            pending: dict[Any, int] = {}
            row_iter = iter(rows)

            def submit_next() -> bool:
                if stop.is_set():
                    return False
                try:
                    row = next(row_iter)
                except StopIteration:
                    return False
                pending[pool.submit(worker_wrapper, row, model, args.seed, stop)] = row["id"]
                return True

            for _ in range(workers):
                if not submit_next():
                    break

            while pending:
                done = next(as_completed(pending))
                pending.pop(done)
                result = done.result()
                if result["outcome"] == "deferred":
                    log_line(f"{result['id']} deferred: {result['error'] or 'budget used'}")
                elif result["outcome"] == "staged":
                    staged += 1
                    log_line(f"staged {result['id']} {result['path']}")
                    if result["qc_flag"]:
                        log_line(f"{result['id']} qc_flag {result['qc_flag']}")
                else:
                    failed += 1
                    log_line(f"{result['id']} fail {result['error']}")
                if stop.is_set() or orclient.spend_cap_reached():
                    stop.set()
                    continue
                submit_next()
    finally:
        close_all_conns()

    spend = orclient.total_spend() - start_spend
    print(f"staged {staged} / failed {failed} / spend {spend:.6f}")


if __name__ == "__main__":
    main()
