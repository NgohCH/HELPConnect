"""BI-02 academic comparison and explicit, evidence-bound improvement decisions."""
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import subprocess
import time
import test_case_acceptance as fixtures
import unittest
import test_manager_reporting


class ImprovementTest(unittest.TestCase):
    request = test_manager_reporting.ManagerReportTest.request
    setUp = test_manager_reporting.ManagerReportTest.setUp
    migrate = test_manager_reporting.ManagerReportTest.migrate
    manager = 'synthetic-supervisor'
    base = '/reports/improvements'
    period = '?service=general&term=orientation&year=2025&week=1'

    def seed_periods(self):
        self.ledger.query("""
            INSERT INTO case_ledger.improvement_periods(service,term,academic_year,starts,complete_until,population)
            VALUES ('general','orientation',2024,'2024-09-02','2024-09-09',100),
                   ('general','orientation',2025,'2025-08-25','2025-09-01',200);
        """)

    def proposal(self):
        return self.request('POST',self.base+self.period,token=self.manager,key='proposal',
                            body={'command':'propose','measure':'review_access_guidance','due':'2027-02-01'})

    def test_bi02_suppressed_history_fails_then_retries(self):
        self.migrate(through=45)
        self.seed_periods()
        self.ledger.query("""
            CREATE FUNCTION case_ledger.skip_history() RETURNS trigger LANGUAGE plpgsql AS
                'BEGIN RETURN NULL; END';
            CREATE TRIGGER simulate_failure BEFORE INSERT ON case_ledger.improvement_history
                FOR EACH ROW EXECUTE FUNCTION case_ledger.skip_history();
        """)
        self.assertEqual(self.proposal()[0],503)
        self.assertEqual(self.ledger.query('SELECT count(*) FROM case_ledger.improvement_history;'),'0')
        self.ledger.query('DROP TRIGGER simulate_failure ON case_ledger.improvement_history;')
        result = self.proposal()
        self.assertEqual(result[0],201)
        self.assertEqual(self.proposal(),result)
        self.assertEqual(self.ledger.query('SELECT count(*) FROM case_ledger.improvement_history;'),'1')

    def test_bi02_upgrade_withholds_unverifiable_original_membership(self):
        self.migrate(through=44)
        self.seed_periods()
        proposal = self.proposal()[1]
        self.ledger.query(Path('db/migrations/045_durable_improvement_decisions.sql').read_text())
        code, report = self.request('GET',self.base+self.period,token=self.manager)
        self.assertEqual(code,200)
        self.assertEqual(report['actions'][0]['history'][0]['evidence'],{'state':'unavailable'})
        self.assertEqual(self.request('POST', self.base+self.period,token=self.manager,key='decision',
                                     body={'command':'approve','id':proposal['id']})[0],409)

    def test_bi02_waiting_approval_rechecks_sources(self):
        self.migrate(through=45)
        self.seed_periods()
        action = self.proposal()[1]
        with subprocess.Popen(fixtures.psql_command(self.ledger.database,{}), stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding='utf8') as lock:
            lock.stdin.write("BEGIN; SELECT id FROM case_ledger.improvement_history FOR UPDATE;\n")
            lock.stdin.flush()
            self.assertEqual(lock.stdout.readline().strip(), action['id'])
            with ThreadPoolExecutor(max_workers=1) as pool:
                result = pool.submit(self.request,'POST', self.base+self.period, token=self.manager,key='decision',
                                     body={'command':'approve','id':action['id']})
                try:
                    deadline = time.monotonic()+5
                    while self.ledger.query("""SELECT EXISTS (SELECT FROM pg_stat_activity
                        WHERE datname=current_database() AND wait_event_type='Lock'
                        AND query LIKE '%improvement_register%');""") != 't':
                        self.assertLess(time.monotonic(), deadline)
                    self.ledger.query("UPDATE case_ledger.improvement_periods SET population=201 WHERE academic_year=2025;")
                finally:
                    lock.stdin.write("ROLLBACK;\n\\q\n")
                    lock.stdin.flush()
                self.assertEqual(result.result(timeout=8)[0],409)

    def test_bi02_week_and_explicit_decision(self):
        self.migrate(through=45)
        def read():
            return self.request('GET', self.base + self.period, token=self.manager)
        self.assertEqual(read(), (200, {'state':'insufficient_data','actions':[]}))
        self.assertEqual(self.request('GET', self.base + self.period, token='synthetic-a')[0], 403)
        self.seed_periods()
        test_manager_reporting.ManagerReportTest.measured_cases(self)
        result = read()[1]
        self.assertEqual(result['state'], 'observed')
        self.assertEqual([week['population'] for week in result['weeks']], [100,200])
        self.assertEqual(result['weeks'][1]['days'][0]['date'], '2025-08-25')
        self.assertEqual(len(result['weeks'][1]['days']), 7)
        self.assertEqual([(w['cases'],w['per_100']) for w in result['weeks']], [(3,3),(0,0)])
        self.assertEqual([d['cases'] for d in result['weeks'][0]['days']], [2,1,0,0,0,0,0])
        self.assertIs(result['weeks'][1]['days'][0]['above_previous_rate'], False)
        self.assertNotIn('fixture private text', str(result))
        propose = {'command':'propose','measure':'review_access_guidance','due':'2027-02-01'}
        def post(key, command):
            return self.request('POST', self.base+self.period, token=self.manager, key=key, body=command)
        status, action = post('proposal',propose)
        self.assertEqual(status, 201)
        self.assertEqual(action['state'], 'proposed')
        self.assertEqual(post('proposal',propose), (201,action))
        self.assertEqual(post('proposal',dict(propose,due='2027-02-02'))[0], 409)
        approval={'command':'approve','id':action['id']}
        self.assertEqual(self.request('POST', self.base+self.period,token='synthetic-a',key='approve',body=approval)[0],403)
        self.ledger.query("UPDATE case_ledger.cases SET osc_owner_ref='synthetic-other' WHERE idempotency_key='3'")
        self.assertEqual(post('stale',approval)[0],409)
        self.ledger.query("UPDATE case_ledger.cases SET osc_owner_ref='synthetic-osc-queue' WHERE idempotency_key='3'")
        self.assertEqual(post('approve',approval)[1]['state'],'approved')
        self.assertEqual(read()[1]['actions'][0]['state'],'approved')
        self.assertEqual(post('approve',approval)[1]['state'],'approved')
        self.assertEqual(post('approve-again',approval)[0],409)
        self.assertEqual(self.request('POST',self.base+self.period.replace('week=1','week=2'),
                                     token=self.manager,key='other-week',body=approval)[0],404)
        self.ledger.query("UPDATE case_ledger.improvement_periods SET population=101 WHERE academic_year=2024;")
        current = read()[1]
        self.assertEqual(current['weeks'][0]['population'],101)
        history = current['actions'][0]['history']
        self.assertEqual([step['state'] for step in history], ['proposed','approved'])
        self.assertEqual(history[-1]['evidence']['weeks'][0]['population'],100)
        self.ledger.query("UPDATE case_ledger.cases SET data_classification='restricted' WHERE idempotency_key='3'")
        history = read()[1]['actions'][0]['history']
        self.assertEqual(history[-1]['evidence'], {'state':'unavailable'})
        self.ledger.query(Path('db/rollback/045_durable_improvement_decisions.sql').read_text())
        self.assertEqual(read()[0],503)
        self.ledger.query(Path('db/migrations/045_durable_improvement_decisions.sql').read_text())
        self.assertEqual(read()[1]['actions'][0]['state'],'approved')
