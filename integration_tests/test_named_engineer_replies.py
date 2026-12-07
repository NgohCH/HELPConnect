"""CASE-01/COMM-01. Existing synthetic assignments bound each IT engineer's reply."""
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

import test_published_department_intake
from app.notification_worker import deliver_next


class NamedEngineerReplies(TestCase):
    fixture = test_published_department_intake.PublishedDepartmentIntakeTest
    create_ledger = fixture.create_ledger
    request = fixture.request
    student = fixture.student
    farah = 'synthetic-engineer:farah'
    jason = 'synthetic-engineer:jason'

    def setUp(self):
        with patch.dict('os.environ', HELP_SYNTHETIC_NAMED_IT='1'):
            self.fixture.setUp(self)
        self.ledger.query(Path('db/migrations/047_named_engineer_replies.sql').read_text(encoding='utf-8'))
        self.ledger.query("""INSERT INTO case_ledger.pilot_it_staff VALUES
            ('synthetic-engineer:farah','Farah Ismail',true),('synthetic-engineer:jason','Jason Lim',true)""")
        self.server = self.intake
        status, _ = self.request('POST','/admin/services/moodle-access',token='synthetic-service-admin',key='publish',
            body={'expected_version':0,'policy':{'label':'Moodle access','route':'general','response_seconds':120,
                  'resolution_seconds':3600,'remedy_department':'it','tasks':{'it':{'ola_seconds':600}},'knowledge':[]}})
        self.assertEqual(status, 201)

    def assign(self, reference, scope, person, audience, *, version=0):
        return self.ledger.query("""INSERT INTO case_ledger.pilot_it_assignments
            (case_id,requester_ref,scope,person_ref,audience,workflow_version)
            VALUES (:'id','synthetic-person-a',:'scope',:'person',:'audience',:'version') RETURNING id;""",
            id=reference, scope=scope, person=person, audience=audience, version=version).splitlines()[0]

    def send(self, actor, assignment, key='reply'):
        self.server = self.departments
        return self.request('POST', f'/department/assignments/{assignment}/reply', token=actor,key=key,
                            body={'text':'The synthetic IT check is complete.'})

    def test_comm_01_attributed_task_reply_delivers_once_and_follows_reassignment(self):
        status, result = self.student('task-case')
        self.assertEqual(status, 201)
        reference = result['id']
        private = self.assign(reference, 'task', self.farah, 'staff')
        self.assertEqual(self.send(self.farah, private)[0],404)
        assignment = self.assign(reference, 'task', self.farah, 'requester')
        self.assertEqual(self.send(self.jason, assignment)[0],404)
        response = self.send(self.farah, assignment)
        self.assertEqual(response[0],201)
        self.assertEqual(self.send(self.farah, assignment),response)
        receipt = '/department/assignments/' + assignment + '/receipt'
        self.assertEqual(self.request('POST',receipt,token=self.farah,key='reply',body={}),(200,response[1]))
        self.assertEqual(self.request('POST',receipt,token=self.farah,key='unused',body={}),(200,{'id':None}))
        self.assertEqual(self.request('POST',receipt,token=self.jason,key='reply',body={})[0],404)
        self.server = self.intake
        path = '/intake/cases/' + reference + '/conversation'
        code, history = self.request('GET',path,token='synthetic-a')
        self.assertEqual(code,200)
        self.assertEqual([(m['id'],m['author'],m['team']) for m in history],
                         [(response[1]['id'],'Farah Ismail','IT')])
        self.assertEqual(self.request('POST',path,token='synthetic-a',key='answer',
                                     body={'text':'The laptop works.','kind':'reply'})[0],201)
        event = self.ledger.query("""SELECT event_id FROM case_ledger.outbox
            WHERE payload->>'message_id'=:'message_id'""",message_id=response[1]['id'])
        self.assertEqual(deliver_next(self.ledger.database,event_id=event)['state'],'delivered')
        self.assertEqual(deliver_next(self.ledger.database,event_id=event),{'state':'idle'})
        self.assertEqual(self.ledger.query("""SELECT count(*) FROM case_ledger.audit a JOIN case_ledger.pilot_it_replies r
            ON r.correlation_id=a.correlation_id WHERE r.message_id=:'id' AND a.actor_ref=:'person'
            AND a.acting_role='pilot-engineer'""",id=response[1]['id'],person=self.farah),'1')
        next_assignment = self.assign(reference, 'task', self.jason, 'requester')
        self.assertEqual(self.send(self.farah, assignment)[0],404)
        self.assertEqual(self.request('POST',receipt,token=self.farah,key='reply',body={})[0],404)
        self.assertEqual(self.send(self.jason, next_assignment)[0],201)
        self.ledger.query("UPDATE case_ledger.pilot_it_staff SET enabled=false WHERE person_ref=:'person'",person=self.jason)
        self.assertEqual(self.send(self.jason, next_assignment)[0],404)

    def test_case_01_whole_case_requires_current_it_owner(self):
        code, result = self.student('whole-case')
        self.assertEqual(code,201)
        reference = result['id']
        assignment = self.assign(reference,'case',self.farah,'requester')
        self.assertEqual(self.send(self.farah,assignment)[0],404)
        self.ledger.query("UPDATE case_ledger.cases SET osc_owner_ref='synthetic-it-queue' WHERE id=:'id'",id=reference)
        self.assertEqual(self.send(self.farah,assignment)[0],404)
        assignment = self.assign(reference,'case',self.farah,'requester')
        self.assertEqual(self.send(self.farah,assignment)[0],201)
        self.ledger.query("UPDATE case_ledger.cases SET osc_owner_ref='synthetic-osc-queue' WHERE id=:'id'",id=reference)
        self.assertEqual(self.send(self.farah,assignment)[0],404)
        self.ledger.query("UPDATE case_ledger.cases SET osc_owner_ref='synthetic-it-queue' WHERE id=:'id'",id=reference)
        self.assertEqual(self.send(self.farah,assignment,key='after-return')[0],404)

    def test_comm_01_incompatible_delivery_schema_rolls_back_entire_reply(self):
        code, result = self.student('delivery-contract')
        self.assertEqual(code,201)
        reference = result['id']
        assignment = self.assign(reference,'task',self.farah,'requester')
        self.ledger.query("""
            CREATE FUNCTION case_ledger.future_event_version() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN NEW.schema_version := 'synthetic-future'; RETURN NEW; END $$;
            CREATE TRIGGER future_version BEFORE INSERT ON case_ledger.outbox FOR EACH ROW
                WHEN (NEW.event_type='case.conversation') EXECUTE FUNCTION case_ledger.future_event_version();
        """)
        self.assertEqual(self.send(self.farah,assignment)[0],503)
        self.assertEqual(self.ledger.query("SELECT count(*) FROM case_ledger.case_messages WHERE case_id=:'id'",id=reference),'0')
        self.ledger.query('DROP TRIGGER future_version ON case_ledger.outbox')
        self.assertEqual(self.send(self.farah,assignment)[0],201)
