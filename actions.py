"""Everything an operator can do to a lead. The CLI and the web app both use this.

Functions take an open connection, change state, commit, and return a short
message. They raise :class:`ActionError` when the lead is not in a state where
the action makes sense. Nothing here sends a message or takes a payment.
"""

from __future__ import annotations

import datetime as dt
import json
import pathlib
import re
import sqlite3
from typing import Any

import check
import config
import db
import looks
import packet
import targeting

FOLLOW_AFTER_DAYS = 3
MAX_FOLLOWUPS = 2
STALE_HOURS = 48
LIVE = "gone_at IS NULL AND exclude_reason IS NULL"
REJECT_REASONS = ("scale", "structure", "style", "photo", "other")
REPLY_KINDS = ("interested", "question", "price", "no", "auto")
CHANNELS = ("email", "text")
STAGES = ("harvest", "contact", "vision", "stage", "review", "packet", "outreach",
          "followup", "talks", "won", "lost", "filtered")


class ActionError(ValueError):
    """An action that does not apply, explained for the operator."""


def in_days(days: float) -> str:
    return (dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
            + dt.timedelta(days=days)).isoformat(timespec="seconds")


def get_lead(c: sqlite3.Connection, lead_id: int) -> sqlite3.Row:
    row = c.execute("SELECT * FROM targets WHERE id=?", (lead_id,)).fetchone()
    if row is None:
        raise ActionError(f"There is no lead #{lead_id}.")
    return row


def update(c: sqlite3.Connection, lead_id: int, **fields: Any) -> None:
    sets = ", ".join(f"{name}=?" for name in fields)
    c.execute(f"UPDATE targets SET {sets} WHERE id=?", (*fields.values(), lead_id))


def one_of(value: str, allowed: tuple[str, ...], label: str) -> str:
    if value not in allowed:
        raise ActionError(f"{label} must be one of: {', '.join(allowed)}.")
    return value


# --- where a lead is ----------------------------------------------------------

def stage_of(row: sqlite3.Row) -> str:
    """Return the pipeline stage a lead is sitting in."""
    status = row["status"]
    if status == "won":
        return "won"
    if status == "dead" or (status == "replied" and row["reply_kind"] == "no"):
        return "lost"
    if status == "replied":
        return "talks"
    if status == "sent":
        due = row["next_follow_at"] and row["next_follow_at"] <= db.now()
        return "followup" if due or (row["followups"] or 0) > 0 else "outreach"
    if row["gone_at"] or row["exclude_reason"] or status == "skip":
        return "filtered"
    if status == "approved":
        return "packet"
    if status in ("staged", "rejected"):
        return "review"
    if not row["contact_ok"]:
        return "contact" if row["contact_checked_at"] or status != "new" else "harvest"
    return "vision" if status == "new" else "stage"


def sender(c: sqlite3.Connection) -> dict[str, str]:
    """Return the sender identity from settings, falling back to .env."""
    saved = {r["key"]: r["value"] for r in c.execute("SELECT key, value FROM settings")}
    return {"name": saved.get("sender_name") or config.SENDER_NAME,
            "address": saved.get("sender_address") or config.SENDER_ADDRESS}


