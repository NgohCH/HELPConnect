"""COMM-01 scoped retries for post-acceptance changes and timed operational work."""
from pathlib import Path
import unittest

from app.notification_worker import deliver_next
import test_conversation


class ScopedNotificationTest(unittest.TestCase):
    create_ledger = test_conversation.ConversationTest.create_ledger
    apply_intake_migrations = test_conversation.ConversationTest.apply_intake_migrations
    start_intake = test_conversation.ConversationTest.start_intake
    request = test_conversation.ConversationTest.request
    send = test_conversation.ConversationTest.send

    def setUp(self):
        test_conversation.ConversationTest.setUp(self)
        for name in ('015_synthetic_notifications', '030_service_notifications'):
            self.ledger.query(Path(f'db/migrations/{name}.sql').read_text())

    def test_comm_01_delivery_distinguishes_reply_from_acceptance_and_rechecks_scope(self):
        self.assertEqual(deliver_next(self.ledger.database)['state'], 'delivered')
        self.assertEqual(self.send('synthetic-agent','answer','reply','Synthetic reply')[0], 201)
        self.assertEqual(deliver_next(self.ledger.database)['state'], 'delivered')
        self.assertEqual(deliver_next(self.ledger.database), {'state':'idle'})
        self.assertEqual(self.send('synthetic-agent','private','internal_note','Internal only')[0], 201)
        self.assertEqual(deliver_next(self.ledger.database), {'state':'idle'})
        self.assertEqual(self.send('synthetic-agent','answer2','reply','Second update')[0], 201)
        self.ledger.query("UPDATE case_ledger.cases SET requester_ref='synthetic-person-b';")
        self.assertEqual(deliver_next(self.ledger.database), {'state':'idle'})

    def test_ops_01_clock_warns_escalates_acknowledges_and_resolves_once(self):
        from app.notification_worker import service_alert
        from uuid import uuid4

        alert = str(uuid4())
        case = self.path.split('/')[3]
        db = self.ledger.database
        self.assertEqual(service_alert(db, alert, 'schedule', case_id=case,
                         warn_at='2026-09-01T08:00:00Z', escalate_at='2026-09-01T09:00:00Z')['state'], 'scheduled')
        def tick(at):
            return service_alert(db, alert, 'observe', at='2026-09-01T' + at + 'Z')['state']
        self.assertEqual(tick('07:59:00'), 'scheduled')
        self.assertEqual(tick('08:00:00'), 'warning')
        self.assertEqual(tick('08:30:00'), 'warning')
        self.assertEqual(tick('09:00:00'), 'escalated')
        for action, expected in [('acknowledge', 'acknowledged'), ('resolve', 'resolved')]:
            first = service_alert(db, alert, action, at='2026-09-01T09:05:00Z')
            self.assertEqual(first['state'], expected)
            self.assertEqual(service_alert(db, alert, action, at='2026-09-01T09:05:00Z'), first)
        self.assertEqual(tick('10:00:00'), 'resolved')
        self.assertEqual(self.ledger.query('SELECT count(*) FROM case_ledger.service_alert_steps;'), '4')
        self.assertEqual([deliver_next(db)['state'] for _ in range(6)], ['delivered'] * 5 + ['idle'])
class AssignmentDeliveryTest(unittest.TestCase):
    import test_t016_agent_workspace as workspace
    create_ledger = workspace.AgentWorkspaceTest.create_ledger
    request = workspace.AgentWorkspaceTest.request
    submit = workspace.AgentWorkspaceTest.submit

    def setUp(self):
        self.workspace.AgentWorkspaceTest.setUp(self)
        import test_t005_workflow
        test_t005_workflow.upgrade_workflow_fixture(self.ledger, after=3)
        for pattern in ('029_*', '032_*', '033_*', '037_*', '039_*'):
            for migration in Path('db/migrations').glob(pattern):
                self.ledger.query(migration.read_text(encoding='utf-8'))

    def test_current_assignee_receives_one_scoped_notification(self):
        case = self.submit('Synthetic handoff notification')
        database = self.ledger.database
        self.assertEqual(deliver_next(database)['state'], 'delivered')
        path = f'/intake/cases/{case}/assignment'
        sequence = '0'
        for key, recipient in [('first', 'synthetic-osc-agent'), ('transfer', 'synthetic-osc-agent-2')]:
            status, result = self.request('POST', path, token='synthetic-agent', key=key, body={
                'expected_sequence': sequence, 'assignee': recipient, 'context': 'Synthetic handoff'})
            self.assertEqual(status, 201)
            sequence = result['sequence']
        self.assertEqual(deliver_next(database)['state'], 'delivered')
        self.assertEqual(deliver_next(database)['state'], 'idle')
        recipients = self.ledger.query('SELECT recipient_ref FROM case_ledger.notification_fixture_receipts ORDER BY recipient_ref;')
        self.assertEqual(recipients.splitlines(), ['synthetic-osc-agent-2', 'synthetic-person-a'])

    def test_concurrent_roster_withdrawal_prevents_delivery(self):
        from concurrent.futures import ThreadPoolExecutor
        import subprocess
        import time
        from test_case_acceptance import psql_command

        case = self.submit('Synthetic duty transfer')
        db = self.ledger.database
        self.assertEqual(deliver_next(db)['state'], 'delivered')
        self.assertEqual(self.request('POST', f'/intake/cases/{case}/assignment', token='synthetic-agent',
            key='transfer', body={'expected_sequence':'0','assignee':'synthetic-osc-agent-2',
                                  'context':'Synthetic cover'})[0], 201)
        with ThreadPoolExecutor(1) as pool, subprocess.Popen(psql_command(db, {}), text=True,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE) as tx:
            tx.stdin.write("BEGIN; DELETE FROM case_ledger.osc_queue_agents WHERE agent_ref='synthetic-osc-agent-2'; SELECT 'locked';\n")
            tx.stdin.flush()
            self.assertEqual(tx.stdout.readline().strip(), 'locked')
            delivery = pool.submit(deliver_next, db)
            try:
                for _ in range(30):
                    if delivery.done() or self.ledger.query(
                            "SELECT EXISTS(SELECT FROM pg_stat_activity WHERE datname=current_database() "
                            "AND wait_event_type='Lock' AND query LIKE '%process_notification%');") == 't':
                        break
                    time.sleep(.05)
            finally:
                tx.communicate('COMMIT;\n',timeout=10)
            self.assertEqual(delivery.result(timeout=10), {'state':'idle'})
