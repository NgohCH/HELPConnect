"""COMM-01. The requester receives one durable receipt before OSC opens a case."""
from pathlib import Path
import unittest

from app.notification_worker import deliver_next
import test_mailbox


class InitialAcknowledgementTest(unittest.TestCase):
    create_ledger = test_mailbox.MailboxTest.create_ledger
    apply_intake_migrations = test_mailbox.MailboxTest.apply_intake_migrations
    request = test_mailbox.MailboxTest.request
    start_intake = test_mailbox.MailboxTest.start_intake
    receive = test_mailbox.MailboxTest.receive

    def setUp(self):
        test_mailbox.MailboxTest.setUp(self)
        self.migration = Path('db/migrations/046_initial_acknowledgement.sql').read_text(encoding='utf-8')
        self.ledger.query(Path('db/migrations/015_synthetic_notifications.sql').read_text(encoding='utf-8'))
        self.ledger.query(self.migration)

    def conversation(self, reference):
        result, messages = self.request('GET', f'/intake/cases/{reference}/conversation', token='synthetic-a')
        self.assertEqual(result, 200)
        return messages

    def verify_receipt(self, reference):
        messages = self.conversation(reference)
        self.assertEqual(len(messages), 1)
        receipt, = messages
        self.assertEqual(receipt['kind'], 'acknowledgement')
        self.assertEqual(receipt['author'], 'Automatic service')
        self.assertIn(reference, receipt['text'])
        self.assertIn('OSC', receipt['text'])
        self.assertEqual(deliver_next(self.ledger.database)['state'], 'delivered')
        self.assertEqual(deliver_next(self.ledger.database), {'state': 'idle'})
        self.assertEqual(self.conversation(reference), messages)
        return receipt

    def test_comm_01_web_intake_receipt_before_osc_and_after_replay(self):
        def submit():
            return self.request('POST', '/intake/cases', token='synthetic-a', key='receipt',
                                body={'category': 'access', 'answers': {'affected_service': 'moodle'},
                                      'text': 'Synthetic access enquiry'})
        code, receipt = submit()
        self.assertEqual(code, 201)
        self.assertEqual(submit()[1]['id'], receipt['id'])
        self.verify_receipt(receipt['id'])

    def test_comm_01_mail_duplicates_and_template_snapshots(self):
        first = self.receive('first')
        self.assertEqual(first['state'], 'accepted')
        self.assertEqual(self.receive('first'), first)
        original = self.verify_receipt(first['case_id'])
        self.ledger.query("UPDATE case_ledger.receipt_template SET body='OSC has received {reference}. {next_step}'")
        second = self.receive('second')
        current = self.verify_receipt(second['case_id'])
        self.assertEqual(current['text'], f"OSC has received {second['case_id']}. OSC will review your case and send the next update here.")
        self.assertEqual(self.conversation(first['case_id']), [original])

    def test_comm_01_template_requires_a_next_step(self):
        result = self.ledger.run_sql("UPDATE case_ledger.receipt_template SET body='{reference}'")
        self.assertNotEqual(result.returncode, 0, "A reference alone gives the requester no next step")

    def test_comm_01_upgrade_and_guarded_rollback_preserve_messages(self):
        rollback = Path('db/rollback/046_initial_acknowledgement.sql').read_text(encoding='utf-8')
        self.ledger.query(rollback)
        first = self.receive('before-upgrade')['case_id']
        self.receive('older-reply', in_reply_to='before-upgrade', text='Earlier clarification')
        before = self.conversation(first)
        self.assertEqual([row['text'] for row in before], ['Earlier clarification'])
        self.ledger.query(self.migration)
        self.assertEqual(self.conversation(first), before)
        self.ledger.query("UPDATE case_ledger.receipt_template SET body='Case {reference}. {next_step}'")
        self.assertIn('Preserve configured receipt template', self.ledger.run_sql(rollback).stderr)
        second = self.receive('after-upgrade')['case_id']
        history = self.conversation(second)
        self.assertEqual([row['kind'] for row in history], ['acknowledgement'])
        self.assertIn('Populated acknowledgement history', self.ledger.run_sql(rollback).stderr)
        self.assertEqual(self.conversation(second), history)
        self.assertEqual(self.conversation(first), before)

    def test_comm_01_missing_template_aborts_intake_atomically(self):
        self.ledger.query("DELETE FROM case_ledger.receipt_template")
        code, _ = self.request('POST', '/intake/cases', token='synthetic-a', key='missing-template',
                               body={'category': 'access', 'answers': {'affected_service': 'moodle'},
                                     'text': 'Synthetic access enquiry'})
        self.assertEqual(code, 503)
        for relation in ('cases', 'audit', 'outbox', 'case_messages'):
            self.assertEqual(self.ledger.query(f'SELECT count(*) FROM case_ledger.{relation}'), '0', relation)
