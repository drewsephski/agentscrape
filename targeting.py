"""Who is worth pitching: exclusions, contact rules, and the 0-100 score.

Everything here reads stored columns only, so the rules do not care whether a
listing came from Redfin, a licensed feed, or manual entry.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import sqlite3
from typing import Any, Mapping

import config

STAGEABLE_TYPES = frozenset({"house", "condo", "townhouse"})
MIN_PHOTOS = 5
MIN_DOM = 21
RECENT_DAYS = 30
AGENT_COOLDOWN_DAYS = 30
# Page-wide phone matches and brokerage lines are leads for a lookup, not contacts.
TRUSTED_PHONE_SOURCES = frozenset({"manual", "agent_label", "seed"})
EMAIL_RE = re.compile(r"^[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}$", re.I)

REMARK_EXCLUSIONS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("teardown or investor", re.compile(
        r"tear.?down|investor special|cash only|uninhabitable|needs? (?:a )?(?:full|complete|total) (?:rehab|renovation)"
        r"|sold (?:strictly )?as.is|handyman special", re.I)),
    ("auction", re.compile(r"\bauction\b", re.I)),
    ("tenant occupied", re.compile(r"tenant.occupied|currently (?:leased|rented)|tenants? in place", re.I)),
    ("not built yet", re.compile(r"to.be.built|not yet (?:built|started)|proposed construction", re.I)),
    ("already staged or furnished", re.compile(
        r"virtual(?:ly)?.stag|professionally staged|(?:sold|comes|offered|fully) furnished|furnishings (?:convey|included)", re.I)),
)
VACANT_RE = re.compile(
    r"\bvacant\b|immediate (?:occupancy|possession)|quick (?:close|closing|possession)|move.in.ready", re.I)


def get(row: Mapping[str, Any] | sqlite3.Row, key: str) -> Any:
    """Read a field from a dict or a sqlite row, or None when absent."""
    return row[key] if key in row.keys() else None


def loads(raw: Any, default: Any) -> Any:
    """Parse stored JSON, returning ``default`` when it is empty or invalid."""
    try:
        return json.loads(raw) if raw else default
    except (TypeError, ValueError):
        return default


def days_since(stamp: str | None) -> float | None:
    """Return days since an ISO timestamp, or None."""
    if not stamp:
        return None
    try:
        then = dt.datetime.fromisoformat(stamp)
    except ValueError:
        return None
    now = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
    return (now - then).total_seconds() / 86400


def recent(stamp: str | None) -> bool:
    """Return True when the timestamp falls inside the recent-trigger window."""
    age = days_since(stamp)
    return age is not None and age <= RECENT_DAYS


def exclude_reason(row: Mapping[str, Any], min_dom: int = MIN_DOM) -> str | None:
    """Return why a listing should never reach a paid call, or None."""
    kind = get(row, "property_type")
    if kind and kind not in STAGEABLE_TYPES:
        return f"type={kind}"
    price = int(get(row, "price") or 0)
    if not config.MIN_PRICE <= price <= config.MAX_PRICE:
        return "price outside band"
    if int(get(row, "photos") or 0) < MIN_PHOTOS:
        return f"fewer than {MIN_PHOTOS} photos"
    remarks = get(row, "remarks") or ""
    for reason, pattern in REMARK_EXCLUSIONS:
        if pattern.search(remarks):
            return reason
    trigger = (get(row, "new_construction") or recent(get(row, "cut_at"))
               or recent(get(row, "relisted_at")))
    if int(get(row, "dom") or 0) < min_dom and not trigger:
        return f"under {min_dom} days with no trigger"
    return None


def agent_key(agent: str | None, email: str | None = None, phone: str | None = None) -> str | None:
    """Return a stable identity for grouping one agent's listings."""
    name = re.sub(r"[^a-z ]", "", (agent or "").lower())
    name = " ".join(name.split())
    if name:
        return name
    return (email or "").lower().strip() or (phone or "").strip() or None


def valid_email(email: str | None) -> bool:
    """Return True for a plausible, non-Redfin address."""
    email = (email or "").strip()
    return bool(EMAIL_RE.match(email)) and not email.lower().endswith("@redfin.com")


def contact_usable(row: Mapping[str, Any], shared_phones: set[str]) -> bool:
    """Return True when the row has an email or a phone tied to the agent.

    A number listed for two different agents is an office line, so it does not
    count unless someone entered it by hand.
    """
    if valid_email(get(row, "email")):
        return True
    phone, source = get(row, "phone"), get(row, "contact_source")
    if not phone or source not in TRUSTED_PHONE_SOURCES:
        return False
    return source == "manual" or phone not in shared_phones


