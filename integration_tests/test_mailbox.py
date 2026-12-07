"""INT-01 synthetic inbound mailbox and case-thread acceptance."""
from pathlib import Path
import unittest

import test_case_api
import test_t006_intake


class MailboxTest(unittest.TestCase):
    create_ledger = test_case_api.CaseApiTest.create_ledger
    apply_intake_migrations = test_t006_intake.IntakeJourneyTest.apply_intake_migrations
    request = test_case_api.CaseApiTest.request
    start_intake = test_t006_intake.IntakeJourneyTest.start_intake

    def setUp(self):
        self.ledger = self.create_ledger()
        self.apply_intake_migrations(self.ledger)
        self.ledger.query(Path("db/migrations/022_case_conversation.sql").read_text())
        self.ledger.query(Path("db/migrations/027_synthetic_mailbox.sql").read_text())
        self.ledger.query("""
            INSERT INTO case_ledger.fixture_mail_senders(address, requester) VALUES
                ('student-a@fixture.invalid','synthetic-person-a'),('student-b@fixture.invalid','synthetic-person-b'),
                ('ambiguous@fixture.invalid','synthetic-person-a'),('ambiguous@fixture.invalid','synthetic-person-b');
            INSERT INTO case_ledger.fixture_mail_recipients(address,route_ref,classification)
                VALUES ('osc@fixture.invalid','synthetic-route','internal');
        """)
        for migration in Path("db/migrations").glob("041_*"):
            self.ledger.query(migration.read_text())
        self.start_intake(self.ledger.database)

    def receive(self, message_id, **changes):
        from app.synthetic_mailbox import receive
        message = dict(message_id=message_id, sender="student-a@fixture.invalid",
                       recipient="osc@fixture.invalid", text="Synthetic Moodle enquiry", attachments=[])
        return receive(self.ledger.database, message | changes)

    def test_int_01_new_mail_reply_duplicate_and_quarantine(self):
        accepted = self.receive("one", attachments=["screenshot.png"])
        self.assertEqual(accepted["state"], "accepted")
        self.assertEqual(accepted["quarantined"], 1)
        self.assertEqual(self.receive("one", attachments=["screenshot.png"]), accepted)
        reply = self.receive("two", in_reply_to="one", text="Synthetic clarification")
        self.assertEqual(reply["case_id"], accepted["case_id"])
        self.assertEqual(self.receive("two", in_reply_to="one", text="Synthetic clarification"), reply)
        path = "/intake/cases/" + reply["case_id"] + "/conversation"
        self.assertEqual([m["text"] for m in self.request("GET", path, token="synthetic-a")[1]],
                         ["Synthetic clarification"])
        self.assertEqual(self.request("GET", "/cases/" + reply["case_id"] + "/attachments", token="synthetic-a")[1], [])
        self.assertEqual(self.receive("three", sender="ambiguous@fixture.invalid"), {"state":"held"})
        self.assertEqual(self.receive("four", in_reply_to="one", sender="student-b@fixture.invalid"), {"state":"held"})
        self.assertEqual(self.receive("five", recipient="restricted@fixture.invalid"), {"state":"held"})

    def test_current_sender_and_acceptance_receipt_required_on_replay(self):
        first = self.receive('initial')
        self.assertEqual(first['state'], 'accepted')
        self.ledger.query("UPDATE case_ledger.fixture_mail_senders SET active=false")
        self.assertEqual(self.receive('initial'), {'state':'held'})
        self.ledger.query("UPDATE case_ledger.fixture_mail_senders SET active=true")
        self.assertEqual(self.receive('initial'), first)
        self.ledger.query("UPDATE case_ledger.fixture_mail_recipients SET active=false")
        self.assertEqual(self.receive('initial'), {'state':'held'})
        self.assertEqual(self.receive('threaded', in_reply_to='initial'), {'state':'held'})
        self.assertEqual(self.request('GET', '/intake/cases/'+first['case_id']+'/conversation',
                                      token='synthetic-a'), (200, []))
        self.ledger.query("UPDATE case_ledger.fixture_mail_recipients SET active=true")
        self.assertEqual(self.receive('initial'), first)
        # A negative response from the receipt verifier must reach the caller.
        self.ledger.query("""CREATE OR REPLACE FUNCTION case_ledger.has_acceptance_receipt(target uuid)
            RETURNS boolean LANGUAGE sql STABLE AS 'SELECT false';""")
        self.assertEqual(self.receive('initial'), {'state':'held'})
