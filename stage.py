"""Virtual-stage ready listings with the OpenRouter image-edit model.

  python stage.py
  python stage.py --limit 10
  python stage.py --ids 1,2,3
  python stage.py --model black-forest-labs/flux-3-1-image
  python stage.py --seed 42
  python stage.py --force

Only leads with a usable agent contact are staged, one per agent, best score
first. The fixed parts of each room are listed before the edit and checked
after it. A failed check gets one retry that names the problem, then waits for a
person. Nothing here approves a render.
"""

from __future__ import annotations

import argparse
import io
import json
import pathlib
import random
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Iterator

import requests
from PIL import Image, ImageOps, ImageStat

import check
import config
import db
import looks
import orclient
import targeting
import vision as vision_stage

TIER_STYLE = {
    "budget": "simple, new-looking, affordable pieces, never worn",
    "mid": "current, well-made pieces at a comfortable middle price",
    "luxury": "tailored designer pieces with refined materials and generous scale",
}
REJECT_HINTS = {
    "scale": "the furniture was the wrong size for the room; match it to the doors, windows and ceiling height",
    "structure": "part of the house was changed or blocked; keep every listed part visible and exactly as in the photo, "
                 "hang nothing on the walls and use fewer pieces",
    "style": "the furniture did not suit the home; use the pieces described here with realistic shadows",
}

MAX_ATTEMPTS = 3
TRIES_PER_RUN = 2
DEFAULT_LIMIT = 12
MAX_SHAPE_GAP = 0.01
FALLBACK_RATIOS = (
    "21:9", "2:1", "16:9", "3:2", "7:5", "4:3", "5:4", "1:1",
    "4:5", "3:4", "5:7", "2:3", "9:16", "1:2", "9:21",
)

_thread = threading.local()
_print_lock = threading.Lock()
_conn_lock = threading.Lock()
_look_lock = threading.Lock()
_open_conns: list[sqlite3.Connection] = []


def prompt(d: dict[str, Any], tier: str, look: str, structure: dict[str, Any], fix: str | None = None) -> str:
    """Build the edit prompt. ``fix`` says what went wrong last time."""
    parts = looks.describe(look, d["room"], None if fix else structure.get("art_wall"))
    names = [i["name"] for i in structure.get("items") or []]
    clear = [i["name"] for i in structure.get("items") or [] if i["walk"]]
    text = f"""Edit this photo of an empty {d['room']} by adding furniture only. The house stays exactly as photographed.
KEEP UNCHANGED: camera position, lens, framing and crop; every window, door, opening, wall, wall corner, ceiling line, baseboard, light fixture, outlet, built-in and view outside. Walls: {d['walls']}. Floor: {d['floor']}.
THESE MUST ALL STILL BE VISIBLE, in the same place, size and shape: {'; '.join(names) or 'everything built into the room'}.
ADD: {parts['pieces']}, {parts['rug']}, one leafy plant. Use {parts['wood']} for the wood, a clear step lighter or darker than the floor. Leave out any piece that does not fit comfortably.
STYLE: {TIER_STYLE.get(tier, TIER_STYLE['mid'])}.
WALLS: {parts['art']}
PLACEMENT: {structure.get('seating') or 'group the furniture on the largest open floor area'}. Float the furniture on the rug instead of pushing it against windows or openings. True-to-life scale against the doors and windows, flat on the floor in correct perspective. Leave open floor in front of {'; '.join(clear) or 'every door, opening and stair'}.
LIGHT: {d['light']}. Match its direction, softness and color temperature, with natural contact shadows.
RESULT: a sharp, professional listing photo in which only furniture was added."""
    if fix:
        text += f"\nTHE LAST ATTEMPT FAILED: {fix}. Correct this first."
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


def before_path(row_id: int, version: int) -> pathlib.Path:
    """Return the before-image that belongs to one render version."""
    return pathlib.Path(config.OUT) / f"{row_id}_before_v{version}.jpg"


