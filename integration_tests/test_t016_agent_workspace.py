"""CASE-01/BI-01 at the permitted OSC workspace HTTP boundary."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

import test_case_api
import test_t006_intake


class AgentWorkspaceTest(TestCase):
    request = test_case_api.CaseApiTest.request
    create_ledger = test_case_api.CaseApiTest.create_ledger

    def setUp(self):
        self.ledger = self.create_ledger()
        test_t006_intake.IntakeJourneyTest.apply_intake_migrations(self, self.ledger)
        for migration in sorted(Path('db/migrations').glob('*.sql')):
            if int(migration.name[:3]) in (15, 22, 25, 26, 30, 31, 34, 42, 50, 51):
                self.ledger.query(migration.read_text(encoding='utf-8'))
        with patch.dict('os.environ', HELP_SYNTHETIC_AGENT_WORKSPACE='1'):
            test_t006_intake.IntakeJourneyTest.start_intake(self, self.ledger.database)

    def submit(self, text, category='general', answers=None):
        status, receipt = self.request('POST', '/intake/cases', token='synthetic-a', key=text,
                                       body={'text': text, 'category': category, 'answers': answers or {}})
        self.assertEqual(status, 201)
        return receipt['id']

    def test_filter_projects_subject_service_owner_and_priority_only_within_current_scope(self):
        case = self.submit('Synthetic Moodle access issue', 'access', {'affected_service': 'moodle'})
        self.submit('Synthetic general issue')
        restricted = self.submit('Synthetic confidential issue', 'grievance')
        status, queue = self.request('GET', '/intake/queue?service=moodle', token='synthetic-agent')
        self.assertEqual(status, 200)
        self.assertTrue(queue['workspace'])
        self.assertEqual([row['id'] for row in queue['cases']], [case])
        item = queue['cases'][0]
        self.assertEqual((item['subject'], item['service'], item['owner'], item['priority_review']),
                         ('Synthetic Moodle access issue', 'Moodle', 'OSC queue', False))
        self.assertTrue(item['next_action'])
        self.assertIsNone(item['assigned_to'])
        self.assertNotIn(restricted, str(queue))

        self.assertEqual(self.request('GET', '/intake/queue?priority=review', token='synthetic-agent')[1]['cases'], [])
        self.request('POST', f'/intake/cases/{case}/assistance', token='synthetic-a', key='help', body={})
        status, queue = self.request('GET', '/intake/queue?priority=review&service=moodle', token='synthetic-agent')
        self.assertEqual(status, 200)
        self.assertEqual([row['id'] for row in queue['cases']], [case])
        self.assertTrue(queue['cases'][0]['priority_review'])
        self.assertEqual(self.request('GET', '/intake/queue?service=moodle', token='synthetic-a')[0], 404)
        self.assertEqual(self.request('GET', '/intake/queue?service=moodle', token='synthetic-restricted-agent')[1]['cases'], [])

    def test_two_agents_claim_from_unassigned_and_handoff_to_my_work(self):
        first = self.submit('First synthetic request')
        status, receipt = self.request('POST', '/intake/cases', token='synthetic-b', key='second',
                                      body={'text': 'Second request', 'category': 'general', 'answers': {}})
        self.assertEqual(status, 201)
        second = receipt['id']
        agents = {'synthetic-agent': 'synthetic-osc-agent', 'synthetic-agent-2': 'synthetic-osc-agent-2'}

        def ids(token, view):
            code, queue = self.request('GET', '/intake/queue?work=' + view, token=token)
            self.assertEqual(code, 200)
            return {row['id'] for row in queue['cases']}

        for token in agents:
            self.assertEqual(ids(token, 'unassigned'), {first, second})
            self.assertEqual(ids(token, 'mine'), set())

        def claim(token):
            return self.request('POST', f'/intake/cases/{first}/assignment', token=token, key='claim',
                                body={'assignee': agents[token], 'context': 'Taking request',
                                      'expected_sequence': '0'})[0]

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = dict(zip(agents, pool.map(claim, agents)))
        self.assertEqual(sorted(outcomes.values()), [201, 409])
        winner, = [token for token in agents if outcomes[token] == 201]
        colleague, = [token for token in agents if token != winner]
        code, _ = self.request('POST', f'/intake/cases/{second}/assignment', token=winner, key='handoff',
                               body={'assignee': agents[colleague], 'context': 'Colleague to follow up',
                                     'expected_sequence': '0'})
        self.assertEqual(code, 201)
        self.assertEqual(ids(winner, 'mine'), {first})
        self.assertEqual(ids(colleague, 'mine'), {second})
        self.assertEqual(ids(colleague, 'unassigned'), set())

    def test_teammate_handoff_preserves_the_scheduled_followup(self):
        case = self.submit('Synthetic case with an active follow-up')
        route = f'/intake/cases/{case}/assignment'
        old_agent, new_agent = 'synthetic-agent', 'synthetic-agent-2'
        deadline = '2026-12-01T01:00:00+00:00'
        code, assigned = self.request('POST', route, token=old_agent, key='initial',
                                      body={'assignee': 'synthetic-osc-agent', 'context': 'Original assignment',
                                            'expected_sequence': '0', 'due_at': deadline})
        self.assertEqual(code, 201)
        handoff = {'assignee': 'synthetic-osc-agent-2', 'context': 'Covering an absent teammate',
                   'expected_sequence': assigned['sequence']}
        result = self.request('POST', route, token=new_agent, key='cover', body=handoff)
        self.assertEqual(result[0], 201)
        self.assertEqual(self.request('POST', route, token=new_agent, key='cover', body=handoff), result)
        self.assertEqual(self.request('GET', '/intake/queue?work=mine', token=old_agent)[1]['cases'], [])
        item, = self.request('GET', '/intake/queue?work=mine', token=new_agent)[1]['cases']
        self.assertEqual(item['id'], case)
        self.assertEqual(datetime.fromisoformat(item['due_at']), datetime.fromisoformat(deadline))
        self.assertEqual(self.request('GET', route, token=new_agent)[1]['context'], 'Covering an absent teammate')
        final = self.request('POST', route, token=old_agent, key='back',
                             body={'assignee': 'synthetic-osc-agent', 'context': 'Back on duty',
                                   'expected_sequence': result[1]['sequence'],
                                   'due_at': '2026-12-01T02:00:00+00:00'})
        self.assertEqual(final[0], 201)
        self.assertEqual(self.request('POST', route, token=new_agent, key='cover', body=handoff), result)
        self.assertEqual(self.request('POST', route, token=new_agent, key='cover', body=handoff | {'due_at': None})[0], 409)
        self.assertEqual(self.request('GET', route, token=new_agent)[1]['sequence'], final[1]['sequence'])

    def test_deadline_upgrade_and_guarded_rollback_preserve_existing_receipts(self):
        rollback = Path('db/rollback/051_preserve_assignment_deadline.sql').read_text(encoding='utf-8')
        upgrade = Path('db/migrations/051_preserve_assignment_deadline.sql').read_text(encoding='utf-8')
        self.ledger.query(rollback)
        case = self.submit('Synthetic pre-upgrade follow-up')
        route = f'/intake/cases/{case}/assignment'
        command = {'assignee': 'synthetic-osc-agent', 'context': 'Existing assignment',
                   'expected_sequence': '0', 'due_at': '2026-12-01T01:00:00+00:00'}

        def assign():
            return self.request('POST', route, token='synthetic-agent', key='first', body=command)

        original = assign()
        self.assertEqual(original[0], 201)
        self.ledger.query(upgrade)
        self.assertEqual(assign(), original)
        self.ledger.query(rollback)
        self.assertEqual(assign(), original)
        self.ledger.query(upgrade)
        transfer = self.request('POST', route, token='synthetic-agent-2', key='cover',
                                body={'assignee': 'synthetic-osc-agent-2', 'context': 'Current cover',
                                      'expected_sequence': original[1]['sequence']})
        self.assertEqual(transfer[0], 201)
        with self.assertRaisesRegex(AssertionError, 'Cannot remove assignment retry provenance'):
            self.ledger.query(rollback)
        self.assertEqual(assign(), original)
        self.assertEqual(self.request('GET', route, token='synthetic-agent-2')[1]['sequence'],
                         transfer[1]['sequence'])

    def test_personal_activity_counts_assignments_first_visible_responses_and_actual_resolutions(self):
        day = datetime.now(timezone(timedelta(hours=8))).date().isoformat()
        mine, colleague = 'synthetic-agent', 'synthetic-agent-2'
        first = self.submit('Synthetic first case')
        untouched = self.submit('Synthetic unassigned case')
        path = f'/intake/cases/{first}/assignment'
        activity = f'/intake/activity?from={day}&through={day}'
        def counts(agent, period=activity):
            status, result = self.request('GET', period, token=agent)
            self.assertEqual(status, 200)
            return [result[k] for k in ('assignments', 'first_responses', 'resolutions')]
        self.assertEqual(counts(mine), [0, 0, 0])
        def assign(assignee, sequence, key):
            return self.request('POST', path, token=mine, key=key, body={
                'assignee': assignee, 'expected_sequence': sequence, 'context': 'Synthetic coordination handoff'})
        self.assertEqual(self.request('GET', path, token=mine)[1]['assignee'], None)
        assigned = assign('synthetic-osc-agent', '0', 'claim')
        self.assertEqual(assigned[0], 201)
        self.assertEqual(assign('synthetic-osc-agent', '0', 'claim'), assigned)
        self.assertEqual(assign('synthetic-osc-agent-2', '0', 'stale')[0], 409)
        moved = assign('synthetic-osc-agent-2', assigned[1]['sequence'], 'handoff')
        self.assertEqual(moved[0], 201)
        status, page = self.request('GET', '/intake/queue', token=mine)
        self.assertEqual(status, 200)
        self.assertEqual(next(row['assigned_to'] for row in page['cases'] if row['id'] == first), 'Test OSC colleague')
        self.assertEqual(self.request('GET', path, token=colleague)[1]['context'], 'Synthetic coordination handoff')
        message = f'/intake/cases/{first}/conversation'
        for token, kind, key in [(mine, 'internal_note', 'note'), ('synthetic-a', 'reply', 'student'),
                                 (colleague, 'request_information', 'first'), (mine, 'reply', 'second')]:
            self.assertEqual(self.request('POST', message, token=token, key=key,
                body={'kind': kind, 'text': 'Synthetic message'})[0], 201)
        # Imported, dated lifecycle transitions for a resolved, reopened and re-resolved case.
        self.ledger.query("""
            INSERT INTO case_ledger.audit (case_id, actor_ref, acting_role, source_system, correlation_id,
                previous_status,new_status,policy_version,reason,occurred_at)
            VALUES (:'id','synthetic-osc-agent','agent','help-connect',gen_random_uuid(),
                    'IN_PROGRESS','RESOLVED','T005-SLA-LOCAL-v1','transition',clock_timestamp()),
                   (:'id','synthetic-osc-supervisor','supervisor','help-connect',gen_random_uuid(),
                    'RESOLVED','REOPENED','T005-SLA-LOCAL-v1','transition',clock_timestamp()),
                   (:'id','synthetic-osc-agent-2','agent','help-connect',gen_random_uuid(),
                    'IN_PROGRESS','RESOLVED','T005-SLA-LOCAL-v1','transition',clock_timestamp());
        """, id=first)
        self.assertEqual(counts(mine), [1, 0, 1])
        self.assertEqual(counts(colleague), [1, 1, 1])
        self.assertEqual(counts(mine, '/intake/activity?from=2000-01-01&through=2000-01-01'), [0, 0, 0])
        self.assertIsNone(self.request('GET', f'/intake/cases/{untouched}/assignment', token=mine)[1]['assignee'])
        self.assertEqual(self.request('GET', activity, token='synthetic-a')[0], 404)
        self.assertEqual(self.request('GET', path, token='synthetic-restricted-agent')[0], 404)
        self.ledger.query("UPDATE case_ledger.cases SET osc_owner_ref='other-osc' WHERE id=:'id';", id=first)
        self.assertEqual(counts(mine), [0, 0, 0])

    def test_handoff_requires_current_scope_and_a_durable_audit_and_event(self):
        case = self.submit('Synthetic handoff fixture')
        path = f'/intake/cases/{case}/assignment'
        def assign(key, assignee='synthetic-osc-agent', expected='0'):
            return self.request('POST', path, token='synthetic-agent', key=key, body={
                'assignee': assignee, 'expected_sequence': expected, 'context': 'Synthetic handoff'})
        self.assertEqual(assign('outside', 'synthetic-restricted-osc-agent')[0], 403)
        self.ledger.query("""
            CREATE FUNCTION case_ledger.omit_assignment_event() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN RETURN NULL; END; $$;
            CREATE TRIGGER omit_assignment BEFORE INSERT ON case_ledger.outbox FOR EACH ROW
            WHEN (NEW.event_type='case.assignment_changed') EXECUTE FUNCTION case_ledger.omit_assignment_event();
        """)
        self.assertEqual(assign('claim'), (503, {'error': 503}))
        self.assertEqual(self.ledger.counts(), [1, 1, 1])
        self.assertEqual(self.ledger.query('SELECT count(*) FROM case_ledger.case_assignments;'), '0')
        self.ledger.query('DROP TRIGGER omit_assignment ON case_ledger.outbox;')
        with ThreadPoolExecutor(2) as pool:
            replies = list(pool.map(assign, ['claim', 'claim']))
        self.assertEqual(replies[0], replies[1])
        self.assertEqual(replies[0][0], 201)
        self.assertEqual(self.ledger.counts(), [1, 2, 2])
        self.assertEqual(assign('claim', 'synthetic-osc-agent-2')[0], 409)
        cleared = assign('unassign', None, replies[0][1]['sequence'])
        self.assertEqual(cleared[0], 201)
        self.assertIsNone(self.request('GET', path, token='synthetic-agent')[1]['assignee'])

    def test_resolution_window_uses_half_open_malaysia_days(self):
        case = self.submit('Synthetic boundary fixture')
        self.ledger.query("""
            INSERT INTO case_ledger.audit (case_id,actor_ref,acting_role,source_system,correlation_id,
                previous_status,new_status,policy_version,reason,occurred_at)
            SELECT :'id'::uuid,'synthetic-osc-agent','agent','help-connect',gen_random_uuid(),
                'IN_PROGRESS','RESOLVED','T005-SLA-LOCAL-v1','transition',observed FROM unnest(
                ARRAY['2000-01-01T15:59:59Z','2000-01-01T16:00:00Z','2000-01-02T15:59:59Z',
                      '2000-01-02T16:00:00Z']::timestamptz[]) AS observed;
        """, id=case)
        url = '/intake/activity?from=2000-01-02&through=2000-01-02'
        self.assertEqual(self.request('GET', url, token='synthetic-agent'),
                         (200, {'assignments': 0, 'first_responses': 0, 'resolutions': 2}))

    def test_queue_shows_agent_scheduled_followup_and_waiting_action(self):
        case = self.submit('Synthetic service awaiting reply')
        self.ledger.query("UPDATE case_ledger.cases SET status='WAITING_USER' WHERE id=:'id';", id=case)
        target = f'/intake/cases/{case}/assignment'
        command = {'assignee': 'synthetic-osc-agent', 'expected_sequence': '0', 'context': 'Check response',
                   'due_at': '2026-12-15T09:30:00+08:00'}
        self.assertEqual(self.request('POST', target, token='synthetic-agent', key='due', body=command)[0], 201)
        status, result = self.request('GET', '/intake/queue', token='synthetic-agent')
        self.assertEqual(status, 200)
        row = result['cases'][0]
        self.assertEqual(datetime.fromisoformat(row['due_at']), datetime.fromisoformat(command['due_at']))
        self.assertEqual(row['status'], 'WAITING_USER')
        self.assertIn('student', row['next_action'].lower())
        changed = {**command, 'due_at': '2026-12-16T09:30:00+08:00'}
        self.assertEqual(self.request('POST', target, token='synthetic-agent', key='due', body=changed)[0], 409)

    def test_subject_service_reference_and_status_search_uses_current_scope(self):
        ordinary = self.submit('Looking for a course', 'access', {'affected_service': 'moodle'})
        hidden = self.submit('Looking for a confidential course', 'grievance')
        def refs(search, token='synthetic-agent'):
            code, result = self.request('GET', '/intake/queue?' + search, token=token)
            self.assertEqual(code, 200)
            return [row['id'] for row in result['cases']]
        self.assertEqual(refs('q=course&status=NEW'), [ordinary])
        self.assertEqual(refs('q=MOODLE'), [ordinary])
        self.assertEqual(refs('q=' + ordinary), [ordinary])
        self.assertEqual(refs('q=' + hidden), [])
        self.assertEqual(refs('q=course&status=WAITING_USER'), [])
        self.assertEqual(refs('q=course&status=NEW', 'synthetic-restricted-agent'), [hidden])

    def test_search_continuation_rechecks_corrected_subject_and_status(self):
        refs = test_t006_intake.IntakeJourneyTest.seed_ordinary_cases(self, self.ledger, 53)
        status, page = self.request('GET', '/intake/queue?q=issue&status=NEW', token='synthetic-agent')
        self.assertEqual(status, 200)
        self.assertEqual(len(page['cases']), 50)
        cursor = page['next']
        self.ledger.query("UPDATE case_ledger.cases SET corrected_text='Changed subject' WHERE id=:'id';", id=refs[50])
        self.ledger.query("UPDATE case_ledger.cases SET status='WAITING_USER' WHERE id=:'id';", id=refs[51])
        for suffix in ['', '&q=changed']:
            self.assertEqual(self.request('GET', '/intake/queue?after=' + cursor + suffix, token='synthetic-agent')[0], 404)
        status, last = self.request('GET', '/intake/queue?after=' + cursor + '&q=issue', token='synthetic-agent')
        self.assertEqual(status, 200)
        self.assertEqual([case['id'] for case in last['cases']], [refs[52]])
        self.assertIsNone(last['next'])

    def test_unassigned_continuation_rechecks_a_claim_after_the_first_page(self):
        refs = test_t006_intake.IntakeJourneyTest.seed_ordinary_cases(self, self.ledger, 52)
        _, page = self.request('GET', '/intake/queue?work=unassigned', token='synthetic-agent')
        self.assertEqual([row['id'] for row in page['cases']], refs[:50])
        code, _ = self.request('POST', f'/intake/cases/{refs[50]}/assignment',
                               token='synthetic-agent-2', key='take', body={
                                   'expected_sequence': '0', 'assignee': 'synthetic-osc-agent-2',
                                   'context': 'Taking the next request'})
        self.assertEqual(code, 201)
        status, rest = self.request('GET', '/intake/queue?after=' + page['next'], token='synthetic-agent')
        self.assertEqual(status, 200)
        self.assertEqual([row['id'] for row in rest['cases']], [refs[51]])
        self.assertIsNone(rest['next'])

    def test_personal_queue_fails_closed_after_database_rollback(self):
        ref = self.submit('Still in the team queue')
        self.ledger.query(Path('db/rollback/050_osc_personal_queue.sql').read_text(encoding='utf-8'))
        self.assertEqual(self.request('GET', '/intake/queue?work=mine', token='synthetic-agent')[0], 503)
        status, team = self.request('GET', '/intake/queue', token='synthetic-agent')
        self.assertEqual(status, 200)
        self.assertEqual([row['id'] for row in team['cases']], [ref])
