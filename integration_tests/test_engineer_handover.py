"""CASE-01, COMM-01 and WF-02 through authenticated named IT handovers."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

import test_named_engineer_replies
import test_t005_workflow
from app.case_api import APPEND_WORKFLOW, ApiError, postgres_fixture
from app.named_it_worker import run_next_check
from app.workflow import SlaPolicy


class EngineerHandover(TestCase):
    fixture = test_named_engineer_replies.NamedEngineerReplies.fixture
    create_ledger = fixture.create_ledger
    request = fixture.request
    student = fixture.student
    assign = test_named_engineer_replies.NamedEngineerReplies.assign
    send = test_named_engineer_replies.NamedEngineerReplies.send
    farah = test_named_engineer_replies.NamedEngineerReplies.farah
    jason = test_named_engineer_replies.NamedEngineerReplies.jason
    coordinator = 'synthetic-it-coordinator'

    def setUp(self):
        with patch.dict('os.environ', HELP_SYNTHETIC_ENGINEER_HANDOVER='1'):
            test_named_engineer_replies.NamedEngineerReplies.setUp(self)
        migration = Path('db/migrations/055_named_engineer_handover.sql')
        self.ledger.query(Path('db/migrations/053_department_task_cover.sql').read_text(encoding='utf-8'))
        self.ledger.query(migration.read_text(encoding='utf-8'))

    def history(self, assignment, token):
        self.server = self.departments
        return self.request('GET', f'/department/assignments/{assignment}/conversation', token=token)

    def handover(self, assignment, assignee, *, token=None, key='handover'):
        self.server = self.departments
        return self.request('POST', f'/department/assignments/{assignment}/handover',
                            token=token or self.coordinator, key=key,
                            body={'assignee': assignee, 'reason': 'Synthetic cover for an absence'})

    def check_handover(self, scope, *, confidential):
        self.assertEqual(self.student('case')[0], 201)
        case_id = self.ledger.query('SELECT id FROM case_ledger.cases')
        owner = 'synthetic-it-queue' if scope == 'case' else 'synthetic-osc-queue'
        staff = 'synthetic-agent'
        path = f'/intake/cases/{case_id}/conversation'
        student_reply = self.request('POST', path, token='synthetic-a', key='student-reply',
                                     body={'kind': 'reply', 'text': 'Synthetic student reply'})
        note = self.request('POST', path, token=staff, key='internal-note',
                            body={'kind': 'internal_note', 'text': 'Synthetic prior staff note'})
        self.assertEqual((student_reply[0], note[0]), (201, 201))
        self.server = self.departments
        started, work = self.request('POST', f'/cases/{case_id}/workflow', token='synthetic-it',
                                     key='start', body={'action': 'start', 'expected_version': 1})
        self.assertEqual(started, 200)
        if confidential:
            owner = 'synthetic-restricted-osc' if scope == 'task' else owner
        classification = 'restricted' if confidential else 'internal'
        self.ledger.query("""UPDATE case_ledger.cases SET osc_owner_ref=:'owner',
            data_classification=:'classification' WHERE id=:'id'""",
            id=case_id, owner=owner, classification=classification)
        assigned = self.assign(case_id, scope, self.farah, 'staff' if confidential else 'requester',
                               version=work['version'])
        details = self.ledger.query("""SELECT concat_ws('|',c.status,c.version,c.osc_owner_ref,
            w.policy::text) FROM case_ledger.cases c JOIN case_ledger.local_workflows w ON w.case_id=c.id
            WHERE c.id=:'id'""", id=case_id)

        if scope == 'case' and not confidential:
            with ThreadPoolExecutor(max_workers=2) as pool:
                simultaneous = [pool.submit(self.handover, assigned, self.jason, key=key)
                                for key in ('handover', 'rival')]
                outcomes = [result.result() for result in simultaneous]
            self.assertEqual(sorted(status for status, _ in outcomes), [200, 409])
            status, moved = next(result for result in outcomes if result[0] == 200)
            winning_key = ('handover', 'rival')[outcomes.index((status, moved))]
        else:
            status, moved = self.handover(assigned, self.jason)
            winning_key = 'handover'
        self.assertEqual(status, 200)
        current = moved['id']
        self.assertNotEqual(current, assigned)
        self.assertEqual(self.handover(assigned, self.jason, key=winning_key), (status, moved))
        self.assertEqual(self.handover(assigned, self.jason, key='stale')[0], 409)
        self.assertEqual(self.handover(current, self.farah, token=self.farah)[0], 404)
        self.assertEqual(self.ledger.query("""SELECT concat_ws('|',c.status,c.version,c.osc_owner_ref,
            w.policy::text) FROM case_ledger.cases c JOIN case_ledger.local_workflows w ON w.case_id=c.id
            WHERE c.id=:'id'""", id=case_id), details)

        for assignment, engineer, access in ((current, self.jason, 'assignee'),
                                              (assigned, self.farah, 'watcher')):
            code, history = self.history(assignment, engineer)
            self.assertEqual(code, 200)
            self.assertEqual(history['access'], access)
            self.assertEqual(history['issue'], 'Synthetic sign-in problem')
            self.assertEqual(history['answers']['affected_service'], 'moodle')
            self.assertEqual([action['action'] for action in history['task_history']], ['start'])
            self.assertEqual(history['task_history'][0]['deadline'], work['task']['deadline'])
            self.assertEqual([item['id'] for item in history['messages']],
                             [student_reply[1]['id'], note[1]['id']])
            self.assertEqual(self.history(assignment, engineer)[1], history)
        self.assertEqual(self.history(current, self.farah)[0], 404)
        self.assertEqual(self.history(assigned, self.jason)[0], 404)
        if scope == 'task':
            original_departments = self.departments
            if not confidential:
                code, board = self.request('GET', '/department/tasks?work=team', token='synthetic-it')
                self.assertEqual(code, 200)
                task, = board['tasks']
                self.assertEqual((task['assignee'], task['actions'], board['totals']['handoffs']),
                                 (self.jason, [], 1))
                self.assertEqual(self.request('GET', '/department/tasks?work=mine',
                                              token='synthetic-it')[1]['tasks'], [])
                with patch.dict('os.environ', APP_ENV='development', HELP_SYNTHETIC_CASE_API='1',
                                HELP_SYNTHETIC_INTAKE='0', HELP_SYNTHETIC_DEPARTMENT_WORKSPACE='1',
                                HELP_SYNTHETIC_NAMED_IT='1', HELP_SYNTHETIC_ENGINEER_HANDOVER='0'):
                    test_t005_workflow.WorkflowTest.start(self, workflow_policy=SlaPolicy())
                    self.departments = self.server
                self.assertEqual(self.handover(current, self.farah, key='disabled')[0], 401)
            workflow = f'/department/assignments/{current}/workflow'
            version = int(self.ledger.query("SELECT version FROM case_ledger.cases WHERE id=:'id'", id=case_id))
            wait = {'action': 'wait', 'expected_version': version, 'reason': 'Awaiting a synthetic observation',
                    'next_action': 'Review the synthetic result'}
            status, waited = self.request('POST', workflow, token=self.jason, key='wait', body=wait)
            self.assertEqual(status, 200)
            self.assertEqual(waited['task']['deadline'], work['task']['deadline'])
            self.assertEqual(self.request('POST', workflow, token=self.jason, key='wait', body=wait), (status, waited))
            self.assertEqual(self.request('POST', f'/department/assignments/{assigned}/workflow',
                                          token=self.farah, key='old-work', body=wait)[0], 404)
            self.assertEqual(self.request('POST', f'/cases/{case_id}/workflow',
                                          token='synthetic-it', key='old-duty', body=wait)[0], 404)
            self.assertEqual(self.history(assigned, self.farah)[0], 200)
            code, history = self.history(current, self.jason)
            self.assertEqual(code, 200)
            self.assertEqual(history['task_history'][-1]['reason'], wait['reason'])
            self.assertEqual(history['task_history'][-1]['author'], self.jason)
            resume = {'action': 'resume_task', 'expected_version': waited['version']}
            status, resumed = self.request('POST', workflow, token=self.jason, key='resume', body=resume)
            self.assertEqual(status, 200)
            self.ledger.query("""
                CREATE FUNCTION case_ledger.suppress_named_task_event() RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN RETURN NULL; END $$;
                CREATE TRIGGER suppress_named_task_event BEFORE INSERT ON case_ledger.outbox FOR EACH ROW
                    WHEN (NEW.event_type='case.workflow_updated') EXECUTE FUNCTION case_ledger.suppress_named_task_event();
            """)
            complete = {'action': 'complete', 'expected_version': resumed['version']}
            self.assertEqual(self.request('POST', workflow, token=self.jason, key='complete', body=complete)[0], 503)
            self.assertEqual(self.history(current, self.jason)[1]['version'], resumed['version'])
            self.ledger.query('DROP TRIGGER suppress_named_task_event ON case_ledger.outbox')
            status, completed = self.request('POST', workflow, token=self.jason, key='complete', body=complete)
            self.assertEqual(status, 200)
            self.assertEqual(completed['task']['status'], 'completed')
            self.assertEqual(completed['task']['deadline'], work['task']['deadline'])
            self.assertEqual(self.history(assigned, self.farah)[1]['owner'], owner)
            self.departments = original_departments
        self.assertEqual(self.history(current, self.coordinator)[0], 404)
        self.assertEqual(self.history(current, 'synthetic-b')[0], 404)
        audited = self.ledger.query("""SELECT DISTINCT actor_ref FROM case_ledger.audit
            WHERE case_id=:'id' AND reason='restricted engineer history read' ORDER BY actor_ref""", id=case_id)
        self.assertEqual(audited.splitlines(), [self.farah, self.jason] if confidential else [])
        self.assertEqual(self.send(self.farah, assigned)[0], 404)
        self.assertEqual(self.send(self.jason, current)[0], 404 if confidential else 201)

        assistance = f'/department/assignments/{assigned}/assistance'
        fields = {'text': 'Synthetic watcher assistance'}
        first = self.request('POST', assistance, token=self.farah, key='help', body=fields)
        self.assertEqual(first[0], 201)
        self.assertEqual(self.request('POST', assistance, token=self.farah, key='help', body=fields), first)
        self.assertEqual(self.request('POST', assistance, token=self.farah, key='help',
                                      body={'text': 'Different assistance'})[0], 409)
        self.assertIn(first[1]['id'], {item['id'] for item in self.history(current, self.jason)[1]['messages']})
        self.server = self.intake
        student_history = self.request('GET', path, token='synthetic-a')
        self.assertEqual(student_history[0], 200)
        self.assertNotIn(first[1]['id'], {item['id'] for item in student_history[1]})
        self.assertEqual(self.ledger.query("""SELECT count(*) FROM case_ledger.outbox
                     WHERE payload->>'message_id'=:'message'""", message=first[1]['id']), '0')
        self.assertEqual(self.ledger.query("""SELECT count(*) FROM case_ledger.audit WHERE case_id=:'case'
            AND actor_ref='synthetic-it-coordinator' AND reason='Synthetic cover for an absence'""", case=case_id), '1')

        if scope == 'case' and not confidential:
            rollback = Path('db/rollback/055_named_engineer_handover.sql').read_text(encoding='utf-8')
            blocked = self.ledger.run_sql(rollback)
            self.assertNotEqual(blocked.returncode, 0)
            self.assertIn('Named engineer handover history exists', blocked.stderr)
            status, reassigned = self.handover(current, self.farah, key='return-to-watcher')
            self.assertEqual(status, 200)
            self.assertEqual(self.history(current, self.jason)[1]['access'], 'watcher')
            self.assertEqual(self.history(reassigned['id'], self.farah)[1]['access'], 'assignee')
            self.assertEqual(self.history(assigned, self.farah)[0], 404)
            self.assertEqual(self.send(self.farah, reassigned['id'], key='resumed-reply')[0], 201)
            self.ledger.query("UPDATE case_ledger.cases SET osc_owner_ref='synthetic-osc-queue' WHERE id=:'id'", id=case_id)
            self.assertEqual(self.handover(assigned, self.jason, key='revoked')[0], 404)

        self.ledger.query("UPDATE case_ledger.pilot_it_staff SET enabled=false WHERE person_ref=:'person'",
                          person=self.farah)
        self.assertEqual(self.history(assigned, self.farah)[0], 404)

    def check_dependent_check_recovers_after_reassignment(self, *, confidential):
        self.server = self.intake
        policy = {'label': 'Moodle access', 'route': 'general', 'response_seconds': 120,
                  'resolution_seconds': 3600, 'remedy_department': 'registry', 'knowledge': [],
                  'tasks': {'it': {'ola_seconds': 600},
                            'registry': {'ola_seconds': 600, 'prerequisites': ['it'], 'connector': 'check'}}}
        self.assertEqual(self.request('POST', '/admin/services/moodle-access', token='synthetic-service-admin',
                                      key='dependent-policy', body={'expected_version': 1, 'policy': policy})[0], 201)
        status, created = self.student('dependent-check')
        self.assertEqual(status, 201)
        reference = created['id']
        self.server = self.departments
        status, started = self.request('POST', f'/cases/{reference}/workflow', token='synthetic-it', key='start',
                                       body={'action': 'start', 'expected_version': 1})
        self.assertEqual(status, 200)
        if confidential:
            self.ledger.query("""UPDATE case_ledger.cases SET osc_owner_ref='synthetic-restricted-osc',
                data_classification='restricted' WHERE id=:'id'""", id=reference)
        previous = self.assign(reference, 'task', self.farah, 'staff' if confidential else 'requester',
                               version=started['version'])
        code, assigned = self.handover(previous, self.jason)
        self.assertEqual(code, 200)
        workflow = f"/department/assignments/{assigned['id']}/workflow"
        request = {'action': 'complete', 'expected_version': started['version'], 'evidence': 'fixture-a'}
        self.ledger.query("""
            CREATE FUNCTION case_ledger.suppress_named_advance() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN RETURN NULL; END $$;
            CREATE TRIGGER suppress_named_advance BEFORE UPDATE ON case_ledger.cases
                FOR EACH ROW WHEN (OLD.version<>NEW.version)
                EXECUTE FUNCTION case_ledger.suppress_named_advance();
        """)
        self.assertEqual(self.request('POST', workflow, token=self.jason, key='complete', body=request)[0], 503)
        self.assertEqual(self.ledger.query("""SELECT concat(c.version,'|',count(w.*))
            FROM case_ledger.cases c JOIN case_ledger.local_workflow_actions w ON w.case_id=c.id
            WHERE c.id=:'id' GROUP BY c.version""", id=reference), f"{started['version']}|1")
        self.ledger.query('DROP TRIGGER suppress_named_advance ON case_ledger.cases')
        self.ledger.query("""
            CREATE FUNCTION case_ledger.suppress_named_check() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN RETURN NULL; END $$;
            CREATE TRIGGER suppress_named_check BEFORE INSERT ON case_ledger.named_it_checks
                FOR EACH ROW EXECUTE FUNCTION case_ledger.suppress_named_check();
        """)
        self.assertEqual(self.request('POST', workflow, token=self.jason, key='complete', body=request)[0], 503)
        self.assertEqual(self.ledger.query("SELECT version FROM case_ledger.cases WHERE id=:'id'",
                                          id=reference), str(started['version']))
        self.assertEqual(self.ledger.query('SELECT count(*) FROM case_ledger.named_it_checks'), '0')
        self.ledger.query('DROP TRIGGER suppress_named_check ON case_ledger.named_it_checks')
        result = self.request('POST', workflow, token=self.jason, key='complete', body=request)
        self.assertEqual(result[0], 200)
        original_version = result[1]['version']
        pending = self.ledger.query("""SELECT correlation_id FROM case_ledger.named_it_checks
            WHERE case_id=:'id' AND origin_version=:'version' AND completed_version IS NULL""",
            id=reference, version=original_version)
        self.assertTrue(pending)
        self.assertEqual(self.request('POST', workflow, token=self.jason, key='complete', body=request), result)

        denied = self.ledger.run_sql(
            "SET ROLE helpconnect_case_api; SELECT case_ledger.run_named_it_check('{}');")
        self.assertNotEqual(denied.returncode, 0)
        self.assertIn('permission denied', denied.stderr)
        if not confidential:
            dispatch = json.loads(self.ledger.query("""
                SELECT outcome->'dispatch' FROM case_ledger.local_workflow_actions
                WHERE case_id=:'id' AND version=:'version'
            """, id=reference, version=original_version))
            ordinary_connector = {'id': reference, 'role': 'connector', 'actor': 'synthetic-access-connector',
                                  'department_workspace': '1', 'correlation': pending,
                                  'key': f'access-check-{original_version}',
                                  'request': {'action': 'connector_result', 'origin_version': original_version,
                                              **dispatch},
                                  'outcome': {'contract': 3, 'timed_out': False, 'unavailable': False,
                                              'completed_at': datetime.now(timezone.utc).isoformat(),
                                              'fact': 'fixture-a'}}
            self.assertIsNone(postgres_fixture(self.ledger.database, APPEND_WORKFLOW, ordinary_connector))
            status, _ = self.request('POST', f'/cases/{reference}/workflow', token='synthetic-agent',
                                     key='ordinary-osc-retry',
                                     body={'action': 'retry', 'expected_version': original_version})
            self.assertEqual(status, 409)
            self.assertEqual(self.ledger.query('SELECT count(*) FROM case_ledger.named_it_checks'), '1')

        self.ledger.query("""
            CREATE FUNCTION case_ledger.fail_first_named_observation() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN RAISE EXCEPTION 'Synthetic worker interruption'; END $$;
            CREATE TRIGGER fail_first_named_observation BEFORE INSERT ON case_ledger.local_workflow_actions
                FOR EACH ROW WHEN (NEW.request->>'action'='connector_result')
                EXECUTE FUNCTION case_ledger.fail_first_named_observation();
        """)
        with self.assertRaises(ApiError) as interrupted:
            run_next_check(self.ledger.database)
        self.assertEqual(interrupted.exception.status, 503)
        self.assertEqual(self.ledger.query("""SELECT correlation_id FROM case_ledger.named_it_checks
            WHERE case_id=:'id' AND completed_version IS NULL""", id=reference), pending)
        back = self.handover(assigned['id'], self.farah, key='back-to-farah')
        self.assertEqual(back[0], 200)
        self.assertEqual(self.request('POST', workflow, token=self.jason, key='complete', body=request)[0], 404)
        self.ledger.query("UPDATE case_ledger.pilot_it_staff SET enabled=false WHERE person_ref=:'person'", person=self.jason)
        self.ledger.query('DROP TRIGGER fail_first_named_observation ON case_ledger.local_workflow_actions')
        if confidential:
            faults = (('cases', 'UPDATE'), ('local_workflow_actions', 'INSERT'), ('audit', 'INSERT'),
                      ('outbox', 'INSERT'), ('named_it_checks', 'UPDATE'))
            for table, operation in faults:
                with self.subTest(suppressed_worker_write=table):
                    self.ledger.query(f"""
                        CREATE TRIGGER suppress_worker_write BEFORE {operation} ON case_ledger.{table}
                            FOR EACH ROW EXECUTE FUNCTION case_ledger.suppress_named_advance();
                    """)
                    with self.assertRaises(ApiError) as suppressed:
                        run_next_check(self.ledger.database)
                    self.assertEqual(suppressed.exception.status, 503)
                    self.assertEqual(self.ledger.query("SELECT version FROM case_ledger.cases WHERE id=:'id'",
                                                      id=reference), str(original_version))
                    self.assertEqual(self.ledger.query("""
                        SELECT completed_version FROM case_ledger.named_it_checks WHERE correlation_id=:'id'
                    """, id=pending), '')
                    self.ledger.query(f'DROP TRIGGER suppress_worker_write ON case_ledger.{table}')
        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                states = sorted(pool.map(lambda _: run_next_check(self.ledger.database)['state'], range(2)))
        except ApiError as error:
            diagnostic = self.ledger.run_sql("""
                SET ROLE helpconnect_named_check_worker;
                SELECT case_ledger.run_named_it_check('{"outcome":"fixture-a"}');
            """)
            self.fail(f'Worker returned {error.status}. Fixture diagnostic: {diagnostic.stderr}')
        self.assertEqual(states, ['completed', 'idle'])
        self.assertEqual(run_next_check(self.ledger.database), {'state': 'idle'})
        self.assertEqual(self.ledger.query("""SELECT correlation_id FROM case_ledger.named_it_checks
            WHERE case_id=:'id' AND completed_version=origin_version+1""", id=reference), pending)
        self.assertEqual(self.ledger.query("""SELECT string_agg(correlation_id::text, ',' ORDER BY new_version)
            FROM case_ledger.audit WHERE case_id=:'id' AND reason IN ('complete','connector_result')""",
            id=reference), pending + ',' + pending)
        self.assertEqual(self.ledger.query("""SELECT count(*) FROM case_ledger.outbox
            WHERE subject_ref=:'id' AND correlation_id=:'correlation' AND event_type='case.workflow_updated'""",
            id=reference, correlation=pending), '2')
        next_route = f"/department/assignments/{back[1]['id']}/workflow"
        code, projected = self.request('GET', next_route, token=self.farah)
        self.assertEqual(code, 200)
        self.assertEqual(projected['tasks']['registry']['status'], 'assigned')
        status, advanced = self.request('POST', f'/cases/{reference}/workflow',
                                        token='synthetic-registry', key='registry-start',
                                        body={'action': 'start', 'expected_version': projected['version']})
        self.assertEqual(status, 404 if confidential else 200)
        if not confidential:
            self.assertEqual(advanced['task']['status'], 'in_progress')
        self.ledger.query("UPDATE case_ledger.pilot_it_staff SET enabled=true WHERE person_ref=:'person'", person=self.jason)
        again = self.handover(back[1]['id'], self.jason, key='back-to-jason')
        self.assertEqual(again[0], 200)
        next_route = f"/department/assignments/{again[1]['id']}/workflow"
        self.assertEqual(self.request('POST', next_route, token=self.jason, key='complete', body=request)[0], 409)

    def test_confidential_dependent_check_recovers_after_reassignment(self):
        self.check_dependent_check_recovers_after_reassignment(confidential=True)

    def test_ordinary_dependent_check_recovers_after_reassignment(self):
        self.check_dependent_check_recovers_after_reassignment(confidential=False)

    def test_empty_handover_rollback_and_reapply(self):
        rollback = Path('db/rollback/055_named_engineer_handover.sql').read_text(encoding='utf-8')
        self.ledger.query(rollback)
        self.assertEqual(self.ledger.query("SELECT to_regclass('case_ledger.pilot_it_handovers')"), '')
        self.ledger.query(Path('db/migrations/055_named_engineer_handover.sql').read_text(encoding='utf-8'))
        self.assertEqual(self.ledger.query("SELECT count(*) FROM case_ledger.pilot_it_handovers"), '0')

    def test_whole_case(self):
        self.check_handover('case', confidential=False)

    def test_task(self):
        self.check_handover('task', confidential=False)

    def test_confidential_whole_case(self):
        self.check_handover('case', confidential=True)

    def test_confidential_task(self):
        self.check_handover('task', confidential=True)