def write(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> None:
    """Commit one statement, retrying if SQLite reports the database is locked."""
    def go() -> None:
        conn.execute(sql, params)
        conn.commit()
    db.write_retry(go)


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


def pad_to(source: Image.Image, ratio: float) -> Image.Image:
    """Extend a photo with its own mirrored edge until it has ``ratio``. The photo stays top left."""
    w, h = source.size
    full = (w, round(w / ratio)) if w / h > ratio else (round(h * ratio), h)
    out = Image.new("RGB", full)
    out.paste(ImageOps.flip(source), (0, h))
    out.paste(ImageOps.mirror(source), (w, 0))
    out.paste(source, (0, 0))
    return out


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


def render_once(
    text: str, photo: str, source: Image.Image, model: str, seed: int,
) -> tuple[Image.Image, str]:
    """Render with ``model``, or with the fallback model when it is unavailable.

    Returns the image and the model that made it.
    """
    def render(name: str) -> tuple[Image.Image, str]:
        # Models offer fixed shapes. Pad to the nearest one and trim after, so nothing is cropped.
        target = parse_ratio(ranked_aspect_ratios(source, name)[0]) or source.width / source.height
        shape = source.width / source.height
        if abs(target - shape) / shape <= MAX_SHAPE_GAP:
            return decode_image(generate_staged(text, photo, source, name, seed)), name
        padded = pad_to(source, target)
        image = decode_image(generate_staged(text, check.data_url(padded, 2048), padded, name, seed))
        return image.crop((0, 0, round(image.width * source.width / padded.width),
                           round(image.height * source.height / padded.height))), name

    try:
        return render(model)
    except orclient.SpendCapExceeded:
        raise
    except orclient.OpenRouterError as exc:
        spare = config.STAGE_FALLBACK
        if not spare or spare == model or exc.status == 401:
            raise
        log_line(f"{model} did not answer ({exc.status}); using {spare}")
        return render(spare)


def fix_for(rows: list[dict[str, str]]) -> str:
    """Turn failed checks into one instruction for the retry."""
    return "; ".join(r["note"].rstrip(".") for r in check.failures(rows))[:600]


def stage_photo(
    payload: dict[str, Any], tier: str, look: str, structure: dict[str, Any], photo: str,
    source: Image.Image, model: str, seed: int | None, fix: str | None, name: str = "",
) -> Iterator[dict[str, Any]]:
    """Yield each render with its checklist. Stops after a pass or one retry."""
    for attempt in range(TRIES_PER_RUN):
        used_seed = seed if seed is not None else random.randint(0, 2**31 - 1)
        try:
            image, made_by = render_once(prompt(payload, tier, look, structure, fix), photo, source, model, used_seed)
        except orclient.OpenRouterError:
            if attempt == 0:
                raise
            return  # Keep the first render for a person to judge.
        cost = orclient.last_cost()
        orclient.clear_cost()  # The check may fail before it is billed.
        rows = check.judge(source, image, structure)
        cost += orclient.last_cost()
        yield {"image": image, "rows": rows, "model": made_by, "seed": used_seed, "cost": cost}
        if not check.failures(rows):
            return
        fix = fix_for(rows)
        log_line(f"{name} try {attempt + 1} failed the check: {fix}")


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
    write(
        conn,
        """UPDATE targets SET status=?, error=?, stage_attempts=?
           WHERE id=?""",
        (status, error, attempts, row_id),
    )


def pick_look(conn: sqlite3.Connection, row: sqlite3.Row, source: Image.Image, structure: dict[str, Any]) -> str:
    """Use the look the operator asked for, or choose one, and save it with the room's fixed parts."""
    with _look_lock:  # Workers must see each other's picks.
        look = row["look_want"]
        if look not in looks.LOOKS:
            light = ImageStat.Stat(source.convert("L")).mean[0]
            avoid = row["look"] if row["reject_reason"] == "style" else None
            look = looks.choose(row["tier"], light, looks.recent(conn, row["id"]), row["id"], avoid)
        write(conn, "UPDATE targets SET look=?, look_at=datetime('now'), look_want=NULL, structure_json=? WHERE id=?",
              (look, json.dumps(structure), row["id"]))
        return look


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
        source = fetch_source(photo)
        if row["vision_json"]:
            payload = load_vision(row)
        else:  # A person picked this photo, so nobody has described it yet.
            payload, cost, error = vision_stage.classify_row(photo)
            problem = error if payload is None else vision_stage.skip_reason(payload)
            if payload is None or problem:
                raise ValueError(f"that photo cannot be staged: {problem}")
            write(conn, "UPDATE targets SET vision_json=?, room=?, light=? WHERE id=?",
                  (json.dumps(payload), payload["room"], payload["light"], row["id"]))
        structure = targeting.loads(row["structure_json"], {})
        if structure.get("photo") != photo or not structure.get("items"):
            structure = {"photo": photo, **check.inventory(source)}
            cost += orclient.last_cost()
        look = pick_look(conn, row, source, structure)
        # A new photo or a new look starts fresh; the old problem no longer applies.
        fix = REJECT_HINTS.get(row["reject_reason"] or "")
        if row["reject_reason"] == "structure" and row["qc_flag"]:
            fix = f"{fix}. {row['qc_flag']}"
        fewest = None
        for shot in stage_photo(payload, row["tier"], look, structure, photo, source, model, seed, fix, f"#{row['id']}"):
            cost += shot["cost"]
            version += 1
            source_path = before_path(row["id"], version)
            source.save(source_path, quality=92)
            path = output_path(row["id"], version)
            shot["image"].save(path, "JPEG", quality=94)
            flag, misses = check.flag(shot["rows"]), len(check.failures(shot["rows"]))
            if fewest is not None and misses > fewest:
                write(conn, "UPDATE targets SET stage_cost=COALESCE(?,0)+?, render_version=? WHERE id=?",
                      (row["stage_cost"], cost, version, row["id"]))
                continue  # The retry came out worse, so the first render stays up for review.
            fewest = misses
            write(
                conn,
                """UPDATE targets SET status='staged', staged_path=?, source_path=?, stage_model=?,
                   stage_seed=?, stage_cost=COALESCE(?,0)+?, stage_attempts=?, render_version=?,
                   qc_flag=?, qc_json=?, error=NULL WHERE id=?""",
                (str(path), str(source_path), shot["model"], shot["seed"], row["stage_cost"], cost,
                 attempts, version, flag, json.dumps(shot["rows"]), row["id"]),
            )
            result.update(outcome="staged", path=str(path), qc_flag=flag, cost=cost)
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
            structure = check.inventory(source)
            cost += orclient.last_cost()
            # The rest of the house matches the room the agent already liked.
            look = row["look"] if row["look"] in looks.LOOKS else looks.choose(
                row["tier"], ImageStat.Stat(source.convert("L")).mean[0], [], row["id"])
            flag, fewest = None, None
            for shot in stage_photo(payload, row["tier"], look, structure, url, source, model, None, None, f"photo {number}"):
                cost += shot["cost"]
                misses = len(check.failures(shot["rows"]))
                if fewest is None or misses <= fewest:
                    fewest, flag = misses, check.flag(shot["rows"])
                    shot["image"].save(after, "JPEG", quality=94)
            write(
                conn,
                """INSERT INTO extras(target_id, photo_url, room, before_path, staged_path, qc_flag, cost, created_at)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (row["id"], url, payload["room"], before, after, flag, cost, db.now()),
            )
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
