"""Offline checks of the state rules. Run: .venv/bin/python -m unittest"""

import io
import json
import os
import pathlib
import smtplib
import tempfile
import threading
import unittest
from unittest import mock

TMP = tempfile.TemporaryDirectory()
os.environ.update(DB=f"{TMP.name}/t.db", OUT=f"{TMP.name}/out", SENDER_NAME="", SENDER_ADDRESS="",
                  SEND_DELAY_S="0", SMTP_HOST="smtp.test", SMTP_PORT="587", SMTP_USER="u",
                  SMTP_PASS="p", SMTP_FROM="Jo Seller <jo@movedin.test>")

from PIL import Image  # noqa: E402

import actions  # noqa: E402
import check  # noqa: E402
import contacts  # noqa: E402
import db  # noqa: E402
import harvest  # noqa: E402
import looks  # noqa: E402
import mailer  # noqa: E402
import orclient  # noqa: E402
import proof  # noqa: E402
import stage  # noqa: E402
import send  # noqa: E402
import targeting  # noqa: E402

PAGE = """<script id="__NEXT_DATA__" type="application/json">%s</script>"""


def page(mls: str, status: str = "ACTIVE", own: str = "479-555-0100") -> str:
    return PAGE % json.dumps({"a": {
        "standardStatus": status,
        "listingAttribution": {"mlsListingId": mls, "agentOrOfficePhoneEmail": own},
        "details": {"listingId": mls, "agentOffice": {
            "listOffice": {"listOfficeName": "ACME REALTY, LLC", "listOfficePhone": "479-555-0100"},
            "listAgent": {"listAgentFullname": "JO MCLEE", "listAgentEmail": "Jo@AcmeRealty.com"}}}}})


