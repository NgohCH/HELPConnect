"""T-006 synthetic student journey at the loopback HTTP boundary."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import subprocess
from threading import Thread
from time import monotonic, sleep
import unittest
from unittest.mock import patch

import test_case_api

RECEIPT_POLICY = '013_local_intake_receipt_policy'


class IntakeJourneyTest(unittest.TestCase):
    request = test_case_api.CaseApiTest.request
    create_ledger = test_case_api.CaseApiTest.create_ledger

    def create_intake_ledger(self):
        ledger = self.create_ledger()
        self.apply_intake_migrations(ledger)
        return ledger

    def apply_intake_migrations(self, ledger):
        for migration in ('011_local_intake_experience', '012_local_intake_recovery', RECEIPT_POLICY):
            ledger.query(Path(f'db/migrations/{migration}.sql').read_text(encoding='utf-8'))

    def start_intake(self, database='helpconnect_t004', *, port=0):
        from app.case_api import make_server

        with patch.dict('os.environ', HELP_SYNTHETIC_INTAKE='1'):
            server = make_server(database, port=port)
        self.addCleanup(server.server_close)
        thread = Thread(target=server.serve_forever)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        self.server = server

    def test_student_can_load_intake_and_get_only_relevant_questions(self):
        self.start_intake()
        code, catalogue = self.request('GET', '/intake/questions', token='synthetic-a')
        self.assertEqual(code, 200)
        self.assertEqual([question['id'] for question in catalogue['access']['questions']],
                         ['affected_service'])
        self.assertEqual(catalogue['general']['questions'], [])
        self.assertEqual(self.request('GET', '/intake/questions')[0], 401)
        self.assertEqual(self.request('GET', '/intake')[0], 200)

    def test_switch_disables_intake_and_cannot_enable_workflow_replay(self):
        from app.case_api import make_server
        from app.workflow import SlaPolicy

        with patch.dict('os.environ', HELP_SYNTHETIC_INTAKE='0'):
            self.server = test_case_api.CaseApiTest.start_api(self, 'helpconnect_t004')
        self.assertEqual(self.request('GET', '/intake', token='synthetic-a')[0], 404)
        with patch.dict('os.environ', HELP_SYNTHETIC_INTAKE='1'):
            with self.assertRaisesRegex(ValueError, 'workflow replay to be disabled'):
                make_server('helpconnect_t004', port=0, workflow_policy=SlaPolicy())

    def test_student_submits_answers_once_with_ordinary_ledger_guarantees(self):
        ledger = self.create_intake_ledger()
        self.start_intake(ledger.database)
        body = {'text': 'Synthetic Moodle request', 'category': 'access',
                'answers': {'affected_service': 'moodle'}}

        def submit(payload=body):
            return self.request('POST', '/intake/cases', token='synthetic-a', key='intake', body=payload)

        self.assertEqual(submit({**body, 'answers': {}})[0], 400)
        self.assertEqual(submit({**body, 'category': 'general'})[0], 400)
        self.assertEqual(submit({**body, 'requester_ref': 'synthetic-person-b'})[0], 400)
        response = submit()
        self.assertEqual(response[0], 201)
        self.assertEqual(submit(), response)
        self.assertEqual(submit({**body, 'answers': {'affected_service': 'other'}})[0], 409)
        case_path = f"/cases/{response[1]['id']}"
        self.assertEqual(self.request('GET', case_path + '/workflow', token='synthetic-agent')[0], 404)
        self.assertEqual(self.request('GET', case_path, token='synthetic-b')[0], 404)
        self.assertEqual(ledger.counts(), [1, 1, 1])

    def test_sc_17_prioritises_existing_case_for_scoped_osc_review(self):
        ledger = self.create_intake_ledger()
        self.start_intake(ledger.database)
        body = {'text': 'Synthetic Moodle request', 'category': 'access',
                'answers': {'affected_service': 'moodle'}}
        code, created = self.request('POST', '/intake/cases', token='synthetic-a', key='create', body=body)
        self.assertEqual(code, 201)
        case_id = created['id']
        path = f'/intake/cases/{case_id}'
        ledger.query("UPDATE case_ledger.cases SET status = 'WAITING_USER' WHERE id = :'id'::uuid;",
                     id=case_id)
        self.assertEqual(self.request('GET', path, token='synthetic-b')[0], 404)
        code, student = self.request('GET', path, token='synthetic-a')
        self.assertEqual(code, 200)
        self.assertEqual(student['status'], 'WAITING_USER')
        self.assertTrue(student['next_action'])
        self.assertNotIn('summary', student)

        def ask(token, key):
            return self.request('POST', path + '/assistance', token=token, key=key, body={})

        self.assertEqual(ask('synthetic-b', 'other')[0], 404)
        with ThreadPoolExecutor(2) as pool:
            first, second = [pool.submit(ask, 'synthetic-a', key) for key in ('help', 'another-help')]
            self.assertEqual(first.result(), second.result())
            self.assertEqual(first.result(), (200, {'id': case_id, 'priority_review': True}))
        self.assertEqual(ask('synthetic-a', 'help'), first.result())
        self.assertEqual(ledger.counts(), [1, 2, 2])
        code, updated = self.request('GET', path, token='synthetic-a')
        self.assertEqual(code, 200)
        self.assertNotEqual(updated['next_action'], student['next_action'])
        code, agent = self.request('GET', path, token='synthetic-agent')
        self.assertEqual(code, 200)
        self.assertEqual(agent['summary'], {'category': 'Access to an online service',
                                            'issue': body['text'], 'affected_service': 'Moodle'})
        self.assertTrue(agent['priority_review'])
        self.assertNotIn('requester_ref', agent)
        code, queue = self.request('GET', '/intake/queue', token='synthetic-agent')
        self.assertEqual(code, 200)
        self.assertEqual(queue, {'cases': [{'id': case_id, 'status': 'WAITING_USER', 'priority_review': True}],
                                 'next': None})
        self.assertEqual(self.request('GET', path, token='synthetic-restricted-agent')[0], 404)
        self.assertEqual(self.request('GET', '/intake/queue', token='synthetic-restricted-agent'),
                         (200, {'cases': [], 'next': None}))

    def test_sc_17_agent_can_discover_priority_work_after_the_first_page(self):
        ledger = self.create_intake_ledger()
        self.start_intake(ledger.database)
        ledger.query("""
            WITH seeded AS (
                INSERT INTO case_ledger.cases (accepted_by, requester_ref, source_system, source_context,
                    idempotency_key, route_ref, submission, osc_owner_ref, data_classification)
                SELECT 'synthetic-person-a', 'synthetic-person-a', 'help-connect', 'priority-fixture',
                    n::text, 'synthetic-route', '{"text":"Synthetic issue"}', 'synthetic-osc-queue', 'internal'
                FROM generate_series(1, 50) AS n RETURNING id
            )
            INSERT INTO case_ledger.intake_priority_reviews (case_id, requested_at)
            SELECT id, statement_timestamp() - interval '1 day' FROM seeded;
        """)
        code, created = self.request('POST', '/intake/cases', token='synthetic-a', key='new-case',
                                     body={'text': 'Recent stalled case', 'category': 'general', 'answers': {}})
        self.assertEqual(code, 201)
        case_id = created['id']
        self.assertEqual(self.request('POST', f'/intake/cases/{case_id}/assistance',
                                      token='synthetic-a', key='help', body={})[0], 200)
        code, earlier = self.request('GET', '/intake/queue', token='synthetic-agent')
        self.assertEqual(code, 200)
        self.assertEqual(len(earlier['cases']), 50)
        self.assertNotIn(case_id, {item['id'] for item in earlier['cases']})
        cursor = earlier['next']
        self.assertEqual(self.request('GET', f'/intake/queue?after={cursor}', token='synthetic-agent'),
                         (200, {'cases': [{'id': case_id, 'status': 'NEW', 'priority_review': True}],
                                'next': None}))
        self.assertEqual(self.request('GET', f'/intake/queue?after={cursor}', token='synthetic-restricted-agent'),
                         (404, {'error': 404}))

    def seed_ordinary_cases(self, ledger, count):
        return ledger.query("""
            INSERT INTO case_ledger.cases (id, accepted_by, requester_ref, source_system, source_context,
                idempotency_key, route_ref, submission, osc_owner_ref, data_classification)
            SELECT ('00000000-0000-4000-8000-' || lpad(n::text, 12, '0'))::uuid,
                'synthetic-person-a', 'synthetic-person-a', 'help-connect', 'paging-fixture',
                n::text, 'synthetic-route', '{"text":"Synthetic issue"}', 'synthetic-osc-queue', 'internal'
            FROM generate_series(1, :'count'::int) AS n RETURNING id;
        """, count=str(count)).splitlines()

    def test_sc_02_receipt_recovers_committed_case_outside_recent_list(self):
        ledger = self.create_intake_ledger()
        self.start_intake(ledger.database)
        key = 'receipt-fixture'
        body = {'text': 'Original synthetic request', 'category': 'general', 'answers': {}}
        result = self.request('POST', '/intake/cases', token='synthetic-a', key=key, body=body)
        self.assertEqual(result[0], 201)
        self.seed_ordinary_cases(ledger, 51)
        recent = self.request('GET', '/cases', token='synthetic-a')[1]
        self.assertEqual(len(recent), 50)
        self.assertNotIn(result[1]['id'], [case['id'] for case in recent])
        self.assertEqual(self.request('POST', '/intake/cases', token='synthetic-a', key=key,
                                      body={**body, 'text': 'Edited synthetic request'})[0], 409)
        self.assertEqual(self.request('GET', '/intake/receipt', token='synthetic-a', key=key),
                         (200, result[1]))
        self.assertEqual(self.request('POST', '/intake/cases', token='synthetic-a', key=key,
                                      body={**body, 'category': 'grievance'})[0], 409)
        self.assertEqual(self.request('GET', '/intake/receipt', token='synthetic-b', key=key),
                         (200, {'state': 'pending'}))
        self.assertEqual(self.request('GET', '/intake/receipt', token='synthetic-agent', key=key)[0], 404)
        self.assertEqual(ledger.counts(), [52, 1, 1])

    def test_sc_02_lookup_miss_during_in_flight_acceptance_keeps_receipt_recoverable(self):
        ledger = self.create_intake_ledger()
        self.start_intake(ledger.database)
        key = 'late-commit'
        body = {'text': 'Synthetic late acceptance', 'category': 'general', 'answers': {}}
        command = test_case_api.ledger_fixture.psql_command(ledger.database, {})
        with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              encoding='utf-8') as lock, ThreadPoolExecutor(2) as pool:
            lock.stdin.write("BEGIN; LOCK TABLE case_ledger.outbox IN SHARE MODE; SELECT 'locked';\n")
            lock.stdin.flush()
            self.assertEqual(lock.stdout.readline().strip(), 'locked')
            try:
                submit = pool.submit(self.request, 'POST', '/intake/cases',
                                     token='synthetic-a', key=key, body=body)
                deadline = monotonic() + 4
                while ledger.query("""
                    SELECT EXISTS (SELECT FROM pg_locks
                        WHERE relation = 'case_ledger.outbox'::regclass
                        AND database = (SELECT oid FROM pg_database WHERE datname = current_database())
                        AND mode = 'RowExclusiveLock' AND NOT granted);
                """) != 't':
                    self.assertLess(monotonic(), deadline, 'Acceptance never reached the blocked outbox insert')
                    sleep(0.05)
                self.assertEqual(self.request('GET', '/intake/receipt', token='synthetic-a', key=key),
                                 (200, {'state': 'pending'}))
                resolve = pool.submit(self.request, 'POST', '/intake/receipt',
                                      token='synthetic-a', key=key, body={})
                deadline = monotonic() + 4
                while ledger.query("""
                    SELECT EXISTS (
                        SELECT FROM pg_locks retirement
                        JOIN pg_locks acceptance ON acceptance.pid = ANY(pg_blocking_pids(retirement.pid))
                        WHERE retirement.locktype = 'advisory' AND NOT retirement.granted
                            AND acceptance.database = retirement.database
                            AND acceptance.database = (SELECT oid FROM pg_database WHERE datname = current_database())
                            AND acceptance.relation = 'case_ledger.outbox'::regclass
                            AND acceptance.mode = 'RowExclusiveLock' AND NOT acceptance.granted
                    );
                """) != 't':
                    self.assertLess(monotonic(), deadline, 'Retirement never waited on the acceptance lock')
                    sleep(0.05)
            finally:
                lock.stdin.write('ROLLBACK;\n\\q\n')
                lock.stdin.flush()
            accepted = submit.result(timeout=8)
            self.assertEqual(accepted[0], 201)
            self.assertEqual(resolve.result(timeout=8), (200, accepted[1]))
        self.assertEqual(self.request('GET', '/intake/receipt', token='synthetic-a', key=key),
                         (200, accepted[1]))
        self.assertEqual(ledger.counts(), [1, 1, 1])

    def test_sc_02_populated_upgrade_preserves_matching_legacy_retries_on_both_routes(self):
        ledger = self.create_ledger()
        ledger.query(Path('db/migrations/011_local_intake_experience.sql').read_text(encoding='utf-8'))
        earlier = ledger.query("""
            SELECT case_ledger.submit_case(jsonb_build_object(
                'actor', 'synthetic-person-a', 'role', 'requester', 'requester', 'synthetic-person-a',
                'key', 'shared-legacy-key', 'route', 'synthetic-route', 'classification', 'internal',
                'submission', '{"text":"Synthetic original general","category":"general","answers":{}}'::jsonb,
                'correlation', gen_random_uuid()));
        """)
        later = ledger.query("""
            SELECT case_ledger.submit_case(jsonb_build_object(
                'actor', 'synthetic-person-a', 'role', 'requester', 'requester', 'synthetic-person-a',
                'key', 'shared-legacy-key', 'route', 'synthetic-restricted-route', 'classification', 'restricted',
                'submission', '{"text":"Synthetic original grievance","category":"grievance","answers":{}}'::jsonb,
                'correlation', gen_random_uuid()));
        """)
        self.assertNotEqual(earlier, later)
        ledger.query(Path('db/migrations/012_local_intake_recovery.sql').read_text(encoding='utf-8'))
        self.start_intake(ledger.database)
        retired = {'token': 'synthetic-a', 'key': 'legacy-retired'}
        self.assertEqual(self.request('POST', '/intake/receipt', **retired, body={}),
                         (200, {'state': 'retired'}))
        migration = Path(f'db/migrations/{RECEIPT_POLICY}.sql').read_text(encoding='utf-8')
        rollback = Path(f'db/rollback/{RECEIPT_POLICY}.sql').read_text(encoding='utf-8')
        definitions = """SELECT pg_get_functiondef('case_ledger.find_intake_receipt(jsonb)'::regprocedure) ||
                                pg_get_functiondef('case_ledger.resolve_intake_attempt(jsonb)'::regprocedure);"""
        previous = ledger.query(definitions)
        ledger.query(migration)
        self.assertNotEqual(ledger.query(definitions), previous)
        ledger.query(rollback)
        self.assertEqual(ledger.query(definitions), previous)
        self.assertEqual(self.request('GET', '/intake/receipt', **retired), (200, {'state': 'retired'}))
        ledger.query(migration)
        self.assertEqual(self.request('GET', '/intake/receipt', **retired), (200, {'state': 'retired'}))
        request = {'token': 'synthetic-a', 'key': 'shared-legacy-key'}
        for category, case_id in (('general', earlier), ('grievance', later)):
            body = {'text': f'Synthetic original {category}', 'category': category, 'answers': {}}
            with self.subTest(category=category):
                self.assertEqual(self.request('POST', '/intake/cases', **request, body=body),
                                 (201, {'id': case_id}))
                self.assertEqual(self.request('POST', '/intake/cases', **request,
                                              body={**body, 'text': 'Synthetic changed text'})[0], 409)
        self.assertEqual(ledger.counts(), [2, 2, 2])
        self.assertEqual(self.request('GET', '/intake/receipt', **request), (200, {'id': earlier}))
        self.assertEqual(self.request('POST', '/intake/cases', **retired, body=body)[0], 409)

    def test_sc_12_confidential_receipt_requires_requester_and_audits_each_disclosure(self):
        ledger = self.create_intake_ledger()
        self.start_intake(ledger.database)
        path = '/intake/receipt'
        key = 'restricted-receipt'
        body = {'text': 'Synthetic confidential request', 'category': 'grievance', 'answers': {}}
        created = self.request('POST', '/intake/cases', token='synthetic-a', key=key, body=body)
        self.assertEqual(created[0], 201)
        for method, payload in (('GET', None), ('POST', {})):
            with self.subTest(method=method):
                self.assertEqual(self.request(method, path, key=key, body=payload), (401, {'error': 401}))
                for token in ('synthetic-agent', 'synthetic-restricted-agent'):
                    self.assertEqual(self.request(method, path, token=token, key=key, body=payload),
                                     (404, {'error': 404}))
                self.assertEqual(self.request(method, path, token='synthetic-b', key=key, body=payload),
                                 (200, {'state': 'pending' if method == 'GET' else 'retired'}))
        self.assertEqual(ledger.counts(), [1, 1, 1])
        for method, payload in (('GET', None), ('POST', {})):
            self.assertEqual(self.request(method, path, token='synthetic-a', key=key, body=payload),
                             (200, created[1]))
        self.assertEqual(ledger.query("""
            SELECT count(DISTINCT correlation_id) FROM case_ledger.audit
            WHERE case_id = :'id'::uuid AND actor_ref = 'synthetic-person-a'
                AND acting_role = 'requester' AND source_system = 'help-connect'
                AND reason = 'restricted case read' AND previous_status = new_status;
        """, id=created[1]['id']), '2')
        ledger.query("""
            ALTER TABLE case_ledger.audit ADD CONSTRAINT synthetic_receipt_audit_failure
                CHECK (reason <> 'restricted case read') NOT VALID;
        """)
        for method, payload in (('GET', None), ('POST', {})):
            self.assertEqual(self.request(method, path, token='synthetic-a', key=key, body=payload),
                             (503, {'error': 503}))
        self.assertEqual(ledger.counts(), [1, 3, 1])

    def test_sc_01_confirmed_rollback_can_retire_attempt_before_a_fresh_submit(self):
        ledger = self.create_intake_ledger()
        self.start_intake(ledger.database)
        key = 'rolled-back'
        body = {'text': 'Synthetic rollback', 'category': 'general', 'answers': {}}
        ledger.query("""
            ALTER TABLE case_ledger.outbox ADD CONSTRAINT synthetic_acceptance_failure
                CHECK (event_type <> 'case.accepted') NOT VALID;
        """)
        self.assertEqual(self.request('POST', '/intake/cases', token='synthetic-a', key=key, body=body)[0], 503)
        self.assertEqual(ledger.counts(), [0, 0, 0])
        self.assertEqual(self.request('GET', '/intake/receipt', token='synthetic-a', key=key),
                         (200, {'state': 'pending'}))
        for _ in range(2):
            self.assertEqual(self.request('POST', '/intake/receipt', token='synthetic-a', key=key, body={}),
                             (200, {'state': 'retired'}))
        ledger.query('ALTER TABLE case_ledger.outbox DROP CONSTRAINT synthetic_acceptance_failure;')
        changed_route = {**body, 'category': 'grievance'}
        for payload in (body, changed_route):
            self.assertEqual(self.request('POST', '/intake/cases', token='synthetic-a', key=key, body=payload)[0],
                             409)
        accepted = self.request('POST', '/intake/cases', token='synthetic-a', key='fresh', body=changed_route)
        self.assertEqual(accepted[0], 201)
        self.assertEqual(ledger.counts(), [1, 1, 1])
        self.assertEqual(self.request('GET', '/intake/receipt', token='synthetic-a', key='fresh'),
                         (200, accepted[1]))
        self.assertEqual(ledger.counts(), [1, 2, 1])
        ledger.query(Path(f'db/rollback/{RECEIPT_POLICY}.sql').read_text(encoding='utf-8'))
        rollback = Path('db/rollback/012_local_intake_recovery.sql').read_text(encoding='utf-8')
        refused = ledger.run_sql(rollback)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn('Retired intake attempts exist', refused.stderr)

    def test_sc_17_open_view_survives_priority_changes_at_and_after_boundary(self):
        ledger = self.create_intake_ledger()
        self.start_intake(ledger.database)
        ids = self.seed_ordinary_cases(ledger, 54)
        for reprioritised in (ids[52], ids[49]):
            with self.subTest(reprioritised=reprioritised):
                # Each scenario starts with ordinary cases and no prior assistance.
                ledger.query('DELETE FROM case_ledger.intake_priority_reviews;')
                code, first = self.request('GET', '/intake/queue', token='synthetic-agent')
                self.assertEqual(code, 200)
                self.assertEqual([row['id'] for row in first['cases']], ids[:50])
                cursor = first['next']
                self.assertEqual(self.request('POST', f'/intake/cases/{reprioritised}/assistance',
                                              token='synthetic-a', key='help', body={})[0], 200)
                code, second = self.request('GET', f'/intake/queue?after={cursor}', token='synthetic-agent')
                self.assertEqual(code, 200)
                self.assertEqual([row['id'] for row in second['cases']], ids[50:])
                self.assertIsNone(second['next'])
                code, fresh = self.request('GET', '/intake/queue', token='synthetic-agent')
                self.assertEqual(code, 200)
                self.assertEqual(fresh['cases'][0]['id'], reprioritised)

    def test_sc_12_continuation_rechecks_scope_and_audits_only_disclosed_rows(self):
        ledger = self.create_intake_ledger()
        self.start_intake(ledger.database)
        ids = self.seed_ordinary_cases(ledger, 53)
        ledger.query("""
            UPDATE case_ledger.cases SET osc_owner_ref = 'synthetic-restricted-osc',
                data_classification = 'restricted';
        """)
        code, first = self.request('GET', '/intake/queue', token='synthetic-restricted-agent')
        self.assertEqual(code, 200)
        self.assertEqual([row['id'] for row in first['cases']], ids[:50])
        ledger.query("""
            UPDATE case_ledger.cases SET osc_owner_ref = 'different-restricted-osc'
            WHERE id IN (:'boundary'::uuid, :'unseen'::uuid);
        """, boundary=ids[49], unseen=ids[51])
        path = '/intake/queue?after=' + first['next']
        self.assertEqual(self.request('GET', path, token='synthetic-agent')[0], 404)
        code, rest = self.request('GET', path, token='synthetic-restricted-agent')
        self.assertEqual(code, 200)
        self.assertEqual([row['id'] for row in rest['cases']], [ids[50], ids[52]])
        self.assertIsNone(rest['next'])
        self.assertEqual(ledger.query("""
            SELECT count(*) FROM case_ledger.audit WHERE reason = 'restricted queue read';
        """), '52')
        self.assertEqual(ledger.query("""
            SELECT count(*) FROM case_ledger.audit WHERE case_id = :'unseen'::uuid;
        """, unseen=ids[51]), '0')

    def test_sc_18_notices_are_server_scoped_and_expiry_archives(self):
        ledger = self.create_intake_ledger()
        self.start_intake(ledger.database)
        self.assertEqual(self.request('GET', '/intake/notices', token='synthetic-a'), (200, []))
        ledger.query("""
            INSERT INTO case_ledger.intake_notices
                (title, message, requester_ref, starts_at, ends_at)
            VALUES
                ('Before', 'Synthetic upcoming', NULL, now() + interval '1 day', now() + interval '2 days'),
                ('During', 'Synthetic eligible', 'synthetic-person-a',
                    now() - interval '1 day', now() + interval '1 day'),
                ('After', 'Synthetic expired', NULL, now() - interval '2 days', now() - interval '1 day');
        """)
        code, notices = self.request('GET', '/intake/notices', token='synthetic-a')
        self.assertEqual(code, 200)
        self.assertEqual([notice['title'] for notice in notices], ['During'])
        self.assertEqual(notices[0]['action_category'], 'general')
        self.assertEqual(self.request('GET', '/intake/notices', token='synthetic-b'), (200, []))
        self.assertEqual(self.request('GET', '/intake/notices?requester_ref=synthetic-person-a',
                                      token='synthetic-b')[0], 400)
        self.assertEqual(self.request('GET', '/intake/notices', token='synthetic-agent')[0], 404)
        self.assertEqual(ledger.query('SELECT title FROM case_ledger.intake_notice_archive;'), 'After')

    def test_sc_17_assistance_failure_rolls_back_and_restricted_case_stays_scoped(self):
        ledger = self.create_intake_ledger()
        self.start_intake(ledger.database)
        code, created = self.request('POST', '/intake/cases', token='synthetic-a', key='restricted',
                                     body={'text': 'Synthetic grievance', 'category': 'grievance', 'answers': {}})
        self.assertEqual(code, 201)
        path = f"/intake/cases/{created['id']}"
        ledger.query("""
            ALTER TABLE case_ledger.outbox ADD CONSTRAINT synthetic_priority_failure
                CHECK (event_type <> 'case.priority_review_requested') NOT VALID;
        """)
        try:
            self.assertEqual(self.request('POST', path + '/assistance', token='synthetic-a', key='ask',
                                          body={})[0], 503)
            self.assertEqual(ledger.counts(), [1, 1, 1])
            self.assertEqual(ledger.query('SELECT count(*) FROM case_ledger.intake_priority_reviews;'), '0')
        finally:
            ledger.query('ALTER TABLE case_ledger.outbox DROP CONSTRAINT synthetic_priority_failure;')
        self.assertEqual(self.request('POST', path + '/assistance', token='synthetic-a', key='ask', body={})[0], 200)
        self.assertEqual(self.request('GET', path, token='synthetic-agent')[0], 404)
        self.assertEqual(self.request('GET', '/intake/queue', token='synthetic-agent'),
                         (200, {'cases': [], 'next': None}))
        code, queue = self.request('GET', '/intake/queue', token='synthetic-restricted-agent')
        self.assertEqual(code, 200)
        self.assertEqual(queue, {'cases': [{'id': created['id'], 'status': 'NEW', 'priority_review': True}],
                                 'next': None})
        code, reviewed = self.request('GET', path, token='synthetic-restricted-agent')
        self.assertEqual(code, 200)
        self.assertEqual(reviewed['summary']['issue'], 'Synthetic grievance')
        self.assertEqual(self.request('GET', f"/cases/{created['id']}",
                                      token='synthetic-restricted-agent')[0], 401)
        self.assertEqual(ledger.query("""
            SELECT count(*) FROM case_ledger.audit
            WHERE acting_role = 'restricted-agent'
                AND reason IN ('restricted case read', 'restricted queue read');
        """), '2')
        self.assertEqual(self.request('GET', path, token='synthetic-a')[0], 200)
        self.assertEqual(ledger.query("""
            SELECT data_classification FROM case_ledger.outbox WHERE event_type = 'case.priority_review_requested';
        """), 'restricted')

    def test_rollback_removes_empty_intake_schema_and_preserves_populated_data(self):
        ledger = self.create_intake_ledger()
        self.start_intake(ledger.database)
        rollback = Path('db/rollback/011_local_intake_experience.sql').read_text(encoding='utf-8')
        recovery_rollback = Path('db/rollback/012_local_intake_recovery.sql').read_text(encoding='utf-8')
        policy_rollback = Path(f'db/rollback/{RECEIPT_POLICY}.sql').read_text(encoding='utf-8')
        code, created = self.request('POST', '/intake/cases', token='synthetic-a', key='intake',
                                     body={'text': 'Synthetic case', 'category': 'general', 'answers': {}})
        self.assertEqual(code, 201)
        ledger.query(policy_rollback)
        ledger.query(recovery_rollback)
        ledger.query(rollback)
        self.assertEqual(ledger.query("SELECT to_regclass('case_ledger.intake_priority_reviews');"), '')
        self.assertEqual(self.request('GET', f"/cases/{created['id']}", token='synthetic-a')[0], 200)
        self.apply_intake_migrations(ledger)
        self.assertEqual(self.request('POST', f"/intake/cases/{created['id']}/assistance",
                                      token='synthetic-a', key='ask', body={})[0], 200)
        blocked = ledger.run_sql(rollback)
        self.assertNotEqual(blocked.returncode, 0)
        self.assertIn('Intake data exists', blocked.stderr)
        self.assertEqual(ledger.counts(), [1, 2, 2])
        self.assertEqual(ledger.query('SELECT count(*) FROM case_ledger.intake_priority_reviews;'), '1')
