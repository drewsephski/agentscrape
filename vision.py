"""Find the best empty room in each listing with the OpenRouter vision model.

  python vision.py
  python vision.py --limit 10
  python vision.py --ids 1,2,3
  python vision.py --dry-run
  python vision.py --force

Two passes: a cheap look at contact sheets of every photo, then a full-size
check of the few best empty rooms. A lead is only skipped when every photo was
actually looked at; anything less is retried on a later run.
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

import requests
from PIL import Image, ImageDraw, ImageFont

import config
import db
import orclient
import targeting

SYS = """You inspect real-estate photos. Reply with JSON only:
{"kind":"empty|furnished|exterior|rendering|floorplan|other","room":"living|bedroom|dining|kitchen|bath|office|other",
 "walls":"<color + texture>","floor":"<material + tone>","window":"<count, position, blinds or bare>",
 "door":"<present and where>","light":"<source, direction, hardness>","tier":"budget|mid|luxury",
 "hero":<1-10>,"unfinished":true|false,"overlay_text":true|false}
kind=empty only for a real photograph taken inside a room with no movable furniture at all. Anything taken outdoors,
including porches, patios and garages, is exterior. Drawings, computer renderings and AI-generated images are rendering. Built-ins, appliances and fireplaces are not furniture.
room: an open main room is living, even when a kitchen is visible behind it. Use other for hallways, closets,
laundry, garages, basements and unfinished spaces.
hero: how well this photo would sell the room once furnished. High = wide view, plenty of open floor, level
camera, decent light. Low = tight corner, mostly wall or ceiling, doorway view, blurry.
unfinished: construction is not complete (bare drywall, subfloor, missing trim or fixtures).
overlay_text: a caption, disclaimer or logo is printed on the photo."""

TRIAGE_SYS = """You see a contact sheet of numbered photos from one home listing. Reply with JSON only:
{"empty":[{"n":<photo number>,"room":"living|bedroom|dining|office","hero":<1-10>}],
 "furnished_rooms":<count>,"dark":true|false,"poor_quality":true|false,"dated":true|false,"cluttered":true|false,
 "not_this_home":true|false}
empty: only living rooms, bedrooms, dining rooms or offices with bare floors and no movable furniture. Leave out
kitchens, baths, hallways, closets, garages, exteriors, floor plans, drawings and any room with furniture.
hero: how good the photo would look once furnished (wide view and open floor score high).
dark: interiors are mostly dim. poor_quality: blurry, crooked or phone-snapshot photos.
not_this_home: printed text on any photo says stock photography, representative photo, model home, rendering or
AI-generated. A price or lender promotion alone does not count.
dated: old finishes. cluttered: rooms full of belongings."""

KINDS = frozenset({"empty", "furnished", "exterior", "rendering", "floorplan", "other"})
ROOMS = frozenset({"living", "bedroom", "dining", "kitchen", "bath", "office", "other"})
TIERS = frozenset({"budget", "mid", "luxury"})
READY_ROOMS = frozenset({"living", "bedroom", "dining", "office"})
REQUIRED_TEXT_FIELDS = ("walls", "floor", "light")
OPTIONAL_TEXT_FIELDS = ("window", "door")
NONE_VISIBLE = "none visible"
MAX_PHOTOS = 60
SHEET_COLS, SHEET_ROWS = 4, 3
CELL_W, CELL_H = 400, 300
MAX_VERIFY = 3
MIN_PHOTO_WIDTH = 700
MAX_VISION_ATTEMPTS = 3
DEFAULT_LIMIT = 60
# The main living space sells a listing best, so it wins close calls.
ROOM_BONUS = {"living": 3, "dining": 1, "bedroom": 1, "office": 0}

_thread = threading.local()
_print_lock = threading.Lock()


def parse_args() -> argparse.Namespace:
    """Parse the vision CLI. No flags preserves the original run-all behaviour."""
    parser = argparse.ArgumentParser(description="Classify new listing photos.")
    parser.add_argument("--limit", type=int, default=DEFAULT_LIMIT, help="max rows, best score first")
    parser.add_argument("--ids", type=str, default=None, help="comma-separated target ids")
    parser.add_argument("--dry-run", action="store_true", help="classify but do not write")
    parser.add_argument("--force", action="store_true", help="re-run already-processed rows")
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
    return conn


def close_thread_conn() -> None:
    """Close this thread's SQLite connection if it was opened."""
    conn = getattr(_thread, "conn", None)
    if conn is not None:
        conn.close()
        _thread.conn = None


