"""Send one email at a time from the operator's own mailbox.

Every send is a person pressing a button for one lead. There is no batch send.
The login is checked before it is saved, and lives in ``.mail.json``, readable
only by this user account.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import pathlib
import smtplib
import sqlite3
import ssl
import threading
from email.message import EmailMessage
from email.utils import formataddr, make_msgid, parseaddr
from typing import Any

import actions
import config
import db
import packet
import targeting

LOGIN = config.ROOT / ".mail.json"
DAILY_CAP = int(os.getenv("MAIL_DAILY_CAP", "20"))  # Small volumes keep a mailbox out of spam folders.
TIMEOUT = 40
_lock = threading.Lock()  # One send at a time, so a double click cannot mail an agent twice.


def login() -> dict[str, Any] | None:
    """The mailbox connected in the app, else the SMTP_* settings in ``.env``, else None."""
    try:
        return json.loads(LOGIN.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    address = parseaddr(config.SMTP_FROM)[1]
    if not (config.SMTP_HOST and config.SMTP_PASS and targeting.valid_email(address)):
        return None
    return {"address": address, "user": config.SMTP_USER or address, "password": config.SMTP_PASS,
            "host": config.SMTP_HOST, "port": config.SMTP_PORT}


def _open(who: dict[str, Any]) -> smtplib.SMTP:
    context = ssl.create_default_context()
    if who["port"] == 465:
        server: smtplib.SMTP = smtplib.SMTP_SSL(who["host"], 465, timeout=TIMEOUT, context=context)
    else:
        server = smtplib.SMTP(who["host"], who["port"], timeout=TIMEOUT)
        server.starttls(context=context)
    try:
        server.login(who.get("user") or who["address"], who["password"])
    except BaseException:
        server.close()
        raise
    return server


def connect(address: str, password: str, host: str = "", port: int = 465) -> str:
    """Check a mailbox login and save it."""
    address, host = address.strip(), host.strip() or "smtp.gmail.com"
    if not targeting.valid_email(address):
        raise actions.ActionError("Enter the email address you send from.")
    if host == "smtp.gmail.com":
        password = "".join(password.split())  # Google shows app passwords with spaces.
    if not password:
        raise actions.ActionError("Enter the app password.")
    who = {"address": address, "password": password, "host": host, "port": port}
    try:
        _open(who).quit()
    except smtplib.SMTPAuthenticationError:
        raise actions.ActionError("That login was refused. Gmail needs an app password, not your normal one.") from None
    except (OSError, smtplib.SMTPException):
        raise actions.ActionError(f"Could not reach {host}. Check the server name and your connection.") from None
    handle = os.open(LOGIN, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(handle, "w", encoding="utf-8") as file:
        json.dump(who, file)
    os.chmod(LOGIN, 0o600)
    return f"Connected. Emails go out from {address}."


def disconnect() -> str:
    LOGIN.unlink(missing_ok=True)
    return "Mailbox disconnected."


def sent_today(c: sqlite3.Connection) -> int:
    since = (dt.datetime.now(dt.timezone.utc).replace(tzinfo=None) - dt.timedelta(days=1)).isoformat(timespec="seconds")
    return c.execute("SELECT COUNT(*) FROM mails WHERE at>=?", (since,)).fetchone()[0]


def state(c: sqlite3.Connection) -> dict[str, Any]:
    who = login()
    return {"address": who["address"] if who else None, "saved": LOGIN.exists(), "today": sent_today(c), "cap": DAILY_CAP}


def compose(row: sqlite3.Row, sender: dict[str, str], who: dict[str, Any], to: str, subject: str, body: str,
            image: pathlib.Path | None, reply_to: str | None = None) -> EmailMessage:
    """Build the message. The mailing address and a way to say no are always in it."""
    body = body.strip()
    squeezed = " ".join(body.split())
    if sender["address"] not in squeezed:
        body += f"\n\n{sender['name']}\n{sender['address']}"
    if "no thanks" not in squeezed.lower():
        body += '\n\nIf you\'d rather not hear from me, reply "no thanks" and I won\'t write again.'
    message = EmailMessage()
    message["From"] = formataddr((sender["name"], who["address"]))
    message["To"] = to
    message["Subject"] = " ".join(subject.split())
    message["Message-ID"] = make_msgid(domain=who["address"].split("@")[1])
    message["List-Unsubscribe"] = f"<mailto:{who['address']}?subject=no%20thanks>"
    if reply_to:
        message["In-Reply-To"] = message["References"] = reply_to
    message.set_content(body + "\n")
    if image:
        message.add_attachment(image.read_bytes(), maintype="image", subtype="jpeg", filename=f"{packet.slug(row).split('-', 1)[1]}-before-after.jpg")
    return message


def _deliver(who: dict[str, Any], message: EmailMessage) -> None:
    try:
        server = _open(who)
    except smtplib.SMTPAuthenticationError:
        raise actions.ActionError("Your mailbox refused the login. Connect it again. Nothing was sent.") from None
    except (OSError, smtplib.SMTPException):
        raise actions.ActionError("Your mail server did not answer. Nothing was sent.") from None
    try:
        server.send_message(message)
    except smtplib.SMTPResponseException as exc:
        raise actions.ActionError(f"The mail server refused the message ({exc.smtp_code}). Nothing was sent.") from None
    except smtplib.SMTPRecipientsRefused:
        raise actions.ActionError("The mail server refused that address. Nothing was sent.") from None
    except (OSError, smtplib.SMTPException):
        # The connection dropped mid-send, so it may or may not have gone out.
        raise actions.ActionError("The connection dropped while sending. Look in your Sent folder before trying again.") from None
    finally:
        server.close()


def send(c: sqlite3.Connection, lead_id: int, subject: str = "", body: str = "", test: bool = False) -> str:
    """Email one lead: the pitch when approved, a follow-up when already sent. A test goes to yourself."""
    who = login()
    if not who:
        raise actions.ActionError("Connect your email first.")
    with _lock:
        row, sender = actions.get_lead(c, lead_id), actions.sender(c)
        follow = row["status"] == "sent"
        if row["status"] not in ("approved", "sent"):
            raise actions.ActionError("This lead is not waiting for an email.")
        if not (sender["name"] and sender["address"]):
            raise actions.ActionError("Add your name and mailing address first.")
        if not test:
            if not targeting.valid_email(row["email"]):
                raise actions.ActionError("There is no email for this agent.")
            if not row["contact_ok"]:
                raise actions.ActionError("This contact is not verified.")
            if follow and (row["followups"] or 0) >= actions.MAX_FOLLOWUPS:
                raise actions.ActionError(f"This lead already had {actions.MAX_FOLLOWUPS} follow-ups.")
            problems = [] if follow else actions.blockers(row, targeting.held_agents(c), sender)
            if problems:
                raise actions.ActionError("Not ready to send. " + ". ".join(problems) + ".")
            if sent_today(c) >= DAILY_CAP:
                raise actions.ActionError(f"You reached {DAILY_CAP} emails in 24 hours. Sending more risks the spam folder.")
        image, drafts = None, packet.drafts(row, actions.other_listings(c, row), sender)
        if not follow:
            path, drafts = actions.build_packet(c, row)
            image = path / "before-after.jpg"
        first = c.execute("SELECT subject, message_id FROM mails WHERE target_id=? AND kind='sent' ORDER BY id LIMIT 1",
                          (lead_id,)).fetchone()
        pitch_subject, _, pitch = drafts["email"].removeprefix("Subject: ").partition("\n")
        if follow:
            subject = f"Re: {first['subject'] if first else pitch_subject}"
        message = compose(row, sender, who, who["address"] if test else row["email"],
                          subject.strip() or pitch_subject, body.strip() or (drafts["follow_up"] if follow else pitch),
                          image, (first["message_id"] if first else row["message_id"]) if follow else None)
        if test:
            message.replace_header("Subject", f"[Test] {message['Subject']}")
        _deliver(who, message)
        if test:
            return f"Test sent to {who['address']}. The agent got nothing."
        c.execute("INSERT INTO mails(target_id, at, kind, recipient, subject, message_id) VALUES (?,?,?,?,?,?)",
                  (lead_id, db.now(), "follow" if follow else "sent", row["email"], message["Subject"], message["Message-ID"]))
        c.commit()
        if follow:
            actions.log_follow(c, lead_id, "email")
        else:
            actions.log_sent(c, lead_id, "email", message_id=message["Message-ID"])
        return f"{'Follow-up sent' if follow else 'Sent'} to {row['email']}."
