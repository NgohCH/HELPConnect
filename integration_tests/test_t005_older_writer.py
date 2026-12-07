"""T-005 SC-09/SC-11 on PostgreSQL with the actual 98440b8 HTTP writer."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from http.client import RemoteDisconnected
import json
from pathlib import Path
from subprocess import DEVNULL, PIPE, Popen
import sys
from threading import Barrier
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import patch

import test_t005_workflow as fixtures
from app.workflow import SlaPolicy


class ReplayUpgrade(fixtures.WorkflowTest):
    def older_writer(self, *, rules=None, timeout=False, first_fact='fixture-a'):
        snapshot = Path(__file__).with_name('fixtures') / 't005-98440b8'

        def historical_module(filename):
            name = 't005_older_' + Path(filename).stem
            module = ModuleType(name)
            self.enterContext(patch.dict(sys.modules, {name: module}))
            path = snapshot / filename
            exec(compile(path.read_text(encoding='utf-8'), str(path), 'exec'), module.__dict__)
            return module

        department = historical_module('app/department_workflow.py')
        with patch.dict(sys.modules, {'app.department_workflow': department}):
            writer = historical_module('app/case_api.py')
        self.ledger.query(Path('db/rollback/004_local_workflow.sql').read_text(encoding='utf-8'))
        for migration in ('004_local_workflow.sql', '005_local_workflow_remediation.sql',
                          '006_local_connector_observations.sql'):
            self.ledger.query((snapshot / 'db' / 'migrations' / migration).read_text(encoding='utf-8'))
        self.start(server_factory=writer.make_server, workflow_policy=SlaPolicy(),
                   task_rules=rules, access_check=lambda: 'fixture-a')
        self.submit()
        append = writer.postgres_fixture

        def future_result(db, statement, payload):
            if 'append_local_workflow' in statement and payload['role'] == 'connector':
                completed = datetime.now(timezone.utc) + timedelta(seconds=90)
                outcome = {**payload['outcome'], 'completed_at': completed.isoformat(),
                           'timed_out': timeout, 'fact': None if timeout else first_fact}
                payload = {**payload, 'outcome': outcome}
            return append(db, statement, payload)

        with patch.object(writer, 'postgres_fixture', side_effect=future_result):
            self.complete_prerequisites()

    def upgrade(self, access_check):
        fixtures.upgrade_workflow_fixture(self.ledger, after=6)
        self.start(workflow_policy=SlaPolicy(), access_check=access_check)

    def ok(self, action, role, key, version, **fields):
        status, response = self.command(action, role, key, version, **fields)
        self.assertEqual(status, 200, response)
        return response

    def test_sc_11_mixed_replay_requires_matching_audit_provenance(self):
        from app.case_api import READ_WORKFLOW, postgres_fixture

        rules = {
            'finance': {'ola_seconds': 100},
            'registry': {'ola_seconds': 100},
            'it': {'ola_seconds': 100, 'prerequisites': ['finance', 'registry'], 'connector': 'check'},
            'parking': {'ola_seconds': 100, 'prerequisites': ['finance', 'registry'], 'connector': 'evidence'},
            'library': {'ola_seconds': 100, 'prerequisites': ['it'], 'connector': 'check'},
        }
        self.older_writer(rules=rules, first_fact=None)
        self.ok('start', 'it', 'old-start-it', 6)
        self.ok('complete', 'it', 'old-complete-it', 7, evidence='fixture-a')
        self.ok('start', 'library', 'old-start-library', 9)
        self.ok('start', 'parking', 'old-start-parking', 10)
        self.ok('complete', 'parking', 'old-complete-parking', 11)
        case_id = self.view()['id']
        original = self.replay_rows()
        mixed = original[7]
        self.assertEqual(set(mixed['request']['targets']), {'library', 'parking'})
        self.upgrade(lambda: self.fail('Replay dispatched a connector check'))

        def provenance():
            projection = postgres_fixture(self.ledger.database, READ_WORKFLOW, {
                'id': case_id, 'role': 'agent', 'actor': 'synthetic-osc-agent',
            })
            return projection['actions'][7]['provenance']

        audit = provenance()
        self.assertTrue(audit['authorised'])
        self.assertEqual(audit['connector_key'], 'access-check-8')
        current = self.view()
        self.assertEqual(current['tasks']['parking']['status'], 'completed')
        self.assertEqual(datetime.fromisoformat(current['tasks']['parking']['assigned_at']),
                         datetime.fromisoformat(mixed['occurred_at']))
        self.assert_task_without_ola(current['tasks']['library'], 'blocked')
        self.assertEqual(current['osc_reviews'][0]['verification'], 'verified')

        # Model damaged historical audit in this disposable database only.
        with self.subTest(provenance='misdirected'):
            self.ledger.query("""
                BEGIN;
                ALTER TABLE case_ledger.audit DISABLE TRIGGER audit_append_only;
                UPDATE case_ledger.audit SET correlation_id = (
                    SELECT correlation_id FROM case_ledger.audit
                    WHERE case_id = :'id'::uuid AND previous_version = 4
                ) WHERE case_id = :'id'::uuid AND previous_version = 8;
                ALTER TABLE case_ledger.audit ENABLE TRIGGER audit_append_only;
                ALTER TABLE case_ledger.local_workflow_actions
                    DISABLE TRIGGER local_workflow_actions_append_only;
                UPDATE case_ledger.local_workflow_actions SET idempotency_key = 'access-check-4'
                WHERE case_id = :'id'::uuid AND version = 9;
                ALTER TABLE case_ledger.local_workflow_actions
                    ENABLE TRIGGER local_workflow_actions_append_only;
                COMMIT;
            """, id=case_id)
            wrong = provenance()
            self.assertNotEqual(wrong['correlation'], audit['correlation'])
            self.assertEqual(wrong['connector_key'], 'access-check-4')
            self.assert_blocked_mixed_replay()

        with self.subTest(provenance='missing'):
            self.ledger.query("""
                BEGIN;
                ALTER TABLE case_ledger.audit DISABLE TRIGGER audit_append_only;
                DELETE FROM case_ledger.audit
                WHERE case_id = :'id'::uuid AND previous_version = 8;
                ALTER TABLE case_ledger.audit ENABLE TRIGGER audit_append_only;
                COMMIT;
            """, id=case_id)
            self.assertEqual(provenance(), {
                'authorised': False, 'correlation': None, 'connector_key': None, 'retry_decision': False,
            })
            self.assert_blocked_mixed_replay()

    def assert_blocked_mixed_replay(self):
        current = self.view()
        self.assertEqual(current['version'], 12)
        self.assert_task_without_ola(current['tasks']['parking'], 'blocked')
        self.assert_task_without_ola(current['tasks']['library'], 'blocked')
        review, = current['osc_reviews']
        self.assertEqual(review['verification'], 'unverified')
        self.assertEqual(review['actions'][-5:], [
            {'action': 'connector_result', 'version': 9, 'department': 'library'},
            {'action': 'connector_result', 'version': 9, 'department': 'parking'},
            {'action': 'start', 'version': 10, 'department': 'library'},
            {'action': 'start', 'version': 11, 'department': 'parking'},
            {'action': 'complete', 'version': 12, 'department': 'parking'},
        ])
        historical = review['recorded_terminal_tasks']['parking']
        self.assertEqual(historical['status'], 'completed')
        self.assertIsNone(historical['assigned_at'])

    def race_mixed_retry(self, version, reason):
        from app import case_api

        initial_reads = Barrier(2)
        postgres = case_api.postgres_fixture

        def synchronise(database, sql, data):
            result = postgres(database, sql, data)
            if sql == case_api.READ_WORKFLOW and data.get('key') == 'approved-downstream':
                initial_reads.wait(timeout=5)
            return result

        # Model two processes by letting both requests read before either commits.
        with (patch.object(case_api, 'WORKFLOW_LOCKS', (nullcontext(),)),
              patch.object(case_api, 'postgres_fixture', side_effect=synchronise),
              ThreadPoolExecutor(max_workers=2) as pool):
            requests = [pool.submit(self.command, 'retry', 'supervisor', 'approved-downstream',
                                    version, reason=reason) for _ in range(2)]
            first, second = (request.result() for request in requests)
        self.assertEqual(first, second)
        return first

    def prepare_downstream_retry(self, *, mixed, access_check):
        rules = {
            'finance': {'ola_seconds': 100},
            'registry': {'ola_seconds': 100},
            'it': {'ola_seconds': 100, 'prerequisites': ['finance', 'registry'], 'connector': 'check'},
            'facilities': {'ola_seconds': 100, 'prerequisites': ['it']},
        }
        if mixed:
            rules['library'] = {'ola_seconds': 100, 'prerequisites': ['it'], 'connector': 'check'}
        self.older_writer(rules=rules)
        self.ok('start', 'it', 'old-start-it', 6)
        old_it = self.ok('complete', 'it', 'old-complete-it', 7, evidence='fixture-a')
        departments = ('facilities', 'library') if mixed else ('facilities',)
        for name in departments:
            self.ok('start', name, f'old-start-{name}', self.view()['version'])
            self.ok('complete', name, f'old-complete-{name}', self.view()['version'])
        old = self.view()
        self.assertEqual([old['tasks'][name]['status'] for name in departments], ['completed'] * len(departments))
        history = self.replay_rows()
        self.upgrade(access_check)
        recovered = self.view()
        self.assertEqual(self.replay_rows(), history)
        self.assertEqual(recovered['version'], old['version'])
        for name in ('it', *departments):
            self.assert_task_without_ola(recovered['tasks'][name], 'blocked')
        review, = recovered['osc_reviews']
        expected_actions = ['start', 'complete'] + (['connector_result'] if mixed else [])
        expected_actions += ['start', 'complete'] * len(departments)
        self.assertEqual([action['action'] for action in review['actions']], expected_actions)
        self.assertEqual(review['verification'], 'verified')
        self.assertEqual(review['recorded_terminal_tasks']['it'], old_it['task'])
        self.assertEqual(self.command('retry', 'agent', 'no-approval', old['version'])[0], 409)
        self.assertEqual(self.command('retry', 'agent', 'forged', old['version'], reason='Forged')[0], 404)
        self.ok('retry', 'supervisor', 'recheck-it', old['version'], reason='OSC verified IT repeat work')
        reopened_version = self.view()['version']
        self.ok('start', 'it', 'new-start-it', reopened_version)
        self.ok('complete', 'it', 'new-complete-it', reopened_version + 1, evidence='fixture-a')
        return departments, old['version'], rules

    def retry_path(self, *, mixed):
        snapshots = []

        def observe():
            durable = self.view()
            snapshots.append((durable, self.replay_rows()[-1], self.ledger.counts()))
            return 'fixture-a'

        departments, old_version, _ = self.prepare_downstream_retry(mixed=mixed, access_check=observe)
        self.assertEqual(len(snapshots), 1)
        before = self.view()
        approve_version = before['version'] + 1
        reason = 'OSC verified downstream repeat work'
        response = (self.race_mixed_retry(before['version'], reason) if mixed else
                    self.command('retry', 'supervisor', 'approved-downstream', before['version'], reason=reason))
        self.assertEqual(response[0], 200, response)
        self.assertEqual(response[1]['version'], approve_version)
        self.assertEqual(len(snapshots), 2 if mixed else 1)
        self.assertEqual(response[1]['tasks']['facilities']['status'], 'assigned')
        decisions = {'it': old_version + 1, **dict.fromkeys(departments, approve_version)}
        self.assertEqual(response[1]['osc_reviews'][0]['retry_decisions'], decisions)
        if mixed:
            durable, row, counts = snapshots[-1]
            self.assertEqual(durable['version'], approve_version)
            self.assertEqual(durable['osc_reviews'][0]['retry_decisions'], decisions)
            self.assertEqual(durable['tasks']['facilities']['status'], 'assigned')
            self.assert_task_without_ola(durable['tasks']['library'], 'blocked')
            self.assertEqual(row['request']['reason'], reason)
            self.assertEqual(row['outcome']['dispatch']['targets'], {'library': {'it': 'fixture-a'}})
            self.assertEqual(counts, [1, approve_version, approve_version])
        after = self.view()
        rows = self.replay_rows()
        counts = self.ledger.counts()
        self.assertEqual(after['version'], approve_version + mixed)
        self.assertEqual(counts, [1, after['version'], after['version']])
        self.assertEqual(after['osc_reviews'][0]['retry_decisions'], decisions)
        retry_row = rows[approve_version - 2]
        self.assertEqual(retry_row['response'], response[1])
        self.assertEqual('dispatch' in retry_row['outcome'], mixed)
        if mixed:
            observation, = rows[approve_version - 1:]
            self.assertEqual(observation['idempotency_key'], f'access-check-{approve_version}')
            self.assertEqual(observation['request']['origin_version'], approve_version)
        self.assertEqual(self.command('retry', 'supervisor', 'approved-downstream',
                                      before['version'], reason=reason), response)
        self.assertEqual(self.command('retry', 'supervisor', 'approved-downstream', before['version'],
                                      reason='Changed decision'), (409, {'error': 409, 'reason': 'idempotency_conflict'}))
        self.assertEqual(self.command('retry', 'supervisor', 'new-stale-key', before['version'], reason=reason),
                         (409, {'error': 409, 'reason': 'stale_case_version'}))
        self.assertEqual(self.replay_rows(), rows)
        self.assertEqual(self.ledger.counts(), counts)
        self.assertEqual(self.view()['version'], after['version'])
        self.assertEqual(len(snapshots), 2 if mixed else 1)

    def test_local_only_retry(self):
        self.retry_path(mixed=False)

    def test_mixed_retry_and_second_connector_hop(self):
        self.retry_path(mixed=True)

    def test_sc_11_scoped_recovery_after_process_interruption(self):
        _, _, rules = self.prepare_downstream_retry(mixed=True, access_check=lambda: 'fixture-a')
        before = self.view()['version']
        original_server = self.server
        command = """
