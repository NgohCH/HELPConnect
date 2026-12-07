"""SC-02/14/21 on one schema, listener and local notification worker."""
from pathlib import Path
import unittest
from unittest.mock import patch

import test_case_api
import test_t007_connectors
from app.notification_worker import deliver_next


class IntegratedJourneyTest(unittest.TestCase):
    request = test_case_api.CaseApiTest.request

    def test_moodle_intake_on_full_schema_is_ready_and_delivers_once(self):
        ledger = test_case_api.CaseApiTest.create_ledger(self)
        for path in sorted(Path('db/migrations').glob('*.sql')):
            # create_ledger supplies migrations 001–003 and the common acceptance upgrade 017.
            if int(path.name[:3]) not in (1, 2, 3, 17):
                ledger.query(path.read_text(encoding='utf-8'))

        with patch.dict('os.environ', HELP_SYNTHETIC_INTAKE='1', HELP_SYNTHETIC_CONNECTORS='1'):
            self.server = test_case_api.CaseApiTest.start_api(self, ledger.database)
        self.assertEqual(self.request('GET', '/health/ready'), (200, {'status': 'ready'}))
        create = dict(token='synthetic-a', key='integrated-moodle',
                      body={'text': 'Synthetic Moodle access', 'category': 'access',
                            'answers': {'affected_service': 'moodle'}})
        submitted = self.request('POST', '/intake/cases', **create)
        self.assertEqual(submitted[0], 201)
        self.assertEqual(self.request('POST', '/intake/cases', **create), submitted)
        ref = submitted[1]['id']
        self.assertEqual(self.request('GET', f'/intake/cases/{ref}', token='synthetic-a')[0], 200)
        self.assertEqual(self.request('GET', f'/cases/{ref}/workflow', token='synthetic-agent')[0], 404)
        self.assertEqual(self.request('GET', '/api/v1/integrations/ems/context/synthetic-person-a',
                                      token='synthetic-ems-read-a')[0], 200)
        self.assertEqual(deliver_next(ledger.database)['state'], 'delivered')
        self.assertEqual(deliver_next(ledger.database), {'state': 'idle'})
        self.assertEqual(ledger.counts(), [1, 1, 1])

        ledger.query("""
            INSERT INTO case_ledger.intake_routes
                (source_system, route_ref, data_classification, osc_owner_ref, policy_version, enabled)
            VALUES ('survey-platform', 'synthetic-survey-referral', 'internal',
                    'synthetic-osc-queue', 'synthetic-survey-v1', true);
            INSERT INTO case_ledger.survey_followup_permissions (feedback_ref, person_ref, expires_at)
            VALUES ('synthetic-feedback-a', 'synthetic-person-a', clock_timestamp() + interval '1 hour');
        """)
        # Use the connector helper's raw signed HTTP body on the same live listener.
        connector = test_t007_connectors.ConnectorTest()
        connector.server = self.server
        event = connector.referral()
        referral = connector.send_event(event)
        self.assertEqual(referral[0], 201)
        self.assertNotEqual(referral[1]['id'], ref)
        self.assertEqual(connector.send_event(event), referral)
        self.assertEqual(ledger.counts(), [2, 2, 2])
        self.assertEqual(ledger.query('SELECT count(*) FROM case_ledger.survey_referral_receipts;'), '1')
        # T-008 permits only HELP Connect origin, even for a signed Survey referral.
        self.assertEqual(deliver_next(ledger.database), {'state': 'idle'})
        self.assertEqual(ledger.query('SELECT case_id FROM case_ledger.notification_fixture_receipts;'), ref)