def visual_points(row: Mapping[str, Any]) -> float:
    """Score visual need out of 40. Uses remarks until photos are triaged."""
    triage = loads(get(row, "triage_json"), None)
    if not triage:
        points = 5.0
        if VACANT_RE.search(get(row, "remarks") or ""):
            points += 12
        if get(row, "new_construction"):
            points += 10
        return points
    # Only rooms confirmed at full size count. Contact sheets overstate them.
    rooms = {c["payload"].get("room") for c in loads(get(row, "candidates_json"), [])}
    if not rooms:
        return 0.0
    # The photo's own rating (usually 6-9) separates otherwise equal leads.
    hero = float(loads(get(row, "vision_json"), {}).get("hero") or 6)
    points = (22.0 if get(row, "room") == "living" else 15.0) + max(0.0, min(hero - 6, 3.0))
    if len(rooms) > 1:
        points += 5
    if triage.get("dark") or triage.get("poor_quality"):
        points += 10
    return points


def urgency_points(row: Mapping[str, Any]) -> float:
    """Score the seller's reason to act now, out of 30."""
    dom = int(get(row, "dom") or 0)
    if 45 <= dom <= 120:
        points = 15.0
    elif 21 <= dom < 45 or 120 < dom <= 180:
        points = 8.0
    else:
        points = 3.0 if dom > 180 else 0.0
    points += 10 if recent(get(row, "cut_at")) else 0
    points += 5 if recent(get(row, "relisted_at")) else 0
    points += 8 if get(row, "new_construction") else 0
    return min(points, 30.0)


def fit_points(row: Mapping[str, Any]) -> float:
    """Score commercial fit out of 15."""
    price = int(get(row, "price") or 0)
    points = 10.0 if 325_000 <= price <= 700_000 else 5.0
    return points + (5 if get(row, "property_type") in {"house", "townhouse"} else 0)


def score(row: Mapping[str, Any], agent_listings: int = 0) -> float:
    """Return pitch priority from 0 to 100."""
    leverage = 15 if agent_listings >= 3 else 8 if agent_listings == 2 else 0
    return round(visual_points(row) + urgency_points(row) + fit_points(row) + leverage, 1)


def rescore(conn: sqlite3.Connection) -> None:
    """Recompute agent_key, contact_ok and score for every unsent target."""
    rows = conn.execute("SELECT * FROM targets").fetchall()
    keys = {r["id"]: agent_key(r["agent"], r["email"], r["phone"]) for r in rows}
    phone_agents: dict[str, set[str]] = {}
    listings: dict[str, int] = {}
    for r in rows:
        key = keys[r["id"]]
        if key and r["phone"]:
            phone_agents.setdefault(r["phone"], set()).add(key)
        if key and not r["gone_at"] and not r["exclude_reason"] and r["status"] not in ("skip", "dead"):
            listings[key] = listings.get(key, 0) + 1
    shared = {phone for phone, agents in phone_agents.items() if len(agents) > 1}
    for r in rows:
        key = keys[r["id"]]
        conn.execute(
            "UPDATE targets SET agent_key=?, contact_ok=?, score=? WHERE id=?",
            (key, int(contact_usable(r, shared)), score(r, listings.get(key or "", 0)), r["id"]),
        )
    conn.commit()


def held_agents(conn: sqlite3.Connection) -> dict[str, str]:
    """Return agents who should not get a new pitch, with the reason."""
    held: dict[str, str] = {}
    for r in conn.execute(
        """SELECT t.agent_key, e.kind, e.at, e.detail FROM events e JOIN targets t ON t.id=e.target_id
           WHERE t.agent_key IS NOT NULL ORDER BY e.at"""
    ):
        if r["kind"] == "reply" and r["detail"] == "no":
            held[r["agent_key"]] = "said no"
        elif r["kind"] == "sent" and held.get(r["agent_key"]) != "said no":
            if (days_since(r["at"]) or 0) < AGENT_COOLDOWN_DAYS:
                held[r["agent_key"]] = "was contacted recently"
    return held


def reasons(row: Mapping[str, Any], agent_listings: int = 0) -> list[str]:
    """Return the plain-language reasons this listing is worth a pitch."""
    out: list[str] = []
    names = {"living": "living room", "dining": "dining room"}
    if get(row, "room"):
        rooms = {c["payload"].get("room") for c in loads(get(row, "candidates_json"), [])} - {get(row, "room")}
        out.append(f"empty {names.get(get(row, 'room'), get(row, 'room'))}")
        out += [f"empty {names.get(room, room)} too" for room in sorted(r for r in rooms if r)]
    if int(get(row, "dom") or 0) >= MIN_DOM:
        out.append(f"{get(row, 'dom')} days on market")
    if recent(get(row, "cut_at")) and get(row, "cut_from"):
        out.append(f"price cut ${int(get(row, 'cut_from')) - int(get(row, 'price')):,}")
    if recent(get(row, "relisted_at")):
        out.append("recently relisted")
    if get(row, "new_construction"):
        out.append("new construction")
    if agent_listings > 1:
        out.append(f"agent has {agent_listings} qualifying listings")
    return out