def tier_for(price: int | None) -> str:
    """Map listing price to the staging tier used by the rest of the pipeline."""
    value = int(price or 0)
    return "budget" if value < 300000 else "mid" if value < 700000 else "luxury"


def _optional_text(value: Any) -> str:
    """Return a usable optional field, defaulting missing values to none visible."""
    if value is None:
        return NONE_VISIBLE
    if isinstance(value, str) and not value.strip():
        return NONE_VISIBLE
    if isinstance(value, str):
        return value.strip()
    return str(value)


def normalize_vision(payload: dict[str, Any]) -> dict[str, Any]:
    """Fill missing door/window fields so later staging prompts stay complete."""
    normalized = dict(payload)
    for field in OPTIONAL_TEXT_FIELDS:
        normalized[field] = _optional_text(normalized.get(field))
    return normalized


def validate_vision(payload: dict[str, Any]) -> str | None:
    """Return a schema-violation reason, or None if ``payload`` is valid.

    A missing door or window is legal, as is the literal ``none visible``.
    """
    kind = payload.get("kind")
    if kind not in KINDS:
        return f"kind must be one of {sorted(KINDS)}, got {kind!r}"
    room = payload.get("room")
    if room not in ROOMS:
        return f"room must be one of {sorted(ROOMS)}, got {room!r}"
    for field in REQUIRED_TEXT_FIELDS:
        value = payload.get(field)
        if not isinstance(value, str) or not value.strip():
            return f"{field} must be a non-empty string, got {value!r}"
    for field in OPTIONAL_TEXT_FIELDS:
        value = payload.get(field)
        if value is None:
            continue
        if isinstance(value, str):
            continue
        return f"{field} must be a string when present, got {value!r}"
    hero = payload.get("hero")
    if isinstance(hero, bool) or not isinstance(hero, (int, float)):
        return f"hero must be a number, got {hero!r}"
    tier = payload.get("tier")
    if tier not in TIERS:
        return f"tier must be one of {sorted(TIERS)}, got {tier!r}"
    return None


def describe_photo(url: str, repair: str | None = None) -> tuple[dict[str, Any], float]:
    """Call the vision model and return ``(parsed_json, cost)``."""
    user = "Inspect this photo."
    if repair:
        user = (
            "Inspect this photo.\n\n"
            f"Your previous JSON failed validation: {repair}. "
            "Reply with JSON only matching the schema."
        )
    parsed = orclient.describe(url, SYS, user, response_format="json_object")
    return parsed, orclient.last_cost()


def classify_row(url: str) -> tuple[dict[str, Any] | None, float, str | None]:
    """Describe a photo, validate it, and retry once on schema failure.

    Returns ``(payload, cost, error)``. ``payload`` is None when both
    attempts fail validation or the model reply cannot be parsed.
    """
    cost = 0.0
    last_reason = "vision classification failed"
    schema_failed = False
    for attempt in range(2):
        repair = last_reason if attempt else None
        try:
            payload, call_cost = describe_photo(url, repair=repair)
            cost += call_cost
        except orclient.SpendCapExceeded:
            raise
        except orclient.OpenRouterError as exc:
            last_reason = str(exc)
            # Parse failures are treated like schema failures and retried once.
            if attempt == 0 and (
                "JSON" in last_reason or "json" in last_reason
            ):
                schema_failed = True
                continue
            return None, cost, last_reason
        reason = validate_vision(payload)
        if reason is None:
            return normalize_vision(payload), cost, None
        last_reason = reason
        schema_failed = True
    if schema_failed:
        return None, cost, last_reason
    return None, cost, last_reason


def skip_reason(payload: dict[str, Any]) -> str | None:
    """Return why a valid classification is not stageable, else None."""
    if payload["kind"] != "empty":
        return str(payload["kind"])
    if payload["room"] not in READY_ROOMS:
        return f"room={payload['room']}"
    if payload.get("unfinished") is True:
        return "unfinished"
    # Builders print "stock photography" disclaimers on photos of other homes.
    if payload.get("overlay_text") is True:
        return "text on photo"
    return None


def row_get(row: sqlite3.Row, key: str) -> Any:
    """Read a sqlite row field, returning None when the column is absent."""
    if key not in row.keys():
        return None
    return row[key]


