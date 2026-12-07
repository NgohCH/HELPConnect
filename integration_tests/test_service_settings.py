"""WF-01 and KB-01 scoped policy publication and requester experience."""
import unittest
from pathlib import Path
from unittest.mock import patch

import test_conversation


class ServiceSettingsTest(unittest.TestCase):
    create_ledger = test_conversation.ConversationTest.create_ledger
    apply_intake_migrations = test_conversation.ConversationTest.apply_intake_migrations
    start_intake = test_conversation.ConversationTest.start_intake
    request = test_conversation.ConversationTest.request

    def setUp(self):
        self.ledger = self.create_ledger()
        self.apply_intake_migrations(self.ledger)
        for migration in ('015_synthetic_notifications','022_case_conversation','030_service_notifications','031_service_configuration'):
            self.ledger.query(Path(f'db/migrations/{migration}.sql').read_text())
        with patch.dict('os.environ', HELP_SYNTHETIC_SERVICE_ADMIN='1'):
            self.start_intake(self.ledger.database)

    def test_wf01_published_service_drives_intake_and_scoped_knowledge(self):
        route = "/admin/services/library"
        config = {"label":"Library support","route":"general","response_seconds":900,"resolution_seconds":86400,
                  "remedy_department":"library", "tasks":{"library":{"ola_seconds":3600}},
                  "knowledge":[{"title":"Library access","text":"Use the library sign-in page.","audience":"requester"}]}
        body = {"expected_version":0,"policy":config}
        self.assertIn(self.request("POST", route, token="synthetic-agent", key="publish", body=body)[0], (403,404))
        result = self.request("POST", route, token="synthetic-service-admin", key="publish", body=body)
        self.assertEqual(result, (201,{"service":"library","version":1}))
        self.assertEqual(self.request("POST", route, token="synthetic-service-admin", key="publish", body=body), result)
        catalogue = self.request("GET","/intake/questions",token="synthetic-a")[1]
        self.assertEqual(catalogue["library"]["label"], "Library support")
        knowledge = self.request("GET","/intake/knowledge?service=library",token="synthetic-a")
        self.assertEqual(knowledge, (200,[{"title":"Library access","text":"Use the library sign-in page."}]))
        receipt = self.request("POST","/intake/cases", token="synthetic-a",key="submit",
                               body={"text":"Library account","category":"library","answers":{}})
        self.assertEqual(receipt[0],201)
        self.assertEqual(self.ledger.query("SELECT version FROM case_ledger.case_service_policy WHERE case_id=:'id'",
                                         id=receipt[1]["id"]), "1")

    def test_case01_published_and_legacy_services_in_scoped_queue(self):
        for migration in sorted(Path('db/migrations').glob('*.sql')):
            if int(migration.name[:3]) in (25, 26, 34, 42):
                self.ledger.query(migration.read_text(encoding='utf-8'))
        with patch.dict('os.environ', HELP_SYNTHETIC_SERVICE_ADMIN='1', HELP_SYNTHETIC_AGENT_WORKSPACE='1'):
            self.start_intake(self.ledger.database)
        config = {'label': 'Learning resources', 'route': 'general', 'response_seconds': 120,
                  'resolution_seconds': 600, 'tasks': {'library': {'ola_seconds': 240}},
                  'remedy_department': 'library', 'knowledge': []}
        status, _ = self.request('POST', '/admin/services/library', token='synthetic-service-admin',
                                 key='register', body={'expected_version': 0, 'policy': config})
        self.assertEqual(status, 201)
        status, receipt = self.request('POST', '/intake/cases', token='synthetic-a', key='student',
                                       body={'category': 'library', 'answers': {}, 'text': 'Synthetic question'})
        self.assertEqual(status, 201)

        def queue(query='', token='synthetic-agent'):
            return self.request('GET', '/intake/queue' + query, token=token)

        for query in ('', '?service=library', '?q=resources'):
            status, result = queue(query)
            self.assertEqual(status, 200)
            self.assertEqual([(r['id'], r['service']) for r in result['cases']],
                             [(receipt['id'], 'Learning resources')])
            self.assertEqual(result['services']['library'], 'Learning resources')
        status, result = queue('?q=resources', 'synthetic-restricted-agent')
        self.assertEqual(status, 200)
        self.assertEqual(result['cases'], [])
        self.assertNotIn('library', result['services'])
        self.assertEqual(queue('?service=library', 'synthetic-restricted-agent')[0], 400)

        # Historical direct submissions use the category itself and have no policy binding.
        legacy = self.ledger.submit(key='legacy', submission='{"category":"moodle-access","text":"Synthetic sign-in"}')
        for query in ('?service=moodle-access', '?q=Moodle'):
            status, result = queue(query)
            self.assertEqual(status, 200)
            self.assertEqual([(r['id'], r['service']) for r in result['cases']],
                             [(legacy, 'Moodle access')])

    def test_wf01_republishes_previous_policy_and_rejects_cycle(self):
        route = '/admin/services/library'
        policy = {'label':'Library support','route':'general','response_seconds':120,'resolution_seconds':600,
                  'tasks':{'library':{'ola_seconds':240}},'remedy_department':'library','knowledge':[]}
        def publish(key, **cmd):
            return self.request('POST',route,token='synthetic-service-admin',key=key,body=cmd)
        self.assertEqual(publish('one',expected_version=0,policy=policy)[0],201)
        self.assertEqual(publish('two',expected_version=1,policy=dict(policy,label='Campus library'))[0],201)
        self.assertEqual(publish('stale',expected_version=0,policy=policy)[0],409)
        bad = dict(policy,tasks={'library':{'ola_seconds':120,'prerequisites':['library']}})
        self.assertEqual(publish('cycle',expected_version=2,policy=bad)[0],400)
        self.assertEqual(publish('restore',expected_version=2,restore_version=1)[0],201)
        history=self.request('GET',route,token='synthetic-service-admin')[1]
        self.assertEqual([v['version'] for v in history],[3,2,1])
        self.assertEqual(history[0]['policy'],policy)

    def test_cx03_scoped_notice_publication_and_notification_rule(self):
        notice = {"title":"Library maintenance","message":"Use the staffed desk.","requester":"synthetic-person-a",
                  "category":"general","starts_at":"2020-01-01T00:00:00Z","ends_at":"2099-01-01T00:00:00Z"}
        result=self.request('POST','/admin/notices',token='synthetic-service-admin',key='notice',body=notice)
        self.assertEqual(result[0],201)
        self.assertEqual(self.request('POST','/admin/notices',token='synthetic-service-admin',key='notice',body=notice),result)
        self.assertEqual(len(self.request('GET','/intake/notices',token='synthetic-a')[1]),1)
        self.assertEqual(self.request('GET','/intake/notices',token='synthetic-b')[1],[])
        rule=self.request('POST','/admin/notifications/reply',token='synthetic-service-admin',key='disable',
                          body={'enabled':False})
        self.assertEqual(rule,(200,{'kind':'reply','enabled':False}))
        self.assertEqual(self.ledger.query("SELECT enabled FROM case_ledger.service_notification_rules WHERE kind='reply'"),'f')
