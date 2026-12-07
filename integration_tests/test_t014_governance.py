"""SC-24 through the loopback case API on a disposable ledger clone."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Thread
import unittest

from app.case_api import make_server
import test_case_api as api


class GovernanceTest(unittest.TestCase):
    create_ledger = api.CaseApiTest.create_ledger
    request = api.CaseApiTest.request
    create_case = api.CaseApiTest.create_case

    def setUp(self):
        self.ledger = self.create_ledger()
        self.ledger.query(Path('db/migrations/019_synthetic_governance.sql').read_text(encoding='utf-8'))
        self.server = make_server(self.ledger.database, port=0, local_governance=True)
        self.addCleanup(self.server.server_close)
        thread = Thread(target=self.server.serve_forever)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)
        self.case = self.create_case()
        self.enrol(self.case)

    def enrol(self, case):
        self.ledger.query("""
            INSERT INTO case_ledger.synthetic_retention_records
                (case_id, operator_ref, purpose, payload, dispose_after)
            VALUES (:'case', 'synthetic-osc-agent', 'synthetic-record-review', 'synthetic-sample', now());
        """, case=case)

    def call(self, suffix='exports', *, case=None, token='synthetic-agent',
             purpose='synthetic-record-review', key='synthetic-key'):
        return self.request('DELETE' if suffix == 'retention-record' else 'POST',
                            f'/cases/{case or self.case}/{suffix}', token=token,
                            body={'purpose': purpose}, key=key)

    def audit(self):
        return self.ledger.query("""
            SELECT action || ':' || count(*) FROM case_ledger.synthetic_governance_audit
            GROUP BY action ORDER BY action;
        """).splitlines()

    def test_sc24_scoped_export(self):
        with ThreadPoolExecutor(2) as pool:
            first, second = list(pool.map(lambda _: self.call(), range(2)))
        self.assertEqual(first, second)
        status, receipt = first
        self.assertEqual(status, 201, receipt)
        path = f"exports/{receipt['id']}/download"
        self.assertEqual(self.call(path), (200, {'record': 'synthetic-sample'}))
        restricted = self.create_case(category='grievance')
        self.enrol(restricted)
        for options in ({'purpose': 'other'}, {'token': 'synthetic-a'},
                        {'case': restricted}, {'case': self.create_case(key='unregistered')}):
            self.assertEqual(self.call(**options)[0], 404)
            self.assertEqual(self.call(path, **options)[0], 404)
            self.assertEqual(self.call('retention-record', **options)[0], 404)
        self.ledger.query("UPDATE case_ledger.synthetic_retention_records SET enabled=false WHERE case_id=:'case'",
                          case=self.case)
        self.assertEqual(self.call(path)[0], 404)
        self.assertEqual(self.audit(), ['created:1', 'downloaded:1'])

    def test_sc24_expired_export(self):
        status, receipt = self.call()
        self.assertEqual(status, 201)
        self.ledger.query("UPDATE case_ledger.synthetic_exports SET expires_at=now() WHERE id=:'id'", id=receipt['id'])
        for _ in range(2):
            self.assertEqual(self.call(f"exports/{receipt['id']}/download")[0], 410)
        self.assertEqual(self.call()[0], 410)
        self.assertEqual(self.audit(), ['created:1', 'expired:1'])

    def test_sc24_per_record_hold_schedule_and_disposal(self):
        status, receipt = self.call()
        self.assertEqual(status, 201)
        path = f"exports/{receipt['id']}/download"
        for policy in ("legal_hold=true", "legal_hold=false, dispose_after=now() + interval '1 day'"):
            self.ledger.query(f"UPDATE case_ledger.synthetic_retention_records SET {policy} WHERE case_id=:'case'",
                              case=self.case)
            self.assertEqual(self.call('retention-record')[0], 404)
            self.assertEqual(self.call(path), (200, {'record': 'synthetic-sample'}))
        other = self.create_case(key='second-record')
        self.enrol(other)
        self.ledger.query("UPDATE case_ledger.synthetic_retention_records SET dispose_after=now() WHERE case_id=:'case'",
                          case=self.case)
        with ThreadPoolExecutor(2) as pool:
            replies = list(pool.map(lambda _: self.call('retention-record'), range(2)))
        self.assertEqual(replies, [(200, {'disposed': True})] * 2)
        self.assertEqual(self.call()[0], 404)
        self.assertEqual(self.call(path)[0], 404)
        self.assertEqual(self.audit(), ['created:1', 'disposed:1', 'downloaded:2'])
        self.assertEqual(self.ledger.query("SELECT payload IS NULL FROM case_ledger.synthetic_retention_records "
                                         "WHERE case_id=:'case'", case=self.case), 't')
        self.assertEqual(self.call(case=other)[0], 201)
        self.assertEqual(self.request('GET', f'/cases/{self.case}', token='synthetic-a')[0], 200)

    def test_sc24_rollback_preserves_populated_records_and_clean_schema_reinstalls(self):
        rollback = Path('db/rollback/019_synthetic_governance.sql').read_text(encoding='utf-8')
        self.assertIn('Governance records present', self.ledger.run_sql(rollback).stderr)
        self.assertEqual(self.call()[0], 201)
        other = self.create_ledger()
        migration = Path('db/migrations/019_synthetic_governance.sql').read_text(encoding='utf-8')
        other.query(migration)
        other.query(rollback)
        self.assertEqual(other.query("SELECT to_regclass('case_ledger.synthetic_exports') IS NULL"), 't')
        other.query(migration)

    def test_sc24_receipt_does_not_serve_later_payload(self):
        receipt = self.call()[1]
        self.ledger.query("UPDATE case_ledger.synthetic_retention_records SET payload='synthetic-replacement' "
                          "WHERE case_id=:'case'", case=self.case)
        self.assertEqual(self.call(f"exports/{receipt['id']}/download")[0], 404)
        self.assertEqual(self.call()[0], 404)
        refreshed = self.call(key='reissued')[1]
        self.assertEqual(self.call(f"exports/{refreshed['id']}/download"),
                         (200, {'record': 'synthetic-replacement'}))

    def test_sc24_operator_records_unobserved_expiry_after_disposal_once(self):
        receipt = self.call()[1]
        self.assertEqual(self.call('retention-record')[0], 200)
        self.ledger.query("UPDATE case_ledger.synthetic_exports SET expires_at=now() WHERE id=:'id'", id=receipt['id'])
        def sweep(token):
            return self.request('POST', '/governance/export-expiry', token=token, body={})
        self.assertEqual(sweep('synthetic-agent')[0], 404)
        self.assertEqual(sweep('synthetic-supervisor'), (200, {'recorded': 1}))
        self.assertEqual(sweep('synthetic-supervisor'), (200, {'recorded': 0}))
        self.assertEqual(self.audit(), ['created:1', 'disposed:1', 'expired:1'])

    def test_sc24_audit_storage_failure_rolls_back_disposal_and_refuses_content(self):
        receipt = self.call()[1]
        self.ledger.query("""
            ALTER TABLE case_ledger.synthetic_governance_audit ADD CHECK (action = 'created');
        """)
        self.assertEqual(self.call(f"exports/{receipt['id']}/download"), (503, {'error': 503}))
        self.assertEqual(self.call('retention-record'), (503, {'error': 503}))
        self.assertEqual(self.ledger.query("SELECT payload FROM case_ledger.synthetic_retention_records "
                                          "WHERE case_id=:'case'", case=self.case), 'synthetic-sample')
        self.assertEqual(self.audit(), ['created:1'])

    def test_sc24_disposal_receipt_requires_exact_stored_transition(self):
        # Model a storage schema which cannot faithfully record the transition instant.
        self.ledger.query("""
            ALTER TABLE case_ledger.synthetic_retention_records
                ALTER COLUMN disposed_at TYPE date USING disposed_at::date;
        """)
        self.assertEqual(self.call('retention-record'), (503, {'error': 503}))
        self.assertEqual(self.ledger.query("SELECT payload FROM case_ledger.synthetic_retention_records "
                                          "WHERE case_id=:'case'", case=self.case), 'synthetic-sample')
        self.assertEqual(self.audit(), [])

    def test_sc24_sweep_is_bounded_and_legacy_receipts_stay_unavailable(self):
        receipt = self.call()[1]
        self.ledger.query("""
            UPDATE case_ledger.synthetic_exports SET payload_digest=NULL WHERE id=:'id';
            INSERT INTO case_ledger.synthetic_exports(case_id,actor_ref,purpose,request_key,expires_at)
                SELECT case_id,actor_ref,purpose,'synthetic-expiry-' || i,now() - interval '1 hour'
                FROM case_ledger.synthetic_exports CROSS JOIN generate_series(1,33) i WHERE id=:'id';
        """, id=receipt['id'])
        self.ledger.query(Path('db/migrations/019_synthetic_governance.sql').read_text(encoding='utf-8'))
        self.assertEqual(self.call(f"exports/{receipt['id']}/download")[0], 404)
        self.assertEqual(self.call()[0], 404)
        for count in (32, 1, 0):
            self.assertEqual(self.request('POST', '/governance/export-expiry', token='synthetic-supervisor',
                                          body={}), (200, {'recorded': count}))
        self.assertEqual(self.audit(), ['created:1', 'expired:33'])
