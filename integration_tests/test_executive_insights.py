"""SC-22/SC-23 through the loopback executive report."""
import json
from pathlib import Path
from threading import Thread
import unittest
from unittest.mock import patch

import test_case_api as api


class ExecutiveReportTest(unittest.TestCase):
    request = api.CaseApiTest.request
    create_ledger = api.CaseApiTest.create_ledger
    path = '/analytics/executive?service=general&period=2024'

    def setUp(self):
        from app.case_api import make_server

        self.ledger = self.create_ledger()
        with patch.dict('os.environ', HELP_SYNTHETIC_INTAKE='1'):
            self.server = make_server(self.ledger.database, port=0, executive_insights=True)
        self.addCleanup(self.server.server_close)
        thread = Thread(target=self.server.serve_forever)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)

    def test_sc22_authorisation_and_query_boundaries(self):
        self.assertEqual(self.request('GET', self.path)[0], 401)
        self.assertEqual(self.request('GET', self.path, token='synthetic-agent')[0], 403)
        self.assertEqual(self.request('GET', self.path + '&requester=one', token='synthetic-executive')[0], 400)
        self.assertEqual(self.request('GET', '/cases', token='synthetic-executive')[0], 401)

    def migrate(self):
        for migration in ('018_executive_insights', '023_executive_intake_and_survey'):
            self.ledger.query(Path(f'db/migrations/{migration}.sql').read_text(encoding='utf-8'))

    def add_period(self, year, population, people, *, repeats=1, restricted=0):
        self.ledger.query(f"""
            INSERT INTO case_ledger.executive_population VALUES ({year}, 'general', {population});
            WITH inserted AS (
                INSERT INTO case_ledger.cases
                    (accepted_by, requester_ref, source_system, source_context, idempotency_key,
                     route_ref, submission, osc_owner_ref, data_classification)
                SELECT 'synthetic-agent', 'synthetic-person-' || i, 'help-connect', 'local',
                    '{year}-' || i || '-' || j, 'synthetic-route',
                    '{{"category":"general","text":"synthetic confidential narrative"}}',
                    'synthetic-osc-queue', CASE WHEN i > {people} THEN 'restricted' ELSE 'internal' END
                FROM generate_series(1,{people + restricted}) i, generate_series(1,{repeats}) j
                RETURNING id
            )
            INSERT INTO case_ledger.audit
                (case_id, actor_ref, acting_role, source_system, correlation_id, new_status,
                 policy_version, reason, occurred_at)
            SELECT id, 'synthetic-agent', 'agent', 'help-connect', gen_random_uuid(), 'NEW',
                'fixture-v1', 'case accepted', '{year}-09-01 00:00:00+08'
            FROM inserted;
        """)

    def report(self):
        status, report = self.request('GET', self.path, token='synthetic-executive')
        self.assertEqual(status, 200, report)
        return report

    def test_sc22_small_intersection_counts_people_and_omits_restricted_records(self):
        self.migrate()
        self.add_period(2024, 100, 2, repeats=4, restricted=5)
        report = self.report()
        self.assertEqual(report['observation'], {'state': 'unavailable'})
        self.assertEqual(report['forecast'], {'state': 'insufficient_data'})
        self.assertNotIn('synthetic-person', json.dumps(report))
        self.assertNotIn('narrative', json.dumps(report))

    def test_sc23_estimate_pools_three_consecutive_releasable_septembers(self):
        self.migrate()
        self.add_period(2022, 100, 10)
        self.add_period(2024, 200, 40, restricted=4)
        report = self.report()
        self.assertEqual(report['forecast'], {'state': 'insufficient_data'})
        self.assertEqual(report['observation']['cases'], 40)
        self.add_period(2023, 50, 5)
        forecast = self.report()['forecast']
        self.assertEqual(forecast['state'], 'estimated')
        self.assertEqual(forecast['academic_year'], 2025)
        self.assertEqual(forecast['cases_per_100'], 15.71)
        self.assertEqual(forecast['observed_range_per_100'], [10, 20])
        self.assertEqual([(s['academic_year'], s['cases'], s['population']) for s in forecast['samples']],
                         [(2022, 10, 100), (2023, 5, 50), (2024, 40, 200)])
        self.assertIn('acceptance audit', self.report()['provenance'])

    def test_sc22_outcome_requires_releasable_group_and_complement_at_period_end(self):
        self.migrate()
        self.add_period(2024, 25, 7)
        self.assertEqual(self.report()['observation']['outcomes'], {'state': 'unavailable'})
        self.ledger.query("""
            INSERT INTO case_ledger.audit
                (case_id, actor_ref, acting_role, source_system, correlation_id, new_status,
                 policy_version, reason, occurred_at)
            SELECT id, 'synthetic-supervisor', 'supervisor', 'help-connect', gen_random_uuid(),
                'CLOSED_RESOLVED', 'fixture-v1', 'verified closure',
                CASE WHEN requester_ref = 'synthetic-person-4' THEN '2024-10-01 00:00+08'::timestamptz
                     ELSE '2024-09-30 23:59+08'::timestamptz END
            FROM case_ledger.cases WHERE requester_ref IN
                 ('synthetic-person-1','synthetic-person-2','synthetic-person-3','synthetic-person-4')
        """)
        self.assertEqual(self.report()['observation']['outcomes'],
                         {'state': 'observed', 'closed_resolved': 3, 'other': 4})

    def test_sc22_rollback_keeps_case_ledger_and_denies_direct_population_reads(self):
        self.migrate()
        self.add_period(2024, 50, 6)
        from app.case_api import ApiError, postgres_fixture

        with self.assertRaises(ApiError):
            postgres_fixture(self.ledger.database,
                             'SELECT to_jsonb(p) FROM case_ledger.executive_population p', {})
        for migration in ('023_executive_intake_and_survey', '018_executive_insights'):
            self.ledger.query(Path(f'db/rollback/{migration}.sql').read_text(encoding='utf-8'))
        self.assertEqual(self.request('GET', self.path, token='synthetic-executive')[0], 503)
        self.assertEqual(self.ledger.counts(), [6, 6, 0])
        self.migrate()
        self.assertEqual(self.report()['observation'], {'state': 'unavailable'})

    def test_sc22_current_intake_and_legacy_moodle_count_once(self):
        from test_t006_intake import IntakeJourneyTest

        IntakeJourneyTest.apply_intake_migrations(self, self.ledger)
        self.migrate()
        self.add_period(2024, 100, 3)
        self.ledger.query("""
            UPDATE case_ledger.executive_population SET service = 'moodle-access';
            UPDATE case_ledger.cases SET submission = '{"category":"moodle-access"}';
            CREATE FUNCTION public.fixture_acceptance_clock() RETURNS trigger
            LANGUAGE plpgsql AS $$ BEGIN
                NEW.occurred_at := '2024-09-08 10:00+08';
                RETURN NEW;
            END $$;
            CREATE TRIGGER fixture_acceptance_clock BEFORE INSERT ON case_ledger.audit
                FOR EACH ROW WHEN (NEW.reason = 'case accepted')
                EXECUTE FUNCTION public.fixture_acceptance_clock();
            CREATE TRIGGER fixture_acceptance_clock BEFORE INSERT ON case_ledger.outbox
                FOR EACH ROW WHEN (NEW.event_type = 'case.accepted')
                EXECUTE FUNCTION public.fixture_acceptance_clock();
        """)
        for service in ('moodle', 'student-portal'):
            request = dict(token='synthetic-a', key=service, body={
                'category': 'access', 'text': 'Synthetic service question', 'answers': {'affected_service': service}})
            receipt = self.request('POST', '/intake/cases', **request)
            self.assertEqual(receipt[0], 201, receipt)
            self.assertEqual(self.request('POST', '/intake/cases', **request), receipt)
        paired = self.ledger.query("""
            SELECT count(*) FROM case_ledger.outbox e JOIN case_ledger.audit a
              ON a.case_id = e.subject_ref AND a.correlation_id = e.correlation_id
             AND a.occurred_at = e.occurred_at
            WHERE e.event_type = 'case.accepted' AND a.reason = 'case accepted';
        """)
        self.assertEqual(paired, '2')
        self.path = '/analytics/executive?service=moodle-access&period=2024'
        self.assertEqual(self.report()['observation']['cases'], 4)

    def test_sc22_feedback_response_count_requires_publishable_survey_sample(self):
        self.migrate()
        self.add_period(2024, 100, 5)
        self.assertEqual(self.report()['feedback'], {'state': 'insufficient_data'})
        self.ledger.query("""
            INSERT INTO case_ledger.executive_survey_sample VALUES (2024, 'general', 20, 2, 9);
        """)
        self.assertEqual(self.report()['feedback'], {'state': 'insufficient_data'})
        self.ledger.query("""
            UPDATE case_ledger.executive_survey_sample SET respondents = 5, invited = 7;
        """)
        self.assertEqual(self.report()['feedback'], {'state': 'insufficient_data'})
        self.ledger.query("UPDATE case_ledger.executive_survey_sample SET invited = 20;")
        self.assertEqual(self.report()['feedback'], {
            'state': 'observed', 'response_count': 9, 'provenance': 'Synthetic aggregate Survey sample'})

    def test_sc22_populated_018_upgrades_and_downgrades_without_losing_inputs(self):
        before = Path('db/migrations/018_executive_insights.sql').read_text(encoding='utf-8')
        self.ledger.query(before)
        self.add_period(2024, 100, 5)
        original = self.report()
        self.assertEqual(original['observation']['population'], 100)
        self.assertNotIn('feedback', original)

        forward = Path('db/migrations/023_executive_intake_and_survey.sql').read_text(encoding='utf-8')
        reverse = Path('db/rollback/023_executive_intake_and_survey.sql').read_text(encoding='utf-8')
        self.ledger.query(forward)
        self.ledger.query("INSERT INTO case_ledger.executive_survey_sample VALUES (2024,'general',30,5,9);")
        upgraded = self.report()
        self.assertEqual(upgraded['observation'], original['observation'])
        self.assertEqual(upgraded['feedback']['response_count'], 9)
        self.ledger.query(reverse)
        self.assertEqual(self.report(), original)
        self.assertEqual(self.ledger.query("SELECT has_table_privilege('helpconnect_case_api', "
                                         "'case_ledger.executive_survey_sample', 'SELECT');"), 'f')
        self.assertEqual(self.ledger.counts(), [5, 5, 0])
        self.ledger.query(forward)
        self.assertEqual(self.report(), upgraded)