def save_sender(c: sqlite3.Connection, name: str, address: str) -> str:
    name, address = name.strip(), " ".join(address.split())
    if len(name) < 2:
        raise ActionError("Enter the name you sign messages with.")
    if not re.search(r"\d", address) or len(address) < 10:
        raise ActionError("Enter a full mailing address, including the street or PO box number.")
    for key, value in (("sender_name", name), ("sender_address", address)):
        c.execute("INSERT INTO settings(key,value) VALUES (?,?) "
                  "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))
    c.commit()
    return "Sender saved."


def blockers(row: sqlite3.Row, held: dict[str, str], who: dict[str, str]) -> list[str]:
    """Return what stops an approved lead from being sent. Empty means ready."""
    out = []
    if not (who["name"] and who["address"]):
        out.append("Add your name and mailing address")
    if not row["contact_ok"]:
        out.append("Add a verified agent contact")
    if row["agent_key"] in held:
        out.append(f"This agent {held[row['agent_key']]}")
    age = targeting.days_since(row["last_seen"])
    if age is None or age * 24 > STALE_HOURS:
        out.append("Recheck that the listing is still active")
    for path in ("staged_path", "source_path"):
        if not row[path] or not pathlib.Path(row[path]).exists():
            out.append("The image file is missing; stage it again")
            break
    return out


def best_channel(row: sqlite3.Row) -> str:
    return "email" if targeting.valid_email(row["email"]) else "text"


def agent_count(c: sqlite3.Connection, row: sqlite3.Row) -> int:
    if not row["agent_key"]:
        return 0
    return c.execute(
        f"SELECT COUNT(*) FROM targets WHERE agent_key=? AND {LIVE} AND status NOT IN ('skip','dead')",
        (row["agent_key"],)).fetchone()[0]


def other_listings(c: sqlite3.Connection, row: sqlite3.Row) -> list[str]:
    """Return up to two more of this agent's addresses with confirmed empty rooms."""
    if not row["agent_key"]:
        return []
    return [r["address"] for r in c.execute(
        f"""SELECT address FROM targets WHERE agent_key=? AND id<>? AND {LIVE}
            AND status IN ('ready','staged','approved') ORDER BY score DESC LIMIT 2""",
        (row["agent_key"], row["id"]))]


def build_packet(c: sqlite3.Connection, row: sqlite3.Row) -> tuple[pathlib.Path, dict[str, str]]:
    """Write this lead's packet folder and return it with the message drafts."""
    try:
        return packet.build(row, other_listings(c, row), sender(c))
    except (OSError, TypeError) as exc:
        raise ActionError(f"The packet could not be built: {exc}") from exc


# --- contact ------------------------------------------------------------------

def save_contact(c: sqlite3.Connection, lead_id: int, agent: str = "", broker: str = "",
                 email: str = "", phone: str = "") -> str:
    """Save a hand-checked contact, and reuse it for the agent's other listings."""
    row = get_lead(c, lead_id)
    fields: dict[str, Any] = {k: v.strip() for k, v in
                              (("agent", agent), ("broker", broker), ("email", email), ("phone", phone))
                              if v and v.strip()}
    if not fields:
        raise ActionError("Enter an agent name, brokerage, email or phone.")
    if "email" in fields and not targeting.valid_email(fields["email"]):
        raise ActionError(f"{fields['email']} is not a usable email address.")
    if "phone" in fields:
        number = re.sub(r"\D", "", fields["phone"])
        number = number[1:] if len(number) == 11 and number[0] == "1" else number
        if len(number) != 10:
            raise ActionError(f"{fields['phone']} is not a 10-digit phone number.")
        fields["phone"] = f"{number[:3]}-{number[3:6]}-{number[6:]}"
    if "phone" in fields or "email" in fields:
        # An older number that nobody confirmed must not become trusted here.
        if "phone" not in fields and row["contact_source"] not in ("manual", "agent_label"):
            fields["phone"] = None
        fields["contact_source"] = "manual"
    update(c, lead_id, **fields)
    new = get_lead(c, lead_id)
    shared = 0
    if new["contact_source"] == "manual" and new["agent"] and new["broker"]:
        shared = c.execute(
            """UPDATE targets SET phone=?, email=?, contact_source='manual'
               WHERE id<>? AND lower(agent)=lower(?) AND lower(broker)=lower(?)
                 AND COALESCE(contact_source,'')<>'manual'""",
            (new["phone"], new["email"], lead_id, new["agent"], new["broker"])).rowcount
    targeting.rescore(c)
    message = "Contact saved." if get_lead(c, lead_id)["contact_ok"] else \
        "Saved, but an email or direct phone is still needed."
    return message + (f" Also added to {shared} more of this agent's listings." if shared else "")


# --- review -------------------------------------------------------------------

def approve(c: sqlite3.Connection, lead_id: int, anyway: bool = False) -> str:
    """Approve a render. One that failed the check needs a second, explicit yes."""
    row = get_lead(c, lead_id)
    if row["status"] != "staged":
        raise ActionError(f"#{lead_id} has no staged image waiting for review.")
    if not row["staged_path"] or not pathlib.Path(row["staged_path"]).exists():
        raise ActionError("The staged image file is missing. Stage it again.")
    failed = check.failures(targeting.loads(row["qc_json"], []))
    if failed and not anyway:
        raise ActionError(f"The check found a problem: {failed[0]['note']}. Approve again if you looked and it is fine.")
    update(c, lead_id, status="approved", reject_reason=None)
    c.commit()
    return "Approved."


def unapprove(c: sqlite3.Connection, lead_id: int) -> str:
    if get_lead(c, lead_id)["status"] != "approved":
        raise ActionError(f"#{lead_id} is not approved.")
    update(c, lead_id, status="staged")
    c.commit()
    return "Moved back to review."


def reject(c: sqlite3.Connection, lead_id: int, reason: str) -> str:
    row = get_lead(c, lead_id)
    if row["status"] not in ("staged", "approved"):
        raise ActionError(f"#{lead_id} has no staged image to reject.")
    one_of(reason, REJECT_REASONS, "Reason")
    update(c, lead_id, status="rejected", reject_reason=reason)
    c.commit()
    return "Rejected."


def rooms(row: sqlite3.Row) -> list[dict[str, Any]]:
    """Return the other empty rooms of this listing that could be staged instead."""
    photos = targeting.loads(row["photos_json"], [])
    found = {x["url"]: {"n": x.get("n"), "url": x["url"], "room": x["payload"]["room"]}
             for x in targeting.loads(row["candidates_json"], [])}
    for item in targeting.loads(row["triage_json"], {}).get("empty", []):
        number = item.get("n")
        if isinstance(number, int) and 1 <= number <= len(photos) and item.get("room") in looks.LOOKS["clay"].rooms:
            found.setdefault(photos[number - 1], {"n": number, "url": photos[number - 1], "room": item["room"]})
    found.pop(row["stage_photo"], None)
    return list(found.values())


def restage(c: sqlite3.Connection, lead_id: int, reason: str = "", look: str = "", photo: str = "") -> str:
    """Queue one new render: same room, a different furniture look, or another photo."""
    row = get_lead(c, lead_id)
    if row["status"] not in ("staged", "approved", "rejected", "stage_failed", "ready"):
        raise ActionError(f"#{lead_id} cannot be staged again now.")
    if look and look not in looks.LOOKS:
        raise ActionError("That furniture look does not exist.")
    fields: dict[str, Any] = {"look_want": look or None}
    message = "Queued for another render."
    if photo:
        if photo not in {r["url"] for r in rooms(row)}:
            raise ActionError("That photo is not one of the empty rooms.")
        known = next((x["payload"] for x in targeting.loads(row["candidates_json"], []) if x["url"] == photo), None)
        fields.update(stage_photo=photo, vision_json=json.dumps(known) if known else None)
        if known:
            fields.update(room=known["room"], light=known["light"])
        reason, message = "", "Queued with the photo you picked."
    elif look:
        reason, message = "", f"Queued with {looks.LOOKS[look].name.lower()}."
    if reason:
        one_of(reason, REJECT_REASONS, "Reason")
    if reason == "photo":  # Legacy path: move on to the next-best room by itself.
        update(c, lead_id, status="rejected", reject_reason=reason)
        return requeue(c, lead_id)
    fields.update(status="ready", stage_attempts=0, error=None, reject_reason=reason or None)
    update(c, lead_id, **fields)
    c.commit()
    return message


def confirm_active(c: sqlite3.Connection, lead_id: int) -> str:
    """Record that a person opened the listing and saw it is still for sale."""
    get_lead(c, lead_id)
    update(c, lead_id, last_seen=db.now(), gone_at=None)
    c.commit()
    return "Marked as still active."


def set_proof(c: sqlite3.Connection, lead_id: int, allowed: bool) -> str:
    """Record whether this before/after may appear on the public page."""
    row = get_lead(c, lead_id)
    # The pitch says the sample was not posted anywhere, so only an agent who answered can allow it.
    if allowed and stage_of(row) not in ("talks", "won"):
        raise ActionError("Ask the agent first. You can record permission once they have replied.")
    update(c, lead_id, proof_ok_at=db.now() if allowed else None)
    c.commit()
    return "Allowed on the website." if allowed else "Kept off the website."


def requeue(c: sqlite3.Connection, lead_id: int) -> str:
    """Send one reject back for a new render, or on to its next-best room."""
    row = get_lead(c, lead_id)
    if row["status"] not in ("rejected", "stage_failed"):
        raise ActionError(f"#{lead_id} is not waiting to be staged again.")
    fields: dict[str, Any] = {"status": "ready", "stage_attempts": 0}
    message = "Queued for another render."
    if row["reject_reason"] == "photo":
        left = [x for x in targeting.loads(row["candidates_json"], []) if x["url"] != row["stage_photo"]]
        if left:
            best = left[0]["payload"]
            fields.update(stage_photo=left[0]["url"], vision_json=json.dumps(best), room=best["room"],
                          light=best["light"], candidates_json=json.dumps(left), reject_reason=None)
            message = f"Queued with a different photo ({best['room']})."
        else:
            fields.update(status="skip", error="no other empty room to stage")
            message = "No other empty room to stage, so this lead is filtered out."
    update(c, lead_id, **fields)
    c.commit()
    return message


def drop(c: sqlite3.Connection, lead_id: int) -> str:
    """Take an unsent lead out of the running."""
    row = get_lead(c, lead_id)
    if row["sent_at"]:
        raise ActionError("This lead was already sent. Mark it lost instead.")
    update(c, lead_id, status="skip", error="dropped by you")
    c.commit()
    return "Dropped."


# --- outreach -----------------------------------------------------------------

def need_sent(row: sqlite3.Row) -> None:
    if not row["sent_at"]:
        raise ActionError(f"#{row['id']} has not been logged as sent.")


def log_sent(c: sqlite3.Connection, lead_id: int, channel: str | None = None,
             message_id: str | None = None) -> str:
    row = get_lead(c, lead_id)
    if row["status"] != "approved":
        raise ActionError(f"#{lead_id} is not approved and waiting to be sent.")
    problems = blockers(row, targeting.held_agents(c), sender(c))
    if problems:
        raise ActionError("Not ready to send. " + ". ".join(problems) + ".")
    channel = one_of(channel or best_channel(row), CHANNELS, "Channel")
    if not row["email" if channel == "email" else "phone"]:
        raise ActionError(f"There is no {'email' if channel == 'email' else 'phone number'} for this agent.")
    fields = {"status": "sent", "sent_at": db.now(), "followups": 0,
              "next_follow_at": in_days(FOLLOW_AFTER_DAYS), "error": None}
    if message_id:
        fields["message_id"] = message_id
    update(c, lead_id, **fields)
    db.add_event(c, lead_id, "sent", channel)
    c.commit()
    return f"Logged as sent by {channel}. Follow up in {FOLLOW_AFTER_DAYS} days."


def log_follow(c: sqlite3.Connection, lead_id: int, channel: str | None = None) -> str:
    row = get_lead(c, lead_id)
    if row["status"] != "sent":
        raise ActionError("Only leads waiting on a reply get follow-ups.")
    count = (row["followups"] or 0) + 1
    if count > MAX_FOLLOWUPS:
        raise ActionError(f"This lead already had {MAX_FOLLOWUPS} follow-ups. Mark it lost or wait for a reply.")
    channel = one_of(channel or best_channel(row), CHANNELS, "Channel")
    due = in_days(FOLLOW_AFTER_DAYS * (count + 1)) if count < MAX_FOLLOWUPS else None
    update(c, lead_id, followups=count, next_follow_at=due)
    db.add_event(c, lead_id, "follow", channel)
    c.commit()
    return f"Follow-up {count} logged. " + (f"Next one is due {due[:10]}." if due else "That was the last one.")


def log_reply(c: sqlite3.Connection, lead_id: int, kind: str) -> str:
    row = get_lead(c, lead_id)
    need_sent(row)
    one_of(kind, REPLY_KINDS, "Reply")
    db.add_event(c, lead_id, "reply", detail=kind)
    if kind == "auto":
        c.commit()
        return "Auto-reply noted. The follow-up stays scheduled."
    if row["status"] != "won":
        update(c, lead_id, status="replied", replied_at=db.now(), reply_kind=kind, next_follow_at=None)
    c.commit()
    return "Marked as no. This agent won't be pitched again." if kind == "no" else "Reply logged."


def mark_won(c: sqlite3.Connection, lead_id: int, amount: float | None = None) -> str:
    row = get_lead(c, lead_id)
    need_sent(row)
    if amount is not None and not 0 <= amount < 1_000_000:
        raise ActionError("Enter the agreed amount as a positive number.")
    images = 1 + len(good_extras(c, lead_id))
    c.execute("""INSERT INTO orders(target_id, images, amount, created_at) VALUES (?,?,?,?)
                 ON CONFLICT(target_id) DO UPDATE SET images=excluded.images,
                 amount=COALESCE(excluded.amount, orders.amount)""", (lead_id, images, amount, db.now()))
    if row["status"] != "won":
        db.add_event(c, lead_id, "won")
        update(c, lead_id, status="won", sold_at=db.now(), next_follow_at=None)
    c.commit()
    return "Sale recorded." if amount is None else f"Sale recorded at ${amount:,.0f}."


def mark_dead(c: sqlite3.Connection, lead_id: int) -> str:
    row = get_lead(c, lead_id)
    if row["status"] == "won":
        raise ActionError("This lead is already won.")
    update(c, lead_id, status="dead", next_follow_at=None)
    db.add_event(c, lead_id, "dead")
    c.commit()
    return "Marked as lost."


def add_note(c: sqlite3.Connection, lead_id: int, text: str) -> str:
    row = get_lead(c, lead_id)
    text = " ".join(text.split())
    if not text:
        raise ActionError("Write a note first.")
    line = f"{db.now()[:10]} {text}"
    update(c, lead_id, notes=f"{row['notes']}\n{line}" if row["notes"] else line)
    c.commit()
    return "Note saved."


# --- delivery -----------------------------------------------------------------

def good_extras(c: sqlite3.Connection, lead_id: int) -> list[sqlite3.Row]:
    return c.execute("SELECT * FROM extras WHERE target_id=? AND status='approved' ORDER BY id",
                     (lead_id,)).fetchall()


def review_extra(c: sqlite3.Connection, extra_id: int, keep: bool) -> str:
    changed = c.execute("UPDATE extras SET status=? WHERE id=?",
                        ("approved" if keep else "rejected", extra_id)).rowcount
    if not changed:
        raise ActionError("That photo no longer exists.")
    c.commit()
    return "Photo added to the delivery." if keep else "Photo removed."


def deliver(c: sqlite3.Connection, lead_id: int) -> str:
    """Write the full-size, labeled files an agent receives after saying yes."""
    row = get_lead(c, lead_id)
    if stage_of(row) not in ("talks", "won"):
        raise ActionError("Deliver full-size files after the agent says yes.")
    extras = good_extras(c, lead_id)
    try:
        path = packet.build_order(row, extras, sender(c))
    except (OSError, TypeError) as exc:
        raise ActionError(f"The files could not be prepared: {exc}") from exc
    c.execute("""INSERT INTO orders(target_id, images, folder, created_at) VALUES (?,?,?,?)
                 ON CONFLICT(target_id) DO UPDATE SET images=excluded.images, folder=excluded.folder""",
              (lead_id, 1 + len(extras), str(path), db.now()))
    c.commit()
    count = 1 + len(extras)
    return f"{count} full-size file{'s' if count > 1 else ''} ready in {path}."


def mark_delivered(c: sqlite3.Connection, lead_id: int) -> str:
    if not c.execute("UPDATE orders SET delivered_at=? WHERE target_id=? AND folder IS NOT NULL",
                     (db.now(), lead_id)).rowcount:
        raise ActionError("Prepare the full-size files first.")
    db.add_event(c, lead_id, "delivered")
    c.commit()
    return "Delivery logged."


# --- report -------------------------------------------------------------------

LEADS_SQL = """SELECT t.id, t.room, t.region_id, (t.new_construction=1) new_build,
    (SELECT channel FROM events WHERE target_id=t.id AND kind='sent' ORDER BY id LIMIT 1) channel,
    EXISTS(SELECT 1 FROM events WHERE target_id=t.id AND kind='reply' AND detail<>'auto') replied,
    EXISTS(SELECT 1 FROM events WHERE target_id=t.id AND kind='reply'
           AND detail IN ('interested','question','price')) positive,
    EXISTS(SELECT 1 FROM events WHERE target_id=t.id AND kind='won') won,
    (SELECT amount FROM orders WHERE target_id=t.id) revenue
    FROM targets t WHERE EXISTS(SELECT 1 FROM events WHERE target_id=t.id AND kind='sent')"""


def report(c: sqlite3.Connection) -> dict[str, Any]:
    """Count from the event log, so a lead that later dies still counts as sent."""
    total = c.execute(f"""SELECT COUNT(*) sent, COALESCE(SUM(replied),0) replied,
        COALESCE(SUM(positive),0) positive, COALESCE(SUM(won),0) won,
        COALESCE(SUM(CASE WHEN won THEN revenue END),0) revenue FROM ({LEADS_SQL})""").fetchone()
    cost = c.execute("""SELECT COALESCE(SUM(COALESCE(vision_cost,0)+COALESCE(stage_cost,0)),0)
        + (SELECT COALESCE(SUM(cost),0) FROM extras) FROM targets""").fetchone()[0]
    groups = {}
    for column in ("channel", "room", "new_build", "region_id"):
        groups[column] = [dict(r) for r in c.execute(
            f"""SELECT {column} key, COUNT(*) sent, SUM(replied) replied, SUM(positive) positive,
                SUM(won) won FROM ({LEADS_SQL}) GROUP BY {column} ORDER BY sent DESC""")]
    return {**dict(total), "cost": round(cost, 4), "groups": groups}
