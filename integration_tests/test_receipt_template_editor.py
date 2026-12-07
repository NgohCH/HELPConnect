"""COMM-01. A versioned service-admin edit changes only later acknowledgements."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import unittest

import test_service_settings


class ReceiptTemplateEditorTest(unittest.TestCase):
    create_ledger = test_service_settings.ServiceSettingsTest.create_ledger
    apply_intake_migrations = test_service_settings.ServiceSettingsTest.apply_intake_migrations
    start_intake = test_service_settings.ServiceSettingsTest.start_intake
    request = test_service_settings.ServiceSettingsTest.request
    endpoint = '/admin/receipt-template'
    admin = 'synthetic-service-admin'

    def setUp(self):
        test_service_settings.ServiceSettingsTest.setUp(self)
        for name in ('046_initial_acknowledgement', '049_receipt_template_editor'):
            self.ledger.query(Path(f'db/migrations/{name}.sql').read_text(encoding='utf-8'))

    def edit(self, key, body, version=1, token=None):
        return self.request('POST', self.endpoint, token=token or self.admin, key=key,
                            body={'body': body, 'expected_version': version})

    def test_comm01_scoped_versioned_template_and_rollback(self):
        rollback = Path('db/rollback/049_receipt_template_editor.sql').read_text(encoding='utf-8')
        self.ledger.query(rollback)
        self.ledger.query(Path('db/migrations/049_receipt_template_editor.sql').read_text(encoding='utf-8'))
        first = self.request('GET', self.endpoint, token=self.admin)
        self.assertEqual((first[0], first[1]['version']), (200, 1))
        for token in ('synthetic-a', 'synthetic-agent'):
            self.assertEqual(self.request('GET', self.endpoint, token=token)[0], 403)
            self.assertEqual(self.edit('denied', first[1]['body'], token=token)[0], 403)
        self.assertEqual(self.edit('invalid', '{reference}')[0], 400)
        self.assertEqual(self.edit('invalid', '{next_step}')[0], 400)
        options = ['Case {reference}. {next_step}', 'Thank you. {next_step} Case {reference}.']
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(lambda body: self.edit(body[:4], body), options))
        self.assertCountEqual([status for status, _ in outcomes], [200, 409])
        winner = next(data for status, data in outcomes if status == 200)
        key = winner['body'][:4]
        self.assertEqual(self.edit(key, winner['body']), (200, winner))
        self.assertEqual(self.edit(key, 'Receipt {reference}. {next_step}')[0], 409)
        self.assertEqual(winner['version'], 2)
        self.assertIn('Preserve receipt template versions', self.ledger.run_sql(rollback).stderr)
        self.assertEqual(self.request('GET', self.endpoint, token=self.admin), (200, winner))
        self.assertEqual(self.ledger.query("SELECT count(*) FROM case_ledger.service_admin_actions "
                                         "WHERE action='receipt-template' AND actor_ref='synthetic-service-admin'"), '1')