def photo_candidates(row: sqlite3.Row) -> list[str]:
    """Return photo URLs to try, preferring ``photos_json`` when it is present.

    ``photos_json`` is walked in order and capped at eight URLs. When it is
    null, the row falls back to ``first_photo``.
    """
    raw = row_get(row, "photos_json")
    if raw:
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, list):
            urls = [item.strip() for item in parsed if isinstance(item, str) and item.strip()]
            if urls:
                return urls[:MAX_PHOTOS]
    photo = row_get(row, "first_photo")
    if isinstance(photo, str) and photo.strip():
        return [photo.strip()]
    return []


def select_rows(conn: sqlite3.Connection, args: argparse.Namespace) -> list[sqlite3.Row]:
    """Select live, qualified rows, best score first."""
    clauses = ["gone_at IS NULL", "exclude_reason IS NULL"]
    params: list[Any] = []
    if args.force:
        clauses.append("status IN ('new','ready','skip')")
    else:
        clauses.append("status='new'")
        clauses.append("COALESCE(vision_attempts,0) < ?")
        params.append(MAX_VISION_ATTEMPTS)
    ids = parse_ids(args.ids)
    if ids is not None:
        if not ids:
            return []
        placeholders = ",".join("?" for _ in ids)
        clauses.append(f"id IN ({placeholders})")
        params.extend(ids)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    sql = f"SELECT * FROM targets {where} ORDER BY score DESC, id"
    if args.limit is not None:
        sql += " LIMIT ?"
        params.append(args.limit)
    return list(conn.execute(sql, params).fetchall())


def fetch_thumb(url: str) -> Image.Image | None:
    """Download one photo at contact-sheet size, or None when it will not load."""
    try:
        response = requests.get(url, timeout=30)
        response.raise_for_status()
        image = Image.open(io.BytesIO(response.content))
        image.draft("RGB", (CELL_W * 2, CELL_H * 2))
        image = image.convert("RGB")
        image.thumbnail((CELL_W, CELL_H))
        return image
    except Exception:
        return None


