"""SC-02/14 receipt acknowledgements across an upgrade of the synthetic ledger."""
from pathlib import Path
from unittest import TestCase

import test_case_api
import test_t006_intake
import test_t007_connectors


class ReceiptUpgradeTest(TestCase):
    create_ledger = test_case_api.CaseApiTest.create_ledger
    prepare_referral = test_t007_connectors.ConnectorTest.prepare_referral
    event = test_t007_connectors.ConnectorTest.event
    referral = test_t007_connectors.ConnectorTest.referral
    send_event = test_t007_connectors.ConnectorTest.send_event
    request = test_t007_connectors.ConnectorTest.request

    def setUp(self):
        self.ledger = self.create_ledger()
        test_t006_intake.IntakeJourneyTest.apply_intake_migrations(self, self.ledger)
        self.prepare_referral()

    def upgrade(self):
        for script in sorted(Path('db/migrations').glob('*.sql')):
            if int(script.name[:3]) in (15, 16, 21):
                self.ledger.query(script.read_text(encoding='utf-8'))

    def test_student_lookup_and_retirement_withhold_historically_incomplete_case(self):
        test_t006_intake.IntakeJourneyTest.start_intake(self, self.ledger.database)
        def intake(method, path, **kwargs):
            return test_case_api.CaseApiTest.request(self, method, path, token='synthetic-a', key='upgrade', **kwargs)
        body = {'text': 'Synthetic receipt recovery', 'category': 'general', 'answers': {}}
        self.assertEqual(intake('POST', '/intake/cases', body=body)[0], 201)
        self.ledger.query('DELETE FROM case_ledger.outbox;')
        self.upgrade()
        for method, options in [('GET', {}), ('POST', {'body': {}})]:
            with self.subTest(method=method):
                self.assertEqual(intake(method, '/intake/receipt', **options), (503, {'error': 503}))
        self.assertEqual(self.ledger.counts(), [1, 1, 0])
        self.assertEqual(self.ledger.query('SELECT count(*) FROM case_ledger.retired_intake_attempts;'), '0')

    def test_survey_replay_withholds_historically_incomplete_case(self):
        test_t007_connectors.ConnectorTest.start_server(self, connectors='1')
        event = self.referral()
        self.assertEqual(self.send_event(event)[0], 201)
        self.ledger.query('DELETE FROM case_ledger.outbox;')
        self.upgrade()
        self.assertEqual(self.send_event(event), (503, {'error': 503}))
        self.assertEqual(self.ledger.counts(), [1, 1, 0])

    def test_survey_missing_receipt_rolls_back_then_retry_delivers_same_reference(self):
        self.upgrade()
        test_t007_connectors.ConnectorTest.start_server(self, connectors='1')
        event = self.referral()
        self.ledger.query('''
            CREATE FUNCTION case_ledger.suppress_fixture_receipt() RETURNS trigger
            LANGUAGE plpgsql AS $$ BEGIN RETURN NULL; END; $$;
            CREATE TRIGGER suppress_fixture_receipt BEFORE INSERT ON case_ledger.survey_referral_receipts
            FOR EACH ROW EXECUTE FUNCTION case_ledger.suppress_fixture_receipt();
        ''')
        self.assertEqual(self.send_event(event), (503, {'error': 503}))
        self.assertEqual(self.ledger.counts(), [0, 0, 0])
        self.assertEqual(self.ledger.query('SELECT count(*) FROM case_ledger.survey_referral_receipts;'), '0')
        self.ledger.query('DROP TRIGGER suppress_fixture_receipt ON case_ledger.survey_referral_receipts;')
        accepted = self.send_event(event)
        self.assertEqual(accepted[0], 201)
        self.assertEqual(self.send_event(event), accepted)
        self.assertEqual(self.ledger.counts(), [1, 1, 1])
        self.assertEqual(self.ledger.query('SELECT count(*) FROM case_ledger.survey_referral_receipts;'), '1')
