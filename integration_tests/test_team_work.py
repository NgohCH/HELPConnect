"""CASE-01/BI-01 through the manager and agent HTTP workspaces."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Thread
from unittest import TestCase
from unittest.mock import patch

import test_case_api


class TeamWorkTest(TestCase):
    request = test_case_api.CaseApiTest.request

    def setUp(self):
        self.ledger = test_case_api.CaseApiTest.create_ledger(self)
        for migration in sorted(Path('db/migrations').glob('*.sql')):
            if 3 < int(migration.name[:3]) != 17:
                self.ledger.query(migration.read_text(encoding='utf-8'))
        with patch.dict('os.environ', HELP_SYNTHETIC_INTAKE='1', HELP_SYNTHETIC_AGENT_WORKSPACE='1'):
            self.start_server(manager_reporting=True)

    def start_server(self, **options):
        from app.case_api import make_server

        self.server = make_server(self.ledger.database, port=0, **options)
        self.addCleanup(self.server.server_close)
        thread = Thread(target=self.server.serve_forever)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)

    def submit(self, text, category='general'):
        result = self.request('POST', '/intake/cases', token='synthetic-a', key=text,
                              body={'text': text, 'category': category, 'answers': {}})
        self.assertEqual(result[0], 201)
        return result[1]['id']

    def test_manager_can_find_open_work_and_reassign_before_a_deadline(self):
        manager = 'synthetic-supervisor'
        old_agent, new_agent = 'synthetic-agent', 'synthetic-agent-2'
        case = self.submit('Synthetic task before escalation')
        restricted = self.submit('Synthetic excluded work', 'grievance')
        deadline = (datetime.now(timezone.utc) + timedelta(hours=2)).replace(microsecond=0).isoformat()
        assignment = f'/intake/cases/{case}/assignment'
        conversation = f'/intake/cases/{case}/conversation'
        status, first = self.request('POST', assignment, token=old_agent, key='assign',
                                     body={'assignee': 'synthetic-osc-agent', 'context': 'Original ownership',
                                           'expected_sequence': '0', 'due_at': deadline})
        self.assertEqual(status, 201)
        self.assertEqual(self.request('POST', conversation, token=old_agent, key='reply',
                                      body={'kind': 'reply', 'text': 'Work has started'})[0], 201)
        original = self.request('GET', conversation, token='synthetic-a')
        path = '/reports/team-work'
        code, workload = self.request('GET', path + '?assignee=synthetic-osc-agent&deadline=soon', token=manager)
        self.assertEqual(code, 200, workload)
        row, = workload['cases']
        self.assertEqual((row['id'], row['due_at'], row['deadline_state']), (case, deadline, 'soon'))
        self.assertNotIn(restricted, str(workload))
        self.assertEqual(self.request('GET', path + '/' + restricted, token=manager)[0], 404)
        self.assertEqual(self.request('GET', path, token=old_agent)[0], 403)
        self.assertEqual(self.request('POST', f'/intake/cases/{case}/assistance', token='synthetic-a',
                                      key='priority', body={})[0], 200)
        updated, = self.request('GET', path + '?status=NEW&deadline=soon', token=manager)[1]['cases']
        self.assertTrue(updated['priority_review'])
        self.assertGreater(datetime.fromisoformat(updated['last_update']), datetime.fromisoformat(row['last_update']))

        detail = path + '/' + case
        command = {'assignee': 'synthetic-osc-agent-2', 'context': 'Cover before escalation',
                   'expected_sequence': first['sequence']}
        result = self.request('POST', detail, token=manager, key='handoff', body=command)
        self.assertEqual(result[0], 201, result)
        self.assertEqual(self.request('POST', detail, token=manager, key='handoff', body=command), result)
        code, item = self.request('GET', detail, token=manager)
        self.assertEqual(code, 200)
        self.assertEqual((item['actor'], item['previous_assignee'], item['assignee'], item['context'], item['due_at']),
                         ('synthetic-osc-supervisor', 'synthetic-osc-agent', 'synthetic-osc-agent-2',
                          'Cover before escalation', deadline))
        self.assertEqual(self.request('GET', conversation, token='synthetic-a'), original)
        self.assertEqual(self.request('GET', '/intake/queue?work=mine', token=old_agent)[1]['cases'], [])
        item, = self.request('GET', '/intake/queue?work=mine', token=new_agent)[1]['cases']
        self.assertEqual((item['id'], item['due_at']), (case, deadline))
        self.ledger.query(Path('db/rollback/052_manager_team_work.sql').read_text(encoding='utf-8'))
        self.assertEqual(self.request('GET', path, token=manager)[0], 503)
        self.ledger.query(Path('db/migrations/052_manager_team_work.sql').read_text(encoding='utf-8'))
        self.assertEqual(self.request('GET', detail, token=manager)[1]['assignee'], 'synthetic-osc-agent-2')
        self.ledger.query("UPDATE case_ledger.cases SET status='CLOSED_RESOLVED' WHERE id=:'case'", case=case)
        self.assertEqual(self.request('GET', detail, token=manager)[0], 404)
        self.assertEqual(self.request('POST', detail, token=manager, key='handoff', body=command), result)

    def test_department_handoff_does_not_emit_a_requester_lifecycle_notification(self):
        from app.workflow import SlaPolicy

        rollback = Path('db/rollback/054_private_department_handoff.sql').read_text(encoding='utf-8')
        self.ledger.query(rollback)
        self.ledger.query(Path('db/migrations/054_private_department_handoff.sql').read_text(encoding='utf-8'))
        with patch.dict('os.environ', HELP_SYNTHETIC_INTAKE='0', HELP_SYNTHETIC_DEPARTMENT_WORKSPACE='1',
                        HELP_SYNTHETIC_TASK_COVER='1'):
            self.start_server(workflow_policy=SlaPolicy())
        code, receipt = self.request('POST', '/cases', token='synthetic-a', key='accept',
                                     body={'text': 'Synthetic task with separate OSC status', 'category': 'moodle-access'})
        self.assertEqual(code, 201, receipt)
        case = receipt['id']
        work = f'/cases/{case}/workflow'
        for version, target in enumerate(('triaged', 'assigned'), 1):
            code, data = self.request('POST', work, token='synthetic-agent', key=target,
                                      body={'action': 'transition', 'target': target, 'expected_version': version})
            self.assertEqual(code, 200, data)
        code, data = self.request('POST', work, token='synthetic-finance', key='start',
                                  body={'action': 'start', 'expected_version': 3})
        self.assertEqual(code, 200, data)
        code, data = self.request('POST', work, token='synthetic-finance', key='cover',
                                  body={'action': 'delegate', 'expected_version': 4, 'reason': 'Internal rota cover'})
        self.assertEqual(code, 200, data)
        visible = self.ledger.query("""
            SELECT e.payload->>'version' FROM case_ledger.notification_events n
            JOIN case_ledger.outbox e USING(event_id)
            WHERE n.case_id=:'case' AND n.recipient_ref='synthetic-person-a'
              AND e.event_type='case.workflow_updated' AND e.payload->>'version' IN ('3','5')
            ORDER BY e.payload->>'version';
        """, case=case).splitlines()
        self.assertEqual(visible, ['3'], 'Only the actual case assignment should notify the requester')
        self.ledger.query("UPDATE case_ledger.service_notification_rules SET enabled=false WHERE kind='assignment'")
        with self.assertRaisesRegex(AssertionError, 'Rollback would expose an internal department handoff'):
            self.ledger.query(rollback)