def contact_sheet(cells: list[tuple[int, Image.Image]]) -> str:
    """Tile numbered thumbnails into one JPEG data URL."""
    rows = -(-len(cells) // SHEET_COLS)
    sheet = Image.new("RGB", (SHEET_COLS * CELL_W, rows * CELL_H), "white")
    draw = ImageDraw.Draw(sheet)
    font = ImageFont.load_default(size=36)
    for slot, (number, image) in enumerate(cells):
        x, y = (slot % SHEET_COLS) * CELL_W, (slot // SHEET_COLS) * CELL_H
        sheet.paste(image, (x, y))
        draw.rectangle((x, y, x + 62, y + 46), fill="black")
        draw.text((x + 8, y + 2), str(number), fill="yellow", font=font)
    out = io.BytesIO()
    sheet.save(out, "JPEG", quality=85)
    return "data:image/jpeg;base64," + base64.b64encode(out.getvalue()).decode()


def triage(urls: list[str]) -> tuple[dict[str, Any], float, bool]:
    """Look at every photo on contact sheets.

    Returns ``(summary, cost, complete)``. ``complete`` is False when any photo
    or sheet could not be read, so "nothing found" cannot be trusted.
    """
    with ThreadPoolExecutor(max_workers=6) as pool:
        thumbs = list(pool.map(fetch_thumb, urls))
    cells = [(n, image) for n, image in enumerate(thumbs, start=1) if image is not None]
    complete = len(cells) == len(urls)
    size = SHEET_COLS * SHEET_ROWS
    empty: dict[int, dict[str, Any]] = {}
    votes = {"dark": 0, "poor_quality": 0, "dated": 0, "cluttered": 0}
    not_this_home = False
    cost, sheets, furnished = 0.0, 0, 0
    for start in range(0, len(cells), size):
        batch = cells[start : start + size]
        numbers = {n for n, _ in batch}
        try:
            reply = orclient.describe(
                contact_sheet(batch), TRIAGE_SYS,
                f"Photos {min(numbers)} to {max(numbers)}.", response_format="json_object",
            )
        except orclient.SpendCapExceeded:
            raise
        except orclient.OpenRouterError as exc:
            log_line(f"contact sheet failed: {exc}")
            complete = False
            continue
        cost += orclient.last_cost()
        sheets += 1
        for item in reply.get("empty") or []:
            if not isinstance(item, dict) or item.get("room") not in READY_ROOMS:
                continue
            try:
                number, hero = int(item["n"]), float(item.get("hero") or 5)
            except (KeyError, TypeError, ValueError):
                continue
            if number in numbers:
                empty[number] = {"n": number, "room": item["room"], "hero": hero}
        not_this_home = not_this_home or reply.get("not_this_home") is True
        for name in votes:
            votes[name] += reply.get(name) is True
        count = reply.get("furnished_rooms")
        furnished += count if isinstance(count, int) else 0
    summary: dict[str, Any] = {"empty": list(empty.values()), "furnished_rooms": furnished,
                               "not_this_home": not_this_home}
    summary.update({name: sheets > 0 and count * 2 > sheets for name, count in votes.items()})
    return summary, cost, complete


def big_enough(url: str) -> bool:
    """Check a photo's real size. An unreachable photo is left to the next step."""
    try:
        response = requests.get(url, timeout=30)
        response.raise_for_status()
        return max(Image.open(io.BytesIO(response.content)).size) >= MIN_PHOTO_WIDTH
    except requests.RequestException:
        return True
    except OSError:
        return False


def photo_hash(url: str) -> str | None:
    """Return a 256-bit difference hash, used to spot reused builder photos."""
    image = fetch_thumb(url)
    if image is None:
        return None
    small = image.convert("L").resize((17, 16))
    pixels = list(small.tobytes())
    bits = "".join("1" if pixels[y * 17 + x] > pixels[y * 17 + x + 1] else "0"
                   for y in range(16) for x in range(16))
    return f"{int(bits, 2):064x}"


def skip_reused_photos(conn: sqlite3.Connection) -> int:
    """Skip unstaged leads whose room photo also appears on another listing.

    Builders reuse one home's photos across a subdivision. Pitching "your empty
    living room" with another home's photo would end the conversation.
    """
    rows = conn.execute("SELECT id, status, photo_hash FROM targets WHERE photo_hash IS NOT NULL").fetchall()
    reused = {
        r["id"] for r in rows for other in rows
        if r["id"] != other["id"]
        and (int(r["photo_hash"], 16) ^ int(other["photo_hash"], 16)).bit_count() <= 8
    }
    for r in rows:
        if r["id"] in reused and r["status"] == "ready":
            db.write_retry(lambda row_id=r["id"]: conn.execute(
                "UPDATE targets SET status='skip', error='photo reused on another listing' WHERE id=?",
                (row_id,)))
    db.write_retry(conn.commit)
    return len(reused)


def rank(room: str, hero: Any) -> float:
    """Order rooms by how well they would carry a pitch."""
    return float(hero or 0) + ROOM_BONUS.get(room, 0)


def classify_listing(row: sqlite3.Row) -> dict[str, Any]:
    """Pick the best empty room. Returns outcome, triage, candidates and cost."""
    urls = photo_candidates(row)
    if not urls:
        raise ValueError("no photos")
    summary, cost, complete = triage(urls)
    if summary["not_this_home"]:
        return {"outcome": "skipped", "reason": "stock photos, not this home", "triage": summary,
                "candidates": [], "cost": cost}
    found = sorted(summary["empty"], key=lambda r: rank(r["room"], r["hero"]), reverse=True)
    confirmed: list[dict[str, Any]] = []
    checked = 0
    for item in found:
        # Stop once there is enough to choose from; keep looking if there is not.
        if checked >= MAX_VERIFY and confirmed:
            break
        url = urls[item["n"] - 1]
        if not big_enough(url):
            continue  # The image model rejects thumbnails, and they pitch badly.
        payload, call_cost, error = classify_row(url)
        cost += call_cost
        checked += 1
        if payload is None:
            log_line(f"{row['id']} photo {item['n']} check failed: {error}")
            complete = False
        elif skip_reason(payload) is None:
            confirmed.append({"n": item["n"], "url": url, "payload": payload})
        else:
            # The close look overruled the contact sheet.
            summary["empty"].remove(item)
    confirmed.sort(key=lambda c: rank(c["payload"]["room"], c["payload"]["hero"]), reverse=True)
    outcome = "ready" if confirmed else "skipped" if complete else "failed"
    return {"outcome": outcome, "reason": "no empty room to stage", "triage": summary, "candidates": confirmed, "cost": cost}


def write_result(conn: sqlite3.Connection, row: sqlite3.Row, result: dict[str, Any]) -> None:
    """Persist one listing's outcome."""
    cost = float(row_get(row, "vision_cost") or 0) + result["cost"]

    def go() -> None:
        if result["outcome"] == "failed":
            conn.execute(
                """UPDATE targets SET error=?, vision_cost=?,
                   vision_attempts=COALESCE(vision_attempts,0)+1 WHERE id=?""",
                ("photos not fully checked; will retry", cost, row["id"]),
            )
        elif result["outcome"] == "skipped":
            conn.execute(
                """UPDATE targets SET status='skip', error=?, triage_json=?,
                   vision_model=?, vision_cost=? WHERE id=?""",
                (result["reason"], json.dumps(result["triage"]), config.VISION_MODEL, cost, row["id"]),
            )
        else:
            best = result["candidates"][0]
            payload = best["payload"]
            conn.execute(
                """UPDATE targets SET status='ready', room=?, light=?, tier=?, stage_photo=?, photo_hash=?,
                   vision_json=?, candidates_json=?, triage_json=?, vision_model=?, vision_cost=?,
                   stage_attempts=0, error=NULL WHERE id=?""",
                (payload["room"], payload["light"], tier_for(row["price"]), best["url"], photo_hash(best["url"]),
                 json.dumps(payload), json.dumps(result["candidates"]), json.dumps(result["triage"]),
                 config.VISION_MODEL, cost, row["id"]),
            )
        conn.commit()

    db.write_retry(go)


def process_row(row: sqlite3.Row, dry_run: bool, stop: threading.Event) -> dict[str, Any]:
    """Classify one row on this worker thread and write through its connection."""
    base = {"id": row["id"], "outcome": "deferred", "error": None}
    if stop.is_set():
        return base
    try:
        result = {**base, **classify_listing(row)}
        if not dry_run:
            write_result(thread_conn(), row, result)
        return result
    except orclient.SpendCapExceeded as exc:
        # Nothing is written, so the lead is picked up again next run.
        stop.set()
        return {**base, "error": str(exc)}
    except Exception as exc:
        if not dry_run:
            conn = thread_conn()

            def go() -> None:
                conn.execute(
                    "UPDATE targets SET error=?, vision_attempts=COALESCE(vision_attempts,0)+1 WHERE id=?",
                    (str(exc), row["id"]),
                )
                conn.commit()

            db.write_retry(go)
        return {**base, "outcome": "failed", "error": str(exc)}
    finally:
        close_thread_conn()


def log_line(message: str) -> None:
    """Print one status line without interleaving worker output."""
    with _print_lock:
        print(message)


def main() -> None:
    """Run vision classification over the selected rows."""
    args = parse_args()
    config.verify_startup()
    start_spend = orclient.total_spend()
    listing = db.conn()
    try:
        rows = select_rows(listing, args)
    finally:
        listing.close()

    stop = threading.Event()
    counts = {"processed": 0, "ready": 0, "skipped": 0, "failed": 0}
    workers = max(1, int(config.CONCURRENCY))

    with ThreadPoolExecutor(max_workers=workers) as pool:
        pending = {}
        row_iter = iter(rows)

        def submit_next() -> bool:
            if stop.is_set():
                return False
            try:
                row = next(row_iter)
            except StopIteration:
                return False
            pending[pool.submit(process_row, row, args.dry_run, stop)] = row["id"]
            return True

        for _ in range(workers):
            if not submit_next():
                break

        while pending:
            done = next(as_completed(pending))
            pending.pop(done)
            result = done.result()
            outcome = result["outcome"]
            if outcome == "deferred":
                log_line(f"{result['id']} deferred: {result['error'] or 'budget used'}")
            else:
                counts["processed"] += 1
                counts[outcome] += 1
                detail = result["error"] or (result.get("reason", "") if outcome == "skipped" else "")
                if result.get("candidates"):
                    best = result["candidates"][0]
                    detail = f"{best['payload']['room']} photo {best['n']} hero={best['payload']['hero']}"
                log_line(f"{result['id']} {outcome} {detail}")
            if stop.is_set() or orclient.spend_cap_reached():
                stop.set()
                continue
            submit_next()

    if not args.dry_run:
        conn = db.conn()
        skip_reused_photos(conn)
        targeting.rescore(conn)
        conn.close()
    spend = orclient.total_spend() - start_spend
    print(
        f"processed {counts['processed']} / ready {counts['ready']} / "
        f"skipped {counts['skipped']} / failed {counts['failed']} / "
        f"spend {spend:.6f}"
    )


if __name__ == "__main__":
    main()
