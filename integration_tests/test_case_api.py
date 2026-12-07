"""T-004 HTTP acceptance checks using the isolated PostgreSQL ledger."""

from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
import json
from pathlib import Path
import subprocess
from threading import Thread
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

import test_case_acceptance as ledger_fixture


SCOPED_DELEGATION_MIGRATION = Path('db/migrations/003_intake_delegation_scope.sql')


class CaseApiTest(unittest.TestCase):
    def setUp(self):
        self.ledger = self.create_ledger()
        self.server = self.start_api(self.ledger.database)

    def create_ledger(self, *, legacy_grants=False):
        ledger = ledger_fixture.CaseAcceptanceTest()
        self.addCleanup(ledger.doCleanups)
        ledger.setUp()
        migration = Path('db/migrations/002_case_api.sql').read_text(encoding='utf-8')
        ledger.query(migration)
        if legacy_grants:
            ledger.query("""
                UPDATE case_ledger.intake_routes SET route_ref = 'synthetic-route'
                WHERE data_classification = 'restricted';

                INSERT INTO case_ledger.delegations (actor_ref, requester_ref, route_ref, expires_at)
                VALUES ('synthetic-staff-delegate', 'synthetic-person-a', 'synthetic-route',
                    now() + interval '1 hour');
            """)
        ledger.query(SCOPED_DELEGATION_MIGRATION.read_text(encoding='utf-8'))
        return ledger

    def start_api(self, database):
        from app.case_api import make_server

        server = make_server(database, port=0)
        self.addCleanup(server.server_close)
        thread = Thread(target=server.serve_forever)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        return server

    def request(self, method, path, *, token=None, body=None, key=None):
        headers = {}
        if token:
            headers['Authorization'] = f'Bearer {token}'
        if body is not None:
            headers['Content-Type'] = 'application/json'
            body = json.dumps(body)
        if key:
            headers['Idempotency-Key'] = key
        conn = HTTPConnection('127.0.0.1', self.server.server_port, timeout=10)
        try:
            conn.request(method, path, body, headers)
            response = conn.getresponse()
            payload = response.read()
            if response.headers.get_content_type() == 'application/json':
                payload = json.loads(payload)
            return response.status, payload
        finally:
            conn.close()

    def test_sc_04_case_uses_verified_identity(self):
        body = {'text': 'Synthetic Moodle request', 'category': 'general'}
        self.assertEqual(self.request('POST', '/cases', body=body, key='create')[0], 401)
        self.assertEqual(self.request('POST', '/cases', token='forged', body=body, key='create')[0], 401)
        forged = {**body, 'requester_ref': 'synthetic-person-b'}
        self.assertEqual(self.request('POST', '/cases', token='synthetic-a', body=forged, key='create')[0], 400)
        status, created = self.request('POST', '/cases', token='synthetic-a', body=body, key='create')
        self.assertEqual(status, 201)
        self.assertEqual(self.request('POST', '/cases', token='synthetic-a', body=body, key='create'),
                         (201, created))
        path = f"/cases/{created['id']}"
        status, record = self.request('GET', path, token='synthetic-a')
        self.assertEqual(status, 200)
        self.assertEqual(record['requester_ref'], 'synthetic-person-a')

    def create_case(self, *, token='synthetic-a', category='general', key='create', **extra):
        status, record = self.request('POST', '/cases', token=token, key=key,
                                      body={'text': 'Synthetic Moodle request', 'category': category, **extra})
        self.assertEqual(status, 201, record)
        return record['id']

    def test_sc_04_other_requester_cannot_read_or_withdraw_case(self):
        case_id = self.create_case()
        path = f'/cases/{case_id}'
        for suffix in ('', '/attachments'):
            self.assertEqual(self.request('GET', path + suffix, token='synthetic-b'),
                             (404, {'error': 404}))
        self.assertEqual(self.request('GET', '/cases?q=Moodle', token='synthetic-b'), (200, []))
        self.assertEqual(self.request('GET', '/cases?q=Moodle', token='synthetic-a')[1][0]['id'], case_id)
        self.assertEqual(self.request('GET', path + '/attachments', token='synthetic-a'), (200, []))
        reason = {'reason': 'Synthetic request no longer needed', 'expected_version': 1}
        self.assertEqual(self.request('DELETE', path, token='synthetic-b', body=reason, key='withdraw'),
                         (404, {'error': 404}))
        self.assertEqual(self.request('GET', path, token='synthetic-a')[1]['status'], 'NEW')
        withdrawn = (200, {'id': case_id, 'status': 'WITHDRAWN', 'version': 2})
        for _ in range(2):
            self.assertEqual(self.request('DELETE', path, token='synthetic-a', body=reason, key='withdraw'),
                             withdrawn)
        self.assertEqual(self.request('DELETE', path, token='synthetic-a', body={**reason, 'reason': 'changed'},
                                      key='withdraw')[0], 409)
        self.assertEqual(self.request('GET', path, token='synthetic-a')[1]['status'], 'WITHDRAWN')
        self.assertEqual(self.ledger.counts(), [1, 2, 2])

    def test_sc_05_delegated_intake_requires_active_scope_and_audits_both_identities(self):
        def accept_for(requester='synthetic-person-a', category='general'):
            return self.request('POST', '/cases', token='synthetic-delegate', key='delegate-case',
                                body={'text': 'Synthetic delegated intake', 'category': category,
                                      'on_behalf_of': requester})

        self.assertEqual(accept_for()[0], 403)
        self.ledger.query("""
            INSERT INTO case_ledger.delegations
                (actor_ref, requester_ref, source_system, route_ref, data_classification, expires_at)
            VALUES ('synthetic-staff-delegate', 'synthetic-unknown-person',
                    'help-connect', 'synthetic-route', 'internal', now() + interval '1 hour');
        """)
        self.assertEqual(accept_for('synthetic-unknown-person')[0], 403)
        self.ledger.query("""
            INSERT INTO case_ledger.delegations
                (actor_ref, requester_ref, source_system, route_ref, data_classification, expires_at)
            VALUES ('synthetic-staff-delegate', 'synthetic-person-a',
                    'help-connect', 'synthetic-route', 'internal', now() - interval '1 hour');
        """)
        self.assertEqual(accept_for()[0], 403)
        self.ledger.query("UPDATE case_ledger.delegations SET expires_at = now() + interval '1 hour';")
        self.assertEqual(accept_for('synthetic-person-b')[0], 403)
        self.assertEqual(accept_for(category='grievance')[0], 403)
        self.assertEqual(self.ledger.counts(), [0, 0, 0])
        status, created = accept_for()
        self.assertEqual(status, 201)
        self.assertEqual(accept_for(), (201, created))
        path = f"/cases/{created['id']}"
        self.assertEqual(self.request('GET', path, token='synthetic-delegate')[0], 404)
        self.assertEqual(self.request('GET', path, token='synthetic-a')[1]['requester_ref'], 'synthetic-person-a')
        self.assertEqual(self.ledger.query("SELECT actor_ref, requester_ref, acting_role FROM case_ledger.audit;"),
                         'synthetic-staff-delegate|synthetic-person-a|delegate')
        self.ledger.query("UPDATE case_ledger.delegations SET revoked_at = now();")
        self.assertEqual(accept_for()[0], 403)

    def test_sc_05_general_intake_is_independent_of_revoked_restricted_route(self):
        request = {'token': 'synthetic-delegate', 'key': 'shared-key', 'body': {
            'text': 'Synthetic delegated request', 'category': 'general',
            'on_behalf_of': 'synthetic-person-a',
        }}
        restricted_request = {**request, 'body': {**request['body'], 'category': 'grievance'}}

        def grant_both_routes(ledger):
            ledger.query("""
                INSERT INTO case_ledger.delegations
                    (actor_ref, requester_ref, source_system, route_ref, data_classification, expires_at)
                VALUES
                    ('synthetic-staff-delegate', 'synthetic-person-a',
                     'help-connect', 'synthetic-route', 'internal', now() + interval '1 hour'),
                    ('synthetic-staff-delegate', 'synthetic-person-a',
                     'help-connect', 'synthetic-restricted-route', 'restricted', now() + interval '1 hour');
            """)

        def revoke_restricted(ledger):
            ledger.query("""
                UPDATE case_ledger.delegations SET revoked_at = now()
                WHERE route_ref = 'synthetic-restricted-route';
            """)

        grant_both_routes(self.ledger)
        revoke_restricted(self.ledger)
        control_status, control = self.request('POST', '/cases', **request)
        self.assertEqual(control_status, 201, control)
        self.assertEqual(set(control), {'id'})
        self.assertEqual(self.ledger.counts(), [1, 1, 1])

        comparison = self.create_ledger()
        self.server = self.start_api(comparison.database)
        grant_both_routes(comparison)
        status, restricted = self.request('POST', '/cases', **restricted_request)
        self.assertEqual(status, 201, restricted)
        revoke_restricted(comparison)
        snapshot = """
            SELECT jsonb_build_array(to_jsonb(c), to_jsonb(a), to_jsonb(o))
            FROM case_ledger.cases c
            JOIN case_ledger.audit a ON a.case_id = c.id
            JOIN case_ledger.outbox o ON o.subject_ref = c.id
            WHERE c.id = :'ref'::uuid;
        """
        original = comparison.query(snapshot, ref=restricted['id'])
        self.assertTrue(original)
        self.assertEqual(self.request('POST', '/cases', **restricted_request), (403, {'error': 403}))
        status, general = self.request('POST', '/cases', **request)
        self.assertEqual(status, control_status, general)
        self.assertNotEqual(general['id'], restricted['id'])
        self.assertEqual({**general, 'id': control['id']}, control)
        self.assertEqual(self.request('POST', '/cases', **request), (201, general))
        changed = {**request, 'body': {**request['body'], 'text': 'Synthetic changed request'}}
        self.assertEqual(self.request('POST', '/cases', **changed),
                         (409, {'error': 409, 'reason': 'idempotency_conflict'}))
        self.assertEqual(comparison.query(snapshot, ref=restricted['id']), original)
        self.assertEqual(comparison.counts(), [2, 2, 2])

    def test_sc_05_legacy_grant_stays_inactive_on_shared_route_reference(self):
        from app.case_api import ROUTES

        ledger = self.create_ledger(legacy_grants=True)
        self.server = self.start_api(ledger.database)

        def accept(category, text='Synthetic delegated request'):
            return self.request(
                'POST', '/cases', token='synthetic-delegate', key='shared-route-key',
                body={'text': text, 'category': category, 'on_behalf_of': 'synthetic-person-a'},
            )

        with patch.dict(ROUTES, {'grievance': ('synthetic-route', 'restricted')}):
            for category in ('general', 'grievance'):
                with self.subTest(category=category):
                    self.assertEqual(accept(category), (403, {'error': 403}))
            self.assertEqual(ledger.counts(), [0, 0, 0])
            ledger.query("""
                UPDATE case_ledger.delegations
                SET source_system = 'help-connect', data_classification = 'internal'
                WHERE source_system IS NULL AND route_ref = 'synthetic-route';
            """)
            general = accept('general')
            self.assertEqual(general[0], 201)
            self.assertEqual(accept('general'), general)
            self.assertEqual(accept('grievance'), (403, {'error': 403}))
            self.assertEqual(ledger.counts(), [1, 1, 1])

            ledger.query("""
                INSERT INTO case_ledger.delegations
                    (actor_ref, requester_ref, source_system, route_ref, data_classification, expires_at)
                VALUES ('synthetic-staff-delegate', 'synthetic-person-a',
                        'help-connect', 'synthetic-route', 'restricted', now() + interval '1 hour');
            """)
            restricted = accept('grievance')
            self.assertEqual(restricted[0], 201)
            self.assertNotEqual(restricted[1]['id'], general[1]['id'])
            self.assertEqual(accept('grievance'), restricted)
            ledger.query("""
                UPDATE case_ledger.delegations SET revoked_at = now()
                WHERE data_classification = 'restricted';
            """)
            self.assertEqual(accept('grievance'), (403, {'error': 403}))
            self.assertEqual(accept('grievance', 'Synthetic changed request'), (403, {'error': 403}))
            self.assertEqual(accept('general'), general)
        self.assertEqual(ledger.counts(), [2, 2, 2])

    def test_sc_05_postgres_delegation_matches_source_and_classification(self):
        self.ledger.query("""
            INSERT INTO case_ledger.intake_routes
                (source_system, route_ref, data_classification, osc_owner_ref, policy_version, enabled)
            VALUES ('synthetic-other-source', 'synthetic-route', 'internal', 'synthetic-osc-queue', 'v1', true),
                   ('help-connect', 'synthetic-route', 'restricted', 'synthetic-restricted-osc', 'v1', true);
            INSERT INTO case_ledger.delegations
                (actor_ref, requester_ref, source_system, route_ref, data_classification, expires_at)
            VALUES ('synthetic-staff-delegate', 'synthetic-person-a',
                    'synthetic-other-source', 'synthetic-route', 'internal', now() + interval '1 hour');
        """)
        command = """
            SET ROLE helpconnect_case_api;
            SELECT case_ledger.submit_case(jsonb_build_object(
                'actor', 'synthetic-staff-delegate', 'role', 'delegate', 'requester', 'synthetic-person-a',
                'route', 'synthetic-route', 'classification', :'classification', 'key', 'scoped',
                'correlation', '12345678-1234-4321-9876-123456789abc',
                'submission', '{"text":"Synthetic delegated request"}'::jsonb));
        """

        def submit(classification):
            return self.ledger.run_sql(command, classification=classification)

        def assert_denied(result):
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('HC003', result.stderr)
            self.assertEqual(result.stdout.strip(), '')

        assert_denied(submit('internal'))
        self.assertEqual(self.ledger.counts(), [0, 0, 0])
        self.ledger.query("""
            UPDATE case_ledger.delegations SET source_system = 'help-connect';
        """)
        assert_denied(submit('restricted'))
        general = submit('internal')
        self.assertEqual(general.returncode, 0, general.stderr)
        self.assertTrue(general.stdout.strip())
        self.assertEqual(submit('internal').stdout, general.stdout)
        self.assertEqual(self.ledger.counts(), [1, 1, 1])
        self.ledger.query("""
            INSERT INTO case_ledger.delegations
                (actor_ref, requester_ref, source_system, route_ref, data_classification, expires_at)
            VALUES ('synthetic-staff-delegate', 'synthetic-person-a',
                    'help-connect', 'synthetic-route', 'restricted', now() + interval '1 hour');
        """)
        restricted = submit('restricted')
        self.assertEqual(restricted.returncode, 0, restricted.stderr)
        self.assertTrue(restricted.stdout.strip())
        self.assertNotEqual(restricted.stdout, general.stdout)
        self.assertEqual(submit('restricted').stdout, restricted.stdout)
        self.assertEqual(self.ledger.counts(), [2, 2, 2])

    def test_sc_12_staff_projections_exclude_restricted_cases(self):
        ordinary = self.create_case(key='ordinary')
        restricted = self.create_case(category='grievance', key='restricted')
        other_queue = self.create_case(token='synthetic-b', key='another-queue')
        self.ledger.query("UPDATE case_ledger.cases SET osc_owner_ref = 'other-queue' WHERE id = :'ref';",
                          ref=other_queue)

        queue = '/queues/synthetic-osc-queue'
        for token in ('synthetic-agent', 'synthetic-analyst'):
            for route in (queue, '/cases?q=Moodle'):
                status, projection = self.request('GET', route, token=token)
                self.assertEqual(status, 200)
                self.assertEqual([row['id'] for row in projection], [ordinary])
                self.assertNotIn('requester_ref', projection[0])
            self.assertEqual(self.request('GET', f'/analytics/cases/{ordinary}', token=token)[0], 200)
            for ref in (restricted, other_queue):
                for route in (f'/cases/{ref}', f'/analytics/cases/{ref}', f'/cases/{ref}/attachments'):
                    self.assertEqual(self.request('GET', route, token=token), (404, {'error': 404}))
        self.assertEqual(self.request('GET', queue, token='synthetic-a')[0], 403)

        attachment = '94ec9909-6dde-458b-af26-b83ea5839614'
        self.ledger.query("""
            INSERT INTO case_ledger.attachments (id, case_id, display_name, cleared) VALUES
              (:'attachment', :'ref', 'Synthetic evidence.txt', true),
              (gen_random_uuid(), :'ref', 'Pending evidence.txt', false);
        """, attachment=attachment, ref=restricted)
        path = f'/cases/{restricted}/attachments'
        metadata = {'id': attachment, 'name': 'Synthetic evidence.txt'}
        self.assertEqual(self.request('GET', path, token='synthetic-a'), (200, [metadata]))
        self.assertEqual(self.request('GET', f'{path}/{attachment}', token='synthetic-a'), (200, metadata))
        for token in ('synthetic-b', 'synthetic-agent', 'synthetic-analyst'):
            self.assertEqual(self.request('GET', f'{path}/{attachment}', token=token), (404, {'error': 404}))
        self.assertEqual(self.ledger.query("""
            SELECT count(*) FROM case_ledger.audit
            WHERE case_id = :'ref' AND actor_ref = 'synthetic-person-a' AND reason = 'restricted case read';
        """, ref=restricted), '2')

    def test_sc_04_only_requester_can_correct_case_and_concurrent_retry_is_safe(self):
        case_id = self.create_case()
        path = f'/cases/{case_id}'
        correction = {'text': 'Synthetic clarified request', 'expected_version': 1}
        self.assertEqual(self.request('PATCH', path, token='synthetic-b', body=correction, key='correct'),
                         (404, {'error': 404}))
        self.assertEqual(self.request('GET', path, token='synthetic-a')[1]['text'], 'Synthetic Moodle request')

        def correct(_):
            return self.request('PATCH', path, token='synthetic-a', body=correction, key='correct')

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(correct, range(2)))
        self.assertEqual(results, [(200, {'id': case_id, 'status': 'NEW', 'version': 2})] * 2)
        self.assertEqual(self.request('GET', path, token='synthetic-a')[1]['text'], correction['text'])
        self.assertEqual(self.request('GET', '/cases?q=clarified', token='synthetic-a')[1][0]['id'], case_id)
        self.assertEqual(self.request('PATCH', path, token='synthetic-a', body={**correction, 'text': 'changed'},
                                      key='correct')[0], 409)
        self.assertEqual(self.create_case(), case_id)
        self.assertEqual(self.ledger.counts(), [1, 2, 2])

    def test_sc_04_failed_outbox_write_leaves_case_unchanged_and_allows_retry(self):
        case_id = self.create_case()
        path = f'/cases/{case_id}'
        self.ledger.query("ALTER TABLE case_ledger.outbox ADD CONSTRAINT synthetic_failure CHECK (false) NOT VALID;")
        data = {'token': 'synthetic-a', 'body': {'text': 'New synthetic description', 'expected_version': 1},
                'key': 'correct'}
        self.assertEqual(self.request('PATCH', path, **data), (503, {'error': 503}))
        self.assertEqual(self.request('GET', path, token='synthetic-a')[1]['text'], 'Synthetic Moodle request')
        self.assertEqual(self.ledger.counts(), [1, 1, 1])
        self.ledger.query('ALTER TABLE case_ledger.outbox DROP CONSTRAINT synthetic_failure;')
        self.assertEqual(self.request('PATCH', path, **data)[0], 200)
        self.assertEqual(self.ledger.counts(), [1, 2, 2])

    def test_sc_04_database_role_and_migration_rollback(self):
        for sql in ('SELECT * FROM case_ledger.cases;', 'SELECT * FROM case_ledger.delegations;',
                    'UPDATE case_ledger.cases SET status = \'NEW\';'):
            result = self.ledger.run_sql('SET ROLE helpconnect_case_api;\n' + sql)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('42501', result.stderr)
        rollback = Path('db/rollback/002_case_api.sql').read_text(encoding='utf-8')

        # A T-003 row predates requester_ref on audit and survives the round trip.
        self.ledger.query(rollback)
        existing = self.ledger.submit()
        self.ledger.query(Path('db/migrations/002_case_api.sql').read_text(encoding='utf-8'))
        self.ledger.query(SCOPED_DELEGATION_MIGRATION.read_text(encoding='utf-8'))
        self.ledger.query(rollback)
        self.assertEqual(self.ledger.submit(), existing)
        self.ledger.query(Path('db/migrations/002_case_api.sql').read_text(encoding='utf-8'))
        self.ledger.query(SCOPED_DELEGATION_MIGRATION.read_text(encoding='utf-8'))
        case_id = self.create_case()
        refused = self.ledger.run_sql(rollback)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn('Refusing to remove populated case API schema', refused.stderr)
        self.assertEqual(self.request('GET', f'/cases/{case_id}', token='synthetic-a')[0], 200)
        self.assertEqual(self.ledger.counts(), [2, 2, 2])

    def test_sc_04_new_mutation_key_with_stale_version_conflicts(self):
        case_id = self.create_case()
        path = f'/cases/{case_id}'
        original = self.request('GET', path, token='synthetic-a')[1]
        self.assertEqual(original.get('version'), 1)
        data = {'token': 'synthetic-a', 'body': {'text': 'Synthetic correction', 'expected_version': 1}, 'key': 'first'}
        result = (200, {'id': case_id, 'status': 'NEW', 'version': 2})
        self.assertEqual(self.request('PATCH', path, **data), result)
        self.assertEqual(self.request('PATCH', path, **data), result)
        self.assertEqual(self.request('PATCH', path, **{**data, 'key': 'stale'}),
                         (409, {'error': 409, 'reason': 'stale_case_version'}))
        changed_version = {**data['body'], 'expected_version': 2}
        self.assertEqual(self.request('PATCH', path, **{**data, 'body': changed_version}),
                         (409, {'error': 409, 'reason': 'idempotency_conflict'}))
        self.assertEqual(self.request('GET', path, token='synthetic-a')[1]['version'], 2)
        self.assertEqual(self.ledger.counts(), [1, 2, 2])

    def test_sc_05_withdrawal_delegation_is_case_scoped(self):
        case_id = self.create_case()
        other = self.create_case(key='other')
        request = {'token': 'synthetic-delegate', 'body': {'reason': 'Synthetic withdrawal', 'expected_version': 1},
                   'key': 'withdraw'}
        self.assertEqual(self.request('DELETE', f'/cases/{case_id}', **request)[0], 404)
        self.ledger.query("""
            INSERT INTO case_ledger.withdrawal_delegations (case_id, actor_ref, expires_at)
            VALUES (:'ref', 'synthetic-staff-delegate', now() - interval '1 hour');
        """, ref=case_id)
        self.assertEqual(self.request('DELETE', f'/cases/{case_id}', **request)[0], 404)
        self.ledger.query("UPDATE case_ledger.withdrawal_delegations SET expires_at = now() + interval '1 hour';")
        self.assertEqual(self.request('DELETE', f'/cases/{other}', **request)[0], 404)
        self.assertEqual(self.request('GET', f'/cases/{case_id}', token='synthetic-delegate')[0], 404)
        self.assertEqual(self.request('DELETE', f'/cases/{case_id}', **request),
                         (200, {'id': case_id, 'status': 'WITHDRAWN', 'version': 2}))
        self.assertEqual(self.ledger.query("""
            SELECT actor_ref, requester_ref FROM case_ledger.audit
             WHERE case_id = :'ref' AND new_status = 'WITHDRAWN';
        """, ref=case_id), 'synthetic-staff-delegate|synthetic-person-a')
        self.ledger.query('UPDATE case_ledger.withdrawal_delegations SET revoked_at = now();')
        self.assertEqual(self.request('DELETE', f'/cases/{case_id}', **request)[0], 404)

    def test_sc_04_conflicting_case_submission_keeps_text_out_of_database_logs(self):
        self.create_case(category='grievance')
        marker = f'synthetic-log-marker-{uuid4().hex}'
        self.assertEqual(self.request('POST', '/cases', token='synthetic-a', key='create',
                                      body={'text': marker, 'category': 'grievance'})[0], 409)
        logs = subprocess.run(['docker', 'logs', 'helpconnect-t004-pg'], capture_output=True,
                              encoding='utf-8', timeout=10, check=True)
        combined = logs.stdout + logs.stderr
        self.assertFalse(marker in combined or marker.encode('ascii').hex() in combined,
                         'PostgreSQL logs contain the synthetic case text')

    def test_sc_04_authorised_policy_errors_return_safe_reasons(self):
        case_id = self.create_case()
        path = f'/cases/{case_id}'
        data = {'token': 'synthetic-a', 'body': {'reason': 'Synthetic withdrawal', 'expected_version': 1}}
        self.assertEqual(self.request('DELETE', path, **data, key='withdraw')[0], 200)
        data['body']['expected_version'] = 2
        self.assertEqual(self.request('DELETE', path, **data, key='new-withdrawal'),
                         (409, {'error': 409, 'reason': 'ineligible_case_status'}))
        self.ledger.query('UPDATE case_ledger.intake_routes SET enabled = false;')
        self.assertEqual(self.request('POST', '/cases', token='synthetic-a', key='disabled-route',
                                      body={'text': 'Synthetic request', 'category': 'general'}),
                         (503, {'error': 503, 'reason': 'no_eligible_intake_route'}))

    def request_after_grant_expiry(self, table, grant_table, request, *, lock_mode='ACCESS EXCLUSIVE'):
        statement = f"BEGIN; LOCK TABLE case_ledger.{table} IN {lock_mode} MODE; SELECT 'locked';\n"
        with subprocess.Popen(ledger_fixture.psql_command(self.ledger.database, {}), stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding='utf-8') as lock:
            try:
                lock.stdin.write(statement)
                lock.stdin.flush()
                self.assertEqual(lock.stdout.readline().strip(), 'locked')
                self.ledger.query(f"UPDATE case_ledger.{grant_table} SET expires_at = now() + interval '4 seconds';")
                with ThreadPoolExecutor(max_workers=1) as pool:
                    reply = pool.submit(request)
                    try:
                        deadline = time.monotonic() + 3
                        while self.ledger.query("""
                            SELECT EXISTS (SELECT 1 FROM pg_locks
                                WHERE database = (SELECT oid FROM pg_database WHERE datname = current_database())
                                AND relation = :'relation'::regclass AND NOT granted);
                        """, relation=f'case_ledger.{table}') != 't':
                            self.assertLess(time.monotonic(), deadline, 'Request did not wait for the ledger lock')
                        self.ledger.query(f"SELECT pg_sleep_until(expires_at + interval '100 milliseconds') "
                                          f'FROM case_ledger.{grant_table};')
                    finally:
                        lock.stdin.write('ROLLBACK;\n\\q\n')
                        lock.stdin.flush()
                    return reply.result(timeout=8)
            finally:
                if lock.poll() is None:
                    lock.stdin.close()
                    lock.wait(timeout=8)

    def test_sc_05_expired_intake_replay_does_not_disclose_conflict(self):
        self.ledger.query("""
            INSERT INTO case_ledger.delegations
                (actor_ref, requester_ref, source_system, route_ref, data_classification, expires_at)
            VALUES ('synthetic-staff-delegate', 'synthetic-person-a',
                    'help-connect', 'synthetic-route', 'internal', now() + interval '1 hour');
        """)
        data = {'token': 'synthetic-delegate', 'key': 'delegated-replay',
                'body': {'text': 'Synthetic request', 'category': 'general', 'on_behalf_of': 'synthetic-person-a'}}
        self.assertEqual(self.request('POST', '/cases', **data)[0], 201)
        data['body']['text'] = 'Synthetic changed text'
        reply = self.request_after_grant_expiry('cases', 'delegations', lambda: self.request('POST', '/cases', **data))
        self.assertEqual(reply, (403, {'error': 403}))
        self.assertEqual(self.ledger.counts(), [1, 1, 1])

    def test_sc_05_expired_withdrawal_replay_does_not_disclose_result(self):
        case_id = self.create_case()
        path = f'/cases/{case_id}'
        self.ledger.query("""
            INSERT INTO case_ledger.withdrawal_delegations (case_id, actor_ref, expires_at)
              VALUES (:'ref', 'synthetic-staff-delegate', now() + interval '1 hour');
        """, ref=case_id)
        data = {'token': 'synthetic-delegate', 'body': {'reason': 'Synthetic withdrawal', 'expected_version': 1},
                'key': 'withdraw'}
        self.assertEqual(self.request('DELETE', path, **data)[0], 200)
        reply = self.request_after_grant_expiry('case_changes', 'withdrawal_delegations',
                                                lambda: self.request('DELETE', path, **data))
        self.assertEqual(reply, (404, {'error': 404}))
        self.assertEqual(self.ledger.counts(), [1, 2, 2])

    def test_sc_05_expiry_during_acceptance_rolls_back_before_acknowledgement(self):
        self.ledger.query("""
            CREATE SEQUENCE case_ledger.synthetic_outbox_attempt;
            CREATE FUNCTION case_ledger.delay_synthetic_outbox() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                PERFORM nextval('case_ledger.synthetic_outbox_attempt');
                PERFORM pg_sleep_until(expires_at + interval '100 milliseconds') FROM case_ledger.delegations;
                RETURN NEW;
            END;
            $$;
            CREATE TRIGGER delay_synthetic_outbox BEFORE INSERT ON case_ledger.outbox
              FOR EACH ROW EXECUTE FUNCTION case_ledger.delay_synthetic_outbox();
            INSERT INTO case_ledger.delegations
                (actor_ref, requester_ref, source_system, route_ref, data_classification, expires_at)
            VALUES ('synthetic-staff-delegate', 'synthetic-person-a',
                    'help-connect', 'synthetic-route', 'internal', now() + interval '4 seconds');
        """)
        self.assertEqual(self.request('POST', '/cases', token='synthetic-delegate', key='expiring', body={
            'text': 'Synthetic delegated intake', 'category': 'general', 'on_behalf_of': 'synthetic-person-a',
        }), (403, {'error': 403}))
        self.assertEqual(self.ledger.query('SELECT is_called FROM case_ledger.synthetic_outbox_attempt;'), 't')
        self.assertEqual(self.ledger.counts(), [0, 0, 0])

    def test_sc_04_restore_preserves_scope_and_committed_case_history(self):
        case_id = self.create_case(category='grievance')
        path = f'/cases/{case_id}'
        self.assertEqual(self.request('PATCH', path, token='synthetic-a', key='restore-probe',
                                      body={'text': 'Synthetic restored description', 'expected_version': 1})[0], 200)
        restored = f't004_restore_{uuid4().hex}'
        self.ledger.query(f'CREATE DATABASE {restored};')
        self.addCleanup(self.ledger.query, f'DROP DATABASE {restored} WITH (FORCE);')
        docker = ['docker', 'exec', '-i', 'helpconnect-t004-pg']
        dump = subprocess.run(docker + ['pg_dump', '-Fc', '-U', 'helpconnect_t004', '-d', self.ledger.database],
                              capture_output=True, timeout=15, check=True)
        subprocess.run(docker + ['pg_restore', '--exit-on-error', '-U', 'helpconnect_t004', '-d', restored],
                       input=dump.stdout, capture_output=True, timeout=15, check=True)
        self.server = self.start_api(restored)
        self.assertEqual(self.request('GET', path, token='synthetic-b')[0], 404)
        status, body = self.request('GET', path, token='synthetic-a')
        self.assertEqual(status, 200)
        self.assertEqual((body['text'], body['version']), ('Synthetic restored description', 2))
        events = ledger_fixture.psql("SELECT event_type FROM case_ledger.outbox ORDER BY occurred_at;",
                                     database=restored)
        self.assertEqual(events.returncode, 0, events.stderr)
        self.assertEqual(events.stdout.splitlines(), ['case.accepted', 'case.corrected'])
        audit = ledger_fixture.psql("SELECT count(*) FROM case_ledger.audit;", database=restored)
        self.assertEqual(audit.returncode, 0, audit.stderr)
        self.assertEqual(audit.stdout.strip(), '3')
