"""Harvest vacant-looking Redfin listings and agent contacts into SQLite.

  python harvest.py
  python harvest.py --region-id 6011 --pages 5
  python harvest.py --zip 72704 --min-dom 30
  python harvest.py --new-construction --limit 20 --dry-run

The whole region is searched and ranked from search data first. Only the best
``--limit`` new listings are stored as targets. Listing pages add contacts
when they load; when they are blocked the lead is kept and waits for
``outreach.py contact``.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import random
import re
import sqlite3
import time
from typing import Any
from urllib.parse import urljoin

import requests

import db
import targeting

DEFAULT_REGION_ID = 6011
DEFAULT_REGION_TYPE = 6
ZIP_REGION_TYPE = 2
PAGE_SIZE = 350
DEFAULT_PAGES = 5
DEFAULT_MIN_DOM = targeting.MIN_DOM
DEFAULT_LIMIT = 60
BLOCKED_PAGE_LIMIT = 2
SOURCE = "redfin"
PROPERTY_TYPES = {1: "house", 2: "condo", 3: "townhouse", 4: "multi-family", 5: "land",
                  6: "other", 7: "manufactured", 8: "co-op"}
# Plans with renderings rather than photos, and homes with no listing agent.
EXCLUDED_SASHES = {"ready to build": "not built yet", "for sale by owner": "no listing agent"}
CONSECUTIVE_429_LIMIT = 5
UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

PHONE_PATTERNS = (
    re.compile(r"\(?\b(\d{3})\)?[-. ](\d{3})[-. ](\d{4})\b"),
    re.compile(r"\+1[-. ]?\(?(\d{3})\)?[-. ](\d{3})[-. ](\d{4})"),
    re.compile(r"\b(\d{3})[-.](\d{3})[-.](\d{4})\b"),
)
EMAIL_RE = re.compile(r"[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}", re.I)
# {mls}_{version}.jpg is photo 0; {mls}_{index}_{version}.jpg is every other photo.
PHOTO_INDEX_RE = re.compile(r"_(\d+)_[0-9A-Z]+\.(?:jpg|jpeg|webp|png)$", re.I)
PHOTO_ZERO_RE = re.compile(r"_[0-9A-Z]+\.(?:jpg|jpeg|webp|png)$", re.I)
REGION_ID_RE = re.compile(r"region_id=(\d+)")

SESSION = requests.Session()
SESSION.headers.update(
    {
        "User-Agent": UA,
        "Accept-Language": "en-US,en;q=0.9",
        "Accept": "application/json,text/html,*/*",
        "Referer": "https://www.redfin.com/",
    }
)

_consecutive_429 = 0
_blocked_pages = 0


class CircuitOpen(RuntimeError):
    """Raised when five consecutive 429 responses abort the harvest."""


def parse_args() -> argparse.Namespace:
    """Parse harvest CLI flags."""
    parser = argparse.ArgumentParser(description="Harvest Redfin listings into SQLite.")
    parser.add_argument("--region-id", type=int, default=DEFAULT_REGION_ID, help="Redfin region id")
    parser.add_argument("--zip", dest="zip_code", type=str, default=None, help="ZIP code to search")
    parser.add_argument("--pages", type=int, default=DEFAULT_PAGES, help="search pages to fetch")
    parser.add_argument("--limit", type=int, default=DEFAULT_LIMIT,
                        help="max new listings to add, best first")
    parser.add_argument("--dry-run", action="store_true", help="scrape but do not write")
    parser.add_argument("--min-dom", type=int, default=DEFAULT_MIN_DOM, help="minimum days on market unless there is a recent trigger")
    parser.add_argument(
        "--new-construction",
        action="store_true",
        help="keep only new-construction listings",
    )
    return parser.parse_args()


def polite_delay() -> None:
    """Sleep the original 1.2-2.8s inter-request delay."""
    time.sleep(random.uniform(1.2, 2.8))


def page_delay() -> None:
    """Sleep the original 4-8s delay between search pages."""
    time.sleep(random.uniform(4.0, 8.0))


def note_status(status: int) -> None:
    """Track consecutive 429s and trip the circuit breaker at five."""
    global _consecutive_429
    if status == 429:
        _consecutive_429 += 1
        if _consecutive_429 >= CONSECUTIVE_429_LIMIT:
            raise CircuitOpen(
                f"{CONSECUTIVE_429_LIMIT} consecutive 429 responses; aborting harvest"
            )
        return
    _consecutive_429 = 0


def request(url: str, *, timeout: int = 25, tries: int = 4) -> requests.Response | None:
    """GET ``url`` with the original 429/backoff policy plus jitter.

    Returns None when every attempt fails. Raises ``CircuitOpen`` after five
    consecutive 429 responses. Deterministic 403/404 responses are not retried.
    """
    last_error: Exception | None = None
    for attempt in range(tries):
        try:
            response = SESSION.get(url, timeout=timeout)
            note_status(response.status_code)
            if response.status_code == 429:
                delay = 8 * (attempt + 1) + random.uniform(0.0, 2.0)
                time.sleep(delay)
                continue
            if response.status_code in {403, 404}:
                print(f"request failed {url}: {response.status_code}")
                return None
            if response.status_code == 202 or (
                response.status_code == 200
                and "stingray" not in url
                and len(response.text) < 4000
                and "cdn-redfin" not in response.text
            ):
                delay = 4 * (attempt + 1) + random.uniform(0.5, 2.0)
                time.sleep(delay)
                continue
            response.raise_for_status()
            _consecutive_429_reset_on_success()
            return response
        except CircuitOpen:
            raise
        except Exception as exc:
            last_error = exc
            time.sleep(3 * (attempt + 1) + random.uniform(0.0, 1.5))
    if last_error is not None:
        print(f"request failed {url}: {last_error}")
    return None


def _consecutive_429_reset_on_success() -> None:
    """Clear the 429 streak after a successful response."""
    global _consecutive_429
    _consecutive_429 = 0


def jget(url: str, tries: int = 4) -> dict[str, Any] | None:
    """Fetch a Redfin stingray JSON payload, stripping the ``{}&&`` prefix."""
    response = request(url, tries=tries)
    if response is None:
        return None
    text = response.text
    if text.startswith("{}&&"):
        text = text[4:]
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        return None
    if not isinstance(payload, dict):
        return None
    return payload


def field_value(raw: Any) -> Any:
    """Unwrap Redfin ``{value: ...}`` fields. Empty wrappers become None."""
    if isinstance(raw, dict):
        if "value" in raw:
            return raw.get("value")
        return None
    return raw


def as_int(raw: Any, default: int = 0) -> int:
    """Coerce a Redfin numeric field to int."""
    value = field_value(raw)
    if value is None or value == "":
        return default
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def listing_address(home: dict[str, Any]) -> str:
    """Build a stable street address from the GIS home payload."""
    street = field_value(home.get("streetLine")) or home.get("address") or ""
    street = str(street).strip()
    unit = field_value(home.get("unitNumber"))
    if isinstance(unit, (str, int)):
        unit_text = str(unit).strip()
        if unit_text and unit_text not in street:
            street = f"{street} #{unit_text}" if street else f"#{unit_text}"
    return street


def listing_url(home: dict[str, Any]) -> str:
    """Return the absolute Redfin listing URL."""
    path = str(home.get("url") or "")
    if path.startswith("http"):
        return path
    return urljoin("https://www.redfin.com", path)


def listing_dom(home: dict[str, Any]) -> int:
    """Return days on market, falling back to timeOnRedfin milliseconds."""
    if home.get("dom") is not None:
        return as_int(home.get("dom"))
    millis = as_int(home.get("timeOnRedfin"))
    if millis > 10000:
        return max(0, millis // 86_400_000)
    return millis


def is_new_construction(home: dict[str, Any]) -> bool:
    """Return True when the GIS payload marks the listing as new construction."""
    if home.get("isNewConstruction") is True:
        return True
    return bool(home.get("newConstruction"))


def search(region_id: int, region_type: int, page: int) -> list[dict[str, Any]]:
    """Return one GIS search page. ``start`` is used because page_number is ignored."""
    start = max(0, (page - 1) * PAGE_SIZE)
    url = (
        "https://www.redfin.com/stingray/api/gis?al=1&market=national"
        f"&num_homes={PAGE_SIZE}&ord=redfin-recommended-asc&page_number={page}"
        f"&start={start}&region_id={region_id}&region_type={region_type}"
        "&sf=1,2,3,5,6,7&status=9&uipt=1,2,3,4,5,6&v=8&zoomLevel=12"
    )
    payload = jget(url) or {}
    homes = (payload.get("payload") or {}).get("homes") or []
    return [home for home in homes if isinstance(home, dict)]


def zip_region(zip_code: str) -> tuple[int, int]:
    """Resolve a ZIP code to a Redfin region id, falling back to the ZIP itself."""
    response = request(f"https://www.redfin.com/zipcode/{zip_code}")
    if response is not None:
        ids = REGION_ID_RE.findall(response.text)
        for raw in ids:
            region_id = int(raw)
            if region_id != int(zip_code):
                return region_id, ZIP_REGION_TYPE
    return int(zip_code), ZIP_REGION_TYPE


def unescape_html(html: str) -> str:
    """Unescape the JSON Redfin embeds in listing HTML."""
    return (
        html.replace("\\\"", '"')
        .replace("\\u002F", "/")
        .replace("\\/", "/")
    )


def extract_json_string(html: str, key: str) -> str:
    """Return the first JSON string value for ``key`` in listing HTML."""
    match = re.search(rf'"{re.escape(key)}"\s*:\s*"([^"]*)"', html)
    if match:
        return match.group(1).strip()
    return ""


def format_phone(groups: tuple[str, str, str]) -> str:
    """Format a 10-digit phone as ``AAA-BBB-CCCC``."""
    return f"{groups[0]}-{groups[1]}-{groups[2]}"


def phones_in(text: str) -> list[str]:
    """Return unique phone numbers found by the configured patterns."""
    found: list[str] = []
    seen: set[str] = set()
    for pattern in PHONE_PATTERNS:
        for match in pattern.finditer(text):
            phone = format_phone(match.group(1, 2, 3))
            if phone not in seen:
                seen.add(phone)
                found.append(phone)
    return found


def photo_index(url: str) -> int:
    """Return the listing photo index encoded in a CDN URL, or a large fallback."""
    name = url.split("?")[0]
    match = PHOTO_INDEX_RE.search(name)
    if match:
        return int(match.group(1))
    return 0 if PHOTO_ZERO_RE.search(name) else 10_000


def photos_from_html(html: str, mls: str) -> list[str]:
    """Collect this listing's ordered photo URLs, ignoring nearby homes' photos."""
    plain = unescape_html(html)
    best: dict[int, str] = {}
    for url in re.findall(r"https://ssl\.cdn-redfin\.com/photo/[^\"'\\s>]+", plain):
        cleaned = url.rstrip("\\")
        if "/bigphoto/" in cleaned and f"/{mls}_" in cleaned:
            best.setdefault(photo_index(cleaned), cleaned)
    return [best[index] for index in sorted(best) if index < 10_000]


def photos_from_gis(home: dict[str, Any]) -> list[str]:
    """Build full-size photo URLs from search data, with no extra requests.

    ``photos`` looks like ``0-1:1,2-43:0``: index ranges and their version.
    The version matters, because ``{mls}_1.jpg`` is version 1 of photo 0, not
    photo 1.
    """
    data_source = home.get("dataSourceId")
    mls = str(field_value(home.get("mlsId")) or "")
    spec = field_value(home.get("photos"))
    if not data_source or not mls or not isinstance(spec, str):
        return []
    base = f"https://ssl.cdn-redfin.com/photo/{data_source}/bigphoto/{mls[-3:]}/{mls}"
    photos: list[str] = []
    for part in spec.split(","):
        match = re.fullmatch(r"(\d+)(?:-(\d+))?:(\w+)", part.strip())
        if not match:
            continue
        first, last, version = int(match[1]), int(match[2] or match[1]), match[3]
        for index in range(first, last + 1):
            photos.append(f"{base}_{version}.jpg" if index == 0 else f"{base}_{index}_{version}.jpg")
    return photos


def contacts_from_html(html: str) -> dict[str, str]:
    """Extract agent, broker, phone, and email from a listing page."""
    plain = unescape_html(html)
    agent = extract_json_string(plain, "listingAgentName") or extract_json_string(plain, "agentName")
    broker = (
        extract_json_string(plain, "listingBrokerName")
        or extract_json_string(plain, "brokerName")
    )
    agent_phone = extract_json_string(plain, "listingAgentNumber")
    broker_phone = extract_json_string(plain, "listingBrokerNumber")
    email = (
        extract_json_string(plain, "listingAgentEmail")
        or extract_json_string(plain, "agentEmail")
        or extract_json_string(plain, "emailAddress")
    )
    phone = source = ""
    # Best evidence first. Only "agent_label" is trusted without a check.
    contact = re.search(r"Contact:\s*([^<]+)", plain)
    for label, text in (
        ("agent_label", agent_phone),
        ("agent_label", contact.group(1) if contact else ""),
        ("broker_line", broker_phone),
        ("page_guess", plain),
    ):
        found = phones_in(text)
        if found:
            phone, source = found[0], label
            break
    return {"agent": agent, "broker": broker, "phone": phone, "email": email,
            "contact_source": source}


def record_from_home(home: dict[str, Any], region_id: int) -> dict[str, Any]:
    """Turn one search result into target fields, using search data only."""
    photos = photos_from_gis(home)
    return {
        "url": listing_url(home),
        "property_id": as_int(home.get("propertyId")),
        "mls_id": str(field_value(home.get("mlsId")) or ""),
        "region_id": region_id,
        "address": listing_address(home),
        "city": home.get("city"),
        "state": home.get("state"),
        "zip": str(home.get("zip") or field_value(home.get("postalCode")) or ""),
        "price": as_int(home.get("price")),
        "dom": listing_dom(home),
        "property_type": PROPERTY_TYPES.get(as_int(home.get("uiPropertyType")), "other"),
        "beds": home.get("beds"),
        "baths": home.get("baths"),
        "sqft": as_int(home.get("sqFt")) or None,
        "year_built": as_int(home.get("yearBuilt")) or None,
        "new_construction": int(is_new_construction(home)),
        "remarks": str(field_value(home.get("listingRemarks")) or ""),
        "photos": len(photos),
        "photos_json": json.dumps(photos),
        "first_photo": photos[0] if photos else "",
        "last_seen": db.now(),
        "gone_at": None,
        "source": SOURCE,
    }


def sash_exclusion(home: dict[str, Any]) -> str | None:
    """Return an exclusion reason carried by a search badge, or None."""
    for sash in home.get("sashes") or []:
        name = str(sash.get("sashTypeName") or "").lower() if isinstance(sash, dict) else ""
        if name in EXCLUDED_SASHES:
            return EXCLUDED_SASHES[name]
    return None


def relist_date(home: dict[str, Any]) -> str | None:
    """Return when a listing came back, if it was on Redfin before this stint."""
    current = as_int(home.get("timeOnRedfin"))
    original = as_int(home.get("originalTimeOnRedfin"))
    if current <= 0 or original - current < 86_400_000:
        return None
    when = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None) - dt.timedelta(milliseconds=current)
    return when.isoformat(timespec="seconds")


def snapshot(conn: sqlite3.Connection, record: dict[str, Any], home: dict[str, Any]) -> None:
    """Record this sighting and copy price-cut and relist history onto ``record``."""
    old = conn.execute(
        "SELECT * FROM snapshots WHERE property_id=?", (record["property_id"],)
    ).fetchone()
    seen = record["last_seen"]
    cut_at = old["cut_at"] if old else None
    cut_from = old["cut_from"] if old else None
    relisted = relist_date(home) or (old["relisted_at"] if old else None)
    if old:
        if record["price"] and old["price"] and record["price"] < old["price"]:
            cut_at, cut_from = seen, old["price"]
        if old["gone_at"] or (old["mls_id"] and old["mls_id"] != record["mls_id"]):
            relisted = seen
    conn.execute(
        """INSERT INTO snapshots(property_id, mls_id, region_id, price, first_seen,
             last_seen, cut_at, cut_from, relisted_at, gone_at)
           VALUES (?,?,?,?,?,?,?,?,?,NULL)
           ON CONFLICT(property_id) DO UPDATE SET mls_id=excluded.mls_id,
             region_id=excluded.region_id, price=excluded.price, last_seen=excluded.last_seen,
             cut_at=excluded.cut_at, cut_from=excluded.cut_from,
             relisted_at=excluded.relisted_at, gone_at=NULL""",
        (record["property_id"], record["mls_id"], record["region_id"], record["price"],
         seen, seen, cut_at, cut_from, relisted),
    )
    record.update(cut_at=cut_at, cut_from=cut_from, relisted_at=relisted)


def add_contacts(record: dict[str, Any]) -> bool:
    """Read contacts from the listing page. Returns False when it is blocked.

    A blocked page is not retried or worked around: after two in a row the run
    stops asking and the leads go to the lookup list.
    """
    global _blocked_pages
    if _blocked_pages >= BLOCKED_PAGE_LIMIT:
        return False
    page = request(record["url"], tries=1)
    if page is None or len(page.text) < 4000:
        _blocked_pages += 1
        if _blocked_pages == BLOCKED_PAGE_LIMIT:
            print("listing pages are blocked; keeping leads without contacts")
        return False
    _blocked_pages = 0
    record.update({k: v for k, v in contacts_from_html(page.text).items() if v})
    photos = photos_from_html(page.text, record["mls_id"])
    if len(photos) > record["photos"]:
        record.update(photos=len(photos), photos_json=json.dumps(photos), first_photo=photos[0])
    return True


def find_target(conn: sqlite3.Connection, record: dict[str, Any]) -> sqlite3.Row | None:
    """Return the stored target for this property, even if its URL changed."""
    return conn.execute(
        "SELECT * FROM targets WHERE property_id=? OR url=? OR url LIKE ? ORDER BY id LIMIT 1",
        (record["property_id"], record["url"], f"%/home/{record['property_id']}"),
    ).fetchone()


def persist(conn: sqlite3.Connection, record: dict[str, Any], previous: sqlite3.Row | None) -> None:
    """Insert or refresh a target. Vision, staging and contact choices are kept."""
    fields = dict(record)
    if previous is not None:
        fields.pop("source")
        # Contacts only fill gaps; a hand-entered contact always wins.
        for name in ("agent", "broker", "phone", "email", "contact_source"):
            if previous[name] or not fields.get(name):
                fields.pop(name, None)
        if previous["phone"]:
            fields.pop("contact_source", None)
        # A new MLS number is a new listing, maybe with a new agent. A lead already contacted
        # keeps its agent, because that is what stops a second pitch to the same person.
        old, new = str(previous["mls_id"] or ""), str(fields.get("mls_id") or "")
        if old and new and old != new and not previous["sent_at"]:
            fields.update(
                agent=None, broker=None, email=None, phone=None, office_phone=None,
                contact_source=None, contact_url=None, contact_ok=0, contact_checked_at=None,
            )
        # New photos deserve another look at a home that had nothing to stage.
        if previous["status"] == "skip" and previous["photos"] != fields["photos"]:
            fields.update(status="new", vision_json=None, triage_json=None, vision_attempts=0)
        sets = ", ".join(f"{name}=?" for name in fields)
        conn.execute(f"UPDATE targets SET {sets} WHERE id=?", (*fields.values(), previous["id"]))
    else:
        marks = ",".join("?" for _ in fields)
        conn.execute(f"INSERT INTO targets({','.join(fields)}) VALUES ({marks})", tuple(fields.values()))


def retire_missing(conn: sqlite3.Connection, region_id: int, started: str) -> int:
    """Mark listings that vanished from a complete region search as off market."""
    conn.execute(
        "UPDATE snapshots SET gone_at=? WHERE region_id=? AND last_seen<? AND gone_at IS NULL",
        (db.now(), region_id, started),
    )
    return conn.execute(
        """UPDATE targets SET gone_at=? WHERE gone_at IS NULL AND region_id=?
           AND (last_seen IS NULL OR last_seen<?)""",
        (db.now(), region_id, started),
    ).rowcount


def search_all(
    region_id: int, region_type: int, pages: int
) -> tuple[list[dict[str, Any]], bool]:
    """Return every search result and whether the whole region was covered."""
    homes: dict[int, dict[str, Any]] = {}
    for page in range(1, max(1, pages) + 1):
        batch = search(region_id, region_type, page)
        for home in batch:
            pid = as_int(home.get("propertyId"))
            if pid:
                homes.setdefault(pid, home)
        if len(batch) < PAGE_SIZE:
            # An empty page can also mean a failed request, so it proves nothing.
            return list(homes.values()), bool(batch)
        if page < pages:
            page_delay()
    return list(homes.values()), False


def harvest(args: argparse.Namespace) -> dict[str, int]:
    """Search, rank, and store the best new listings; refresh known ones."""
    region_id, region_type = args.region_id, DEFAULT_REGION_TYPE
    counts = {"found": 0, "excluded": 0, "refreshed": 0, "new": 0, "gone": 0}
    conn = db.conn()
    started = db.now()
    try:
        if args.zip_code:
            region_id, region_type = zip_region(args.zip_code)
        homes, complete = search_all(region_id, region_type, args.pages)
        counts["found"] = len(homes)
        fresh: list[tuple[float, dict[str, Any]]] = []
        for home in homes:
            record = record_from_home(home, region_id)
            snapshot(conn, record, home)
            reason = sash_exclusion(home) or targeting.exclude_reason(record, args.min_dom)
            record["exclude_reason"] = reason
            previous = find_target(conn, record)
            if previous is not None:
                persist(conn, record, previous)
                counts["refreshed"] += 1
            elif reason:
                counts["excluded"] += 1
            elif not args.new_construction or record["new_construction"]:
                fresh.append((targeting.score(record), record))
        if complete:
            counts["gone"] = retire_missing(conn, region_id, started)
        if not args.dry_run:
            conn.commit()

        fresh.sort(key=lambda item: item[0], reverse=True)
        chosen = fresh if args.limit is None else fresh[: args.limit]
        print(f"{len(fresh)} new listings qualify; keeping the best {len(chosen)}")
        for points, record in chosen:
            try:
                loaded = add_contacts(record)
            except CircuitOpen as exc:
                print(exc)
                globals()["_blocked_pages"] = BLOCKED_PAGE_LIMIT
                loaded = False
            persist(conn, record, None)
            if not args.dry_run:
                conn.commit()
            counts["new"] += 1
            print(f"new {record['address']} ${record['price']:,} {record['dom']}d "
                  f"photos={record['photos']} score={points}", flush=True)
            if loaded:
                polite_delay()
        if args.dry_run:
            conn.rollback()
        else:
            targeting.rescore(conn)
    except CircuitOpen as exc:
        print(f"{exc}; keeping rows collected so far")
        if args.dry_run:
            conn.rollback()
    finally:
        conn.close()
    return counts


def main() -> None:
    """Harvest listings and print a summary."""
    counts = harvest(parse_args())
    print(" / ".join(f"{name} {value}" for name, value in counts.items()))
    if not counts["found"]:
        raise SystemExit("search returned nothing; Redfin may be rate limiting. Try again later.")


if __name__ == "__main__":
    main()