class Pipeline(unittest.TestCase):
    def setUp(self) -> None:
        self.c = db.conn()
        for table in ("targets", "events", "settings", "orders", "extras", "snapshots", "mails"):
            self.c.execute(f"DELETE FROM {table}")
        self.photo = f"{TMP.name}/p.jpg"
        Image.new("RGB", (900, 600), "white").save(self.photo)

    def tearDown(self) -> None:
        self.c.close()

    def lead(self, **fields) -> int:
        row = {"address": "1 Elm St", "url": f"https://x.test/{os.urandom(4).hex()}", "status": "approved",
               "room": "living", "agent": "Jo Lee", "broker": "Acme", "email": "jo@acmerealty.com",
               "contact_source": "mls", "last_seen": db.now(), "staged_path": self.photo,
               "source_path": self.photo, "region_id": 1, **fields}
        lead_id = self.c.execute(
            f"INSERT INTO targets({','.join(row)}) VALUES ({','.join('?' * len(row))})",
            tuple(row.values())).lastrowid
        targeting.rescore(self.c)
        return lead_id

    def test_nothing_is_sendable_without_a_sender(self):
        lead = self.lead()
        with self.assertRaisesRegex(actions.ActionError, "mailing address"):
            actions.log_sent(self.c, lead)
        actions.save_sender(self.c, "Jo Seller", "PO Box 1, Town, AR 72701")
        self.assertIn("Logged as sent", actions.log_sent(self.c, lead))

    def test_one_pitch_per_agent_and_no_means_no(self):
        actions.save_sender(self.c, "Jo Seller", "PO Box 1, Town, AR 72701")
        first, second = self.lead(), self.lead(address="2 Elm St")
        actions.log_sent(self.c, first)
        with self.assertRaisesRegex(actions.ActionError, "contacted recently"):
            actions.log_sent(self.c, second)
        actions.log_reply(self.c, first, "no")
        self.assertEqual(actions.stage_of(actions.get_lead(self.c, first)), "lost")
        with self.assertRaises(actions.ActionError):
            actions.log_sent(self.c, second)

    def test_sale_and_delivery(self):
        actions.save_sender(self.c, "Jo Seller", "PO Box 1, Town, AR 72701")
        lead = self.lead()
        actions.log_sent(self.c, lead)
        with self.assertRaises(actions.ActionError):
            actions.deliver(self.c, lead)
        actions.log_reply(self.c, lead, "interested")
        actions.deliver(self.c, lead)
        actions.mark_won(self.c, lead, 99)
        self.assertEqual(actions.report(self.c)["revenue"], 99)

    def test_only_two_follow_ups(self):
        actions.save_sender(self.c, "Jo Seller", "PO Box 1, Town, AR 72701")
        lead = self.lead()
        actions.log_sent(self.c, lead)
        actions.log_follow(self.c, lead)
        actions.log_follow(self.c, lead)
        with self.assertRaises(actions.ActionError):
            actions.log_follow(self.c, lead)

    def test_contact_needs_the_exact_mls_number(self):
        self.assertIsNone(contacts.parse_listing(page("111"), "222"))
        found = contacts.parse_listing(page("111"), "111")
        self.assertEqual((found["agent"], found["email"]), ("Jo McLee", "jo@acmerealty.com"))
        self.assertIsNone(found["phone"], "a brokerage line is not the agent's phone")
        self.assertEqual(contacts.parse_listing(page("111", own="479-555-0199"), "111")["phone"], "479-555-0199")

    def test_neighbor_address_is_not_a_candidate(self):
        index = contacts.index_by_number(["https://x/ar/t/4769-w-succulent-st/lid-1", "https://x/ar/t/4797-w-succulent-st/lid-2"])
        self.assertEqual(contacts.candidate_urls("4797 W Succulent St", index), ["https://x/ar/t/4797-w-succulent-st/lid-2"])

    def test_vanished_listings_are_retired(self):
        old, new = self.lead(last_seen="2026-01-01T00:00:00"), self.lead(address="2 Elm St")
        self.assertEqual(harvest.retire_missing(self.c, 1, "2026-06-01T00:00:00"), 1)
        self.assertIsNotNone(actions.get_lead(self.c, old)["gone_at"])
        self.assertIsNone(actions.get_lead(self.c, new)["gone_at"])

    def test_budgets_stop_spending(self):
        ledger, orclient.COSTS_PATH = orclient.COSTS_PATH, pathlib.Path(TMP.name, "costs.jsonl")
        try:
            stamp = orclient.datetime.now(orclient.timezone.utc).isoformat()
            for run, cost in ((orclient.RUN_ID, 3.5), ("another run", 11)):
                orclient.COSTS_PATH.write_text(json.dumps({"timestamp": stamp, "run": run, "cost": cost}) + "\n")
                with self.assertRaises(orclient.SpendCapExceeded):
                    orclient._ensure_under_cap(model="m")
        finally:
            orclient.COSTS_PATH = ledger

    def test_failed_check_needs_a_second_yes(self):
        bad = json.dumps([{"key": "windows", "label": "Windows", "state": "fail", "note": "Left window is gone"}])
        lead = self.lead(status="staged", qc_json=bad)
        with self.assertRaisesRegex(actions.ActionError, "window is gone"):
            actions.approve(self.c, lead)
        self.assertEqual(actions.approve(self.c, lead, anyway=True), "Approved.")

    def test_checklist_never_passes_on_silence(self):
        items = check.clean_items([{"kind": "window", "name": "left window", "box": [0, 0, 100, 400]},
                                   {"kind": "door", "name": "front door", "box": [500, 100, 600, 700], "walk": True}])
        good = {"walls_same": True, "camera_same": True, "floor_same": True, "scale_ok": True, "realistic": True}
        states = lambda reply: {r["key"]: r["state"] for r in check.checklist(items, reply)}
        self.assertEqual(states({})["windows"], "unsure")
        self.assertIn("unchecked", check.flag(check.checklist(items, {})))
        clear = {**good, "parts": [{"id": 1, "state": "same"}, {"id": 2, "state": "same"}],
                 "access": [{"id": 2, "floor_visible": "most"}]}
        self.assertIsNone(check.flag(check.checklist(items, clear)))
        self.assertEqual(states(clear)["stairs"], "none")
        lost = {**clear, "parts": [{"id": 1, "state": "gone"}, {"id": 2, "state": "same"}],
                "access": [{"id": 2, "floor_visible": "little", "in_front": "sofa"}]}
        self.assertEqual((states(lost)["windows"], states(lost)["paths"]), ("fail", "fail"))

    def test_looks_rotate_and_art_needs_a_bare_wall(self):
        used: list[str] = []
        for lead_id in range(6):
            used.insert(0, looks.choose("mid", 180, used, lead_id))
        self.assertEqual(len(set(used)), 6)
        self.assertNotEqual(looks.choose("mid", 180, [], 1, avoid=looks.choose("mid", 180, [], 1)),
                            looks.choose("mid", 180, [], 1))
        self.assertIn("Hang nothing", looks.describe("clay", "living", None)["art"])
        for name, look in looks.LOOKS.items():
            self.assertEqual(set(look.rooms), {"living", "bedroom", "dining", "office"}, name)

    def test_restage_keeps_the_lead_and_the_request(self):
        photos = ["https://x/1.jpg", "https://x/2.jpg", "https://x/3.jpg"]
        lead = self.lead(status="staged", stage_photo=photos[0], photos_json=json.dumps(photos), vision_json="{}",
                         triage_json=json.dumps({"empty": [{"n": 1, "room": "living"}, {"n": 2, "room": "bedroom"},
                                                           {"n": 3, "room": "bathroom"}]}))
        self.assertEqual([r["n"] for r in actions.rooms(actions.get_lead(self.c, lead))], [2])
        actions.restage(self.c, lead, look="clay")
        self.assertEqual(actions.get_lead(self.c, lead)["look_want"], "clay")
        with self.assertRaises(actions.ActionError):
            actions.restage(self.c, lead, photo="https://elsewhere/9.jpg")
        actions.restage(self.c, lead, photo=photos[1])
        row = actions.get_lead(self.c, lead)
        self.assertEqual((row["stage_photo"], row["vision_json"], row["status"]), (photos[1], None, "ready"))

    def test_public_page_needs_permission(self):
        actions.save_sender(self.c, "Jo Seller", "PO Box 1, Town, AR 72701")
        lead = self.lead()
        self.assertEqual(proof.pairs(self.c, permitted_only=True), [])
        with self.assertRaisesRegex(actions.ActionError, "Ask the agent"):
            actions.set_proof(self.c, lead, True)
        actions.log_sent(self.c, lead)
        actions.log_reply(self.c, lead, "interested")
        actions.set_proof(self.c, lead, True)
        self.assertEqual([r["id"] for r in proof.pairs(self.c, permitted_only=True)], [lead])

    def test_retry_once_then_wait_for_a_person(self):
        fail = [{"key": "windows", "label": "Windows", "state": "fail", "note": "Left window is gone"}]
        prompts: list[str] = []

        def render(text, photo, source, model, seed):
            prompts.append(text)
            return Image.new("RGB", (900, 600), "gray"), model

        vision = json.dumps({"room": "living", "walls": "white", "floor": "oak", "light": "soft"})
        structure = json.dumps({"photo": self.photo, "items": [{"id": 1, "kind": "window", "name": "left window",
                                                                 "box": None, "walk": False}], "art_wall": None})
        lead = self.lead(status="ready", stage_photo=self.photo, vision_json=vision, structure_json=structure)
        self.c.commit()
        pathlib.Path(stage.config.OUT).mkdir(exist_ok=True)
        with mock.patch.object(stage, "render_once", render), mock.patch.object(check, "judge", lambda *a: fail), \
                mock.patch.object(stage, "fetch_source", lambda url: Image.open(url).convert("RGB")):
            stage.process_row(actions.get_lead(self.c, lead), "m", 1, stage.threading.Event())
        stage.close_all_conns()
        self.assertEqual(len(prompts), 2)
        self.assertIn("Left window is gone", prompts[1])
        self.assertEqual(actions.get_lead(self.c, lead)["status"], "staged")

    def test_odd_shapes_are_padded_then_trimmed(self):
        source = Image.new("RGB", (1108, 709), "white")
        self.assertAlmostEqual(stage.pad_to(source, 1.5).width / stage.pad_to(source, 1.5).height, 1.5, places=2)

        def generate(text, photo, padded, model, seed):
            self.assertTrue(photo.startswith("data:image/jpeg"))
            out = io.BytesIO()
            Image.new("RGB", (1500, 1000)).save(out, "PNG")
            return out.getvalue()

        with mock.patch.object(stage, "generate_staged", generate), \
                mock.patch.object(orclient, "supported_aspect_ratios", lambda m: ["3:2", "16:9"]):
            image, _ = stage.render_once("p", "u", source, "m", 1)
        self.assertAlmostEqual(image.width / image.height, 1108 / 709, places=2)

    def test_fallback_model_steps_in(self):
        asked = []

        def generate(text, photo, source, model, seed):
            asked.append(model)
            if model == "main":
                raise orclient.OpenRouterError("down", model=model, status=503, body="")
            out = io.BytesIO()
            Image.new("RGB", (30, 20)).save(out, "PNG")
            return out.getvalue()

        with mock.patch.object(stage, "generate_staged", generate), \
                mock.patch.object(orclient, "supported_aspect_ratios", lambda m: ["3:2"]):
            self.assertEqual(stage.render_once("p", "u", Image.new("RGB", (30, 20)), "main", 1)[1], stage.config.STAGE_FALLBACK)
        self.assertEqual(asked, ["main", stage.config.STAGE_FALLBACK])

    def test_mls_refresh_clears_the_previous_contact(self):
        lead = self.lead(mls_id="111", phone="479-555-0100", office_phone="479-555-0199",
                         contact_url="https://x.test/old", contact_checked_at=db.now(),
                         property_id=99, status="ready")
        previous = actions.get_lead(self.c, lead)
        self.assertEqual(previous["contact_ok"], 1)
        harvest.persist(self.c, {
            "url": previous["url"], "property_id": 99, "mls_id": "222", "region_id": 1,
            "address": previous["address"], "city": "Town", "state": "AR", "zip": "72701",
            "price": 400000, "dom": 40, "property_type": "house", "beds": 3, "baths": 2,
            "sqft": 1400, "year_built": 1990, "new_construction": 0, "remarks": "",
            "photos": 8, "photos_json": "[]", "first_photo": "", "last_seen": db.now(),
            "gone_at": None, "source": "redfin",
        }, previous)
        self.c.commit()
        targeting.rescore(self.c)
        row = actions.get_lead(self.c, lead)
        self.assertEqual(row["mls_id"], "222")
        self.assertIsNone(row["phone"])
        self.assertIsNone(row["email"])
        self.assertEqual(row["contact_ok"], 0)
        self.assertIsNone(row["agent"])
        self.assertIsNone(row["contact_source"])

    def test_two_threads_can_write_the_shared_db(self):
        lead = self.lead()
        self.c.commit()
        errors: list[BaseException] = []

        def bump() -> None:
            conn = db.conn()
            try:
                for _ in range(25):
                    def go() -> None:
                        conn.execute("UPDATE targets SET notes=COALESCE(notes,'') || 'x' WHERE id=?", (lead,))
                        conn.commit()
                    db.write_retry(go)
            except BaseException as exc:
                errors.append(exc)
            finally:
                conn.close()

        threads = [threading.Thread(target=bump) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        self.assertEqual(len(actions.get_lead(self.c, lead)["notes"] or ""), 50)

    def test_smtp_send_logs_message_id_and_bounce_stays_approved(self):
        actions.save_sender(self.c, "Jo Seller", "PO Box 1, Town, AR 72701")
        lead = self.lead()
        self.c.commit()
        packet_dir = pathlib.Path(stage.config.OUT) / "packets"
        packet_dir.mkdir(parents=True, exist_ok=True)

        class FakeSMTP:
            messages: list = []
            refuse = False

            def __init__(self, host, port, timeout=30):
                self.host, self.port = host, port

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def starttls(self):
                return None

            def login(self, user, password):
                return None

            def send_message(self, message):
                if FakeSMTP.refuse:
                    raise smtplib.SMTPRecipientsRefused({message["To"]: (550, b"no")})
                FakeSMTP.messages.append(message)

        with mock.patch.object(send.smtplib, "SMTP", FakeSMTP):
            FakeSMTP.messages, FakeSMTP.refuse = [], False
            result = send.send_one(self.c, lead)
            row = actions.get_lead(self.c, lead)
            self.assertIn("Logged as sent", result)
            self.assertEqual(row["status"], "sent")
            self.assertIsNotNone(row["sent_at"])
            self.assertTrue(row["message_id"])
            self.assertEqual(FakeSMTP.messages[0]["Message-ID"], row["message_id"])

            bounced = self.lead(address="2 Oak St", agent="Pat Kim", email="pat@acmerealty.com")
            self.c.commit()
            FakeSMTP.refuse = True
            with self.assertRaises(actions.ActionError):
                send.send_one(self.c, bounced)
            stuck = actions.get_lead(self.c, bounced)
            self.assertEqual(stuck["status"], "approved")
            self.assertIsNone(stuck["sent_at"])
            self.assertTrue(stuck["error"])


    def test_email_goes_once_with_image_address_and_opt_out(self):
        out: list = []
        who = {"address": "me@sender.com", "password": "x", "host": "h", "port": 465}
        actions.save_sender(self.c, "Jo Seller", "PO Box 1, Town, AR 72701")
        lead = self.lead()
        with mock.patch.object(mailer, "login", lambda: None), self.assertRaisesRegex(actions.ActionError, "Connect"):
            mailer.send(self.c, lead)
        with mock.patch.object(mailer, "login", lambda: who), mock.patch.object(mailer, "_deliver", lambda w, m: out.append(m)):
            mailer.send(self.c, lead, test=True)
            self.assertEqual((out[0]["To"], actions.get_lead(self.c, lead)["status"]), ("me@sender.com", "approved"))
            mailer.send(self.c, lead, body="Hi Jo, short note.")
            body = out[1].get_body().get_content()
            self.assertEqual(out[1]["To"], "jo@acmerealty.com")
            self.assertIn("PO Box 1", body)
            self.assertIn("no thanks", body)
            self.assertEqual(len(list(out[1].iter_attachments())), 1)
            mailer.send(self.c, lead)
            self.assertEqual(out[2]["In-Reply-To"], out[1]["Message-ID"])
            self.assertIn("PO Box 1", out[2].get_body().get_content())
            other = self.lead(address="2 Elm St")
            with self.assertRaisesRegex(actions.ActionError, "contacted recently"):
                mailer.send(self.c, other)
        self.assertEqual(len(out), 3)

    def test_failed_email_is_not_logged(self):
        actions.save_sender(self.c, "Jo Seller", "PO Box 1, Town, AR 72701")
        lead = self.lead()
        who = {"address": "me@sender.com", "password": "x", "host": "h", "port": 465}
        with mock.patch.object(mailer, "login", lambda: who), \
                mock.patch.object(mailer, "_open", mock.Mock(side_effect=OSError)), \
                self.assertRaisesRegex(actions.ActionError, "Nothing was sent"):
            mailer.send(self.c, lead)
        self.assertEqual(actions.get_lead(self.c, lead)["status"], "approved")
        self.assertEqual(mailer.sent_today(self.c), 0)


if __name__ == "__main__":
    unittest.main()
