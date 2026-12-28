"""Offline checks of the state rules. Run: .venv/bin/python -m unittest"""

import json
import os
import pathlib
import tempfile
import unittest

TMP = tempfile.TemporaryDirectory()
os.environ.update(DB=f"{TMP.name}/t.db", OUT=f"{TMP.name}/out", SENDER_NAME="", SENDER_ADDRESS="")

from PIL import Image  # noqa: E402

import actions  # noqa: E402
import contacts  # noqa: E402
import db  # noqa: E402
import harvest  # noqa: E402
import orclient  # noqa: E402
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
        for table in ("targets", "events", "settings", "orders", "extras", "snapshots"):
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


if __name__ == "__main__":
    unittest.main()
