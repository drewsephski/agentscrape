"""Send approved packet emails over SMTP.

  python send.py
  python send.py --ids 12
  python send.py --dry-run

Sends only status='approved' rows whose actions.blockers() list is empty.
A bounce leaves the lead approved. Manual outreach.py log still works when
SMTP_HOST is unset.
"""

from __future__ import annotations

import argparse
import smtplib
import sqlite3
import sys
import time
from email.message import EmailMessage
from email.utils import make_msgid, parseaddr

import actions
import config
import db
import packet
import targeting


def parse_args() -> argparse.Namespace:
    """Parse send CLI flags."""
    parser = argparse.ArgumentParser(description="Send approved packet emails.")
    parser.add_argument("--ids", type=str, default=None, help="comma-separated target ids")
    parser.add_argument("--dry-run", action="store_true", help="print messages and send nothing")
    return parser.parse_args()


def parse_ids(raw: str | None) -> list[int] | None:
    """Parse ``--ids 1,2,3`` into a list of integers."""
    if raw is None:
        return None
    ids: list[int] = []
    for part in raw.split(","):
        part = part.strip()
        if part:
            ids.append(int(part))
    return ids


def smtp_ready() -> bool:
    """Return True when outbound SMTP is configured."""
    return bool(config.SMTP_HOST and config.SMTP_FROM)


def from_domain() -> str:
    """Return the domain part of SMTP_FROM for Message-ID."""
    address = parseaddr(config.SMTP_FROM)[1]
    if "@" not in address:
        raise actions.ActionError("SMTP_FROM must be an email address.")
    return address.rsplit("@", 1)[1]


def split_draft(draft: str) -> tuple[str, str]:
    """Return ``(subject, body)`` from an email draft."""
    if draft.startswith("Subject: "):
        subject, _, body = draft.partition("\n")
        return subject.removeprefix("Subject: ").strip(), body.strip()
    return "", draft.strip()


def ready_rows(c: sqlite3.Connection, ids: list[int] | None) -> list[sqlite3.Row]:
    """Return approved leads that actions.blockers() says can go out."""
    sql = "SELECT * FROM targets WHERE status='approved'"
    params: list[int] = []
    if ids is not None:
        if not ids:
            return []
        sql += f" AND id IN ({','.join('?' for _ in ids)})"
        params.extend(ids)
    sql += " ORDER BY score DESC, id"
    held, who = targeting.held_agents(c), actions.sender(c)
    rows = []
    for row in c.execute(sql, params):
        if not actions.blockers(row, held, who):
            rows.append(row)
    return rows


def build_message(c: sqlite3.Connection, row: sqlite3.Row) -> tuple[EmailMessage, str]:
    """Build one plain-text packet email and return it with its Message-ID."""
    path, messages = actions.build_packet(c, row)
    attachment = path / "before-after.jpg"
    if not attachment.exists():
        raise actions.ActionError("before-after.jpg is missing; rebuild the packet.")
    subject, body = split_draft(messages["email"])
    message_id = make_msgid(domain=from_domain())
    message = EmailMessage()
    message["From"] = config.SMTP_FROM
    message["To"] = row["email"]
    message["Subject"] = subject or f"{row['address']}: the empty room, furnished"
    message["Message-ID"] = message_id
    message.set_content(body)
    message.add_attachment(
        attachment.read_bytes(), maintype="image", subtype="jpeg", filename="before-after.jpg")
    return message, message_id


def print_message(message: EmailMessage) -> None:
    """Print headers and the plain-text body for a dry run."""
    for key in ("From", "To", "Subject", "Message-ID"):
        print(f"{key}: {message[key]}")
    print()
    print(message.get_body(preferencelist=("plain")).get_content())
    for part in message.iter_attachments():
        print(f"[attachment {part.get_filename()}]")


def deliver_smtp(message: EmailMessage) -> None:
    """Send one message with STARTTLS. Raises SMTP errors to the caller."""
    with smtplib.SMTP(config.SMTP_HOST, config.SMTP_PORT, timeout=30) as smtp:
        smtp.starttls()
        if config.SMTP_USER:
            smtp.login(config.SMTP_USER, config.SMTP_PASS)
        smtp.send_message(message)


def record_error(c: sqlite3.Connection, lead_id: int, error: str) -> None:
    """Keep the lead approved and store the SMTP error."""
    def go() -> None:
        c.execute("UPDATE targets SET error=? WHERE id=? AND status='approved'", (error, lead_id))
        c.commit()
    db.write_retry(go)


def send_one(c: sqlite3.Connection, lead_id: int, *, dry_run: bool = False) -> str:
    """Send one approved lead. Used by the CLI and the operator app."""
    row = actions.get_lead(c, lead_id)
    if row["status"] != "approved":
        raise actions.ActionError(f"#{lead_id} is not approved and waiting to be sent.")
    problems = actions.blockers(row, targeting.held_agents(c), actions.sender(c))
    if problems:
        raise actions.ActionError("Not ready to send. " + ". ".join(problems) + ".")
    if not targeting.valid_email(row["email"]):
        raise actions.ActionError("There is no email for this agent.")
    if dry_run:
        subject, body = split_draft(packet.drafts(row, actions.other_listings(c, row), actions.sender(c))["email"])
        print(f"From: {config.SMTP_FROM or '(SMTP_FROM unset)'}")
        print(f"To: {row['email']}")
        print(f"Subject: {subject}")
        print()
        print(body)
        print("[attachment before-after.jpg]")
        return f"Dry run for #{lead_id}; nothing sent."
    if not smtp_ready():
        raise actions.ActionError("SMTP is not configured. Send the packet yourself, then log it.")
    message, message_id = build_message(c, row)
    try:
        deliver_smtp(message)
    except (smtplib.SMTPRecipientsRefused, smtplib.SMTPDataError) as exc:
        record_error(c, lead_id, str(exc))
        raise actions.ActionError(f"SMTP refused #{lead_id}: {exc}") from exc
    except smtplib.SMTPException as exc:
        record_error(c, lead_id, str(exc))
        raise actions.ActionError(f"SMTP failed for #{lead_id}: {exc}") from exc
    return actions.log_sent(c, lead_id, "email", message_id=message_id)


def run(ids: list[int] | None, dry_run: bool) -> int:
    """Send the ready queue. Returns a process exit code."""
    if not dry_run and not smtp_ready():
        print("SMTP_HOST and SMTP_FROM are required to send. Log sends by hand until they are set.")
        return 1
    c = db.conn()
    attempted = failed = 0
    try:
        rows = ready_rows(c, ids)[: max(0, config.SEND_MAX_PER_RUN)]
        if ids is not None and not rows:
            print("none of those leads are approved and ready to send")
            return 1
        if not rows:
            print("nothing ready to send")
            return 0
        for index, row in enumerate(rows):
            attempted += 1
            try:
                print(send_one(c, row["id"], dry_run=dry_run))
            except actions.ActionError as exc:
                failed += 1
                print(f"#{row['id']} {exc}")
            if not dry_run and index + 1 < len(rows) and config.SEND_DELAY_S > 0:
                time.sleep(config.SEND_DELAY_S)
    finally:
        c.close()
    if attempted and failed == attempted:
        return 1
    return 0


def main() -> None:
    """Send approved packets and exit non-zero only when every attempt failed."""
    args = parse_args()
    sys.exit(run(parse_ids(args.ids), args.dry_run))


if __name__ == "__main__":
    main()
