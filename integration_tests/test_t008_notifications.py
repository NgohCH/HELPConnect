"""T-008 delivery acceptance through case intake and the local worker."""

from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import subprocess
import sys
import unittest
from uuid import uuid4

import test_case_api


MIGRATION = Path('db/migrations/015_synthetic_notifications.sql')


class NotificationJourney(unittest.TestCase):
    create_ledger = test_case_api.CaseApiTest.create_ledger
    start_api = test_case_api.CaseApiTest.start_api
    request = test_case_api.CaseApiTest.request

    def setUp(self):
        self.ledger = self.create_ledger()
        self.ledger.query(MIGRATION.read_text(encoding='utf-8'))
        self.server = self.start_api(self.ledger.database)

    def accept_request(self, *, key='notify-fixture'):
        body = {'text': 'Synthetic notification fixture', 'category': 'general'}
        reply = self.request('POST', '/cases', token='synthetic-a', key=key, body=body)
        self.assertEqual(reply[0], 201)
        self.assertEqual(self.request('POST', '/cases', token='synthetic-a',
                                      key=key, body=body), reply)
        case_id = reply[1]['id']
        event_id = self.ledger.query("""
            SELECT event_id FROM case_ledger.outbox
            WHERE subject_ref = :'case_id'::uuid AND event_type = 'case.accepted';
        """, case_id=case_id)
        self.assertTrue(event_id)
        return case_id, event_id

    def deliver(self, event_id=None, outcome='success'):
        from app.notification_worker import deliver_next

        return deliver_next(self.ledger.database, event_id=event_id, outcome=outcome)

    def test_sc_02_concurrent_replay_delivers_once_to_requester(self):
        case_id, event_id = self.accept_request()
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(self.deliver, [event_id] * 4))
        self.assertEqual(sorted(result['state'] for result in results), ['delivered', 'idle', 'idle', 'idle'])
        self.assertEqual(self.deliver(event_id), {'state': 'idle'})
        self.assertEqual(self.ledger.query("""
            SELECT event_id || '|' || case_id || '|' || recipient_ref
            FROM case_ledger.notification_fixture_receipts;
        """), f'{event_id}|{case_id}|synthetic-person-a')
        self.assertEqual(self.ledger.query("""
            SELECT count(*) FROM case_ledger.notification_attempts;
        """), '1')
        self.assertEqual(self.ledger.counts(), [1, 1, 1])


    def set_due(self, event_id, *, ready=True):
        offset = '-1 day' if ready else '1 day'
        self.ledger.query("""
            UPDATE case_ledger.notification_jobs
            SET next_attempt_at = clock_timestamp() + :'offset'::interval
            WHERE event_id = :'event_id'::uuid;
        """, event_id=event_id, offset=offset)

    def test_sc_10_provider_failure_retries_same_committed_event(self):
        case_id, event_id = self.accept_request()
        first = self.deliver(event_id, 'unavailable')
        self.assertEqual(first, {'state': 'retry_wait', 'event_id': event_id, 'attempt': 1})
        self.assertEqual(self.ledger.counts(), [1, 1, 1])
        self.assertEqual(self.request('GET', f'/cases/{case_id}', token='synthetic-a')[0], 200)
        self.assertEqual(self.ledger.query("""
            SELECT EXTRACT(EPOCH FROM j.next_attempt_at - a.attempted_at)::integer || '|' || a.outcome
            FROM case_ledger.notification_jobs j
            JOIN case_ledger.notification_attempts a USING (event_id);
        """), '1|unavailable')
        self.assertEqual(self.ledger.query('SELECT count(*) FROM case_ledger.notification_fixture_receipts;'), '0')
        self.set_due(event_id, ready=False)
        self.assertEqual(self.deliver(event_id), {'state': 'idle'})
        self.set_due(event_id)
        self.assertEqual(self.deliver(), {'state': 'delivered', 'event_id': event_id, 'attempt': 2})
        self.assertEqual(self.ledger.counts(), [1, 1, 1])
        self.assertEqual(self.ledger.query('SELECT count(*) FROM case_ledger.notification_fixture_receipts;'), '1')

    def test_acknowledgement_loss_reuses_durable_synthetic_receipt(self):
        _, event_id = self.accept_request()
        self.assertEqual(self.deliver(event_id, 'lost_ack'),
                         {'state': 'retry_wait', 'event_id': event_id, 'attempt': 1})
        receipt = self.ledger.query('SELECT received_at FROM case_ledger.notification_fixture_receipts;')
        self.assertTrue(receipt)
        self.set_due(event_id)
        self.assertEqual(self.deliver(event_id), {'state': 'delivered', 'event_id': event_id, 'attempt': 2})
        self.assertEqual(self.ledger.query('SELECT received_at FROM case_ledger.notification_fixture_receipts;'),
                         receipt)
        self.assertEqual(self.ledger.counts(), [1, 1, 1])


    def exhaust(self, event_id):
        for attempt, state in ((1, 'retry_wait'), (2, 'retry_wait'), (3, 'dead_letter')):
            if attempt > 1:
                self.set_due(event_id)
            self.assertEqual(self.deliver(event_id, 'unavailable'),
                             {'state': state, 'event_id': event_id, 'attempt': attempt})
            if attempt == 2:
                self.assertEqual(self.ledger.query("""
                    SELECT EXTRACT(EPOCH FROM j.next_attempt_at - a.attempted_at)::integer
                    FROM case_ledger.notification_jobs j
                    JOIN case_ledger.notification_attempts a USING (event_id) WHERE a.attempt = 2;
                """), '2')

    def test_sc_19_bounded_dead_letter_recovery_is_audited_and_escalates_once(self):
        _, event_id = self.accept_request()
        self.exhaust(event_id)
        self.assertEqual(self.deliver(event_id), {'state': 'idle'})

        from app.case_api import ApiError
        from app.notification_worker import dead_letters, recover_notification

        database = self.ledger.database
        self.assertEqual(dead_letters(database), [{'event_id': event_id, 'attempts': 3}])
        self.assertEqual(self.ledger.query('SELECT count(*) FROM case_ledger.notification_escalations;'), '1')
        command_id = str(uuid4())

        def recover(_):
            return recover_notification(database, event_id, command_id, 'provider_restored')

        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(recover, range(4)))
        self.assertEqual(results, [{'state': 'scheduled', 'event_id': event_id}] * 4)
        self.assertEqual(self.ledger.query("""
            SELECT event_id || '|' || command_id || '|' || operator_ref || '|' || reason
            FROM case_ledger.notification_recoveries;
        """), f'{event_id}|{command_id}|synthetic-notification-admin|provider_restored')
        self.assertEqual(dead_letters(database), [])
        self.assertEqual(self.deliver(event_id, 'unavailable'),
                         {'state': 'dead_letter', 'event_id': event_id, 'attempt': 4})
        self.assertEqual(recover(None), results[0])
        self.assertEqual(self.ledger.run_sql('UPDATE case_ledger.notification_recoveries SET recorded_at = now();').returncode, 3)
        with self.assertRaises(ApiError) as changed:
            recover_notification(database, event_id, command_id, 'confirm_receipt')
        self.assertEqual(changed.exception.body, {'error': 409, 'reason': 'idempotency_conflict'})
        with self.assertRaises(ApiError) as exhausted:
            recover_notification(database, event_id, str(uuid4()), 'provider_restored')
        self.assertEqual(exhausted.exception.body, {'error': 409, 'reason': 'notification_not_recoverable'})
        self.assertEqual(self.deliver(event_id), {'state': 'idle'})
        self.assertEqual(dead_letters(database), [{'event_id': event_id, 'attempts': 4}])
        self.assertEqual(dead_letters(database, after=event_id), [])
        self.assertEqual(self.ledger.query('SELECT count(*) FROM case_ledger.notification_attempts;'), '4')
        self.assertEqual(self.ledger.query('SELECT count(*) FROM case_ledger.notification_escalations;'), '1')
        self.assertEqual(self.ledger.counts(), [1, 1, 1])

    def test_authorised_recovery_delivers_and_removes_only_the_active_dead_letter(self):
        from app.notification_worker import dead_letters, recover_notification

        _, event_id = self.accept_request()
        self.exhaust(event_id)
        database = self.ledger.database
        recover_notification(database, event_id, str(uuid4()), 'provider_restored')
        self.assertEqual(self.deliver(event_id), {'state': 'delivered', 'event_id': event_id, 'attempt': 4})
        self.assertEqual(dead_letters(database), [])
        self.assertEqual(self.deliver(event_id), {'state': 'idle'})
        self.assertEqual(self.ledger.query('SELECT count(*) FROM case_ledger.notification_fixture_receipts;'), '1')
        self.assertEqual(self.ledger.query('SELECT count(*) FROM case_ledger.notification_escalations;'), '1')
        self.assertEqual(self.ledger.query('SELECT count(*) FROM case_ledger.notification_recoveries;'), '1')


    def test_sc_19_revoked_dead_letter_is_hidden_and_eligible_control_recovers(self):
        from app.case_api import ApiError
        from app.notification_worker import dead_letters, recover_notification

        case_id, revoked = self.accept_request(key='notify-revoked')
        _, control = self.accept_request(key='notify-control')
        self.assertEqual(self.request('GET', f'/cases/{case_id}/workflow', token='synthetic-agent')[0], 404)
        for event_id in (revoked, control):
            self.exhaust(event_id)

        database = self.ledger.database
        self.assertEqual(dead_letters(database), [
            {'event_id': event_id, 'attempts': 3} for event_id in sorted((revoked, control))
        ])
        history_sql = """
            SELECT jsonb_build_array(
                (SELECT jsonb_agg(to_jsonb(a) ORDER BY a.attempt)
                 FROM case_ledger.notification_attempts a WHERE a.event_id = :'event'::uuid),
                (SELECT to_jsonb(e) FROM case_ledger.notification_escalations e WHERE e.event_id = :'event'::uuid),
                (SELECT to_jsonb(a) FROM case_ledger.audit a WHERE a.case_id = :'case_id'::uuid),
                (SELECT count(*) FROM case_ledger.notification_recoveries WHERE event_id = :'event'::uuid),
                (SELECT count(*) FROM case_ledger.notification_fixture_receipts WHERE event_id = :'event'::uuid)
            );
        """
        history = self.ledger.query(history_sql, event=revoked, case_id=case_id)
        self.ledger.query("""
            UPDATE case_ledger.cases SET requester_ref = 'synthetic-person-b' WHERE id = :'id'::uuid;
        """, id=case_id)

        with self.assertRaises(ApiError) as ineligible:
            recover_notification(database, revoked, str(uuid4()), 'provider_restored')
        self.assertEqual(ineligible.exception.status, 404)
        self.assertEqual(ineligible.exception.body, {'error': 404})
        self.assertEqual(self.deliver(revoked), {'state': 'idle'})

        command_id = str(uuid4())
        self.assertEqual(recover_notification(database, control, command_id, 'provider_restored'),
                         {'state': 'scheduled', 'event_id': control})
        self.assertEqual(self.deliver(control), {'state': 'delivered', 'event_id': control, 'attempt': 4})
        self.assertEqual(self.deliver(control), {'state': 'idle'})
        self.assertEqual(self.ledger.query("""
            SELECT r.command_id || '|' || r.operator_ref || '|' || r.reason || '|' || f.recipient_ref
            FROM case_ledger.notification_recoveries r
            JOIN case_ledger.notification_fixture_receipts f USING (event_id)
            WHERE r.event_id = :'event'::uuid;
        """, event=control), f'{command_id}|synthetic-notification-admin|provider_restored|synthetic-person-a')
        self.assertEqual(self.ledger.query(history_sql, event=revoked, case_id=case_id), history)
        self.assertEqual(dead_letters(database), [])

    def test_sc_19_revoked_dead_letter_does_not_consume_a_page_slot(self):
        from app.notification_worker import dead_letters

        # Generate accepted cases through the ledger, then seed terminal jobs
        # in bulk. The recovery journey above exercises the real retry path.
        self.ledger.query("""
            SELECT case_ledger.accept_case(
                'synthetic-person-a', 'requester', 'synthetic-person-a', 'help-connect', 'synthetic-intake',
                'notify-page-' || n, '{"text":"Synthetic page fixture"}', 'synthetic-route', 'internal',
                gen_random_uuid()
            )
            FROM generate_series(1, 52) AS fixture(n);
        """)
        event_ids = self.ledger.query("""
            INSERT INTO case_ledger.notification_jobs (event_id, case_id, state, attempts)
            SELECT event_id, subject_ref, 'dead_letter', 3 FROM case_ledger.outbox;
            SELECT event_id FROM case_ledger.outbox ORDER BY event_id;
        """).splitlines()
        self.assertEqual(len(event_ids), 52)
        entries = [{'event_id': event_id, 'attempts': 3} for event_id in event_ids]
        database = self.ledger.database
        self.assertEqual(dead_letters(database), entries[:50])
        cursor = event_ids[49]
        self.assertEqual(dead_letters(database, after=cursor), entries[50:])

        self.ledger.query("""
            UPDATE case_ledger.cases SET requester_ref = 'synthetic-person-b'
            WHERE id = (SELECT subject_ref FROM case_ledger.outbox WHERE event_id = :'event'::uuid);
        """, event=cursor)
        page = dead_letters(database)
        self.assertEqual(page, entries[:49] + [entries[50]])
        self.assertEqual(dead_letters(database, after=page[-1]['event_id']), entries[51:])
        self.assertEqual(dead_letters(database, after=cursor), entries[50:])


    def test_duplicate_event_identities_for_one_case_still_send_once(self):
        case_id, first = self.accept_request()
        second = self.ledger.query("""
            INSERT INTO case_ledger.outbox (subject_ref, event_type, schema_version,
                source_system, correlation_id, data_classification, payload, occurred_at)
            SELECT subject_ref, event_type, schema_version, source_system, correlation_id,
                data_classification, payload, occurred_at FROM case_ledger.outbox
            WHERE event_id = :'first'::uuid RETURNING event_id;
        """, first=first)
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(self.deliver, (first, second)))
        self.assertEqual(sorted(entry['state'] for entry in outcomes), ['delivered', 'idle'])
        self.assertEqual(self.deliver(), {'state': 'idle'})
        self.assertEqual(self.ledger.query("""
            SELECT case_id || '|' || recipient_ref FROM case_ledger.notification_fixture_receipts;
        """), f'{case_id}|synthetic-person-a')
        self.assertEqual(self.ledger.query('SELECT count(*) FROM case_ledger.notification_attempts;'), '1')

    def test_untrusted_events_and_mismatched_recipient_do_not_dispatch(self):
        case_id, event_id = self.accept_request()
        self.assertEqual(self.request('GET', f'/cases/{case_id}/workflow', token='synthetic-agent')[0], 404)
        excluded = self.ledger.query("""
            INSERT INTO case_ledger.outbox (subject_ref, event_type, schema_version, source_system,
                correlation_id, data_classification, payload, occurred_at)
            SELECT e.subject_ref, e.event_type, variant.version, variant.source,
                CASE WHEN variant.wrong_correlation THEN gen_random_uuid() ELSE e.correlation_id END,
                e.data_classification, variant.payload, e.occurred_at
            FROM case_ledger.outbox e CROSS JOIN (VALUES
                ('1.0', 'legacy-cic', false, '{}'::jsonb),
                ('2.0', 'help-connect', false, '{}'::jsonb),
                ('1.0', 'help-connect', true, '{}'::jsonb),
                ('1.0', 'help-connect', false, '{"recipient":"synthetic-person-b"}'::jsonb)
            ) variant(version, source, wrong_correlation, payload)
            WHERE e.event_id = :'event_id'::uuid RETURNING event_id;
        """, event_id=event_id).splitlines()
        self.assertEqual(len(excluded), 4)
        for excluded_event in excluded:
            with self.subTest(event=excluded_event):
                self.assertEqual(self.deliver(excluded_event), {'state': 'idle'})
        self.ledger.query("""
            UPDATE case_ledger.cases SET requester_ref = 'synthetic-person-b' WHERE id = :'case_id'::uuid;
        """, case_id=case_id)
        self.assertEqual(self.deliver(), {'state': 'idle'})
        self.assertEqual(self.ledger.query('SELECT count(*) FROM case_ledger.notification_jobs;'), '0')
        self.assertEqual(self.ledger.query('SELECT count(*) FROM case_ledger.notification_fixture_receipts;'), '0')

    def test_delegated_case_notifies_the_audited_requester(self):
        self.ledger.query("""
            INSERT INTO case_ledger.delegations
                (actor_ref, requester_ref, source_system, route_ref, data_classification, expires_at)
            VALUES ('synthetic-staff-delegate', 'synthetic-person-b', 'help-connect',
                    'synthetic-route', 'internal', clock_timestamp() + interval '1 hour');
        """)
        status, record = self.request('POST', '/cases', token='synthetic-delegate', key='notify-for-b',
                                      body={'text': 'Synthetic delegated fixture', 'category': 'general',
                                            'on_behalf_of': 'synthetic-person-b'})
        self.assertEqual(status, 201)
        self.assertEqual(self.deliver()['state'], 'delivered')
        self.assertEqual(self.ledger.query("""
            SELECT case_id || '|' || recipient_ref FROM case_ledger.notification_fixture_receipts;
        """), f"{record['id']}|synthetic-person-b")
        self.assertEqual(self.ledger.counts(), [1, 1, 1])

    def test_pre_002_upgrade_requires_immutable_recipient_evidence(self):
        from app.notification_worker import deliver_next

        fixtures = test_case_api.ledger_fixture
        legacy = fixtures.CaseAcceptanceTest()
        legacy.setUp()
        self.addCleanup(legacy.doCleanups)
        verified = legacy.submit(key='pre-002-verified')
        tampered = legacy.submit(key='pre-002-tampered')
        actor_matches_altered_recipient = legacy.submit(requester='synthetic-person-b', key='pre-002-inverse')
        delegated = legacy.submit(fixtures.SUBMIT.replace("'requester'", "'delegate'", 1),
                                  actor='synthetic-staff-delegate', key='pre-002-delegated')
        legacy.query("""
            UPDATE case_ledger.cases SET requester_ref = 'synthetic-person-b' WHERE id = :'id'::uuid;
        """, id=tampered)
        legacy.query("""
            UPDATE case_ledger.cases SET requester_ref = 'synthetic-person-a' WHERE id = :'id'::uuid;
        """, id=actor_matches_altered_recipient)
        for migration in ('002_case_api.sql', '003_intake_delegation_scope.sql',
                          '015_synthetic_notifications.sql'):
            legacy.query((Path('db/migrations') / migration).read_text(encoding='utf-8'))
        self.assertEqual(legacy.query('SELECT count(*) FROM case_ledger.audit WHERE requester_ref IS NULL;'), '4')

        for case_id in (actor_matches_altered_recipient, verified, tampered, delegated):
            with self.subTest(case_id=case_id):
                event_id = legacy.query("""
                    SELECT event_id FROM case_ledger.outbox WHERE subject_ref = :'id'::uuid;
                """, id=case_id)
                self.assertEqual(deliver_next(legacy.database, event_id=event_id), {'state': 'idle'})
        self.assertEqual(legacy.query('SELECT count(*) FROM case_ledger.notification_fixture_receipts;'), '0')
        self.assertEqual(legacy.counts(), [4, 4, 4])

    def test_recovery_replay_reauthorises_event_before_returning_acknowledgement(self):
        from app.case_api import ApiError
        from app.notification_worker import recover_notification

        case_id, event_id = self.accept_request()
        self.exhaust(event_id)
        command_id = str(uuid4())
        args = (self.ledger.database, event_id, command_id, 'provider_restored')
        self.assertEqual(recover_notification(*args), {'state': 'scheduled', 'event_id': event_id})
        self.ledger.query("""
            UPDATE case_ledger.cases SET requester_ref = 'synthetic-person-b' WHERE id = :'id'::uuid;
        """, id=case_id)
        with self.assertRaises(ApiError) as ineligible:
            recover_notification(*args)
        self.assertEqual(ineligible.exception.body, {'error': 404})
        self.assertEqual(self.deliver(event_id), {'state': 'idle'})
        self.assertEqual(self.ledger.query('SELECT count(*) FROM case_ledger.notification_recoveries;'), '1')
        self.assertEqual(self.ledger.query('SELECT count(*) FROM case_ledger.notification_attempts;'), '3')
        self.assertEqual(self.ledger.query('SELECT count(*) FROM case_ledger.notification_fixture_receipts;'), '0')

    def test_worker_transaction_failure_preserves_case_and_rolls_back_fixture_effect(self):
        from app.case_api import ApiError

        case_id, event_id = self.accept_request()
        self.ledger.query("""
            CREATE FUNCTION case_ledger.fail_fixture_attempt() RETURNS trigger
            LANGUAGE plpgsql AS $$
            BEGIN
                RAISE EXCEPTION 'Synthetic attempt write failure';
            END;
            $$;
            CREATE TRIGGER fail_fixture_attempt BEFORE INSERT ON case_ledger.notification_attempts
            FOR EACH ROW EXECUTE FUNCTION case_ledger.fail_fixture_attempt();
        """)
        with self.assertRaises(ApiError) as failure:
            self.deliver(event_id)
        self.assertEqual(failure.exception.body, {'error': 503})
        self.assertEqual(self.ledger.counts(), [1, 1, 1])
        self.assertEqual(self.request('GET', f'/cases/{case_id}', token='synthetic-a')[0], 200)
        self.assertEqual(self.ledger.query('SELECT count(*) FROM case_ledger.notification_jobs;'), '0')
        self.assertEqual(self.ledger.query('SELECT count(*) FROM case_ledger.notification_fixture_receipts;'), '0')
        self.ledger.query('DROP TRIGGER fail_fixture_attempt ON case_ledger.notification_attempts;')
        self.assertEqual(self.deliver(event_id), {'state': 'delivered', 'event_id': event_id, 'attempt': 1})

    def test_worker_and_operator_privileges_are_separate(self):
        from app.case_api import ApiError
        from app.notification_worker import recover_notification

        _, event_id = self.accept_request()
        with self.assertRaises(ApiError) as premature:
            recover_notification(self.ledger.database, event_id, str(uuid4()), 'provider_restored')
        self.assertEqual(premature.exception.body, {'error': 409, 'reason': 'notification_not_recoverable'})
        self.assertEqual(self.ledger.query("""
            SELECT has_function_privilege('helpconnect_notification_worker',
                'case_ledger.process_notification(jsonb)', 'EXECUTE')
                AND has_function_privilege('helpconnect_notification_admin',
                    'case_ledger.recover_notification(jsonb)', 'EXECUTE')
                AND NOT has_function_privilege('helpconnect_notification_admin',
                    'case_ledger.process_notification(jsonb)', 'EXECUTE')
                AND NOT has_function_privilege('helpconnect_notification_worker',
                    'case_ledger.recover_notification(jsonb)', 'EXECUTE')
                AND NOT has_function_privilege('helpconnect_notification_worker',
                    'case_ledger.list_notification_dead_letters(jsonb)', 'EXECUTE')
                AND NOT has_function_privilege('helpconnect_case_api',
                    'case_ledger.process_notification(jsonb)', 'EXECUTE')
                AND NOT has_function_privilege('helpconnect_case_api',
                    'case_ledger.recover_notification(jsonb)', 'EXECUTE')
                AND NOT has_table_privilege('helpconnect_notification_worker',
                    'case_ledger.notification_fixture_receipts', 'SELECT,INSERT,UPDATE,DELETE')
                AND NOT has_table_privilege('helpconnect_notification_admin',
                    'case_ledger.notification_recoveries', 'SELECT,INSERT,UPDATE,DELETE');
        """), 't')
        self.assertEqual(self.ledger.query('SELECT count(*) FROM case_ledger.notification_recoveries;'), '0')

    def test_empty_rollback_populated_upgrade_and_refusal_preserve_case(self):
        rollback = Path('db/rollback/015_synthetic_notifications.sql').read_text(encoding='utf-8')
        self.ledger.query(rollback)
        self.assertEqual(self.ledger.query("""
            SELECT to_regclass('case_ledger.notification_jobs') IS NULL
                AND NOT has_schema_privilege('helpconnect_notification_worker', 'case_ledger', 'USAGE');
        """), 't')
        _, event_id = self.accept_request()
        self.ledger.query(MIGRATION.read_text(encoding='utf-8'))
        self.assertEqual(self.deliver(event_id), {'state': 'delivered', 'event_id': event_id, 'attempt': 1})
        result = self.ledger.run_sql(rollback)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Synthetic notification history must be preserved', result.stderr)
        self.assertEqual(self.ledger.query('SELECT count(*) FROM case_ledger.notification_fixture_receipts;'), '1')
        self.assertEqual(self.ledger.counts(), [1, 1, 1])

    def test_populated_restore_keeps_ambiguous_receipt_idempotent(self):
        from app.notification_worker import deliver_next

        _, event_id = self.accept_request()
        self.assertEqual(self.deliver(event_id, 'lost_ack')['state'], 'retry_wait')
        receipt = self.ledger.query('SELECT received_at FROM case_ledger.notification_fixture_receipts;')
        self.set_due(event_id)
        database = f't008_restore_{uuid4().hex}'
        self.ledger.query(f'CREATE DATABASE {database};')
        self.addCleanup(self.ledger.query, f'DROP DATABASE {database} WITH (FORCE);')
        docker = ['docker', 'exec', '-i', 'helpconnect-t004-pg']
        dump = subprocess.run(docker + ['pg_dump', '-Fc', '-U', 'helpconnect_t004', '-d', self.ledger.database],
                              capture_output=True, check=True, timeout=20)
        subprocess.run(docker + ['pg_restore', '--exit-on-error', '-U', 'helpconnect_t004', '-d', database],
                       input=dump.stdout, capture_output=True, check=True, timeout=20)
        self.assertEqual(deliver_next(database, event_id=event_id),
                         {'state': 'delivered', 'event_id': event_id, 'attempt': 2})
        self.assertEqual(deliver_next(database, event_id=event_id), {'state': 'idle'})
        result = test_case_api.ledger_fixture.psql(
            'SELECT received_at FROM case_ledger.notification_fixture_receipts;', database=database,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), receipt)

    def test_cli_requires_opt_in_for_delivery_and_operator_commands(self):
        env = dict(os.environ, APP_ENV='development', HELP_SYNTHETIC_NOTIFICATIONS='0',
                   HELP_SYNTHETIC_NOTIFICATION_RECOVERY='0')
        command = [sys.executable, '-B', '-m', 'app.notification_worker']
        delivery = subprocess.run(command + ['deliver'], env=env, text=True, capture_output=True, timeout=10)
        self.assertEqual(delivery.returncode, 2)
        self.assertIn('Synthetic notifications require explicit development opt-in', delivery.stderr)
        env['HELP_SYNTHETIC_NOTIFICATIONS'] = '1'
        operator = subprocess.run(command + ['dead-letters'], env=env, text=True, capture_output=True, timeout=10)
        self.assertEqual(operator.returncode, 2)
        self.assertIn('Synthetic recovery requires explicit operator opt-in', operator.stderr)
