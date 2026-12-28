#!/usr/bin/env python3
"""Local web server for the operator app. Start it with ./app.sh.

Standard library only. Listens on 127.0.0.1 and refuses requests from other
sites, because this API can change leads and start paid runs. It reads and
writes the same SQLite database and files as the command-line tools.
"""

from __future__ import annotations

import argparse
import collections
import json
import mimetypes
import os
import pathlib
import re
import signal
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import unquote, urlparse

import actions
import config
import db
import looks
import mailer
import orclient
import packet
import proof
import send
import targeting

DIST = config.ROOT / "web" / "dist"
OUT = pathlib.Path(config.OUT).resolve()
MAX_BODY = 64 * 1024
LEAD_FIELDS = ("id", "address", "city", "state", "zip", "price", "dom", "score", "status", "room", "agent",
               "broker", "email", "phone", "office_phone", "contact_ok", "contact_source", "url",
               "new_construction", "qc_flag", "sent_at", "followups", "next_follow_at", "reply_kind", "error",
               "exclude_reason", "gone_at", "last_seen", "added", "reject_reason", "property_type", "beds",
               "baths", "sqft", "year_built", "proof_ok_at")


class Jobs:
    """Runs one pipeline script at a time and keeps its recent output."""

    COMMANDS: dict[str, list[list[str]]] = {
        "harvest": [["harvest.py"]],
        "contacts": [["contacts.py"]],
        "recheck": [["contacts.py", "--recheck"]],
        "vision": [["vision.py"]],
        "stage": [["stage.py"]],
        "all": [["harvest.py"], ["contacts.py"], ["vision.py"], ["stage.py"]],
    }

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.process: subprocess.Popen[str] | None = None
        self.name: str | None = None
        self.step: str | None = None
        self.started = self.finished = 0.0
        self.ok: bool | None = None
        self.cancelled = False
        self.lines: collections.deque[str] = collections.deque(maxlen=200)
        self.rendering: list[int] = []  # leads in the current single-lead render
        self.waiting: list[int] = []    # leads to render when the current run ends

    def state(self) -> dict[str, Any]:
        with self.lock:
            return {"name": self.name, "step": self.step, "running": self.step is not None, "ok": self.ok,
                    "cancelled": self.cancelled, "started": self.started, "finished": self.finished,
                    "lines": list(self.lines)[-60:]}

    def start(self, name: str, steps: list[list[str]] | None = None) -> str:
        steps = steps or self.COMMANDS.get(name)
        if not steps:
            raise actions.ActionError("Unknown job.")
        with self.lock:
            if self.step is not None:
                raise actions.ActionError(f"The {self.name} run is still going. Wait for it or stop it.")
            self.name, self.step, self.ok, self.cancelled = name, steps[0][0].removesuffix(".py"), None, False
            self.started, self.finished = time.time(), 0.0
            self.lines.clear()
        threading.Thread(target=self._run, args=(steps,), daemon=True).start()
        return "Started."

    def render(self, lead_id: int) -> str:
        """Render one lead now, or right after the run that is going."""
        with self.lock:
            if lead_id not in self.waiting:
                self.waiting.append(lead_id)
        return "Rendering now." if self._next() else "It renders after the current run."

    def _next(self) -> bool:
        with self.lock:
            if self.step is not None or not self.waiting:
                return False
            ids, self.waiting = self.waiting, []
        try:
            self.start("stage", [["stage.py", "--force", "--ids", ",".join(map(str, ids))]])
        except actions.ActionError:  # Another run started first.
            with self.lock:
                self.waiting = ids + self.waiting
            return False
        with self.lock:
            self.rendering = ids
        return True

    def in_render(self) -> list[int]:
        with self.lock:
            return [*(self.rendering if self.step else []), *self.waiting]

    def _run(self, steps: list[list[str]]) -> None:
        env = {**os.environ, "OR_RUN_ID": f"app-{int(time.time())}", "PYTHONUNBUFFERED": "1"}
        ok = True
        try:
            for step in steps:
                with self.lock:
                    if self.cancelled:
                        ok = False
                        break
                    self.step = step[0].removesuffix(".py")
                    self.process = subprocess.Popen(
                        [sys.executable, *step], cwd=config.ROOT, env=env, text=True, bufsize=1,
                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
                assert self.process.stdout
                for line in self.process.stdout:
                    with self.lock:
                        self.lines.append(line.rstrip()[:300])
                if self.process.wait() != 0:
                    ok = False
                    # A failed search still leaves stored leads to work on.
                    if step[0] != "harvest.py":
                        break
        except OSError as exc:
            ok = False
            with self.lock:
                self.lines.append(f"could not start: {exc}")
        finally:
            with self.lock:
                self.step = self.process = None
                self.ok, self.finished = ok, time.time()
                self.rendering = []
                if self.cancelled:
                    self.waiting.clear()
            self._next()

    def stop(self) -> str:
        with self.lock:
            if self.step is None:
                raise actions.ActionError("Nothing is running.")
            self.cancelled = True
            if self.process:
                self.process.send_signal(signal.SIGTERM)
        return "Stopping."


JOBS = Jobs()


def file_url(path: str | None) -> str | None:
    """Return the browser URL for a generated file, or None when it is missing."""
    if not path:
        return None
    full = pathlib.Path(path).resolve()
    if not full.is_relative_to(OUT) or not full.exists():
        return None
    return f"/files/{full.relative_to(OUT)}?v={int(full.stat().st_mtime)}"


def summary(row: Any, held: dict[str, str], who: dict[str, str]) -> dict[str, Any]:
    lead = {name: row[name] for name in LEAD_FIELDS}
    stage = actions.stage_of(row)
    lead.update(
        stage=stage,
        thumb=file_url(row["staged_path"]) or row["stage_photo"] or row["first_photo"],
        staged=file_url(row["staged_path"]), before=file_url(row["source_path"]) or row["stage_photo"],
        reasons=targeting.reasons(row),
        blockers=actions.blockers(row, held, who) if stage == "packet" else [],
        follow_due=bool(row["next_follow_at"] and row["next_follow_at"] <= db.now()),
    )
    lead["checks"] = targeting.loads(row["qc_json"], [])
    lead["look"] = looks.LOOKS[row["look"]].name if row["look"] in looks.LOOKS else None
    # Another lead for this agent is ahead, so staging waits on that conversation.
    lead["held"] = held.get(row["agent_key"]) if stage in ("stage", "packet") else None
    return lead


def get_state() -> dict[str, Any]:
    c = db.conn()
    try:
        held, who = targeting.held_agents(c), actions.sender(c)
        rows = c.execute("SELECT * FROM targets ORDER BY score DESC, id").fetchall()
        leads = [summary(r, held, who) for r in rows]
        in_play = {r["agent_key"] for r in rows if r["status"] in ("staged", "approved") and not r["gone_at"]}
        for lead, row in zip(leads, rows):
            if lead["stage"] == "stage" and not lead["held"] and row["agent_key"] in in_play:
                lead["held"] = "has another listing ahead of this one"
        run, day = orclient._spend()
        return {"leads": leads, "stages": actions.STAGES, "sender": who, "job": JOBS.state(),
                "mail": mailer.state(c),
                "rendering": JOBS.in_render(),
                "report": actions.report(c),
                "offer": {"image": config.PRICE_IMAGE, "package": config.PRICE_PACKAGE,
                          "images": config.PACKAGE_IMAGES},
                "spend": {"day": round(day, 4), "cap": config.OR_SPEND_CAP, "budget": config.OR_RUN_BUDGET},
                "smtp": send.smtp_ready()}
    finally:
        c.close()


def get_lead(lead_id: int) -> dict[str, Any]:
    c = db.conn()
    try:
        row = actions.get_lead(c, lead_id)
        lead = summary(row, targeting.held_agents(c), actions.sender(c))
        lead["reasons"] = targeting.reasons(row, actions.agent_count(c, row))
        lead.update({k: row[k] for k in ("remarks", "mls_id", "notes", "contact_url", "contact_checked_at",
                                         "cut_from", "vision_cost", "stage_cost", "stage_photo", "replied_at")})
        lead["rooms"] = actions.rooms(row)
        lead["looks"] = [{"id": k, "name": v.name, "about": v.rooms.get(row["room"] or "", v.rooms["living"]),
                          "current": k == row["look"]}
                         for k, v in looks.LOOKS.items() if (row["tier"] or "mid") in v.tiers]
        lead["photos"] = targeting.loads(row["photos_json"], [])
        lead["empty"] = [e.get("n") for e in targeting.loads(row["triage_json"], {}).get("empty", [])
                         if e.get("room") in ("living", "bedroom", "dining", "office")]
        lead["events"] = [dict(e) for e in c.execute(
            "SELECT at, kind, channel, detail FROM events WHERE target_id=? ORDER BY id DESC", (lead_id,))]
        lead["others"] = [dict(o) for o in c.execute(
            f"""SELECT id, address, score FROM targets WHERE agent_key=? AND id<>? AND {actions.LIVE}
                AND status<>'skip' ORDER BY score DESC""", (row["agent_key"], lead_id))]
        lead["extras"] = [{"id": e["id"], "room": e["room"], "status": e["status"], "qc_flag": e["qc_flag"],
                           "before": file_url(e["before_path"]), "staged": file_url(e["staged_path"]),
                           "photo_url": e["photo_url"]}
                          for e in c.execute("SELECT * FROM extras WHERE target_id=? AND status<>'rejected'",
                                             (lead_id,))]
        order = c.execute("SELECT * FROM orders WHERE target_id=?", (lead_id,)).fetchone()
        lead["order"] = dict(order) if order else None
        if order and order["folder"] and pathlib.Path(order["folder"]).exists():
            folder = pathlib.Path(order["folder"])
            lead["order"]["files"] = [file_url(str(p)) for p in sorted(folder.glob("*.jpg"))]
            lead["order"]["message"] = (folder / "delivery.txt").read_text(encoding="utf-8")
        lead["packet"] = None
        if lead["stage"] in ("packet", "outreach", "followup", "talks", "won") and lead["staged"]:
            if lead["stage"] == "packet":
                path, messages = actions.build_packet(c, row)
            else:
                path, messages = packet.folder(row), packet.drafts(
                    row, actions.other_listings(c, row), actions.sender(c))
            lead["packet"] = {"folder": str(path.resolve()), "drafts": messages,
                              "channel": actions.best_channel(row),
                              "before_after": file_url(str(path / "before-after.jpg")),
                              "after": file_url(str(path / "virtually-staged.jpg"))}
        return lead
    finally:
        c.close()


def text(body: dict[str, Any], key: str) -> str:
    value = body.get(key)
    return value if isinstance(value, str) else ""


def recheck(lead_id: int) -> str:
    """Look the listing up again and say whether it is still for sale."""
    c = db.conn()
    try:
        before = actions.get_lead(c, lead_id)["last_seen"]
        try:
            subprocess.run([sys.executable, "contacts.py", "--recheck", "--ids", str(lead_id)], cwd=config.ROOT,
                           capture_output=True, timeout=90, check=True)
        except (subprocess.SubprocessError, OSError):
            raise actions.ActionError("The listing site did not answer. Open the listing and check it yourself.") from None
        row = actions.get_lead(c, lead_id)
        if row["gone_at"]:
            return "No longer for sale, so it left the queue."
        if row["last_seen"] == before:
            raise actions.ActionError("The listing could not be found automatically. Open it and check it yourself.")
        return "Still for sale."
    finally:
        c.close()


def lead_action(lead_id: int, name: str, body: dict[str, Any]) -> str:
    """Run one operator action."""
    channel = text(body, "channel") or None
    if name == "restage":
        c = db.conn()
        try:
            message = actions.restage(c, lead_id, text(body, "reason"), text(body, "look"), text(body, "photo"))
            ready = actions.get_lead(c, lead_id)["status"] == "ready"
        finally:
            c.close()
        return f"{message} {JOBS.render(lead_id)}" if ready else message
    if name == "recheck":
        return recheck(lead_id)
    if name == "send":
        if JOBS.state()["running"]:
            raise actions.ActionError("Wait for the current run to finish.")
        c = db.conn()
        try:
            return send.send_one(c, lead_id)
        finally:
            c.close()
    if name == "extra":
        numbers = [n for n in body.get("photos") or [] if isinstance(n, int)]
        if not numbers or len(numbers) > 10:
            raise actions.ActionError("Pick between 1 and 10 photos.")
        return JOBS.start("stage", [["stage.py", "--extra", f"{lead_id}:{','.join(map(str, numbers))}"]])
    if name == "open":
        c = db.conn()
        try:
            row = actions.get_lead(c, lead_id)
            order = c.execute("SELECT folder FROM orders WHERE target_id=?", (lead_id,)).fetchone()
        finally:
            c.close()
        folder = pathlib.Path(order["folder"]) if body.get("order") and order and order["folder"] else packet.folder(row)
        if not folder.exists():
            raise actions.ActionError("That folder does not exist yet.")
        subprocess.run(["open" if sys.platform == "darwin" else "xdg-open", str(folder)], check=False)
        return "Folder opened."
    handlers = {
        "contact": lambda c: actions.save_contact(
            c, lead_id, *(text(body, k) for k in ("agent", "broker", "email", "phone"))),
        "approve": lambda c: actions.approve(c, lead_id, body.get("anyway") is True),
        "reject": lambda c: actions.reject(c, lead_id, text(body, "reason")),
        "active": lambda c: actions.confirm_active(c, lead_id),
        "proof": lambda c: actions.set_proof(c, lead_id, body.get("allowed") is True),
        "unapprove": lambda c: actions.unapprove(c, lead_id),
        "drop": lambda c: actions.drop(c, lead_id),
        "send": lambda c: mailer.send(c, lead_id, text(body, "subject"), text(body, "body"), body.get("test") is True),
        "sent": lambda c: actions.log_sent(c, lead_id, channel),
        "follow": lambda c: actions.log_follow(c, lead_id, channel),
        "reply": lambda c: actions.log_reply(c, lead_id, text(body, "kind")),
        "won": lambda c: actions.mark_won(c, lead_id, amount(body.get("amount"))),
        "dead": lambda c: actions.mark_dead(c, lead_id),
        "note": lambda c: actions.add_note(c, lead_id, text(body, "text")),
        "deliver": lambda c: actions.deliver(c, lead_id),
        "delivered": lambda c: actions.mark_delivered(c, lead_id),
        "keep-extra": lambda c: actions.review_extra(c, int(body.get("extra") or 0), True),
        "remove-extra": lambda c: actions.review_extra(c, int(body.get("extra") or 0), False),
    }
    if name not in handlers:
        raise actions.ActionError("Unknown action.")
    c = db.conn()
    try:
        return handlers[name](c)
    finally:
        c.close()


def amount(value: Any) -> float | None:
    if value in (None, ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        raise actions.ActionError("Enter the agreed amount as a number.") from None


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args: Any) -> None:
        """Keep the terminal quiet; failures are reported in the app."""

    def local(self) -> bool:
        """Accept only this machine's own pages (blocks DNS rebinding and CSRF)."""
        hosts = {f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"}
        origin = self.headers.get("Origin")
        return self.headers.get("Host") in hosts and (origin is None or urlparse(origin).netloc in hosts)

    def reply(self, status: int, body: bytes, kind: str, cache: str = "no-store") -> None:
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def json(self, data: Any, status: int = 200) -> None:
        self.reply(status, json.dumps(data).encode(), "application/json")

    def file(self, root: pathlib.Path, name: str, cache: str) -> bool:
        path = (root / name).resolve()
        if not path.is_relative_to(root.resolve()) or not path.is_file():
            return False
        kind = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        self.reply(200, path.read_bytes(), kind, cache)
        return True

    def handle_safely(self, work: Any) -> None:
        try:
            if not self.local():
                self.json({"error": "Open the app from this computer."}, 403)
                return
            work()
        except actions.ActionError as exc:
            self.json({"error": str(exc)}, 400)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as exc:  # The operator needs to see what broke.
            self.json({"error": f"{type(exc).__name__}: {exc}"}, 500)

    def do_GET(self) -> None:
        self.handle_safely(self.get)

    def do_POST(self) -> None:
        self.handle_safely(self.post)

    def get(self) -> None:
        path = unquote(urlparse(self.path).path)
        if path == "/api/state":
            return self.json(get_state())
        if match := re.fullmatch(r"/api/leads/(\d+)", path):
            return self.json(get_lead(int(match[1])))
        if path == "/site/proof.json":
            c = db.conn()
            try:
                return self.json(proof.preview(c))
            finally:
                c.close()
        if path.startswith("/api/"):
            return self.json({"error": "Not found"}, 404)
        if path.startswith("/files/"):
            if not self.file(OUT, path.removeprefix("/files/"), "private, max-age=3600"):
                self.json({"error": "File not found"}, 404)
            return
        name = path.strip("/")
        if name.startswith("assets/") and self.file(DIST, name, "public, max-age=31536000, immutable"):
            return
        page = "site/index.html" if name.split("/")[0] == "site" else "index.html"
        if (name and self.file(DIST, name, "no-cache")) or self.file(DIST, page, "no-cache"):
            return
        self.reply(503, b"The web app is not built yet. Start it with ./app.sh", "text/plain")

    def post(self) -> None:
        if self.headers.get_content_type() != "application/json":
            raise actions.ActionError("Send JSON.")
        size = int(self.headers.get("Content-Length") or 0)
        if size > MAX_BODY:
            raise actions.ActionError("That is too long.")
        try:
            body = json.loads(self.rfile.read(size) or b"{}")
        except ValueError:
            raise actions.ActionError("Send valid JSON.") from None
        if not isinstance(body, dict):
            raise actions.ActionError("Send a JSON object.")
        path = urlparse(self.path).path
        if match := re.fullmatch(r"/api/leads/(\d+)/([a-z-]+)", path):
            message = lead_action(int(match[1]), match[2], body)
        elif path == "/api/sender":
            c = db.conn()
            try:
                message = actions.save_sender(c, text(body, "name"), text(body, "address"))
            finally:
                c.close()
        elif path == "/api/mail":
            port = body.get("port")
            message = mailer.connect(text(body, "address"), text(body, "password"), text(body, "host"),
                                     port if isinstance(port, int) else 465)
        elif path == "/api/mail/off":
            message = mailer.disconnect()
        elif path == "/api/jobs":
            message = JOBS.start(text(body, "name"))
        elif path == "/api/jobs/stop":
            message = JOBS.stop()
        else:
            self.json({"error": "Not found"}, 404)
            return
        self.json({"message": message})


def main() -> None:
    parser = argparse.ArgumentParser(description="Serve the operator app on this computer.")
    parser.add_argument("--port", type=int, default=int(os.getenv("PORT", "4747")))
    args = parser.parse_args()
    os.chdir(config.ROOT)
    OUT.mkdir(parents=True, exist_ok=True)
    db.conn().close()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    server.daemon_threads = True
    print(f"Operator app:  http://localhost:{args.port}\nLanding page:  http://localhost:{args.port}/site", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        if JOBS.state()["running"]:
            JOBS.stop()


if __name__ == "__main__":
    main()
