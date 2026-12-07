"""BI-01 and OPS-02 through the local manager report entry."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Thread
import unittest
from unittest.mock import patch

import test_case_api


class ManagerReportTest(unittest.TestCase):
    request = test_case_api.CaseApiTest.request
    window = '?from=2024-09-01&until=2024-09-03'
    base = '/reports/manager'
    manager = 'synthetic-supervisor'

    def setUp(self):
        from app.case_api import make_server

        self.ledger = test_case_api.CaseApiTest.create_ledger(self)
        with patch.dict('os.environ', HELP_SYNTHETIC_INTAKE='1'):
            self.server = make_server(self.ledger.database, port=0, manager_reporting=True, executive_insights=True)
        self.addCleanup(self.server.server_close)
        thread = Thread(target=self.server.serve_forever)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)

    def test_bi01_scoped_roles_and_bounded_window(self):
        for suffix in ('', '/cases', '/export'):
            method = 'POST' if suffix == '/export' else 'GET'
            self.assertEqual(self.request(method, self.base + suffix + self.window)[0], 401)
            self.assertEqual(self.request(method, self.base + suffix + self.window, token='synthetic-a')[0], 403)
        for query in ('?from=now', self.window + '&queue=restricted', self.window + '&from=2024-09-01',
                      '?from=2024-09-03&until=2024-09-01', '?from=2020-01-01&until=2024-01-01'):
            self.assertEqual(self.request('GET', self.base + query, token=self.manager)[0], 400)

    def migrate(self, *, through=36):
        for migration in sorted(Path('db/migrations').glob('*.sql')):
            if 3 < int(migration.name[:3]) <= through and int(migration.name[:3]) != 17:
                self.ledger.query(migration.read_text(encoding='utf-8'))

    def measured_cases(self):
        self.ledger.query("""
            SET TIME ZONE 'Asia/Kuala_Lumpur';
            WITH fixtures(n, person, class, accepted) AS (VALUES
                (1,'one','internal','2024-08-31 23:00'),
                (2,'two','internal','2024-09-01 01:00'),
                (3,'two','internal','2024-09-02 00:00'),
                (4,'four','internal','2024-09-02 23:00'),
                (5,'one','restricted','2024-09-01 00:00'),
                (6,'five','internal','2024-09-03 00:00')),
            inserted AS (
                INSERT INTO case_ledger.cases
                    (accepted_by,requester_ref,source_system,source_context,idempotency_key,
                     route_ref,submission,osc_owner_ref,data_classification)
                SELECT person,person,'help-connect','synthetic-intake',n::text,'synthetic-route',
                    '{"category":"general","text":"fixture private text"}','synthetic-osc-queue',class
                FROM fixtures RETURNING id,idempotency_key
            )
            INSERT INTO case_ledger.audit
                (case_id,actor_ref,acting_role,source_system,correlation_id,new_status,policy_version,reason,occurred_at)
            SELECT id,person,'requester','help-connect',gen_random_uuid(),'NEW','fixture-v1','case accepted',
                   accepted::timestamptz FROM inserted JOIN fixtures ON n::text=idempotency_key;
            WITH events(n, prior, status, moment) AS (VALUES
                ('1','NEW','WAITING_USER','2024-09-01 00:00'),
                ('1','WAITING_USER','IN_PROGRESS','2024-09-01 02:00'),
                ('1','IN_PROGRESS','RESOLVED','2024-09-01 02:30'),
                ('1','RESOLVED','CLOSED_RESOLVED','2024-09-01 03:00'),
                ('1','CLOSED_RESOLVED','REOPENED','2024-09-02 00:00'),
                ('2','NEW','RESOLVED','2024-09-01 04:30'),
                ('2','RESOLVED','CLOSED_RESOLVED','2024-09-01 05:00'),
                ('3','NEW','CLOSED_UNRESOLVED','2024-09-02 01:00'))
            INSERT INTO case_ledger.audit
                (case_id,actor_ref,acting_role,source_system,correlation_id,previous_status,new_status,
                 policy_version,reason,occurred_at)
            SELECT id,'synthetic-supervisor','supervisor','help-connect',gen_random_uuid(),prior,events.status,
                   'fixture-v1','transition',moment::timestamptz
            FROM events JOIN case_ledger.cases ON idempotency_key=n;
            WITH messages(n,role,kind,moment) AS (VALUES
                ('2','agent','internal_note','2024-09-01 01:05'),
                ('2','agent','reply','2024-09-01 02:00'),
                ('3','agent','request_information','2024-09-02 00:30'),
                ('3','requester','reply','2024-09-02 00:35'))
            INSERT INTO case_ledger.case_messages(case_id,actor_ref,author_role,command_key,kind,body,recorded_at)
            SELECT id,'fixture-staff',role,kind,kind,'fixture private text',moment::timestamptz
            FROM messages JOIN case_ledger.cases ON idempotency_key=n;
        """)

    def test_bi01_worked_period_reconciles_historical_backlog_waits_and_response(self):
        self.migrate()
        self.measured_cases()
        code, report = self.request('GET', self.base + self.window, token=self.manager)
        self.assertEqual(code, 200, report)
        self.assertEqual((report['incoming'], report['backlog'], report['closure_events'],
                          report['reopen_events'], report['repeat_cases'], report['student_followups']),
                         (3, 2, 3, 1, 1, 1))
        self.assertEqual(report['first_response_seconds'], {'samples': 2, 'median': 2700, 'p90': 3420})
        self.assertEqual(report['resolution_seconds'], {'samples': 2, 'median': 12600, 'p90': 12600})
        self.assertEqual(report['age_seconds'], {'samples': 2, 'median': 90000, 'p90': 159120})
        self.assertEqual(report['wait_seconds']['WAITING_USER'], 7200)
        self.assertNotIn('fixture private text', str(report))

    def test_bi01_scoped_drilldown_and_export_recheck_same_population(self):
        self.migrate()
        self.measured_cases()
        self.ledger.query("""
            INSERT INTO case_ledger.manager_response_objectives VALUES ('general','2024-01-01',2700,'fixture-v1');
        """)
        status, report = self.request('GET', self.base + self.window, token=self.manager)
        self.assertEqual(status, 200)
        self.assertEqual(report['first_response_sla'], {'met': 1, 'missed': 2, 'pending': 0, 'unknown': 0})
        status, page = self.request('GET', self.base + '/cases' + self.window, token=self.manager)
        self.assertEqual(status, 200)
        self.assertEqual(page['total'], 4)
        self.assertEqual(sum(case['incoming'] for case in page['cases']), report['incoming'])
        self.assertEqual(sum(case['backlog'] for case in page['cases']), report['backlog'])
        self.assertEqual(report['by_service'], {'general': {'incoming': 3, 'backlog': 2}})
        scoped = self.base + '/export' + self.window
        def download(_):
            return self.request('POST', scoped, token=self.manager, key='local-export')
        with ThreadPoolExecutor(max_workers=2) as pool:
            first, second = pool.map(download, range(2))
        self.assertEqual(first, second)
        status, output = first
        self.assertEqual((status, output['report']), (200, report))
        self.assertEqual(self.request('POST', scoped, token=self.manager, key='local-export'), (200, output))
        self.assertEqual(self.request('POST', scoped, token='synthetic-agent', key='local-export')[0], 403)
        self.assertEqual(self.ledger.query('SELECT count(*) FROM case_ledger.manager_exports'), '1')
        self.ledger.query("UPDATE case_ledger.cases SET data_classification='restricted' WHERE idempotency_key='2';")
        self.assertEqual(self.request('POST', scoped, token=self.manager, key='local-export')[0], 409)
        self.assertEqual(self.request('GET', self.base + '/cases' + self.window, token=self.manager)[1]['total'], 3)
        status, empty = self.request('GET', self.base + self.window + '&service=missing', token=self.manager)
        self.assertEqual(status, 200)
        self.assertEqual(empty['first_response_seconds'], {'samples': 0, 'median': None, 'p90': None})

    def test_ops02_dated_observations_delivery_and_unknowns(self):
        from time import sleep
        from uuid import uuid4
        from app.notification_worker import deliver_next, recover_notification

        self.migrate()
        path = '/reports/operations'
        def read():
            status, result = self.request('GET', path, token=self.manager)
            self.assertEqual(status, 200, result)
            return result
        initial = read()
        self.assertEqual(initial['readiness']['state'], 'unknown')
        self.assertEqual(initial['submissions']['samples'], 0)
        self.assertIsNone(initial['submissions']['p99_ms'])
        self.assertEqual(self.request('GET','/health/ready')[0], 200)
        body = {'category':'general','answers':{},'text':'Synthetic help'}
        self.assertEqual(self.request('POST','/intake/cases',token='synthetic-a',key='one',body=body)[0],201)
        self.assertEqual(self.request('POST','/intake/cases',token='synthetic-a',key='one',
                                      body={**body,'text':'Synthetic changed'})[0],409)
        self.assertEqual(self.request('POST','/intake/cases',token='synthetic-a',key='private',
                                      body={**body,'category':'grievance'})[0],201)
        report = read()
        self.assertEqual(report['readiness']['state'], 'ready')
        self.assertTrue(report['readiness']['observed_at'])
        self.assertEqual((report['submissions']['samples'],report['submissions']['successful']), (2,1))
        self.assertGreaterEqual(report['submissions']['p99_ms'],report['submissions']['p95_ms'])
        self.assertEqual(report['delivery']['backlog'], 1)
        self.assertTrue(report['delivery']['observed_at'])
        event = self.ledger.query("SELECT e.event_id FROM case_ledger.outbox e JOIN case_ledger.cases c "
                                  "ON c.id=e.subject_ref WHERE c.idempotency_key='one' AND e.event_type='case.accepted'")
        for expected, delay in [('retry_wait',1.1),('retry_wait',2.1),('dead_letter',0)]:
            self.assertEqual(deliver_next(self.ledger.database,event_id=event,outcome='unavailable')['state'], expected)
            if delay:
                sleep(delay)
        failed = read()['delivery']
        self.assertEqual((failed['failed_attempts'],failed['dead_letter'],failed['recoveries']), (3,1,0))
        self.assertEqual(recover_notification(self.ledger.database,event,uuid4(),'provider_restored')['state'], 'scheduled')
        self.assertEqual(read()['delivery']['recoveries'], 1)
        self.assertEqual(deliver_next(self.ledger.database,event_id=event)['state'], 'delivered')
        # The worker can consume either submitted case first. Drain the remaining scoped event.
        self.assertEqual(deliver_next(self.ledger.database)['state'], 'delivered')
        report = read()
        self.assertEqual(report['delivery']['backlog'], 0)
        self.assertEqual(report['delivery']['delivered'], 1)
        self.assertTrue(report['delivery']['last_attempt_at'])

    def test_bi01_populated_rollback_retains_export_and_targets(self):
        self.migrate()
        self.measured_cases()
        self.ledger.query("INSERT INTO case_ledger.manager_response_objectives VALUES ('general','2024-01-01',3600,'v1')")
        path = self.base + '/export' + self.window
        before = self.request('POST', path, token=self.manager, key='retained')
        self.assertEqual(before[0], 200)
        self.ledger.query(Path('db/rollback/036_reconcile_manager_sources.sql').read_text(encoding='utf8'))
        self.assertEqual(self.request('GET', self.base + self.window, token=self.manager)[0], 503)
        self.ledger.query(Path('db/migrations/036_reconcile_manager_sources.sql').read_text(encoding='utf8'))
        self.assertEqual(self.request('POST', path, token=self.manager, key='retained'), before)
        self.ledger.query(Path('db/rollback/036_reconcile_manager_sources.sql').read_text(encoding='utf8'))
        self.ledger.query(Path('db/rollback/035_scoped_manager_assignments.sql').read_text(encoding='utf8'))
        self.assertEqual(self.request('GET', self.base + self.window, token=self.manager)[0], 503)
        self.ledger.query(Path('db/migrations/035_scoped_manager_assignments.sql').read_text(encoding='utf8'))
        self.assertEqual(self.request('POST', path, token=self.manager, key='retained'), before)
        self.ledger.query(Path('db/rollback/035_scoped_manager_assignments.sql').read_text(encoding='utf8'))
        self.ledger.query(Path('db/rollback/028_manager_reporting.sql').read_text(encoding='utf8'))
        self.assertEqual(self.request('GET', self.base + self.window, token=self.manager)[0], 503)
        self.ledger.query(Path('db/migrations/028_manager_reporting.sql').read_text(encoding='utf8'))
        self.ledger.query(Path('db/migrations/035_scoped_manager_assignments.sql').read_text(encoding='utf8'))
        self.assertEqual(self.request('POST', path, token=self.manager, key='retained'), before)
        self.assertEqual(self.ledger.query("SELECT count(*) FROM case_ledger.manager_exports"), '1')

    def test_bi01_asof_handoff_and_overlapping_department_counts_respect_queue(self):
        self.migrate()
        self.measured_cases()
        self.ledger.query("""
            SET TIME ZONE 'Asia/Kuala_Lumpur';
            WITH changes(n,queue,assignee,at_) AS (VALUES
                ('1','synthetic-osc-queue','synthetic-osc-agent','2024-09-01'),
                ('1','synthetic-osc-queue','synthetic-osc-agent-2','2024-09-02'),
                ('1','synthetic-osc-queue','synthetic-osc-agent','2024-09-03'),
                ('2','synthetic-restricted-osc','synthetic-restricted-osc-agent','2024-09-02'))
            INSERT INTO case_ledger.case_assignments(case_id,queue_ref,actor_ref,assignee_ref,command_key,
                expected_sequence,context,correlation_id,recorded_at)
            SELECT id,queue,'fixture-agent',assignee,at_,0,'Private handoff',gen_random_uuid(),at_::timestamptz
            FROM changes JOIN case_ledger.cases ON idempotency_key=n ORDER BY at_::timestamptz,n;
            INSERT INTO case_ledger.local_workflows(case_id,accepted_at,policy)
            SELECT id,'2024-08-31 23:00','{"tasks":{"finance":{},"registry":{}}}'
            FROM case_ledger.cases WHERE idempotency_key='1';
        """)
        status, report = self.request('GET',self.base+self.window,token=self.manager)
        self.assertEqual(status, 200)
        self.assertEqual(report['by_agent'], {
            'unassigned': {'incoming': 3, 'backlog': 1}, 'synthetic-osc-agent-2': {'incoming': 0, 'backlog': 1}})
        for team in ('finance','registry'):
            self.assertEqual(report['by_department'][team], {'incoming':0,'backlog':1})
        scoped = self.base+'/cases'+self.window+'&agent=synthetic-osc-agent-2&department=finance'
        self.assertEqual(self.request('GET', scoped, token=self.manager)[1]['total'], 1)

    def test_bi01_stale_schema_refuses_unscoped_assignments(self):
        self.migrate(through=28)
        self.assertEqual(self.request('GET', self.base + self.window, token=self.manager)[0], 503)
        self.ledger.query(Path('db/migrations/035_scoped_manager_assignments.sql').read_text(encoding='utf8'))
        self.assertEqual(self.request('GET', self.base + self.window, token=self.manager)[0], 200)

    def test_ops02_duplicate_acceptance_deliveries_reconcile_to_idle_worker(self):
        from app.notification_worker import deliver_next

        self.migrate(through=43)
        body = {'category':'general','answers':{},'text':'Synthetic duplicate event'}
        code, receipt = self.request('POST','/intake/cases',token='synthetic-a',key='one',body=body)
        self.assertEqual(code, 201)
        self.ledger.query("""
            INSERT INTO case_ledger.outbox(subject_ref,event_type,schema_version,source_system,
                correlation_id,data_classification,payload,occurred_at)
            SELECT subject_ref,event_type,schema_version,source_system,correlation_id,data_classification,payload,occurred_at
            FROM case_ledger.outbox WHERE subject_ref=:'case'::uuid AND event_type='case.accepted';
        """, case=receipt['id'])
        def delivery():
            status, report = self.request('GET','/reports/operations',token=self.manager)
            self.assertEqual(status, 200)
            return report['delivery']
        before = delivery()
        self.assertEqual(deliver_next(self.ledger.database)['state'], 'delivered')
        self.assertEqual(deliver_next(self.ledger.database), {'state':'idle'})
        after = delivery()
        self.assertEqual((before['backlog'],after['backlog'],after['delivered']), (1,0,1))

    def test_ops02_reply_backlog_reconciles_with_delivery_worker(self):
        from app.notification_worker import deliver_next

        self.migrate(through=43)
        code, receipt = self.request('POST', '/intake/cases', token='synthetic-a', key='case',
                                     body={'category':'general', 'answers':{}, 'text':'Synthetic case'})
        self.assertEqual(code, 201)

        def counts():
            status, report = self.request('GET', '/reports/operations', token=self.manager)
            self.assertEqual(status, 200)
            return report['delivery']['backlog'], report['delivery']['delivered']

        self.assertEqual(deliver_next(self.ledger.database)['state'], 'delivered')
        self.assertEqual(counts(), (0, 1))
        path = f"/intake/cases/{receipt['id']}/conversation"
        self.assertEqual(self.request('POST', path, token='synthetic-agent', key='reply',
                                      body={'kind':'reply', 'text':'Synthetic update'})[0], 201)
        self.assertEqual(counts(), (1, 1))
        self.assertEqual(deliver_next(self.ledger.database)['state'], 'delivered')
        self.assertEqual(deliver_next(self.ledger.database), {'state':'idle'})
        self.assertEqual(counts(), (0, 2))
        self.ledger.query(Path('db/rollback/043_manager_delivery_keys.sql').read_text())
        self.assertEqual(self.request('GET', '/reports/operations', token=self.manager)[1]['delivery']['state'], 'unknown')
        self.ledger.query(Path('db/migrations/043_manager_delivery_keys.sql').read_text())
        self.assertEqual(counts(), (0, 2))

    def test_bi01_ordinary_published_cases_keep_their_pinned_response_target(self):
        from test_t006_intake import IntakeJourneyTest

        self.migrate()
        reporting_server = self.server
        with patch.dict('os.environ', HELP_SYNTHETIC_SERVICE_ADMIN='1', HELP_SYNTHETIC_DEPARTMENT_ENROLMENT='1'):
            IntakeJourneyTest.start_intake(self,self.ledger.database)
        self.ledger.query("""
            CREATE FUNCTION public.fixture_acceptance_time() RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN NEW.occurred_at := '2024-09-01 09:00+08'; RETURN NEW; END $$;
            CREATE TRIGGER accept_at BEFORE INSERT ON case_ledger.audit FOR EACH ROW WHEN (NEW.reason='case accepted')
                EXECUTE FUNCTION public.fixture_acceptance_time();
            CREATE TRIGGER accept_at BEFORE INSERT ON case_ledger.outbox FOR EACH ROW WHEN (NEW.event_type='case.accepted')
                EXECUTE FUNCTION public.fixture_acceptance_time();
            CREATE FUNCTION public.fixture_reply_time() RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN NEW.recorded_at := '2024-09-01 09:02+08'; RETURN NEW; END $$;
            CREATE TRIGGER reply_at BEFORE INSERT ON case_ledger.case_messages FOR EACH ROW EXECUTE FUNCTION public.fixture_reply_time();
            INSERT INTO case_ledger.manager_response_objectives VALUES ('library','2020-01-01',1800,'fallback'),
                                                                     ('moodle-access','2020-01-01',1800,'fallback');
        """)
        for service, category, answers in [('library','library',{}),('moodle-access','access',{'affected_service':'moodle'})]:
            policy = {'label': 'Synthetic service','route':'general','response_seconds':60,'resolution_seconds':600,
                      'remedy_department':'library','tasks':{'library':{'ola_seconds':120}},'knowledge':[]}
            route = '/admin/services/'+service
            def publish(version, seconds):
                return self.request('POST',route,token='synthetic-service-admin',key='version-'+str(version),
                    body={'expected_version':version,'policy':{**policy,'response_seconds':seconds}})
            self.assertEqual(publish(0,60)[0],201)
            status, receipt = self.request('POST','/intake/cases',token='synthetic-a',key=service,
                body={'category':category,'answers':answers,'text':'Synthetic help'})
            self.assertEqual(status,201,receipt)
            self.assertEqual(self.request('POST',f"/intake/cases/{receipt['id']}/conversation",token='synthetic-agent',
                key='reply',body={'kind':'reply','text':'Synthetic response'})[0],201)
            self.assertEqual(publish(1,300)[0],201)
        self.server = reporting_server
        for suffix in ('','/cases','/export'):
            method = 'POST' if suffix=='/export' else 'GET'
            status, output = self.request(method,self.base+suffix+self.window,token=self.manager,key='snapshot')
            self.assertEqual(status,200,output)
            if suffix=='/cases':
                self.assertEqual([(row['service'],row['sla']) for row in sorted(output['cases'], key=lambda c:c['service'])],
                                 [('library','missed'),('moodle-access','missed')])
            else:
                report = output['report'] if suffix else output
                self.assertEqual(report['first_response_sla'], {'met':0,'missed':2,'pending':0,'unknown':0})
