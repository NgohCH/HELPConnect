"""T-005 acceptance through the scoped local HTTP API."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from http.client import HTTPConnection
from socket import socket
from threading import Event, Thread
from time import sleep
import unittest
from unittest.mock import patch

import test_case_api as case_fixture
from app.department_workflow import OlaPolicy
from app.workflow import SlaPolicy


WORKFLOW_MIGRATIONS = (
    '004_local_workflow.sql',
    '005_local_workflow_remediation.sql',
    '006_local_connector_observations.sql',
    '007_local_connector_append.sql',
    '008_local_workflow_replay.sql',
    '009_local_workflow_replay_provenance.sql',
    '010_local_workflow_append_result.sql',
)


def upgrade_workflow_fixture(ledger, *, after):
    for number, migration in enumerate(WORKFLOW_MIGRATIONS, start=4):
        if number > after:
            ledger.query(Path('db/migrations', migration).read_text(encoding='utf-8'))


class WorkflowTest(unittest.TestCase):
    create_ledger = case_fixture.CaseApiTest.create_ledger
    request = case_fixture.CaseApiTest.request

    def setUp(self):
        self.ledger = self.create_ledger()
        upgrade_workflow_fixture(self.ledger, after=3)

    def start(self, *, server_factory=None, **options):
        from app.case_api import make_server

        self.server = (server_factory or make_server)(self.ledger.database, port=0, **options)
        self.addCleanup(self.server.server_close)
        thread = Thread(target=self.server.serve_forever)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)

    def submit(self):
        status, created = self.request(
            'POST', '/cases', token='synthetic-a', key='access-case',
            body={'text': 'Synthetic access request', 'category': 'moodle-access'},
        )
        self.assertEqual(status, 201, created)
        self.case_path = '/cases/' + created['id']
        self.path = self.case_path + '/workflow'
        return created

    def view(self):
        status, result = self.request('GET', self.path, token='synthetic-agent')
        self.assertEqual(status, 200, result)
        return result

    def command(self, action, token, key, version, **fields):
        return self.request('POST', self.path, token='synthetic-' + token, key=key,
                            body={'action': action, 'expected_version': version, **fields})

    def test_sc_06_parallel_join_and_ola_assignment(self):
        access_completed = []

        def access_check():
            sleep(0.05)
            access_completed.append(datetime.now(timezone.utc))

        self.start(workflow_policy=SlaPolicy(), access_check=access_check)
        self.submit()
        initial = self.view()
        self.assertEqual(datetime.fromisoformat(initial['accepted_at']), datetime.fromisoformat(
            self.ledger.query("""
                SELECT occurred_at FROM case_ledger.outbox
                WHERE subject_ref = :'id'::uuid AND event_type = 'case.accepted'
            """, id=initial['id']),
        ))
        tasks = initial['tasks']
        self.assertEqual(tasks['finance']['assigned_at'], initial['accepted_at'])
        self.assertEqual(tasks['registry']['assigned_at'], initial['accepted_at'])
        self.assertEqual(tasks['it']['status'], 'blocked')
        self.assertEqual(tasks['it']['block']['reason'], 'missing_prerequisites')
        self.assertTrue(tasks['it']['block']['next_action'])
        self.assertIsNone(tasks['it']['assigned_at'])
        self.assertEqual(tasks['finance']['threshold_seconds'], 14400)
        self.assertEqual(tasks['registry']['threshold_seconds'], 14400)
        self.assertEqual(tasks['it']['threshold_seconds'], 7200)
        self.assertEqual(self.command('start', 'it', 'too-early', 1)[0], 409)
        self.assertEqual(self.command('start', 'registry', 'start-registry', 1)[0], 200)
        self.assertEqual(self.command('complete', 'registry', 'registry', 2, evidence='fixture-a')[0], 200)
        self.assertEqual(self.view()['tasks']['it']['status'], 'blocked')
        self.assertEqual(self.command('start', 'finance', 'start-finance', 3)[0], 200)
        self.assertEqual(self.command('complete', 'finance', 'finance', 4, evidence='fixture-a')[0], 200)
        joined = self.view()
        self.assertEqual(joined['tasks']['it']['status'], 'assigned')
        it = joined['tasks']['it']
        self.assertGreaterEqual(datetime.fromisoformat(it['assigned_at']), access_completed[0])
        self.assertLess(datetime.fromisoformat(joined['tasks']['finance']['terminal_at']),
                        access_completed[0])
        self.assertEqual(datetime.fromisoformat(it['deadline']) - datetime.fromisoformat(it['assigned_at']),
                         timedelta(hours=2))
        self.assertEqual(self.command('start', 'it', 'start-it', joined['version'])[0], 200)
        self.assertEqual(self.command('complete', 'it', 'complete-it', joined['version'] + 1)[0], 200)
        self.assertEqual(self.view()['tasks']['it']['status'], 'completed')

    def complete_prerequisites(self, registry_evidence='fixture-a', version=1):
        self.assertEqual(self.command('start', 'finance', f'start-finance-{version}', version)[0], 200)
        self.assertEqual(self.command('start', 'registry', f'start-registry-{version}', version + 1)[0], 200)
        self.assertEqual(self.command('complete', 'finance', f'finance-{version}', version + 2,
                                      evidence='fixture-a')[0], 200)
        self.assertEqual(self.command('complete', 'registry', f'registry-{version}', version + 3,
                                      evidence=registry_evidence)[0], 200)

    def test_sc_07_rejection_routes_once_and_keeps_case_active(self):
        self.start(workflow_policy=SlaPolicy(True, True))
        self.submit()
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [
                pool.submit(self.command, 'reject', 'finance', 'reject-finance', 1, reason='Wrong team')
                for _ in range(2)
            ]
            responses = [future.result() for future in futures]
        self.assertEqual(responses[0], responses[1])
        status, response = responses[0]
        self.assertEqual(status, 200)
        self.assertEqual(set(response), {'version', 'task'})
        self.assertEqual(response['task']['status'], 'rejected')
        self.assertEqual(self.command('reject', 'finance', 'reject-finance', 1, reason='Changed')[0], 409)
        self.assertEqual(self.command('start', 'registry', 'stale-registry', 1)[0], 409)
        self.assertEqual(self.command('start', 'registry', 'start-registry', 2)[0], 200)
        result = self.view()
        self.assertEqual(result['owner'], 'synthetic-osc-queue')
        self.assertEqual(result['tasks']['it']['status'], 'blocked')
        self.assertEqual([r['reason'] for r in result['osc_reviews']], ['ownership_rejected'])
        self.assertEqual(result['sla']['gross_seconds'], result['sla']['active_seconds'])

    def test_sc_08_conflicting_evidence_blocks_it_and_routes_to_osc(self):
        self.start(workflow_policy=SlaPolicy())
        self.submit()
        self.complete_prerequisites(registry_evidence='fixture-b')
        self.assertEqual(self.command('start', 'it', 'start-it', 5)[0], 409)
        result = self.view()
        self.assertEqual(result['tasks']['it']['status'], 'blocked')
        self.assertEqual([r['reason'] for r in result['osc_reviews']], ['conflicting_evidence'])
        self.assertEqual(result['sla']['gross_seconds'], result['sla']['active_seconds'])

    def test_sc_08_invalidation_after_assignment_blocks_it_without_pausing_ola(self):
        self.start(workflow_policy=SlaPolicy(True, True), ola_policy=OlaPolicy(it=60))
        self.submit()
        self.complete_prerequisites()
        first_it = self.view()['tasks']['it']
        version = self.view()['version']
        self.assertEqual(self.command('start', 'it', 'start-it', version)[0], 200)
        self.assertEqual(self.command('conflict', 'agent', 'late-conflict', version + 1)[0], 200)
        self.assertEqual(self.command('complete', 'it', 'complete-it', version + 2)[0], 409)
        latest_it = self.view()['tasks']['it']
        self.assertEqual(latest_it['status'], 'blocked')
        self.assertEqual(latest_it['assigned_at'], first_it['assigned_at'])
        self.assertEqual(latest_it['deadline'], first_it['deadline'])
        self.assertGreater(latest_it['elapsed_seconds'], first_it['elapsed_seconds'])
        self.assertEqual(latest_it['threshold_seconds'], 60)

    def test_sc_08_conflict_blocks_only_the_affected_task_and_its_dependants(self):
        self.start(workflow_policy=SlaPolicy(), task_rules={
            'finance': {'ola_seconds': 100},
            'registry': {'ola_seconds': 200},
            'library': {'ola_seconds': 300, 'prerequisites': ['finance']},
            'facilities': {'ola_seconds': 400, 'prerequisites': ['library']},
            'it': {'ola_seconds': 500, 'prerequisites': ['finance', 'registry']},
            'support': {'ola_seconds': 600, 'prerequisites': ['it']},
        })
        self.submit()
        self.complete_prerequisites(registry_evidence='fixture-b')
        current = self.view()
        self.assertEqual(current['tasks']['library']['status'], 'assigned')
        self.assertEqual(current['tasks']['facilities']['block']['reason'], 'missing_prerequisites')
        for name in ('it', 'support'):
            self.assertEqual(current['tasks'][name]['block']['reason'], 'conflicting_evidence')
        self.assertEqual(current['osc_reviews'][0]['department'], 'it')
        version = current['version']
        self.assertEqual(self.command('start', 'library', 'library-start', version)[0], 200)
        self.assertEqual(self.command('complete', 'library', 'library-complete', version + 1,
                                      evidence='fixture-a')[0], 200)
        self.assertEqual(self.view()['tasks']['facilities']['status'], 'assigned')
        status, later = self.command('conflict', 'agent', 'library-conflict', version + 2, department='library')
        self.assertEqual(status, 200, later)
        self.assertEqual(later['tasks']['library']['status'], 'completed')
        self.assertEqual(later['tasks']['facilities']['block']['reason'], 'conflicting_evidence')
        self.assertEqual([review['department'] for review in later['osc_reviews']], ['it', 'library'])

    def test_sc_09_withdrawal_freezes_clock_and_prevents_reopening(self):
        self.start(workflow_policy=SlaPolicy())
        self.submit()
        status, _ = self.request('DELETE', self.case_path, token='synthetic-a', key='withdraw',
                                 body={'reason': 'Synthetic withdrawal', 'expected_version': 1})
        self.assertEqual(status, 200)
        withdrawn = self.view()
        self.assertEqual(withdrawn['status'], 'WITHDRAWN')
        self.assertEqual(withdrawn['tasks']['finance']['status'], 'cancelled')
        self.assertEqual(self.command('transition', 'supervisor', 'reopen', 2,
                                      target='reopened', reason='Retry')[0], 409)
        self.assertEqual(self.view()['sla'], withdrawn['sla'])

    def test_sc_09_close_and_reopen_excludes_closed_time(self):
        self.start(workflow_policy=SlaPolicy(True, False))
        self.submit()
        self.assertEqual(self.command('transition', 'agent', 'triage', 1, target='triaged')[0], 200)
        self.assertEqual(self.command('transition', 'agent', 'unauthorised', 2, target='closed_unresolved',
                                      reason='Synthetic unresolved')[0], 404)
        status, closed = self.command('transition', 'supervisor', 'close', 2,
                                      target='closed_unresolved', reason='Synthetic unresolved')
        self.assertEqual(status, 200)
        self.assertEqual(self.view()['sla'], closed['sla'])
        status, reopened = self.command('transition', 'supervisor', 'reopen', 3,
                                        target='reopened', reason='Approved dispute')
        self.assertEqual(status, 200)
        self.assertEqual(reopened['status'], 'REOPENED')
        self.assertEqual(reopened['sla'], closed['sla'])
        self.assertGreater(self.view()['sla']['gross_seconds'], reopened['sla']['gross_seconds'])

    def test_sc_09_archived_review_does_not_suspend_approved_pauses(self):
        self.start(workflow_policy=SlaPolicy(True, True))
        self.submit()
        self.assertEqual(self.command('reject', 'finance', 'reject', 1, reason='Wrong team')[0], 200)
        self.assertEqual(self.command('transition', 'agent', 'triage', 2, target='triaged')[0], 200)
        self.assertEqual(self.command('transition', 'supervisor', 'close', 3,
                                      target='closed_unresolved', reason='Prior cycle')[0], 200)
        self.assertEqual(self.command('transition', 'supervisor', 'reopen', 4,
                                      target='reopened', reason='New remedy cycle')[0], 200)
        self.assertEqual(self.command('transition', 'agent', 'resume', 5, target='in_progress')[0], 200)
        version = 6
        for target in ('waiting_user', 'waiting_vendor'):
            status, entered = self.command('transition', 'agent', target, version, target=target,
                                           reason='Waiting for evidence', next_action='Check response')
            self.assertEqual(status, 200, entered)
            self.assertEqual(entered['osc_reviews'], [])
            self.assertEqual(entered['previous_task_cycles'][0]['osc_reviews'][0]['reason'], 'ownership_rejected')
            status, resumed = self.command('transition', 'agent', f'resume-{target}', version + 1,
                                           target='in_progress')
            self.assertEqual(status, 200, resumed)
            self.assertGreater(resumed['sla']['gross_seconds'], entered['sla']['gross_seconds'])
            self.assertEqual(resumed['sla']['active_seconds'], entered['sla']['active_seconds'])
            version += 2

    def test_sc_09_waits_show_followup_and_obey_both_pause_switches(self):
        for requester, third_party in ((True, False), (False, True)):
            with self.subTest(requester=requester, third_party=third_party):
                self.start(workflow_policy=SlaPolicy(requester, third_party))
                status, created = self.request('POST', '/cases', token='synthetic-a', key=f'wait-{requester}', body={
                    'text': 'Synthetic access request', 'category': 'moodle-access',
                })
                self.assertEqual(status, 201, created)
                self.path = f"/cases/{created['id']}/workflow"
                for version, target in enumerate(('triaged', 'assigned', 'in_progress'), 1):
                    self.assertEqual(self.command('transition', 'agent', target, version, target=target)[0], 200)
                for version, target, enabled in ((4, 'waiting_user', requester),
                                                 (6, 'waiting_vendor', third_party),
                                                 (8, 'waiting_department', False)):
                    status, began = self.command('transition', 'agent', target, version, target=target,
                                                 reason='Waiting for evidence', next_action='Check for evidence')
                    self.assertEqual(status, 200, began)
                    self.assertEqual(self.view()['follow_up'], began['follow_up'])
                    self.assertEqual(began['follow_up']['next_action'], 'Check for evidence')
                    status, ended = self.command('transition', 'agent', f'exit-{target}', version + 1,
                                                 target='in_progress')
                    self.assertEqual(status, 200, ended)
                    self.assertIsNone(ended['follow_up'])
                    duration = ended['sla']['waiting_seconds'][target]
                    self.assertGreater(duration, 0)
                    self.assertAlmostEqual(
                        ended['sla']['active_seconds'] - began['sla']['active_seconds'],
                        0 if enabled else duration, places=5,
                    )

    def test_sc_09_resolved_closure_requires_delivered_and_verified_evidence(self):
        self.start(workflow_policy=SlaPolicy())
        self.submit()
        self.complete_prerequisites()
        self.deliver_remedy()
        version = self.view()['version']
        self.assertEqual(self.command('transition', 'supervisor', 'silent', version, target='closed_resolved',
                                      resolution_verified=True)[0], 400)
        self.assertEqual(self.close_resolved('claimed', version)[0], 409)
        self.assertEqual(self.command('confirm', 'b', 'different-requester', version)[0], 404)
        status, confirmed = self.command('confirm', 'a', 'confirm-remedy', version)
        self.assertEqual((status, confirmed), (200, {'status': 'PENDING_CONFIRMATION', 'version': version + 1}))
        self.assertEqual(self.command('confirm', 'a', 'confirm-remedy', version), (200, confirmed))
        status, closed = self.close_resolved('verified', version + 1)
        self.assertEqual(status, 200)
        self.assertEqual(self.view()['sla'], closed['sla'])
        self.assertEqual(self.command('transition', 'supervisor', 'reopen', closed['version'],
                                      target='reopened', reason='Confirmed later regression')[0], 200)
        self.assertEqual(self.command('transition', 'supervisor', 'resume', closed['version'] + 1,
                                      target='in_progress')[0], 200)
        version = self.view()['version']
        self.assertEqual(self.command('transition', 'agent', 'stale-delivery', version, target='resolved',
                                      evidence='synthetic-access-restored')[0], 409)
        history = self.view()['previous_task_cycles']
        self.assertEqual(history[0]['tasks']['it']['status'], 'completed')
        self.assertEqual(history[0]['tasks']['it']['terminal_at'], closed['tasks']['it']['terminal_at'])
        self.assertEqual(history[0]['completion_facts'], {'finance': 'fixture-a', 'registry': 'fixture-a'})
        self.complete_prerequisites(version=version)
        self.deliver_remedy()
        version = self.view()['version']
        self.assertEqual(self.close_resolved('expired-confirmation', version)[0], 409)
        self.assertEqual(self.command('confirm', 'a', 'confirm-again', version)[0], 200)
        self.assertEqual(self.command('conflict', 'agent', 'late-evidence', version + 1)[0], 200)
        self.assertEqual(self.close_resolved('conflicting-confirmation', version + 2)[0], 409)

    def deliver_remedy(self):
        version = self.view()['version']
        if self.view()['status'] == 'NEW':
            for target in ('triaged', 'assigned', 'in_progress'):
                self.assertEqual(self.command('transition', 'agent', target, version, target=target)[0], 200)
                version += 1
        self.assertEqual(self.command('transition', 'agent', 'unproven', version, target='resolved')[0], 400)
        evidence = {'evidence': 'synthetic-access-restored'}
        self.assertEqual(self.command('transition', 'agent', f'premature-{version}', version,
                                      target='resolved', **evidence)[0], 409)
        self.assertEqual(self.command('start', 'it', f'start-it-{version}', version)[0], 200)
        self.assertEqual(self.command('complete', 'it', f'complete-it-{version}', version + 1)[0], 200)
        self.assertEqual(self.command('transition', 'agent', f'delivered-{version}', version + 2,
                                      target='resolved', **evidence)[0], 200)
        self.assertEqual(self.command('transition', 'agent', f'pending-{version}', version + 3,
                                      target='pending_confirmation')[0], 200)

    def close_resolved(self, key, version):
        return self.command('transition', 'supervisor', key, version, target='closed_resolved',
                            resolution_verified=True, evidence='synthetic-requester-confirmation')

    def test_sc_09_populated_004_upgrade_retains_confirmation_or_refers_missing_evidence(self):
        self.ledger.query(Path('db/rollback/004_local_workflow.sql').read_text(encoding='utf-8'))
        self.ledger.query(Path('db/migrations/004_local_workflow.sql').read_text(encoding='utf-8'))
        self.start(workflow_policy=SlaPolicy(), access_check=lambda: self.fail('Legacy replay dispatched a check'))
        cases = {}
        outcomes = (
            ('timed-out-envelope', {'timed_out': False}, False, True),
            ('timeout-envelope', {'connector_timeout': False}, False, True),
            ('stale', {'timed_out': False}, True, False),
            ('missing', None, True, False),
        )
        for label, outcome, reopened, _ in outcomes:
            status, created = self.request('POST', '/cases', token='synthetic-a', key=label,
                                           body={'text': 'Synthetic 004 request', 'category': 'moodle-access'})
            self.assertEqual(status, 201, created)
            cases[label] = created['id']
            self.seed_legacy_remedy(created['id'], outcome, reopened)
        upgrade_workflow_fixture(self.ledger, after=4)

        for label, _, _, delivered in outcomes:
            with self.subTest(history=label):
                self.path = f'/cases/{cases[label]}/workflow'
                current = self.view()
                self.assertEqual(current['status'], 'PENDING_CONFIRMATION')
                self.assertEqual(current['requester_confirmed'], delivered)
                confirm_version = current['version'] - 1
                self.assertEqual(self.command('confirm', 'b', 'legacy-confirm', confirm_version)[0], 404)
                self.assertEqual(self.command('confirm', 'a', 'legacy-confirm', confirm_version),
                                 (200, {'version': current['version'], 'status': 'PENDING_CONFIRMATION'}))
                if delivered:
                    self.assertEqual(current['tasks']['it']['status'], 'completed')
                    self.assertEqual(self.close_resolved('verified-legacy', current['version'])[0], 200)
                    self.assertEqual(self.view()['status'], 'CLOSED_RESOLVED')
                else:
                    self.assertEqual(self.close_resolved('missing-legacy', current['version'])[0], 409)
                    self.assertEqual([(review['reason'], review['department']) for review in current['osc_reviews']],
                                     [('legacy_remedy_evidence_missing', 'it')])
                    self.assertEqual(self.command('retry', 'agent', 'retry-legacy', current['version'])[0], 409)
                    self.assertEqual(self.command('transition', 'supervisor', 'recover-legacy', current['version'],
                                                  target='reopened', reason='Review missing evidence')[0], 200)
                    reopened = self.view()
                    self.assertEqual(reopened['status'], 'REOPENED')
                    self.assertEqual(reopened['osc_reviews'], [])
                    self.assertEqual(reopened['tasks']['finance']['status'], 'assigned')

    def seed_legacy_remedy(self, case_id, connector_outcome, reopened):
        # Populate the 004 schema with commands and responses from the legacy contract.
        self.ledger.query("UPDATE case_ledger.local_workflows SET policy = policy - 'tasks' - 'remedy_department' "
                          "WHERE case_id = :'id'::uuid", id=case_id)
        commands = [('agent', {'action': 'transition', 'target': target})
                    for target in ('triaged', 'assigned', 'in_progress')]
        if connector_outcome is not None:
            for department in ('finance', 'registry', 'it'):
                commands.extend(((department, {'action': 'start', 'department': department}),
                                 (department, {'action': 'complete', 'department': department,
                                               **({'evidence': 'fixture-a'} if department != 'it' else {})})))
        evidence = {'evidence': 'synthetic-access-restored'} if connector_outcome is not None else {}
        commands.extend([
            ('agent', {'action': 'transition', 'target': 'resolved', **evidence}),
            ('agent', {'action': 'transition', 'target': 'pending_confirmation'}),
            ('requester', {'action': 'confirm'}),
        ])
        if reopened:
            commands.extend([
                ('supervisor', {'action': 'transition', 'target': 'reopened', 'reason': 'Remedy reported again'}),
                ('agent', {'action': 'transition', 'target': 'in_progress'}),
                ('agent', {'action': 'transition', 'target': 'resolved', **evidence}),
                ('agent', {'action': 'transition', 'target': 'pending_confirmation'}),
                ('requester', {'action': 'confirm'}),
            ])
        status = 'NEW'
        now = datetime.now(timezone.utc).isoformat()
        for version, (role, command) in enumerate(commands, 1):
            status = command.get('target', status).upper()
            actor = {'agent': 'synthetic-osc-agent', 'supervisor': 'synthetic-osc-supervisor',
                     'requester': 'synthetic-person-a'}.get(role, 'synthetic-department-' + role)
            response = {'version': version + 1, 'status': status}
            request = {**command, 'expected_version': version}
            outcome = {}
            if role == 'registry' and command['action'] == 'complete':
                outcome = ({**request, **connector_outcome} if 'connector_timeout' in connector_outcome
                           else {**connector_outcome, 'completed_at': now})
            appended = self.ledger.query("SELECT case_ledger.append_local_workflow(:'event'::jsonb)", event=json.dumps({
                'id': case_id, 'actor': actor, 'role': role, 'status': status, 'as_of': now,
                'key': 'legacy-confirm' if version == len(commands) else f'legacy-{version}',
                'correlation': '12345678-1234-4321-9876-123456789abc',
                'request': request, 'response': response, 'outcome': outcome,
            }))
            self.assertEqual(json.loads(appended), response)

    def test_sc_06_historical_contract_two_conflict_does_not_backdate_library_ola(self):
        rules = {
            'finance': {'ola_seconds': 60},
            'registry': {'ola_seconds': 60},
            'it': {'ola_seconds': 60, 'prerequisites': ['finance', 'registry'], 'connector': 'evidence'},
            'library': {'ola_seconds': 60, 'prerequisites': ['finance', 'registry'], 'connector': 'check'},
        }
        self.load_contract_two_workflow(rules, [
            ('finance', 'start', {}), ('registry', 'start', {}),
            ('finance', 'complete', {'evidence': 'fixture-a'}),
            ('registry', 'complete', {'evidence': 'fixture-a'}),
            ('connector', 'connector_result', {}),
        ])
        self.assert_unassigned_library()

    def test_sc_06_historical_connector_conflict_keeps_later_join_ola_unstarted(self):
        rules = {
            'finance': {'ola_seconds': 60},
            'registry': {'ola_seconds': 60},
            'security': {'ola_seconds': 60},
            'records': {'ola_seconds': 60},
            'it': {'ola_seconds': 60, 'prerequisites': ['finance', 'registry'], 'connector': 'evidence'},
            'library': {'ola_seconds': 60, 'prerequisites': ['security']},
            'archive': {'ola_seconds': 60, 'prerequisites': ['records']},
        }
        self.load_contract_two_workflow(rules, [
            ('finance', 'start', {}), ('registry', 'start', {}), ('security', 'start', {}),
            ('finance', 'complete', {'evidence': 'fixture-a'}),
            ('registry', 'complete', {'evidence': 'fixture-a'}),
            ('connector', 'connector_result', {}),
            ('security', 'complete', {'evidence': 'fixture-a'}),
        ])
        self.assert_unassigned_library()
        self.assertEqual(self.command('start', 'records', 'start-current-records', 8)[0], 200)
        self.assertEqual(self.command('complete', 'records', 'complete-current-records', 9,
                                      evidence='fixture-a')[0], 200)
        tasks = self.view()['tasks']
        self.assertEqual(tasks['library']['status'], 'assigned')
        self.assertEqual(tasks['library']['assigned_at'], tasks['archive']['assigned_at'])
        self.assertFalse(tasks['library']['breached'])

    def test_sc_06_historical_prerequisite_conflict_keeps_independent_ola_unstarted(self):
        rules = {
            'finance': {'ola_seconds': 60},
            'registry': {'ola_seconds': 60},
            'it': {'ola_seconds': 60, 'prerequisites': ['finance', 'registry'], 'connector': 'evidence'},
            'library': {'ola_seconds': 60, 'prerequisites': ['registry']},
        }
        self.load_contract_two_workflow(rules, [
            ('finance', 'start', {}), ('registry', 'start', {}),
            ('finance', 'complete', {'evidence': 'fixture-a'}),
            ('registry', 'complete', {'evidence': 'fixture-b'}),
        ])
        self.assert_unassigned_library()

    def test_sc_06_contract_two_retains_ola_for_authorised_independent_work(self):
        rules = {
            'finance': {'ola_seconds': 60},
            'registry': {'ola_seconds': 60},
            'it': {'ola_seconds': 60, 'prerequisites': ['finance', 'registry'], 'connector': 'evidence'},
            'library': {'ola_seconds': 60, 'prerequisites': ['registry']},
        }
        origin = self.load_contract_two_workflow(rules, [
            ('finance', 'start', {}), ('registry', 'start', {}),
            ('finance', 'complete', {'evidence': 'fixture-a'}),
            ('registry', 'complete', {'evidence': 'fixture-b'}),
            ('library', 'start', {}),
        ])
        library = self.view()['tasks']['library']
        self.assertEqual(library['status'], 'in_progress')
        self.assertEqual(datetime.fromisoformat(library['assigned_at']), origin + timedelta(seconds=4))

    def test_sc_07_contract_two_rejection_of_blocked_task_keeps_ola_unstarted(self):
        self.load_contract_two_workflow(self.conflicting_join_rules(), [
            ('finance', 'start', {}), ('registry', 'start', {}),
            ('finance', 'complete', {'evidence': 'fixture-a'}),
            ('registry', 'complete', {'evidence': 'fixture-b'}),
            ('library', 'reject', {'reason': 'Synthetic ownership refusal', 'offset': 120}),
        ])
        view = self.view()
        self.assertEqual(view['version'], 6)
        self.assertEqual(view['owner'], 'synthetic-osc-queue')
        self.assert_task_without_ola(view['tasks']['library'], 'rejected')
        self.assertEqual([r['reason'] for r in view['osc_reviews']].count('ownership_rejected'), 1)

    def test_sc_06_contract_two_osc_response_restores_only_its_cycle_assignment(self):
        facts = [
            ('finance', 'start', {}), ('registry', 'start', {}),
            ('finance', 'complete', {'evidence': 'fixture-a'}),
            ('registry', 'complete', {'evidence': 'fixture-b'}),
        ]

        def triage_response(origin, version):
            return {'version': version, 'status': 'TRIAGED', 'tasks': {'library': {
                'status': 'assigned', 'assigned_at': (origin + timedelta(seconds=4)).isoformat(),
                'deadline': (origin + timedelta(seconds=64)).isoformat(),
            }}}

        def other_cycle_response(origin, version):
            library = {
                'status': 'assigned', 'assigned_at': (origin + timedelta(seconds=11)).isoformat(),
                'deadline': (origin + timedelta(seconds=71)).isoformat(),
            }
            return {'version': version, 'status': 'IN_PROGRESS', 'tasks': {'library': library}}

        origin = self.load_contract_two_workflow(self.conflicting_join_rules(), [
            *facts,
            ('agent', 'transition', {'target': 'triaged', 'response': triage_response}),
            ('supervisor', 'transition', {'target': 'closed_unresolved', 'reason': 'Synthetic closure'}),
            ('supervisor', 'transition', {'target': 'reopened', 'reason': 'Synthetic reopening'}),
            *facts[:-1],
            ('registry', 'complete', {'evidence': 'fixture-b', 'response': other_cycle_response}),
            ('agent', 'transition', {'target': 'in_progress',
                                     'response': lambda at, version: other_cycle_response(at, version - 1)}),
        ])
        view = self.view()
        historic, = view['previous_task_cycles']
        library = historic['tasks']['library']
        self.assertEqual(library['status'], 'cancelled')
        self.assertIsNotNone(library['assigned_at'])
        self.assertEqual(datetime.fromisoformat(library['assigned_at']), origin + timedelta(seconds=4))
        self.assertEqual(datetime.fromisoformat(library['deadline']), origin + timedelta(seconds=64))
        self.assert_task_without_ola(historic['tasks']['it'], 'cancelled')
        self.assert_task_without_ola(view['tasks']['library'], 'blocked')
        self.assert_task_without_ola(view['tasks']['it'], 'blocked')
        self.assertEqual(view['tasks']['it']['block']['reason'], 'conflicting_evidence')

    @staticmethod
    def conflicting_join_rules():
        return {
            'finance': {'ola_seconds': 60},
            'registry': {'ola_seconds': 60},
            'it': {'ola_seconds': 60, 'prerequisites': ['finance', 'registry'], 'connector': 'evidence'},
            'library': {'ola_seconds': 60, 'prerequisites': ['registry']},
        }

    def assert_task_without_ola(self, task, status):
        self.assertEqual((task['status'], task['assigned_at'], task['deadline'],
                          task['elapsed_seconds'], task['breached']),
                         (status, None, None, None, False))

    def load_contract_two_workflow(self, rules, actions):
        self.ledger.query(Path('db/migrations/006_local_connector_observations.sql').read_text(encoding='utf-8'))
        self.start(workflow_policy=SlaPolicy(), task_rules=rules,
                   access_check=lambda: self.fail('Historical replay dispatched a check'))
        case_id = self.submit()['id']
        origin = datetime.now(timezone.utc) - timedelta(hours=1)
        self.ledger.query("UPDATE case_ledger.local_workflows SET accepted_at = :'at'::timestamptz",
                          at=origin.isoformat())
        status = 'NEW'
        for version, (role, action, fields) in enumerate(actions, 1):
            extra = dict(fields)
            at = (origin + timedelta(seconds=extra.pop('offset', version))).isoformat()
            response = extra.pop('response', None)
            command = {'action': action, 'expected_version': version, **extra}
            outcome = {'contract': 2}
            actor = f'synthetic-department-{role}'
            if role == 'connector':
                actor = 'synthetic-access-connector'
                outcome.update(timed_out=False, unavailable=False, completed_at=at, fact='fixture-b')
            elif role in ('agent', 'supervisor'):
                actor = 'synthetic-osc-' + role
                status = command['target'].upper()
            else:
                command['department'] = role
            stored = response(origin, version + 1) if response else {}
            appended = self.ledger.query("SELECT case_ledger.append_local_workflow(:'event'::jsonb)", event=json.dumps({
                'id': case_id, 'actor': actor, 'role': role, 'status': status, 'as_of': at,
                'key': f'contract-two-{version}', 'correlation': '12345678-1234-4321-9876-123456789abc',
                'request': command, 'outcome': outcome, 'response': stored,
            }))
            self.assertEqual(json.loads(appended), stored)
        upgrade_workflow_fixture(self.ledger, after=6)
        return origin

    def assert_unassigned_library(self):
        library = self.view()['tasks']['library']
        self.assertEqual(library['status'], 'blocked')
        self.assertIsNone(library['assigned_at'])
        self.assertIsNone(library['deadline'])
        self.assertIsNone(library['elapsed_seconds'])
        self.assertFalse(library['breached'])

    def test_sc_09_dispute_blocks_closure_then_scoped_delegate_verifies_fresh_remedy(self):
        self.start(workflow_policy=SlaPolicy())
        created = self.submit()
        self.complete_prerequisites()
        self.deliver_remedy()
        version = self.view()['version']
        self.assertEqual(self.command('dispute', 'b', 'foreign-dispute', version, reason='Still broken')[0], 404)
        self.assertEqual(self.command('confirm', 'delegate', 'without-grant', version)[0], 404)
        dispute = self.command('dispute', 'a', 'dispute', version, reason='Still broken')
        self.assertEqual(dispute[0], 200)
        self.assertEqual(self.command('dispute', 'a', 'dispute', version, reason='Still broken'), dispute)
        self.assertEqual(self.close_resolved('disputed-close', version + 1)[0], 409)
        self.assertEqual(self.command('transition', 'supervisor', 'reopen-disputed', version + 1,
                                      target='reopened', reason='Disputed remedy')[0], 200)
        self.assertEqual(self.command('transition', 'agent', 'resume-disputed', version + 2,
                                      target='in_progress')[0], 200)
        self.complete_prerequisites(version=version + 3)
        self.deliver_remedy()
        version = self.view()['version']
        self.ledger.query("""
            INSERT INTO case_ledger.remedy_delegations (case_id, actor_ref, expires_at)
            VALUES (:'id'::uuid, 'synthetic-staff-delegate', now() - interval '1 hour')
        """, id=created['id'])
        self.assertEqual(self.command('confirm', 'delegate', 'expired-grant', version)[0], 404)
        self.ledger.query("UPDATE case_ledger.remedy_delegations SET expires_at = now() + interval '1 hour'")
        status, _ = self.command('confirm', 'delegate', 'valid-grant', version)
        self.assertEqual(status, 200)
        self.ledger.query("UPDATE case_ledger.remedy_delegations SET revoked_at = now()")
        self.assertEqual(self.command('confirm', 'delegate', 'valid-grant', version)[0], 404)
        self.assertEqual(self.close_resolved('verified-by-delegate', version + 1)[0], 200)
        self.assertEqual(self.ledger.query("""
            SELECT actor_ref FROM case_ledger.audit
            WHERE case_id = :'id'::uuid AND reason = 'confirm' AND acting_role = 'delegate'
        """, id=created['id']), 'synthetic-staff-delegate')

    def test_sc_08_conflict_after_closure_routes_once_and_preserves_closure(self):
        self.start(workflow_policy=SlaPolicy(True, True))
        self.submit()
        self.complete_prerequisites()
        self.deliver_remedy()
        version = self.view()['version']
        self.assertEqual(self.command('confirm', 'a', 'confirm', version)[0], 200)
        status, closed = self.close_resolved('close', version + 1)
        self.assertEqual(status, 200)
        version = closed['version']
        self.assertEqual(self.command('conflict', 'b', 'unscoped', version)[0], 404)
        self.assertEqual(self.command('conflict', 'finance', 'unscoped', version)[0], 404)
        conflict = self.command('conflict', 'agent', 'closed-conflict', version)
        self.assertEqual(conflict[0], 200)
        self.assertEqual(self.command('conflict', 'agent', 'closed-conflict', version), conflict)
        self.assertEqual(self.command('conflict', 'supervisor', 'duplicate', version + 1)[0], 409)
        current = self.view()
        self.assertEqual(current['status'], closed['status'])
        self.assertEqual(current['sla'], closed['sla'])
        self.assertEqual(current['tasks'], closed['tasks'])
        self.assertEqual([review['reason'] for review in current['osc_reviews']], ['conflicting_evidence'])
        self.assertEqual(self.close_resolved('close', version - 1), (200, closed))

    def test_sc_11_dispatch_does_not_read_history_after_commit(self):
        from app import case_api

        calls = []
        self.start(workflow_policy=SlaPolicy(), access_check=lambda: calls.append('checked'))
        self.submit()
        self.assertEqual(self.command('start', 'finance', 'start-finance', 1)[0], 200)
        self.assertEqual(self.command('start', 'registry', 'start-registry', 2)[0], 200)
        self.assertEqual(self.command('complete', 'finance', 'finance', 3, evidence='fixture-a')[0], 200)
        postgres = case_api.postgres_fixture
        committed = Event()

        def reject_post_commit_history(database, sql, data):
            if sql == case_api.READ_WORKFLOW and 'key' not in data and committed.is_set():
                raise case_api.ApiError(503)
            result = postgres(database, sql, data)
            if data.get('key') == 'registry' and 'append_local_workflow' in sql:
                committed.set()
            return result

        with patch.object(case_api, 'postgres_fixture', side_effect=reject_post_commit_history):
            first = self.command('complete', 'registry', 'registry', 4, evidence='fixture-a')
            duplicate = self.command('complete', 'registry', 'registry', 4, evidence='fixture-a')
        self.assertTrue(committed.is_set())
        self.assertEqual(first, duplicate)
        self.assertEqual(first[0], 200, first)
        rows = self.replay_rows()
        self.assertEqual(first[1], rows[-2]['response'])
        self.assertEqual([row['idempotency_key'] for row in rows[-2:]], ['registry', 'access-check-5'])
        self.assertEqual(calls, ['checked'])
        self.assertEqual(self.ledger.counts(), [1, 6, 6])

    def test_sc_11_append_without_inserted_metadata_cannot_dispatch(self):
        from app import case_api

        self.start(workflow_policy=SlaPolicy(),
                   access_check=lambda: self.fail('Missing metadata cannot authorise a dispatch'))
        self.submit()
        self.assertEqual(self.command('start', 'finance', 'start-finance', 1)[0], 200)
        self.assertEqual(self.command('start', 'registry', 'start-registry', 2)[0], 200)
        self.assertEqual(self.command('complete', 'finance', 'finance', 3, evidence='fixture-a')[0], 200)
        postgres = case_api.postgres_fixture

        def invalid_inserted(database, sql, data):
            result = postgres(database, sql, data)
            if sql == case_api.APPEND_WORKFLOW and data['key'] == 'registry':
                self.assertIs(result['inserted'], True)
                return {'response': result['response']}
            if sql == case_api.APPEND_WORKFLOW and data['key'] == 'retry-invalid-inserted':
                self.assertIs(result['inserted'], True)
                return {**result, 'inserted': 'false'}
            return result

        with patch.object(case_api, 'postgres_fixture', side_effect=invalid_inserted):
            self.assertEqual(self.command('complete', 'registry', 'registry', 4, evidence='fixture-a'),
                             (503, {'error': 503}))
            self.assertEqual(self.command('retry', 'agent', 'retry-invalid-inserted', 5),
                             (503, {'error': 503}))
        rows = self.replay_rows()
        self.assertEqual([row['idempotency_key'] for row in rows[-2:]],
                         ['registry', 'retry-invalid-inserted'])
        self.assertEqual(self.command('complete', 'registry', 'registry', 4, evidence='fixture-a'),
                         (200, rows[-2]['response']))
        self.assertEqual(self.command('retry', 'agent', 'retry-invalid-inserted', 5),
                         (200, rows[-1]['response']))
        self.assert_task_without_ola(self.view()['tasks']['it'], 'blocked')
        self.assertEqual(self.ledger.counts(), [1, 6, 6])

    def test_sc_11_concurrent_replay_keeps_one_probe_and_one_committed_result(self):
        entered, repeated, release = Event(), Event(), Event()

        def access_check():
            if entered.is_set():
                repeated.set()
            entered.set()
            release.wait(4)

        self.start(workflow_policy=SlaPolicy(), access_check=access_check)
        self.submit()
        self.assertEqual(self.command('start', 'finance', 'start-finance', 1)[0], 200)
        self.assertEqual(self.command('start', 'registry', 'start-registry', 2)[0], 200)
        self.assertEqual(self.command('complete', 'finance', 'finance', 3, evidence='fixture-a')[0], 200)
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(self.command, 'complete', 'registry', 'registry', 4, evidence='fixture-a')]
            try:
                self.assertTrue(entered.wait(3))
                pending = self.view()
                self.assertEqual(pending['tasks']['registry']['status'], 'completed')
                self.assertEqual(pending['tasks']['it']['status'], 'blocked')
                self.assertEqual(pending['tasks']['it']['block']['reason'], 'connector_pending')
                futures.append(pool.submit(self.command, 'complete', 'registry', 'registry', 4, evidence='fixture-a'))
                duplicated = repeated.wait(1)
            finally:
                release.set()
            responses = [future.result() for future in futures]
        self.assertFalse(duplicated)
        self.assertEqual(responses[0], responses[1])
        self.assertEqual(responses[0][0], 200)
        self.assertEqual(self.view()['version'], 6)
        self.assertEqual(self.ledger.counts(), [1, 6, 6])

    def test_sc_11_late_compatible_result_keeps_requester_correction(self):
        corrected, current = self.finish_check_after_requester_change('PATCH', text='Corrected synthetic text')
        self.assertEqual(current['status'], 'NEW')
        self.assertEqual(current['tasks']['it']['status'], 'assigned')
        self.assertEqual(current['osc_reviews'], [])
        status, detail = self.request('GET', self.case_path, token='synthetic-a')
        self.assertEqual(status, 200, detail)
        self.assertEqual(detail['text'], 'Corrected synthetic text')
        self.assertEqual(current['version'], corrected['version'] + 1)

    def test_sc_11_late_incompatible_result_keeps_withdrawal_and_raises_scoped_review(self):
        withdrawn, current = self.finish_check_after_requester_change('DELETE', reason='Synthetic withdrawal')
        self.assertEqual(current['status'], 'WITHDRAWN')
        self.assertEqual(current['tasks']['it']['status'], 'cancelled')
        self.assertIsNone(current['tasks']['it']['assigned_at'])
        self.assertEqual([(r['reason'], r['department']) for r in current['osc_reviews']],
                         [('connector_result_incompatible', 'it')])
        self.assertEqual(current['version'], withdrawn['version'] + 1)
        forged = self.ledger.run_sql("""
            SET ROLE helpconnect_case_api;
            SELECT case_ledger.append_local_workflow(:'event'::jsonb)
        """, event=json.dumps({
            'id': current['id'], 'role': 'connector', 'actor': 'synthetic-access-connector',
            'key': 'obsolete-connector-contract', 'status': 'WITHDRAWN', 'as_of': current['accepted_at'],
            'correlation': '12345678-1234-4321-9876-123456789abc',
            'request': {'action': 'connector_result', 'expected_version': current['version'], 'cycle': 0},
            'outcome': {'contract': 3, 'timed_out': False, 'unavailable': False, 'fact': 'fixture-a',
                        'completed_at': current['accepted_at']}, 'response': {},
        }))
        self.assertNotEqual(forged.returncode, 0)
        self.assertIn('HC006', forged.stderr)
        self.assertEqual(self.view(), current)

    def test_sc_11_three_overlapping_corrections_keep_one_compatible_observation(self):
        from app.case_api import postgres_fixture

        probes = []
        corrections = []

        def overlap(database, sql, data):
            if 'append_local_workflow' in sql and data['role'] == 'connector':
                for index in range(len(corrections), 3):
                    text = f'Synthetic correction {index + 1}'
                    status, result = self.request(
                        'PATCH', self.case_path, token='synthetic-a', key=f'overlap-{index}',
                        body={'expected_version': 5 + index, 'text': text},
                    )
                    self.assertEqual(status, 200, result)
                    corrections.append((result['version'], text))
                    # Put one correction between each read and append on the old API.
                    if 'expected_version' in data['request']:
                        break
            return postgres_fixture(database, sql, data)

        def access_check():
            probes.append('checked')
            return 'fixture-a'

        self.start(workflow_policy=SlaPolicy(), access_check=access_check)
        self.submit()
        self.assertEqual(self.command('start', 'finance', 'start-finance', 1)[0], 200)
        self.assertEqual(self.command('start', 'registry', 'start-registry', 2)[0], 200)
        self.assertEqual(self.command('complete', 'finance', 'finance', 3, evidence='fixture-a')[0], 200)
        with patch('app.case_api.postgres_fixture', side_effect=overlap):
            completed = self.command('complete', 'registry', 'registry', 4, evidence='fixture-a')
        self.assertEqual([version for version, _ in corrections], [6, 7, 8])
        self.assertEqual(completed[0], 200, completed)
        self.assertEqual(self.command('complete', 'registry', 'registry', 4, evidence='fixture-a'), completed)
        self.assertEqual(probes, ['checked'])
        status, detail = self.request('GET', self.case_path, token='synthetic-a')
        self.assertEqual(status, 200, detail)
        self.assertEqual(detail['text'], corrections[-1][1])
        current = self.view()
        self.assertEqual(current['version'], 9)
        self.assertEqual(current['tasks']['it']['status'], 'assigned')
        self.assertEqual(self.ledger.query("""
            SELECT string_agg(outcome->>'fact', ',') FROM case_ledger.local_workflow_actions
            WHERE request->>'action' = 'connector_result'
        """), 'fixture-a')

    def test_sc_11_postgres_validates_and_deduplicates_the_observation(self):
        from app.case_api import postgres_fixture

        def append(database, sql, data):
            if 'append_local_workflow' not in sql or data['role'] != 'connector':
                return postgres_fixture(database, sql, data)
            outcome, command = data['outcome'], data['request']
            invalid = [
                {'outcome': {key: value for key, value in outcome.items() if key != 'fact'}},
                {'outcome': {**outcome, 'timed_out': None}},
                {'outcome': {**outcome, 'completed_at': '2026-02-30T00:00:00+00:00'}},
                {'request': {**command, 'targets': {}}},
                {'request': {**command, 'targets': {'it': {'finance': 'fixture-a'}}}},
                {'request': {**command, 'cycle': 1}},
                {'request': {**command, 'origin_version': 4}, 'key': 'access-check-4'},
            ]
            for overrides in invalid:
                with self.subTest(overrides=overrides):
                    result = self.ledger.run_sql("""
                        SET ROLE helpconnect_case_api;
                        SELECT case_ledger.append_local_workflow(:'event'::jsonb)
                    """, event=json.dumps({**data, **overrides}))
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn('HC006', result.stderr)
            result = postgres_fixture(database, sql, data)
            self.assertEqual(postgres_fixture(database, sql, data), result)
            return result

        self.start(workflow_policy=SlaPolicy(), access_check=lambda: 'fixture-a')
        self.submit()
        with patch('app.case_api.postgres_fixture', side_effect=append):
            self.complete_prerequisites()
        self.assertEqual(self.view()['version'], 6)
        self.assertEqual(self.ledger.counts(), [1, 6, 6])

    def hold_connector_observation(self, **options):
        from app.case_api import postgres_fixture

        pending_append = []

        def hold_observation(database, sql, data):
            if 'append_local_workflow' not in sql or data['role'] != 'connector':
                return postgres_fixture(database, sql, data)
            pending_append.append((database, sql, data))
            return {}

        self.start(workflow_policy=SlaPolicy(), access_check=lambda: 'fixture-a', **options)
        self.submit()
        with patch('app.case_api.postgres_fixture', side_effect=hold_observation):
            self.complete_prerequisites()
        observation, = pending_append
        return observation

    def test_sc_09_future_connector_outcome_leaves_clocks_intact_and_valid_outcome_applies(self):
        from app.case_api import postgres_fixture

        database, sql, data = self.hold_connector_observation()
        before = self.view()
        counts = self.ledger.counts()
        future = {**data, 'outcome': {**data['outcome'], 'completed_at': '9999-12-31T23:59:59Z'}}
        invalid = self.ledger.run_sql("""
            SET ROLE helpconnect_case_api;
            SELECT case_ledger.append_local_workflow(:'event'::jsonb)
        """, event=json.dumps(future))
        self.assertNotEqual(invalid.returncode, 0, 'The database accepted a future outcome')
        self.assertIn('HC006', invalid.stderr)
        pending = self.view()
        self.assertEqual(pending['version'], before['version'])
        self.assertEqual(pending['tasks']['it'], before['tasks']['it'])
        self.assertEqual(self.ledger.counts(), counts)
        self.assertLess(pending['sla']['gross_seconds'], before['sla']['gross_seconds'] + 60)
        self.assertLess(pending['sla']['active_seconds'], before['sla']['active_seconds'] + 60)
        postgres_fixture(database, sql, data)
        assigned = self.view()
        self.assertEqual(assigned['version'], 6)
        self.assertEqual(self.ledger.counts(), [1, 6, 6])
        self.assertEqual(assigned['tasks']['it']['status'], 'assigned')
        self.assertIsNotNone(assigned['tasks']['it']['assigned_at'])
        self.assertFalse(assigned['tasks']['it']['breached'])

    def test_sc_09_preexisting_future_connector_outcome_does_not_affect_replay_or_retry(self):
        from app.case_api import postgres_fixture

        database, sql, data = self.hold_connector_observation()
        before = self.view()
        # Seed an outcome through the earlier append contract, then upgrade.
        self.ledger.query(Path('db/migrations/006_local_connector_observations.sql').read_text(encoding='utf-8'))
        self.assertEqual(postgres_fixture(database, sql, {
            **data, 'request': {**data['request'], 'expected_version': before['version']},
            'status': before['status'], 'as_of': datetime.now(timezone.utc).isoformat(), 'response': {},
            'outcome': {**data['outcome'], 'completed_at': '9999-12-31T23:59:59Z'},
        }), {})
        upgrade_workflow_fixture(self.ledger, after=6)
        pending = self.view()
        self.assertEqual(pending['version'], 6)
        self.assertEqual(pending['tasks']['it']['status'], 'blocked')
        self.assertIsNone(pending['tasks']['it']['assigned_at'])
        self.assertIsNone(pending['tasks']['it']['elapsed_seconds'])
        self.assertLess(pending['sla']['gross_seconds'], before['sla']['gross_seconds'] + 60)
        self.assertLess(pending['sla']['active_seconds'], before['sla']['active_seconds'] + 60)
        self.assertEqual(self.command('retry', 'agent', 'retry-invalid-observation', 6)[0], 200)
        self.assertEqual(self.view()['tasks']['it']['status'], 'assigned')

    def seed_future_outcome_and_start(self, department, *, observation_key=None, **options):
        from app.case_api import postgres_fixture

        database, sql, data = self.hold_connector_observation(**options)
        before = self.view()
        self.ledger.query(Path('db/migrations/006_local_connector_observations.sql').read_text(encoding='utf-8'))
        future = {
            **data, 'key': observation_key or data['key'],
            'request': {**data['request'], 'expected_version': before['version']},
            'status': before['status'], 'as_of': datetime.now(timezone.utc).isoformat(), 'response': {},
            'outcome': {**data['outcome'], 'completed_at': '9999-12-31T23:59:59Z'},
        }
        self.assertEqual(postgres_fixture(database, sql, future), {})
        historical_start = {'action': 'start', 'department': department, 'expected_version': before['version'] + 1}
        stored = {'version': 7, 'task': {'status': 'in_progress'}}
        self.assertEqual(postgres_fixture(database, sql, {
            **future, 'actor': f'synthetic-department-{department}', 'role': department, 'key': 'historical-start',
            'request': historical_start, 'outcome': {'contract': 4},
            'as_of': datetime.now(timezone.utc).isoformat(),
            'response': stored,
        }), stored)
        upgrade_workflow_fixture(self.ledger, after=6)

    def test_sc_11_discarded_future_outcome_does_not_mask_unrelated_start(self):
        rules = {
            **self.conflicting_join_rules(),
            'facilities': {'ola_seconds': 60},
            'library': {'ola_seconds': 60, 'prerequisites': ['facilities']},
        }
        self.seed_future_outcome_and_start('library', task_rules=rules)
        self.assertEqual(self.request('GET', self.path, token='synthetic-agent'), (400, {'error': 400}))
        self.assertEqual(self.ledger.counts(), [1, 7, 7])

    def replay_rows(self):
        return json.loads(self.ledger.query("""
            SELECT jsonb_agg(to_jsonb(a) ORDER BY version)
            FROM case_ledger.local_workflow_actions a
        """))

    def assert_recovered_completion(self, rows, completion_key):
        from app.case_api import APPEND_WORKFLOW, postgres_fixture

        recovered = self.view()
        self.assertEqual(recovered['version'], 8)
        self.assert_task_without_ola(recovered['tasks']['it'], 'blocked')
        self.assertLess(recovered['sla']['gross_seconds'], 60)
        review, = recovered['osc_reviews']
        self.assertEqual((review['department'], review['cycle'], review['verification']), ('it', 0, 'verified'))
        self.assertEqual(review['actions'], [
            {'action': 'start', 'version': 7}, {'action': 'complete', 'version': 8},
        ])
        self.assertEqual(review['recorded_terminal_tasks']['it']['status'], 'completed')
        if 'elapsed_seconds' in rows[-1]['response']['task']:
            self.assertEqual(review['recorded_terminal_tasks']['it'], rows[-1]['response']['task'])
        else:
            for field in ('assigned_at', 'terminal_at', 'deadline', 'elapsed_seconds'):
                self.assertIsNone(review['recorded_terminal_tasks']['it'][field])
        self.assertEqual(self.command('complete', 'it', completion_key, 7), (200, rows[-1]['response']))
        self.assertEqual(self.command('retry', 'agent', 'retry-completed', 8)[0], 409)
        self.assertEqual(self.ledger.counts(), [1, 8, 8])
        self.assertEqual(self.replay_rows(), rows)
        retry = self.command('retry', 'supervisor', 'approved-retry', 8, reason='OSC verified repeat work')
        self.assertEqual(retry[0], 200, retry)
        self.assertEqual(self.command('retry', 'supervisor', 'approved-retry', 8,
                                      reason='OSC verified repeat work'), retry)
        self.assertEqual(self.ledger.counts(), [1, 10, 10])
        self.assertEqual(self.replay_rows()[:len(rows)], rows)
        updated = self.view()
        new_retry, observation = self.replay_rows()[-2:]
        self.assertEqual((new_retry['idempotency_key'], observation['idempotency_key']),
                         ('approved-retry', 'access-check-9'))
        self.assertEqual(postgres_fixture(self.ledger.database, APPEND_WORKFLOW, {
            'id': updated['id'], 'actor': observation['actor_ref'], 'role': 'connector',
            'key': observation['idempotency_key'], 'request': observation['request'],
            'outcome': observation['outcome'], 'correlation': 'c0c0f33f-f73f-45fd-840c-09b37bf5f501',
        }), observation['response'])
        self.assertEqual(self.ledger.counts(), [1, 10, 10])
        self.assertEqual(updated['tasks']['it']['status'], 'assigned')
        self.assertEqual(datetime.fromisoformat(updated['tasks']['it']['assigned_at']),
                         datetime.fromisoformat(observation['occurred_at']))
        self.assertEqual(updated['osc_reviews'][0]['retry_decisions'], {'it': 9})
        self.assertEqual(json.loads(self.ledger.query("""
            SELECT jsonb_agg(jsonb_build_array(a.acting_role, a.reason, (o.payload->>'version')::int)
                             ORDER BY a.previous_version)
            FROM case_ledger.audit a JOIN case_ledger.outbox o
                ON o.subject_ref = a.case_id AND o.occurred_at = a.occurred_at
                AND o.correlation_id = a.correlation_id
            WHERE a.previous_version IN (8, 9)
        """)), [
            ['supervisor', 'OSC verified repeat work', 9], ['connector', 'connector_result', 10],
        ])

    def test_sc_11_replay_groups_later_dispatch_completion(self):
        from app.case_api import APPEND_WORKFLOW, postgres_fixture

        self.seed_future_outcome_and_start('it')
        postgres_fixture(self.ledger.database, APPEND_WORKFLOW, {
            'id': self.view()['id'], 'actor': 'synthetic-department-it', 'role': 'it',
            'key': 'later-complete', 'request': {'action': 'complete', 'department': 'it', 'expected_version': 7},
            'outcome': {'contract': 4}, 'response': {'version': 8, 'task': {'status': 'completed'}},
            'status': 'NEW', 'as_of': datetime.now(timezone.utc).isoformat(),
            'correlation': 'c0c0f33f-f73f-45fd-840c-09b37bf5f501',
        })
        self.assert_recovered_completion(self.replay_rows(), 'later-complete')

    def test_sc_11_replay_refers_uncorroborated_dispatch_without_repeating_work(self):
        self.seed_future_outcome_and_start('it', observation_key='access-check-4')
        original = self.replay_rows()
        pending = self.view()
        self.assert_task_without_ola(pending['tasks']['it'], 'blocked')
        review, = pending['osc_reviews']
        self.assertEqual(review['verification'], 'unverified')
        self.assertEqual(review['actions'], [{'action': 'start', 'version': 7}])
        self.assertEqual(self.command('retry', 'agent', 'ordinary-retry', 7)[0], 409)
        self.assertEqual(self.command('retry', 'agent', 'forged-decision', 7, reason='Forged approval')[0], 404)
        self.assertEqual(self.ledger.counts(), [1, 7, 7])
        self.assertEqual(self.replay_rows(), original)

    def test_sc_11_discarded_future_outcome_preserves_dependent_start_for_osc(self):
        from app.case_api import postgres_fixture

        self.seed_future_outcome_and_start('it')

        def history():
            return json.loads(self.ledger.query("""
                SELECT jsonb_agg(to_jsonb(a) ORDER BY version)
                FROM case_ledger.local_workflow_actions a WHERE version IN (6, 7)
            """))

        rows = history()
        self.assertEqual([row['request']['action'] for row in rows], ['connector_result', 'start'])
        pending = self.view()
        self.assertEqual(pending['version'], 7)
        self.assert_task_without_ola(pending['tasks']['it'], 'blocked')
        self.assertEqual([(r['department'], r['cycle'], r['action'], r['version'])
                          for r in pending['osc_reviews']
                          if r['reason'] == 'historical_task_action_requires_review'],
                         [('it', 0, 'start', 7)])
        self.assertEqual(self.request('GET', self.path, token='synthetic-a')[0], 404)
        self.assertEqual(self.command('start', 'it', 'new-it-start', 7)[0], 409)
        self.assertEqual(self.ledger.counts(), [1, 7, 7])
        self.assertEqual(history(), rows)
        results = []

        def capture_retry(db, statement, payload):
            result = postgres_fixture(db, statement, payload)
            if 'append_local_workflow' in statement and payload['role'] == 'connector':
                results.append((db, statement, payload, result))
            return result

        with patch('app.case_api.postgres_fixture', side_effect=capture_retry):
            retry = self.command('retry', 'agent', 'recover-it', 7)
            self.assertEqual(retry[0], 200)
            self.assertEqual(self.command('retry', 'agent', 'recover-it', 7), retry)
        (db, statement, payload, result), = results
        assigned = self.view()
        self.assertEqual(assigned['version'], 9)
        self.assertEqual(assigned['tasks']['it']['status'], 'assigned')
        assignment = datetime.fromisoformat(self.ledger.query("""
            SELECT occurred_at FROM case_ledger.local_workflow_actions WHERE version = 9
        """))
        self.assertEqual(datetime.fromisoformat(assigned['tasks']['it']['assigned_at']), assignment)
        self.assertEqual(datetime.fromisoformat(assigned['tasks']['it']['deadline']),
                         assignment + timedelta(hours=2))
        self.assertEqual(assigned['osc_reviews'], pending['osc_reviews'])
        self.assertEqual(self.ledger.counts(), [1, 9, 9])
        self.assertEqual(postgres_fixture(db, statement, payload), result)
        self.assertEqual(self.ledger.counts(), [1, 9, 9])
        self.assertEqual(self.view()['version'], 9)
        self.assertEqual(history(), rows)

    def test_sc_11_late_contradictory_fact_keeps_correction_and_routes_to_osc(self):
        corrected, current = self.finish_check_after_requester_change(
            'PATCH', text='Corrected synthetic text', connector_fact='fixture-b',
            task_rules={
                'finance': {'ola_seconds': 100},
                'registry': {'ola_seconds': 200},
                'library': {'ola_seconds': 300, 'prerequisites': ['registry']},
                'it': {'ola_seconds': 400, 'prerequisites': ['finance', 'registry'], 'connector': 'evidence'},
            },
        )
        self.assertEqual(current['version'], corrected['version'] + 1)
        self.assertEqual(current['tasks']['library']['status'], 'assigned')
        self.assertEqual(current['tasks']['it']['block']['reason'], 'conflicting_evidence')
        self.assertEqual([(r['reason'], r['department']) for r in current['osc_reviews']],
                         [('conflicting_evidence', 'it')])
        status, detail = self.request('GET', self.case_path, token='synthetic-a')
        self.assertEqual(status, 200, detail)
        self.assertEqual(detail['text'], 'Corrected synthetic text')

    def finish_check_after_requester_change(self, method, *, connector_fact='fixture-a', task_rules=None, **fields):
        entered, release = Event(), Event()
        probes = []

        def access_check():
            probes.append('checked')
            entered.set()
            if not release.wait(8):
                raise TimeoutError
            return connector_fact

        self.start(workflow_policy=SlaPolicy(), access_check=access_check, task_rules=task_rules)
        self.submit()
        self.assertEqual(self.command('start', 'finance', 'start-finance', 1)[0], 200)
        self.assertEqual(self.command('start', 'registry', 'start-registry', 2)[0], 200)
        self.assertEqual(self.command('complete', 'finance', 'finance', 3, evidence='fixture-a')[0], 200)
        with ThreadPoolExecutor(max_workers=1) as pool:
            completion = pool.submit(self.command, 'complete', 'registry', 'registry', 4, evidence='fixture-a')
            try:
                self.assertTrue(entered.wait(5))
                status, changed = self.request(method, self.case_path, token='synthetic-a', key='requester-change',
                                               body={'expected_version': 5, **fields})
                self.assertEqual(status, 200, changed)
            finally:
                release.set()
            committed = completion.result()
        self.assertEqual(committed[0], 200, committed)
        self.assertEqual(self.command('complete', 'registry', 'registry', 4, evidence='fixture-a'), committed)
        self.assertEqual(probes, ['checked'])
        current = self.view()
        self.assertEqual(self.ledger.query("""
            SELECT jsonb_agg(outcome->'fact')::text FROM case_ledger.local_workflow_actions
            WHERE request->>'action' = 'connector_result'
        """), json.dumps([connector_fact]))
        self.assertEqual(self.ledger.counts(), [1, 7, 7])
        return changed, current

    def test_ineligible_osc_owner_fails_before_workflow_acknowledgement(self):
        self.ledger.query("""
            UPDATE case_ledger.intake_routes SET osc_owner_ref = 'synthetic-other-queue'
            WHERE data_classification = 'internal';
        """)
        self.start(workflow_policy=SlaPolicy())
        body = {'text': 'Synthetic access request', 'category': 'moodle-access'}
        status, response = self.request('POST', '/cases', token='synthetic-a', key='access-case', body=body)
        self.assertEqual((status, response), (503, {'error': 503, 'reason': 'no_eligible_intake_route'}))
        self.assertEqual(self.ledger.counts(), [0, 0, 0])

    def test_sc_06_fourth_department_and_connector_evidence_are_configured(self):
        outcome = None
        self.start(workflow_policy=SlaPolicy(), access_check=lambda: outcome, task_rules={
            'finance': {'ola_seconds': 100},
            'registry': {'ola_seconds': 200},
            'library': {'ola_seconds': 300, 'prerequisites': ['registry']},
            'it': {'ola_seconds': 400, 'prerequisites': ['finance', 'registry'],
                   'connector': 'evidence'},
        })
        self.submit()
        self.assertEqual(self.view()['tasks']['library']['status'], 'blocked')
        self.complete_prerequisites()
        pending = self.view()
        self.assertEqual(pending['tasks']['library']['status'], 'assigned')
        self.assertEqual(pending['tasks']['library']['threshold_seconds'], 300)
        self.assertEqual(self.command('start', 'unconfigured', 'unknown', pending['version'])[0], 404)
        self.start(workflow_policy=SlaPolicy(), access_check=lambda: outcome)
        self.assertEqual(self.command('start', 'library', 'library-start', pending['version'])[0], 200)
        self.assertEqual(pending['tasks']['it']['status'], 'blocked')
        self.assertIsNone(pending['tasks']['it']['assigned_at'])
        self.assertIn('connector_evidence_missing', [item['reason'] for item in pending['osc_reviews']])
        outcome = 'fixture-a'
        self.assertEqual(self.command('retry', 'agent', 'check-evidence', self.view()['version'])[0], 200)
        self.assertEqual(self.view()['tasks']['it']['status'], 'assigned')

    def test_sc_11_timeout_blocks_only_it_until_scoped_retry(self):
        def access_check():
            if failure:
                raise failure

        failure = TimeoutError
        self.start(workflow_policy=SlaPolicy(), access_check=access_check)
        self.submit()
        self.complete_prerequisites()
        result = self.view()
        self.assertEqual([r['reason'] for r in result['osc_reviews']], ['connector_timeout'])
        self.assertEqual(result['tasks']['finance']['status'], 'completed')
        self.assertEqual(result['tasks']['registry']['status'], 'completed')
        self.assertIsNone(result['tasks']['it']['assigned_at'])
        self.assertEqual(self.request('GET', self.path, token='synthetic-b')[0], 404)
        self.assertEqual(self.request('GET', self.path, token='synthetic-finance')[0], 404)
        self.assertEqual(self.command('retry', 'finance', 'forbidden', 5)[0], 404)
        failure = ConnectionError
        self.assertEqual(self.command('retry', 'agent', 'connection-failure', result['version'])[0], 200)
        unavailable = self.view()
        self.assertEqual([r['reason'] for r in unavailable['osc_reviews']], ['connector_unavailable'])
        self.assertEqual(unavailable['tasks']['registry']['status'], 'completed')
        self.assertIsNone(unavailable['tasks']['it']['assigned_at'])
        failure = None
        self.assertEqual(self.command('retry', 'agent', 'retry', unavailable['version'])[0], 200)
        self.assertEqual(self.view()['tasks']['it']['status'], 'assigned')
        self.assertEqual(self.view()['osc_reviews'], [])

    def test_opt_in_pins_policy_and_leaves_restricted_cases_out_of_workflow(self):
        self.start()
        body = {'text': 'Synthetic access request', 'category': 'moodle-access'}
        self.assertEqual(self.request('POST', '/cases', token='synthetic-a', key='access-case', body=body)[0], 400)
        self.start(workflow_policy=SlaPolicy(True, False), ola_policy=OlaPolicy(100, 200, 300))
        created = self.submit()
        status, restricted = self.request('POST', '/cases', token='synthetic-a', key='grievance',
                                          body={**body, 'category': 'grievance'})
        self.assertEqual(status, 201)
        self.assertEqual(self.request('GET', f"/cases/{restricted['id']}/workflow", token='synthetic-agent')[0], 404)
        self.start(workflow_policy=SlaPolicy(False, True))
        self.assertEqual(self.submit(), created)
        result = self.view()
        self.assertTrue(result['sla']['pause_requester_information'])
        self.assertFalse(result['sla']['pause_third_party'])
        self.assertEqual(result['tasks']['finance']['threshold_seconds'], 100)

    def test_sc_20_ai_off_and_unavailable_produce_same_intake_routing_and_access(self):
        def run(key):
            status, created = self.request('POST', '/cases', token='synthetic-a', key=key, body={
                'text': 'Synthetic access request', 'category': 'moodle-access',
            })
            self.assertEqual(status, 201, created)
            path = '/cases/' + created['id']
            self.path = path + '/workflow'
            intake = self.request('GET', path, token='synthetic-a')
            denied = self.request('GET', path, token='synthetic-b')
            self.complete_prerequisites()
            routed = self.view()
            return (status, intake[0], intake[1]['status'], denied,
                    routed['owner'], {name: task['status'] for name, task in routed['tasks'].items()})

        self.start(workflow_policy=SlaPolicy())
        ai_off = run('ai-off')
        connect = socket.connect
        calls = []
        api_address = ('127.0.0.1', self.server.server_port)
        ai_address = ('127.0.0.1', 0)

        def disconnected_network(sock, address):
            if address != api_address:
                calls.append(address)
                raise TimeoutError('Synthetic outbound adapter outage')
            return connect(sock, address)

        with patch.object(socket, 'connect', disconnected_network):
            with self.assertRaises(TimeoutError):
                HTTPConnection(*ai_address, timeout=1).request('POST', '/suggest')
            self.assertEqual(run('ai-unavailable'), ai_off)
        self.assertEqual(calls, [ai_address])

    def test_failed_outbox_write_is_atomic_and_retryable(self):
        probes = []
        self.start(workflow_policy=SlaPolicy(), access_check=lambda: probes.append('probe'))
        self.submit()
        self.assertEqual(self.command('start', 'finance', 'start-finance', 1)[0], 200)
        self.assertEqual(self.command('start', 'registry', 'start-registry', 2)[0], 200)
        self.assertEqual(self.command('complete', 'finance', 'finance', 3, evidence='fixture-a')[0], 200)
        self.ledger.query("""
            ALTER TABLE case_ledger.outbox ADD CONSTRAINT test_no_workflow
            CHECK (event_type <> 'case.workflow_updated') NOT VALID;
        """)
        self.assertEqual(self.command('complete', 'registry', 'registry', 4, evidence='fixture-a')[0], 503)
        self.assertEqual(probes, [])
        self.assertEqual(self.view()['version'], 4)
        self.assertEqual(self.view()['tasks']['registry']['status'], 'in_progress')
        self.ledger.query('ALTER TABLE case_ledger.outbox DROP CONSTRAINT test_no_workflow')
        self.assertEqual(self.command('complete', 'registry', 'registry', 4, evidence='fixture-a')[0], 200)
        self.assertEqual(probes, ['probe'])
        self.assertEqual(self.view()['version'], 6)

    def test_rollback_removes_empty_workflow_and_refuses_populated_workflow(self):
        rollback = Path('db/rollback/004_local_workflow.sql').read_text(encoding='utf-8')
        self.ledger.query(rollback)
        self.assertEqual(self.ledger.query("SELECT to_regclass('case_ledger.local_workflows') IS NULL"), 't')
        self.ledger.query(Path('db/migrations/004_local_workflow.sql').read_text(encoding='utf-8'))
        self.ledger.query(Path('db/migrations/005_local_workflow_remediation.sql').read_text(encoding='utf-8'))
        self.ledger.query(Path('db/migrations/006_local_connector_observations.sql').read_text(encoding='utf-8'))
        self.ledger.query(Path('db/migrations/007_local_connector_append.sql').read_text(encoding='utf-8'))
        self.ledger.query(Path('db/migrations/008_local_workflow_replay.sql').read_text(encoding='utf-8'))
        self.start(workflow_policy=SlaPolicy())
        self.submit()
        result = self.ledger.run_sql(rollback)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Preserve populated workflow data', result.stderr)
        self.assertEqual(self.view()['version'], 1)
