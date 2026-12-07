"""T-023 role screen and authentication contract."""
import unittest

import test_manager_reporting as manager_test


class ReportingViewsTest(unittest.TestCase):
    setUp = manager_test.ManagerReportTest.setUp
    request = manager_test.ManagerReportTest.request
    manager = manager_test.ManagerReportTest.manager

    def test_t023_role_shells_have_no_private_content_and_require_signin(self):
        for path in ('/reporting/manager','/reporting/executive'):
            status, markup = self.request('GET', path)
            self.assertEqual(status, 200)
            self.assertIn(b'role-signin', markup)
            self.assertIn(b'/reporting/reports.js', markup)
            self.assertNotIn(b'fixture private text', markup)
        self.assertEqual(self.request('GET','/reports/operations')[0],401)
        self.assertEqual(self.request('GET','/analytics/executive?service=general&period=2024',
                                      token=self.manager)[0],403)