import json, os, sys
from app.case_api import make_server
from app.workflow import SlaPolicy
server = make_server(sys.argv[1], port=0, workflow_policy=SlaPolicy(),
                     task_rules=json.loads(sys.argv[2]), access_check=lambda: os._exit(77))
print(server.server_port, flush=True)
server.serve_forever()
"""
        reason = 'OSC approved the mixed retry before interruption'
        with Popen([sys.executable, '-B', '-c', command, self.ledger.database, json.dumps(rules)],
                   stdout=PIPE, stderr=DEVNULL, text=True) as process:
            try:
                self.server = SimpleNamespace(server_port=int(process.stdout.readline()))
                with self.assertRaises((RemoteDisconnected, ConnectionResetError)):
                    self.command('retry', 'supervisor', 'interrupted', before, reason=reason)
                self.assertEqual(process.wait(timeout=10), 77)
            finally:
                self.server = original_server
                if process.poll() is None:
                    process.kill()

        calls = []
        self.start(workflow_policy=SlaPolicy(), task_rules=rules,
                   access_check=lambda: calls.append('checked') or 'fixture-a')
        committed = self.view()
        self.assertEqual(committed['version'], before + 1)
        assigned = committed['tasks']['facilities']
        self.assertEqual(assigned['status'], 'assigned')
        self.assert_task_without_ola(committed['tasks']['library'], 'blocked')
        rows = self.replay_rows()
        self.assertEqual(rows[-1]['idempotency_key'], 'interrupted')
        self.assertEqual(rows[-1]['outcome']['dispatch']['targets'], {'library': {'it': 'fixture-a'}})
        self.assertEqual(self.command('retry', 'supervisor', 'interrupted', before, reason=reason),
                         (200, rows[-1]['response']))
        self.assertEqual(calls, [])
        self.assertEqual(self.command('retry', 'agent', 'unapproved-recovery', before + 1)[0], 409)
        recovery_reason = 'OSC approved recovering the pending Library check'
        self.ok('retry', 'supervisor', 'recover', before + 1, reason=recovery_reason)
        after = self.view()
        self.assertEqual(after['version'], before + 3)
        self.assertEqual(calls, ['checked'])
        for key in ('status', 'assigned_at', 'deadline'):
            self.assertEqual(after['tasks']['facilities'][key], assigned[key])
        self.assertEqual(after['tasks']['library']['status'], 'assigned')
        review, = after['osc_reviews']
        self.assertEqual(review['retry_decisions']['facilities'], before + 1)
        self.assertEqual(review['retry_decisions']['library'], before + 2)
        self.assertEqual(self.replay_rows()[:len(rows)], rows)
        retry, observation = self.replay_rows()[-2:]
        self.assertEqual(retry['request']['reason'], recovery_reason)
        self.assertEqual(retry['outcome']['dispatch'], rows[-1]['outcome']['dispatch'])
        self.assertEqual(observation['request']['origin_version'], before + 2)
        self.assertEqual(self.ledger.counts(), [1, before + 3, before + 3])

    def test_timeout_closure_freezes_and_reopen_excludes_closed_interval(self):
        from app.case_api import READ_WORKFLOW, load_workflow, postgres_fixture

        self.older_writer(timeout=True)
        self.ok('transition', 'agent', 'triage', 6, target='triaged')
        frozen = self.ok('transition', 'supervisor', 'close', 7, target='closed_unresolved',
                         reason='OSC ended the unresolved case')
        self.assertEqual(frozen['status'], 'CLOSED_UNRESOLVED')
        self.assertGreaterEqual(frozen['sla']['gross_seconds'], 90)
        original = self.replay_rows()
        self.upgrade(lambda: self.fail('Closing and reopening cannot dispatch a connector'))
        for field in ('status', 'version', 'sla', 'tasks', 'requester_confirmed'):
            self.assertEqual(self.view()[field], frozen[field], field)
        reason = 'OSC approved a fresh remedy cycle'
        reopened = self.ok('transition', 'supervisor', 'reopen', 8, target='reopened', reason=reason)
        self.assertEqual(reopened['sla'], frozen['sla'])
        self.assertEqual(reopened['previous_task_cycles'][0]['tasks'], frozen['tasks'])
        rows = self.replay_rows()
        self.assertEqual(rows[:-1], original)
        self.assertEqual(rows[-1]['request']['reason'], reason)
        self.assertEqual(self.ledger.counts(), [1, 9, 9])
        self.assertEqual(self.ledger.query("""
            SELECT reason FROM case_ledger.audit
            WHERE previous_version = 8 AND acting_role = 'supervisor' AND new_status = 'REOPENED'
        """), reason)
        self.assertGreater(datetime.fromisoformat(rows[-1]['occurred_at']),
                           datetime.fromisoformat(rows[-2]['occurred_at']))
        record = postgres_fixture(self.ledger.database, READ_WORKFLOW, {
            'id': reopened['id'], 'actor': 'synthetic-osc-supervisor', 'role': 'supervisor',
        })
        with_elapsed = load_workflow(record).project(
            datetime.fromisoformat(rows[-1]['occurred_at']) + timedelta(seconds=10), 9,
        )
        for field in ('gross_seconds', 'active_seconds'):
            self.assertAlmostEqual(with_elapsed['sla'][field], frozen['sla'][field] + 10, places=6)


def load_tests(loader, tests, pattern):
    # The base class is collected in test_t005_workflow.
    return unittest.TestSuite(
        ReplayUpgrade(name) for name in loader.getTestCaseNames(ReplayUpgrade)
        if name in ReplayUpgrade.__dict__
    )
