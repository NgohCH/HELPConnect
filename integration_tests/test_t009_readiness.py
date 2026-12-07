"""SC-21 through the loopback case API and disposable PostgreSQL."""

from pathlib import Path
import unittest

import test_case_api


READINESS_MIGRATION = Path('db/migrations/016_intake_readiness.sql')
READINESS_ROLLBACK = Path('db/rollback/016_intake_readiness.sql')


class ReadinessTest(unittest.TestCase):
    create_ledger = test_case_api.CaseApiTest.create_ledger
    start_api = test_case_api.CaseApiTest.start_api
    request = test_case_api.CaseApiTest.request

    def setUp(self):
        self.ledger = self.create_ledger()
        self.ledger.query(READINESS_MIGRATION.read_text(encoding='utf-8'))
        self.server = self.start_api(self.ledger.database)

    def submit(self):
        return self.request('POST', '/cases', token='synthetic-a', key='sc-21-case',
                            body={'text': 'Synthetic readiness journey', 'category': 'general'})

    def test_sc_21_healthy_readiness_and_durable_intake(self):
        self.assertEqual(self.request('GET', '/health/live'), (200, {'status': 'ok'}))
        self.assertEqual(self.request('GET', '/health/ready'), (200, {'status': 'ready'}))
        self.assertEqual(self.ledger.counts(), [0, 0, 0])

        status, case = self.submit()
        self.assertEqual(status, 201, case)
        self.assertEqual(self.request('GET', f"/cases/{case['id']}", token='synthetic-a')[0], 200)
        self.assertEqual(self.request('GET', f"/cases/{case['id']}/workflow", token='synthetic-agent')[0], 404)
        self.assertEqual(self.request('GET', '/health/ready'), (200, {'status': 'ready'}))
        self.assertEqual(self.ledger.counts(), [1, 1, 1])
        self.assertEqual(self.ledger.query("SELECT subject_ref || '|' || event_type FROM case_ledger.outbox;"),
                         f"{case['id']}|case.accepted")

    def test_sc_21_probe_rollback_preserves_intake_and_closes_readiness(self):
        status, case = self.submit()
        self.assertEqual(status, 201, case)
        self.ledger.query(READINESS_ROLLBACK.read_text(encoding='utf-8'))
        self.assertEqual(self.request('GET', '/health/ready'), (503, {'status': 'not_ready'}))
        self.assertEqual(self.request('GET', '/health/live'), (200, {'status': 'ok'}))
        self.assertEqual(self.request('GET', '/cases'), (401, {'error': 401}))
        self.assertEqual(self.submit(), (201, case))
        self.assertEqual(self.ledger.counts(), [1, 1, 1])

        self.ledger.query(READINESS_MIGRATION.read_text(encoding='utf-8'))
        self.assertEqual(self.request('GET', '/health/ready'), (200, {'status': 'ready'}))
        self.assertEqual(self.ledger.counts(), [1, 1, 1])

    def test_sc_21_readiness_requires_scoped_writer_grant(self):
        self.assertEqual(self.ledger.query("""
            SELECT NOT EXISTS (
                SELECT 1 FROM pg_catalog.pg_proc p
                CROSS JOIN LATERAL aclexplode(COALESCE(p.proacl, acldefault('f', p.proowner))) acl
                WHERE p.oid = 'case_ledger.probe_intake_readiness()'::regprocedure
                    AND acl.grantee = 0 AND acl.privilege_type = 'EXECUTE'
            );
        """), 't')
        self.ledger.query('REVOKE EXECUTE ON FUNCTION case_ledger.submit_case(jsonb) FROM helpconnect_case_api;')
        self.assertEqual(self.request('GET', '/health/ready'), (503, {'status': 'not_ready'}))
        self.assertEqual(self.request('GET', '/health/live'), (200, {'status': 'ok'}))
        self.assertEqual(self.ledger.counts(), [0, 0, 0])

    def test_sc_21_postgres_refuses_connections_while_process_is_live(self):
        fixture = test_case_api.ledger_fixture
        database = self.ledger.database

        def allow_connections(allow):
            result = fixture.psql(f'ALTER DATABASE {database} ALLOW_CONNECTIONS {str(allow).lower()};')
            self.assertEqual(result.returncode, 0, result.stderr)

        allow_connections(False)
        try:
            failed = self.ledger.run_sql('SELECT 1;')
            self.assertNotEqual(failed.returncode, 0)
            self.assertIn('not currently accepting connections', failed.stderr)
            self.assertEqual(self.request('GET', '/health/ready'), (503, {'status': 'not_ready'}))
            self.assertEqual(self.request('GET', '/health/live'), (200, {'status': 'ok'}))
        finally:
            allow_connections(True)

        self.assertEqual(self.request('GET', '/health/ready'), (200, {'status': 'ready'}))
        self.assertEqual(self.ledger.counts(), [0, 0, 0])

    def test_sc_21_duplicate_outbox_events_fail_readiness(self):
        self.ledger.query("""
            CREATE FUNCTION case_ledger.duplicate_readiness_outbox() RETURNS trigger
            LANGUAGE plpgsql AS $$
            BEGIN
                INSERT INTO case_ledger.outbox (
                    subject_ref, event_type, schema_version, source_system, correlation_id,
                    data_classification, payload, occurred_at
                ) VALUES (
                    NEW.subject_ref, NEW.event_type, TG_ARGV[0], NEW.source_system,
                    CASE WHEN TG_ARGV[0] = '1.0' THEN NEW.correlation_id ELSE gen_random_uuid() END,
                    NEW.data_classification, NEW.payload, NEW.occurred_at
                );
                RETURN NULL;
            END;
            $$;
        """)
        for duplicate_version in ('1.0', '2.0'):
            with self.subTest(duplicate_version=duplicate_version):
                self.ledger.query("""
                    CREATE TRIGGER duplicate_readiness_outbox AFTER INSERT ON case_ledger.outbox
                    FOR EACH ROW WHEN (pg_trigger_depth() = 0)
                    EXECUTE FUNCTION case_ledger.duplicate_readiness_outbox(:'version');
                """, version=duplicate_version)
                try:
                    self.assertEqual(self.ledger.query('SELECT 1;'), '1')
                    self.assertEqual(self.request('GET', '/health/ready'), (503, {'status': 'not_ready'}))
                    self.assertEqual(self.request('GET', '/health/live'), (200, {'status': 'ok'}))
                    self.assertEqual(self.ledger.counts(), [0, 0, 0])
                    self.assertEqual((self.submit(), self.ledger.counts()),
                                     ((503, {'error': 503}), [0, 0, 0]))
                finally:
                    self.ledger.query('DROP TRIGGER duplicate_readiness_outbox ON case_ledger.outbox;')

                self.assertEqual(self.request('GET', '/health/ready'), (200, {'status': 'ready'}))
                self.assertEqual(self.ledger.counts(), [0, 0, 0])

    def test_sc_01_suppressed_audit_aborts_intake_and_retry_recovers(self):
        self.ledger.query("""
            CREATE FUNCTION case_ledger.skip_acceptance_audit() RETURNS trigger
            LANGUAGE plpgsql AS $$ BEGIN RETURN NULL; END; $$;
            CREATE TRIGGER skip_acceptance_audit BEFORE INSERT ON case_ledger.audit
            FOR EACH ROW EXECUTE FUNCTION case_ledger.skip_acceptance_audit();
        """)
        self.assertEqual((self.submit(), self.ledger.counts()), ((503, {'error': 503}), [0, 0, 0]))
        self.ledger.query('DROP TRIGGER skip_acceptance_audit ON case_ledger.audit;')
        self.assertEqual(self.submit()[0], 201)
        self.assertEqual(self.ledger.counts(), [1, 1, 1])

    def test_sc_21_outbox_failure_stays_unready_while_postgres_is_live(self):
        self.ledger.query("""
            CREATE FUNCTION case_ledger.fail_readiness_outbox() RETURNS trigger
            LANGUAGE plpgsql AS $$
            BEGIN
                IF TG_ARGV[0] = 'reject' THEN
                    RAISE EXCEPTION 'Synthetic outbox fault';
                END IF;
                IF TG_ARGV[0] = 'drop' THEN
                    RETURN NULL;
                ELSIF TG_ARGV[0] = 'incompatible_version' THEN
                    NEW.schema_version := '2.0';
                ELSE
                    PERFORM pg_sleep(5);
                END IF;
                RETURN NEW;
            END;
            $$;
        """)
        for fault in ('reject', 'drop', 'incompatible_version', 'stall'):
            with self.subTest(fault=fault):
                self.ledger.query("""
                    CREATE TRIGGER fail_readiness_outbox BEFORE INSERT ON case_ledger.outbox
                    FOR EACH ROW EXECUTE FUNCTION case_ledger.fail_readiness_outbox(:'fault');
                """, fault=fault)
                try:
                    self.assertEqual(self.ledger.query('SELECT 1;'), '1')
                    self.assertEqual(self.request('GET', '/health/ready'), (503, {'status': 'not_ready'}))
                    self.assertEqual(self.request('GET', '/health/live'), (200, {'status': 'ok'}))
                    if fault in ('reject', 'drop', 'incompatible_version'):
                        response = self.submit()
                        self.assertEqual((response, self.ledger.counts()),
                                         ((503, {'error': 503}), [0, 0, 0]))
                    self.assertEqual(self.ledger.counts(), [0, 0, 0])
                finally:
                    self.ledger.query('DROP TRIGGER fail_readiness_outbox ON case_ledger.outbox;')

                self.assertEqual(self.request('GET', '/health/ready'), (200, {'status': 'ready'}))
                self.assertEqual(self.ledger.counts(), [0, 0, 0])
        self.assertEqual(self.submit()[0], 201)
        self.assertEqual(self.ledger.counts(), [1, 1, 1])
