"""T-007 synthetic connector acceptance through loopback HTTP."""

from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
import hashlib
import hmac
import json
from pathlib import Path
import subprocess
from threading import Thread
import unittest
from unittest.mock import patch
from uuid import uuid4

from connector_contract_assertions import load_contract, matches
import test_case_api
from app.case_api import make_server
from app.connector_fixtures import SyntheticPersonRegistry


SURVEY = '/api/v1/integrations/survey-platform/events'
SIGNING_KEY = b'synthetic-survey-signing-key'
REFERRAL_SCHEMA = Path('db/migrations/014_synthetic_survey_referrals.sql')


class ConnectorTest(unittest.TestCase):
    create_ledger = test_case_api.CaseApiTest.create_ledger
    request_after_grant_expiry = test_case_api.CaseApiTest.request_after_grant_expiry

    def setUp(self):
        self.ledger = self.create_ledger()
        self.start_server(connectors='1')

    def start_server(self, *, connectors, database=None):
        with patch.dict('os.environ', HELP_SYNTHETIC_CONNECTORS=connectors):
            self.server = make_server(database or self.ledger.database, port=0)
        self.addCleanup(self.server.server_close)
        thread = Thread(target=self.server.serve_forever)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)

    def request(self, method, path, body=None, headers=None):
        connection = HTTPConnection('127.0.0.1', self.server.server_port, timeout=12)
        try:
            connection.request(method, path, body, headers or {})
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    def event(self, event_type, payload, **extra):
        return {
            'schema_version': '1.0', 'event_id': str(uuid4()),
            'source_system': 'survey-platform', 'event_type': event_type,
            'occurred_at': '2026-11-28T12:00:00Z', 'correlation_id': str(uuid4()),
            'data_classification': 'internal', 'payload': payload, **extra,
        }

    def send_event(self, event, signature=None):
        body = json.dumps(event).encode('utf-8')
        if signature is None:
            signature = hmac.new(SIGNING_KEY, body, hashlib.sha256).hexdigest()
        return self.request('POST', SURVEY, body, {
            'Content-Type': 'application/json', 'X-Synthetic-Signature': signature,
        })

    def test_sc_13_forged_identity_hint_is_effect_free(self):
        self.prepare_referral()
        anonymous = self.event('feedback.anonymous.submitted', {
            'feedback_ref': 'synthetic-anonymous-feedback', 'identity_hint': 'synthetic-person-a',
        }, subject_ref='synthetic-person-b')
        self.assertTrue(matches(load_contract('survey-events'), anonymous))
        with patch.object(SyntheticPersonRegistry, 'lookup', side_effect=AssertionError) as lookup:
            self.assertEqual(self.send_event(anonymous), (200, {'status': 'received'}))
            self.assertEqual(self.send_event(anonymous), (200, {'status': 'received'}))
        lookup.assert_not_called()
        self.assertEqual(self.ledger.counts(), [0, 0, 0])
        self.assertEqual(self.ledger.query('SELECT count(*) FROM case_ledger.survey_referral_receipts;'), '0')

    def test_connector_switch_preserves_existing_api_when_off(self):
        self.start_server(connectors='')
        self.assertEqual(self.send_event(self.referral()), (404, {'error': 404}))
        self.assertEqual(self.request('GET', '/api/v1/integrations/ems/context/synthetic-person-a',
                                      headers={'Authorization': 'Bearer synthetic-ems-read-a'}),
                         (404, {'error': 404}))
        self.assertEqual(self.request('GET', '/cases', headers={'Authorization': 'Bearer synthetic-a'}),
                         (200, []))

    def prepare_referral(self):
        self.ledger.query(REFERRAL_SCHEMA.read_text(encoding='utf-8'))
        self.ledger.query("""
            INSERT INTO case_ledger.intake_routes
                (source_system, route_ref, data_classification, osc_owner_ref, policy_version, enabled)
            VALUES ('survey-platform', 'synthetic-survey-referral', 'internal',
                    'synthetic-osc-queue', 'synthetic-survey-v1', true);
            INSERT INTO case_ledger.survey_followup_permissions (feedback_ref, person_ref, expires_at)
            VALUES ('synthetic-feedback-a', 'synthetic-person-a', clock_timestamp() + interval '1 hour');
        """)

    def referral(self, feedback_ref='synthetic-feedback-a', person_ref='synthetic-person-a'):
        return self.event('feedback.followup.requested', {
            'feedback_ref': feedback_ref, 'followup_allowed': True,
        }, subject_ref=person_ref)

    def test_sc_14_concurrent_signed_referral_commits_one_followup(self):
        self.prepare_referral()
        event = self.referral()
        self.assertTrue(matches(load_contract('survey-events'), event))
        with ThreadPoolExecutor(max_workers=4) as workers:
            results = list(workers.map(self.send_event, [event] * 4))
        status, body = results[0]
        self.assertEqual(status, 201, results)
        self.assertEqual(results, [(201, body)] * 4)
        case_id = body['id']
        case_path = '/cases/' + case_id
        self.assertEqual(self.request('GET', case_path,
                                      headers={'Authorization': 'Bearer synthetic-a'})[0], 200)
        self.assertEqual(self.request('GET', case_path,
                                      headers={'Authorization': 'Bearer synthetic-b'}), (404, {'error': 404}))
        self.assertEqual(self.ledger.counts(), [1, 1, 1])
        self.assertEqual(self.ledger.query("""
            SELECT count(*)
            FROM case_ledger.survey_referral_receipts receipt
            JOIN case_ledger.audit audit
              ON (audit.case_id, audit.correlation_id) = (receipt.case_id, receipt.correlation_id)
            WHERE receipt.case_id = :'case_id'::uuid
              AND receipt.event_id = :'event_id'::uuid
              AND receipt.feedback_ref = 'synthetic-feedback-a'
              AND audit.source_system = 'survey-platform';
        """, case_id=case_id, event_id=event['event_id']), '1')
        self.assertEqual(self.ledger.query("""
            SELECT requester_ref || '/' || osc_owner_ref
            FROM case_ledger.cases WHERE id = :'case_id'::uuid;
        """, case_id=case_id), 'synthetic-person-a/synthetic-osc-queue')
        self.assertEqual(self.ledger.query("SELECT payload::text FROM case_ledger.outbox;"), '{}')


    def test_fut_01_registers_a_read_only_context_without_changing_the_http_handler(self):
        from app.connector_fixtures import READ_PROVIDERS

        class LibraryContext:
            def lookup(self, person_ref):
                return {'schema_version':'1.0', 'person_ref':person_ref, 'support_available':True}

        path = '/api/v1/integrations/library/support/synthetic-person-a'
        grant = {'Authorization':'Bearer synthetic-library-read-a'}
        self.assertEqual(self.request('GET', path, headers=grant)[0], 404)
        before = self.ledger.counts()
        with patch.dict(READ_PROVIDERS, {('library','support'):('library', LibraryContext())}):
            self.assertEqual(self.request('GET',path,headers=grant), (200,{
                'schema_version':'1.0', 'person_ref':'synthetic-person-a', 'support_available':True}))
            self.assertEqual(self.request('GET',path,headers={'Authorization':'Bearer synthetic-ems-read-a'})[0],401)
            self.assertEqual(self.request('GET',path.replace('person-a','person-b'),headers=grant)[0],404)
            self.assertEqual(self.request('POST',path,headers=grant)[0],405)
        self.assertEqual(self.request('GET', path, headers=grant)[0], 404)
        self.assertEqual(self.ledger.counts(),before)

    def test_versioned_registry_and_ems_reads_are_scoped(self):
        for provider, endpoint, contract, field, expected in (
            ('registry', 'person-registry/people/', 'person-registry-context', 'lifecycle', 'current'),
            ('ems', 'ems/context/', 'ems-context', 'enrolment_status', 'active'),
        ):
            with self.subTest(provider=provider):
                path = '/api/v1/integrations/' + endpoint
                headers = {'Authorization': f'Bearer synthetic-{provider}-read-a'}
                response = self.request('GET', path + 'synthetic-person-a', headers=headers)
                self.assertEqual(response, (200, {
                    'schema_version': '1.0', 'person_ref': 'synthetic-person-a', field: expected,
                }))
                schema = load_contract(contract)
                self.assertTrue(matches(schema, response[1]))
                self.assertFalse(matches(schema, {**response[1], 'name': 'Synthetic name'}))
                self.assertEqual(self.request('GET', path + 'synthetic-person-b', headers=headers),
                                 (404, {'error': 404}))
                self.assertEqual(self.request('GET', path + 'unknown', headers=headers), (404, {'error': 404}))
                self.assertEqual(self.request('GET', path + 'synthetic-person-a',
                                              headers={'Authorization': 'Bearer synthetic-a'}),
                                 (401, {'error': 401}))
                other = 'ems' if provider == 'registry' else 'registry'
                self.assertEqual(self.request('GET', path + 'synthetic-person-a',
                                              headers={'Authorization': f'Bearer synthetic-{other}-read-a'}),
                                 (401, {'error': 401}))
                self.assertEqual(self.request('POST', path + 'synthetic-person-a', headers=headers),
                                 (405, {'error': 405}))
        self.assertEqual(self.ledger.counts(), [0, 0, 0])

    def test_referral_requires_permission_on_acceptance_and_replay(self):
        self.prepare_referral()
        event = self.referral()
        denied = (403, {'error': 403})
        self.assertEqual(self.send_event(self.referral(feedback_ref='synthetic-feedback-missing')), denied)
        self.assertEqual(self.send_event(self.referral(person_ref='synthetic-person-b')), denied)
        self.assertEqual(self.send_event({**event, 'payload': {**event['payload'], 'followup_allowed': False}}),
                         denied)
        self.assertEqual(self.ledger.counts(), [0, 0, 0])
        status, receipt = self.send_event(event)
        self.assertEqual(status, 201)
        self.assertEqual(self.send_event(dict(reversed(list(event.items())))), (201, receipt))
        conflict = (409, {'error': 409, 'reason': 'idempotency_conflict'})
        self.assertEqual(self.send_event({**event, 'occurred_at': '2026-11-28T12:00:01Z'}), conflict)
        self.assertEqual(self.send_event(self.referral()), conflict)
        self.ledger.query("""
            UPDATE case_ledger.survey_followup_permissions
            SET revoked_at = clock_timestamp() WHERE feedback_ref = 'synthetic-feedback-a';
        """)
        self.assertEqual(self.send_event(event), denied)
        self.ledger.query("""
            UPDATE case_ledger.survey_followup_permissions
            SET revoked_at = NULL, expires_at = clock_timestamp() - interval '1 minute'
            WHERE feedback_ref = 'synthetic-feedback-a';
        """)
        self.assertEqual(self.send_event(event), denied)
        self.assertEqual(self.ledger.counts(), [1, 1, 1])
        self.assertEqual(self.ledger.query('SELECT count(*) FROM case_ledger.survey_referral_receipts;'), '1')

    def test_expiry_during_replay_denies_receipt_disclosure(self):
        self.prepare_referral()
        event = self.referral()
        self.assertEqual(self.send_event(event)[0], 201)
        self.ledger.query("""
            ALTER TABLE case_ledger.survey_referral_receipts RENAME TO synthetic_receipt_data;
            CREATE SEQUENCE case_ledger.synthetic_receipt_read;
            CREATE FUNCTION case_ledger.delay_synthetic_receipt_read(p_feedback text) RETURNS boolean
            LANGUAGE plpgsql VOLATILE AS $$
            BEGIN
                PERFORM nextval('case_ledger.synthetic_receipt_read');
                PERFORM pg_sleep_until(expires_at + interval '100 milliseconds')
                FROM case_ledger.survey_followup_permissions WHERE feedback_ref = p_feedback;
                RETURN true;
            END;
            $$;
            CREATE VIEW case_ledger.survey_referral_receipts AS
                SELECT * FROM case_ledger.synthetic_receipt_data
                WHERE case_ledger.delay_synthetic_receipt_read(feedback_ref);
            UPDATE case_ledger.survey_followup_permissions
                SET expires_at = clock_timestamp() + interval '4 seconds'
                WHERE feedback_ref = 'synthetic-feedback-a';
        """)
        self.assertEqual(self.send_event(event), (403, {'error': 403}))
        self.assertEqual(self.ledger.query('SELECT is_called FROM case_ledger.synthetic_receipt_read;'), 't')
        self.assertEqual(self.ledger.counts(), [1, 1, 1])

    def test_expiry_during_receipt_insert_rolls_back_entire_case(self):
        self.prepare_referral()
        event = self.referral()
        observed = self.request_after_grant_expiry(
            'survey_referral_receipts', 'survey_followup_permissions', lambda: self.send_event(event),
            lock_mode='SHARE',
        )
        self.assertEqual(observed, (403, {'error': 403}))
        self.assertEqual(self.ledger.counts(), [0, 0, 0])
        self.assertEqual(self.ledger.query('SELECT count(*) FROM case_ledger.survey_referral_receipts;'), '0')

    def test_referral_outbox_failure_rolls_back_and_retries_once(self):
        self.prepare_referral()
        event = self.referral()
        self.ledger.query("""
            CREATE FUNCTION case_ledger.fail_survey_outbox() RETURNS trigger
            LANGUAGE plpgsql AS $$
            BEGIN
                RAISE EXCEPTION 'Synthetic outbox failure';
            END;
            $$;
            CREATE TRIGGER fail_survey_outbox BEFORE INSERT ON case_ledger.outbox
                FOR EACH ROW EXECUTE FUNCTION case_ledger.fail_survey_outbox();
        """)
        self.assertEqual(self.send_event(event), (503, {'error': 503}))
        self.assertEqual(self.ledger.counts(), [0, 0, 0])
        self.assertEqual(self.ledger.query('SELECT count(*) FROM case_ledger.survey_referral_receipts;'), '0')
        self.ledger.query('DROP TRIGGER fail_survey_outbox ON case_ledger.outbox;')
        status, receipt = self.send_event(event)
        self.assertEqual(status, 201)
        self.assertEqual(self.send_event(event), (201, receipt))
        self.assertEqual(self.ledger.counts(), [1, 1, 1])

    def test_signature_and_schema_rejected_without_durable_effects(self):
        event = self.referral()
        self.assertEqual(self.send_event(event, '0' * 64), (401, {'error': 401}))
        schema = load_contract('survey-events')
        invalid_events = (
            {**event, 'schema_version': '2.0'},
            {**event, 'source_system': 'ems'},
            {**event, 'occurred_at': '2026-02-30T12:00:00Z'},
            {**event, 'occurred_at': '2016-12-31T23:59:60Z'},
            {**event, 'occurred_at': '0000-01-01T00:00:00Z'},
            {**event, 'payload': {**event['payload'], 'followup_allowed': 'true'}},
            {key: value for key, value in event.items() if key != 'subject_ref'},
        )
        for invalid in invalid_events:
            with self.subTest(event=invalid):
                self.assertFalse(matches(schema, invalid))
                self.assertEqual(self.send_event(invalid), (400, {'error': 400}))
        duplicates = json.dumps(event).removesuffix('}') + ', "schema_version": "1.0"}'
        raw = duplicates.encode('utf-8')
        signature = hmac.new(SIGNING_KEY, raw, hashlib.sha256).hexdigest()
        self.assertEqual(self.request('POST', SURVEY, raw, {
            'Content-Type': 'application/json', 'X-Synthetic-Signature': signature,
        }), (400, {'error': 400}))
        self.assertEqual(self.ledger.counts(), [0, 0, 0])

    def test_api_role_only_has_the_scoped_connector_command(self):
        self.prepare_referral()
        self.assertEqual(self.ledger.query("""
            SELECT has_function_privilege('helpconnect_case_api',
                'case_ledger.accept_survey_referral(jsonb)', 'EXECUTE')
                AND NOT has_table_privilege('helpconnect_case_api',
                    'case_ledger.survey_followup_permissions', 'SELECT, INSERT, UPDATE, DELETE')
                AND NOT has_table_privilege('helpconnect_case_api',
                    'case_ledger.survey_referral_receipts', 'SELECT, INSERT, UPDATE, DELETE');
        """), 't')

    def test_populated_restore_preserves_referral_receipt_and_case(self):
        self.prepare_referral()
        event = self.referral()
        status, receipt = self.send_event(event)
        self.assertEqual(status, 201)
        restored = f't007_restore_{uuid4().hex}'
        self.ledger.query(f'CREATE DATABASE {restored};')
        self.addCleanup(self.ledger.query, f'DROP DATABASE {restored} WITH (FORCE);')
        docker = ['docker', 'exec', '-i', 'helpconnect-t004-pg']
        dump = subprocess.run(docker + ['pg_dump', '-Fc', '-U', 'helpconnect_t004', '-d', self.ledger.database],
                              capture_output=True, timeout=15, check=True)
        subprocess.run(docker + ['pg_restore', '--exit-on-error', '-U', 'helpconnect_t004', '-d', restored],
                       input=dump.stdout, capture_output=True, timeout=15, check=True)
        self.start_server(connectors='1', database=restored)
        self.assertEqual(self.send_event(event), (201, receipt))
        result = test_case_api.ledger_fixture.psql("""
            SELECT (SELECT count(*) FROM case_ledger.cases),
                (SELECT count(*) FROM case_ledger.audit),
                (SELECT count(*) FROM case_ledger.outbox),
                (SELECT count(*) FROM case_ledger.survey_referral_receipts);
        """, database=restored)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), '1|1|1|1')

    def test_schema_reversal_protects_populated_receipts(self):
        self.ledger.query(REFERRAL_SCHEMA.read_text(encoding='utf-8'))
        rollback = Path('db/rollback/014_synthetic_survey_referrals.sql').read_text(encoding='utf-8')
        self.ledger.query(rollback)
        self.assertEqual(self.ledger.query("""
            SELECT to_regclass('case_ledger.survey_referral_receipts') IS NULL;
        """), 't')
        self.prepare_referral()
        status, _ = self.send_event(self.referral())
        self.assertEqual(status, 201)
        result = self.ledger.run_sql(rollback)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Synthetic survey data must be preserved before rollback', result.stderr)
        self.assertEqual(self.ledger.counts(), [1, 1, 1])
        self.assertEqual(self.ledger.query('SELECT count(*) FROM case_ledger.survey_referral_receipts;'), '1')
