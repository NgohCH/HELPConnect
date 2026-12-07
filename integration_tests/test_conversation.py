"""COMM-01 and CX-02 student and OSC conversation on a durable case."""
from pathlib import Path
import unittest

import test_case_api
import test_t006_intake


class ConversationTest(unittest.TestCase):
    request = test_case_api.CaseApiTest.request
    create_ledger = test_case_api.CaseApiTest.create_ledger
    apply_intake_migrations = test_t006_intake.IntakeJourneyTest.apply_intake_migrations
    start_intake = test_t006_intake.IntakeJourneyTest.start_intake

    def setUp(self):
        self.ledger = self.create_ledger()
        self.apply_intake_migrations(self.ledger)
        self.ledger.query(Path("db/migrations/022_case_conversation.sql").read_text(encoding="utf-8"))
        for migration in Path("db/migrations").glob("040_*"):
            self.ledger.query(migration.read_text())
        self.start_intake(self.ledger.database)
        code, case = self.request("POST", "/intake/cases", token="synthetic-a", key="moodle",
                                  body={"category": "access", "answers": {"affected_service": "moodle"},
                                        "text": "Synthetic login interruption"})
        self.assertEqual(code, 201)
        self.path = f"/intake/cases/{case['id']}/conversation"

    def send(self, actor, key, kind, text):
        return self.request("POST", self.path, token=actor, key=key, body={"kind": kind, "text": text})

    def test_comm_01_request_information_and_scoped_updates_survive_retry(self):
        request = ("synthetic-agent", "ask", "request_information", "Which service is affected?")
        first = self.send(*request)
        self.assertEqual(first[0], 201)
        self.assertEqual(self.send(*request), first)
        detail = self.path.rsplit("/", 1)[0]
        self.assertIn("information", self.request("GET", detail, token="synthetic-a")[1]["next_action"])
        self.assertEqual(self.send("synthetic-agent", "private", "internal_note", "Synthetic internal note")[0], 201)
        self.assertEqual(self.send("synthetic-a", "answer", "reply", "Moodle")[0], 201)
        self.assertIn("your reply", self.request("GET", detail, token="synthetic-a")[1]["next_action"])
        status, history = self.request("GET", self.path, token="synthetic-a")
        self.assertEqual(status, 200)
        self.assertEqual([m["text"] for m in history], ["Which service is affected?", "Moodle"])
        self.assertEqual(self.request("GET", self.path, token="synthetic-b")[0], 404)
        self.assertEqual(len(self.request("GET", self.path, token="synthetic-agent")[1]), 3)

    def test_comm_01_resolution_response_is_bound_to_the_current_proposal(self):
        first = self.send("synthetic-agent", "propose", "propose_resolution", "Access restored")
        self.assertEqual(first[0], 201)
        detail = self.path.rsplit("/", 1)[0]
        self.assertIn("Confirm or dispute", self.request("GET", detail, token="synthetic-a")[1]["next_action"])
        self.assertEqual(self.send("synthetic-a","followup","reply","Testing again")[0],201)
        self.assertIn("Confirm or dispute", self.request("GET", detail, token="synthetic-a")[1]["next_action"])
        confirm = {"kind": "confirm", "text": "I can sign in", "proposal": first[1]["id"]}
        accepted = self.request("POST", self.path, token="synthetic-a", key="confirm", body=confirm)
        self.assertEqual(accepted[0], 201)
        self.assertIn("your confirmation", self.request("GET", detail, token="synthetic-a")[1]["next_action"])
        self.assertEqual(self.request("POST", self.path, token="synthetic-a", key="confirm", body=confirm), accepted)
        dispute = dict(confirm, kind="dispute", text="Still unavailable")
        self.assertEqual(self.request("POST", self.path, token="synthetic-a", key="dispute", body=dispute)[0], 409)
        second = self.send("synthetic-agent", "second", "propose_resolution", "Try again")
        self.assertEqual(second[0], 201)
        dispute["proposal"] = second[1]["id"]
        self.assertEqual(self.request("POST", self.path, token="synthetic-a", key="dispute", body=dispute)[0], 201)
