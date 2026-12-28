"""Find listing-agent contacts on public, syndicated listing pages.

  python contacts.py
  python contacts.py --limit 20
  python contacts.py --ids 2,10
  python contacts.py --recheck        # also refresh leads that have a contact

Coldwell Banker publishes every MLS listing, not just its own, with the listing
agent, brokerage and current status. A page only counts when its MLS number
matches the lead's exactly, so a neighbor's or an expired listing's agent can
never be attached. Contacts entered by hand are never overwritten.
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import time
from typing import Any, Iterator

import requests

import config
import db
import targeting

SITEMAP_INDEX = "https://www.coldwellbanker.com/xml-sitemap/states/sitemapindex-listings.xml"
CACHE_DIR = config.ROOT / ".cache"
CACHE_HOURS = 24
DELAY_S = 1.0
MAX_CONSECUTIVE_FAILURES = 4
ACTIVE = frozenset({"ACTIVE", "COMING SOON", "NEW", "BACK ON MARKET"})
OFF_MARKET = frozenset({"PENDING", "SOLD", "CLOSED", "CONTINGENT", "WITHDRAWN", "EXPIRED",
                        "CANCELED", "CANCELLED", "ACTIVE UNDER CONTRACT", "UNDER CONTRACT"})
STREET_WORDS = frozenset("n s e w ne nw se sw ave avenue dr drive st street rd road ln lane ct court "
                         "cir circle way loop pl place blvd hts hght xing crossing trl trail".split())

SESSION = requests.Session()
SESSION.headers["User-Agent"] = "Mozilla/5.0 (compatible; listing-contact-lookup/1.0)"


def fetch(url: str) -> str | None:
    """GET one public page politely. Returns None when it is unavailable."""
    time.sleep(DELAY_S)
    try:
        response = SESSION.get(url, timeout=40)
    except requests.RequestException:
        return None
    return response.text if response.status_code == 200 else None


def listing_urls(state: str) -> list[str]:
    """Return every syndicated listing URL for a state, cached for a day."""
    state = state.lower()
    cache = CACHE_DIR / f"listings-{state}.json"
    if cache.exists() and time.time() - cache.stat().st_mtime < CACHE_HOURS * 3600:
        return json.loads(cache.read_text())
    index = fetch(SITEMAP_INDEX) or ""
    maps = [u for u in re.findall(r"<loc>(.*?)</loc>", index) if f"sitemap-listings-{state}-" in u]
    print(f"reading {len(maps)} listing indexes for {state.upper()}", flush=True)
    urls: list[str] = []
    complete = bool(maps)
    for url in maps:
        text = fetch(url)
        if text is None:
            complete = False
            continue
        urls += re.findall(r"<loc>(.*?)</loc>", text)
    if complete:  # Never cache a partial index: it would hide leads for a day.
        CACHE_DIR.mkdir(exist_ok=True)
        cache.write_text(json.dumps(urls))
    return urls


def index_by_number(urls: list[str]) -> dict[str, list[tuple[set[str], str]]]:
    """Group listing URLs by street number for quick matching."""
    index: dict[str, list[tuple[set[str], str]]] = {}
    for url in urls:
        match = re.search(r"/([^/]+)/lid-", url)
        if match:
            tokens = [t for t in match[1].split("-") if t]
            if tokens:
                index.setdefault(tokens[0], []).append((set(tokens[1:]), url))
    return index


def candidate_urls(address: str, index: dict[str, list[tuple[set[str], str]]]) -> list[str]:
    """Return pages whose address could be this one; the MLS number decides."""
    tokens = re.findall(r"[a-z0-9]+", (address or "").lower())
    if not tokens:
        return []
    names = {t for t in tokens[1:] if t not in STREET_WORDS and not t.isdigit()}
    unit = tokens[-1] if "#" in address else None
    found = [(words, url) for words, url in index.get(tokens[0], []) if names <= words]
    found.sort(key=lambda item: unit not in item[0] if unit else False)
    return [url for _, url in found][:4]


def walk(node: Any) -> Iterator[dict[str, Any]]:
    """Yield every object in a nested JSON value."""
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from walk(value)
    elif isinstance(node, list):
        for value in node:
            yield from walk(value)


def digits(text: Any) -> str | None:
    """Return a phone as AAA-BBB-CCCC, or None."""
    number = re.sub(r"\D", "", str(text or ""))
    number = number[1:] if len(number) == 11 and number[0] == "1" else number
    return f"{number[:3]}-{number[3:6]}-{number[6:]}" if len(number) == 10 else None


def tidy(name: Any) -> str:
    """Turn an all-caps MLS name into normal capitalization."""
    text = " ".join(str(name or "").split())
    if text != text.upper():
        return text
    words = text.title().replace("Llc", "LLC").replace("'S", "'s")
    return re.sub(r"\bMc([a-z])", lambda m: "Mc" + m[1].upper(), words)


def parse_listing(html: str, mls_id: str) -> dict[str, Any] | None:
    """Read the listing with exactly this MLS number, or None if it is not here."""
    match = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', html, re.S)
    if not match:
        return None
    try:
        data = json.loads(match[1])
    except ValueError:
        return None
    listing = attribution = None
    status = None
    for node in walk(data):
        if "agentOffice" in node and str(node.get("listingId")) == mls_id:
            listing = listing or node
        if str(node.get("mlsListingId")) == mls_id and "agentOrOfficePhoneEmail" in node:
            attribution = attribution or node
        own = node.get("listingAttribution")
        if isinstance(own, dict) and str(own.get("mlsListingId")) == mls_id:
            status = status or node.get("standardStatus")
    if listing is None:
        return None
    office = listing["agentOffice"].get("listOffice") or {}
    agent = listing["agentOffice"].get("listAgent") or {}
    office_phone = digits(office.get("listOfficePhone"))
    published = (attribution or {}).get("agentOrOfficePhoneEmail")
    email = next((e.strip().lower() for e in (agent.get("listAgentEmail"), published)
                  if targeting.valid_email(e)), None)
    # Only a number that differs from the brokerage line can be the agent's own.
    phones = [digits(v) for k, v in agent.items() if "phone" in k.lower()] + [digits(published)]
    own_phone = next((p for p in phones if p and p != office_phone), None)
    return {
        "agent": tidy(agent.get("listAgentFullname")),
        "broker": tidy(office.get("listOfficeName")),
        "email": email,
        "phone": own_phone,
        "office_phone": office_phone,
        "status": str(status or "").upper(),
    }


def save(conn: sqlite3.Connection, row: sqlite3.Row, found: dict[str, Any], url: str) -> str:
    """Store one result and return a short outcome."""
    fields: dict[str, Any] = {"contact_checked_at": db.now(), "contact_url": url,
                              "office_phone": found["office_phone"]}
    if found["status"] in OFF_MARKET:
        fields["gone_at"] = db.now()
    elif found["status"] in ACTIVE:
        fields.update(last_seen=db.now(), gone_at=None)
    if row["contact_source"] != "manual":
        fields.update({k: found[k] for k in ("agent", "broker", "email") if found[k]})
        if found["phone"]:
            fields.update(phone=found["phone"], contact_source="agent_label")
        elif row["contact_source"] not in ("agent_label",):
            fields.update(phone=None, contact_source="mls" if found["email"] else None)
    conn.execute(f"UPDATE targets SET {', '.join(f'{k}=?' for k in fields)} WHERE id=?",
                 (*fields.values(), row["id"]))
    conn.commit()
    if "gone_at" in fields and fields["gone_at"]:
        return f"off market ({found['status'].lower()})"
    return found["email"] and "email" or found["phone"] and "phone" or "office line only"


def main() -> None:
    """Look up contacts for live leads that need one."""
    parser = argparse.ArgumentParser(description="Find listing-agent contacts.")
    parser.add_argument("--limit", type=int, default=100)
    parser.add_argument("--ids", type=str, default=None, help="comma-separated target ids")
    parser.add_argument("--recheck", action="store_true", help="also refresh leads with a contact")
    args = parser.parse_args()
    conn = db.conn()
    where = ["exclude_reason IS NULL", "status NOT IN ('skip','dead','won')",
             "mls_id IS NOT NULL", "mls_id<>''"]
    params: list[Any] = []
    if args.ids:
        ids = [int(i) for i in args.ids.split(",") if i.strip()]
        where.append(f"id IN ({','.join('?' * len(ids))})")
        params += ids
    else:
        where.append("gone_at IS NULL")
        if not args.recheck:
            where.append("contact_ok=0")
    rows = conn.execute(
        f"SELECT * FROM targets WHERE {' AND '.join(where)} ORDER BY score DESC LIMIT ?",
        (*params, args.limit)).fetchall()
    counts: dict[str, int] = {}
    indexes: dict[str, dict[str, list[tuple[set[str], str]]]] = {}
    failures = 0
    for row in rows:
        state = (row["state"] or "").lower()
        if state not in indexes:
            indexes[state] = index_by_number(listing_urls(state)) if len(state) == 2 else {}
        outcome = "not found"
        for url in candidate_urls(row["address"], indexes[state]):
            html = fetch(url)
            if html is None:
                failures += 1
                outcome = "page unavailable"
                continue
            failures = 0
            found = parse_listing(html, str(row["mls_id"]))
            if found:
                outcome = save(conn, row, found, url)
                break
            outcome = "not found"
        if outcome == "not found":
            conn.execute("UPDATE targets SET contact_checked_at=? WHERE id=?", (db.now(), row["id"]))
            conn.commit()
        counts[outcome] = counts.get(outcome, 0) + 1
        print(f"{row['id']} {row['address']}: {outcome}", flush=True)
        if failures >= MAX_CONSECUTIVE_FAILURES:
            print("pages keep failing; stopping here. Run again later.")
            break
    targeting.rescore(conn)
    conn.close()
    print("contacts: " + (" / ".join(f"{k} {v}" for k, v in counts.items()) or "nothing to look up"))


if __name__ == "__main__":
    main()
