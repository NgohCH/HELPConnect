"""Loopback case API for the disposable synthetic PostgreSQL fixture."""

import argparse
from contextlib import nullcontext
from dataclasses import asdict
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import subprocess
from threading import Lock
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

from app.department_workflow import (
    AccessCheckOutcome, FIXTURE_FACTS, TASK_ACTIONS, DepartmentWorkflow, OlaPolicy,
    department_name, task_catalogue,
)
from app.workflow import CaseStatus, SlaPolicy, WAITING_STATUSES


MAX_BODY = 8192
# Bound memory when serialising local mutations across loopback request threads.
WORKFLOW_LOCKS = tuple(Lock() for _ in range(32))
ROUTES = {
    'general': ('synthetic-route', 'internal'),
    'grievance': ('synthetic-restricted-route', 'restricted'),
}
DATABASE_ERRORS = {
    'HC001': (409, 'idempotency_conflict'),
    'HC002': (503, 'no_eligible_intake_route'),
    'HC003': (403, None),
    'HC004': (404, None),
    'HC005': (409, 'stale_case_version'),
    'HC006': (409, 'ineligible_case_status'),
}


class ApiError(Exception):
    def __init__(self, status, reason=None):
        self.status = status
        self.body = {'error': status}
        if reason is not None:
            self.body['reason'] = reason


class SyntheticOidcVerifier:
    """Substitutes for token validation and Person Registry resolution locally."""

    _subjects = {
        'synthetic-a': ('synthetic-person-a', 'requester'),
        'synthetic-b': ('synthetic-person-b', 'requester'),
        'synthetic-delegate': ('synthetic-staff-delegate', 'delegate'),
        'synthetic-agent': ('synthetic-osc-agent', 'agent'),
        'synthetic-analyst': ('synthetic-osc-analyst', 'analyst'),
        'synthetic-supervisor': ('synthetic-osc-supervisor', 'supervisor'),
    }

    def verify(self, headers, *, allow_department=False):
        values = headers.get_all('Authorization', [])
        token = values[0][7:] if (
            len(values) == 1 and values[0][:7].lower() == 'bearer '
        ) else ''
        principal = self._subjects.get(token)
        if principal is None and allow_department and token.startswith('synthetic-'):
            name = token.removeprefix('synthetic-')
            if department_name(name):
                principal = (f'synthetic-department-{name}', name)
        if principal is None:
            raise ApiError(401)
        return principal

    def is_requester(self, person_ref):
        return (person_ref, 'requester') in self._subjects.values()


def valid_text(value, limit):
    if not isinstance(value, str) or not value.strip() or '\0' in value:
        return False
    try:
        return len(value.encode('utf-8')) <= limit
    except UnicodeError:
        return False


def postgres_fixture(database, sql, arguments):
    """Send a bound parameter through psql with statement and parameter logging redacted."""
    payload = json.dumps(arguments, ensure_ascii=True).encode('ascii').hex()
    statement = (
        'SET log_parameter_max_length = 0;\n'
        'SET log_parameter_max_length_on_error = 0;\n'
        'SET log_error_verbosity = terse;\n'
        'SET ROLE helpconnect_case_api;\n'
        "WITH input AS (SELECT convert_from(decode($1, 'hex'), 'UTF8')::jsonb AS p)\n"
        f'{sql}\n\\bind {payload}\n\\g\n'
    )
    try:
        result = subprocess.run(
            ['docker', 'exec', '-i', 'helpconnect-t004-pg', 'psql', '-XqAt',
             '-v', 'ON_ERROR_STOP=1', '-v', 'VERBOSITY=verbose',
             '-U', 'helpconnect_t004', '-d', database],
            input=statement, capture_output=True, encoding='utf-8', timeout=8,
        )
    except (OSError, subprocess.TimeoutExpired, UnicodeError) as exc:
        raise ApiError(503) from exc
    if result.returncode:
        sqlstate = result.stderr.partition('ERROR:  ')[2].partition(':')[0]
        raise ApiError(*DATABASE_ERRORS.get(sqlstate, (503, None)))
    return json.loads(result.stdout.strip() or 'null')


def workflow_command(body, role):
    action = body.get('action')
    version = body.get('expected_version')
    if not isinstance(action, str) or type(version) is not int or not 1 <= version < 2**63 - 1:
        raise ApiError(400)
    required = {'action', 'expected_version'}
    if action in TASK_ACTIONS:
        if not department_name(role):
            raise ApiError(404)
        if action == 'complete' and 'evidence' in body:
            required.add('evidence')
            if body.get('evidence') not in FIXTURE_FACTS:
                raise ApiError(400)
        if action == 'reject':
            required.add('reason')
    elif action in ('confirm', 'dispute'):
        if role not in ('requester', 'delegate'):
            raise ApiError(404)
        if action == 'dispute':
            required.add('reason')
    elif action in ('transition', 'retry', 'conflict'):
        if role not in ('agent', 'supervisor'):
            raise ApiError(404)
        if action == 'conflict' and 'department' in body:
            required.add('department')
            if not department_name(body['department']):
                raise ApiError(400)
        if action == 'transition':
            required.add('target')
            try:
                target = CaseStatus(body.get('target'))
            except ValueError as exc:
                raise ApiError(400) from exc
            if target == CaseStatus.WITHDRAWN:
                raise ApiError(400)
            if target in (CaseStatus.CLOSED_RESOLVED, CaseStatus.CLOSED_UNRESOLVED, CaseStatus.REOPENED):
                if role != 'supervisor':
                    raise ApiError(404)
            if target == CaseStatus.CLOSED_RESOLVED:
                required.update(('resolution_verified', 'evidence'))
                if (body.get('resolution_verified') is not True
                        or body.get('evidence') != 'synthetic-requester-confirmation'):
                    raise ApiError(400)
            if target == CaseStatus.RESOLVED:
                required.add('evidence')
                if body.get('evidence') != 'synthetic-access-restored':
                    raise ApiError(400)
            if target in (*WAITING_STATUSES, CaseStatus.ESCALATED):
                required.update(('reason', 'next_action'))
            if target in (CaseStatus.CLOSED_UNRESOLVED, CaseStatus.REOPENED):
                required.add('reason')
    else:
        raise ApiError(400)
    if body.keys() != required or any(
        field in required and not valid_text(body.get(field), 400) for field in ('reason', 'next_action')
    ):
        raise ApiError(400)
    return {**body, 'department': role} if action in TASK_ACTIONS else body


def load_workflow(record):
    policy = record['policy']
    if (policy['sla_version'], policy['ola_version']) != (SlaPolicy.version, OlaPolicy.version):
        raise ApiError(503)
    remedy = policy.get('remedy_department', 'it')
    workflow = DepartmentWorkflow(
        record['id'], record['owner'], datetime.fromisoformat(record['accepted_at']),
        SlaPolicy(**policy['sla']), OlaPolicy(**policy['ola']),
        task_rules=policy.get('tasks'), remedy_department=remedy,
    )
    legacy_history = legacy_reopened = legacy_delivery_recorded = False
    for event_time, action, outcome in record['actions']:
        legacy = not outcome.get('contract') and 'tasks' not in policy and action.get('target') != 'withdrawn'
        if not legacy and legacy_history:
            workflow.finish_legacy_history(legacy_reopened, legacy_delivery_recorded)
            legacy_history = False
        observed = AccessCheckOutcome(
            outcome['timed_out'], datetime.fromisoformat(outcome['completed_at']),
            outcome.get('unavailable', False), outcome.get('fact'),
        ) if 'timed_out' in outcome else None
        workflow.apply(action, datetime.fromisoformat(event_time), observed=observed, legacy=legacy)
        if legacy:
            legacy_history = True
            if action.get('target') == 'reopened':
                legacy_reopened = True
            if action.get('target') == 'resolved':
                legacy_delivery_recorded = action.get('evidence') == 'synthetic-access-restored'
    if legacy_history:
        workflow.finish_legacy_history(legacy_reopened, legacy_delivery_recorded)
    return workflow


def make_server(database, port=8081, *, workflow_policy=None, ola_policy=OlaPolicy(),
                access_check=lambda: None, task_rules=None, remedy_department='it'):
    verifier = SyntheticOidcVerifier()
    rules = task_catalogue(task_rules, ola_policy, remedy_department)

    def observe_access():
        # This fixture check is read-only. Only the committed outcome may affect workflow state.
        try:
            fact = access_check()
        except TimeoutError:
            return AccessCheckOutcome(True, datetime.now(timezone.utc))
        except OSError:
            return AccessCheckOutcome(False, datetime.now(timezone.utc), unavailable=True)
        return AccessCheckOutcome(False, datetime.now(timezone.utc), fact=fact if fact in FIXTURE_FACTS else None)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            # URLs and headers can hold case references or sensitive search terms.
            return

        def setup(self):
            super().setup()
            self.connection.settimeout(5)

        def reply(self, status, payload):
            body = json.dumps(payload).encode('utf-8')
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            if status == 401:
                self.send_header('WWW-Authenticate', 'Bearer')
            self.end_headers()
            self.wfile.write(body)

        def read_body(self):
            lengths = self.headers.get_all('Content-Length', [])
            if len(lengths) != 1 or not lengths[0].isascii() or not lengths[0].isdigit():
                raise ApiError(400)
            if (len(lengths[0]) > 5 or int(lengths[0]) > MAX_BODY):
                raise ApiError(413)
            if self.headers.get('Transfer-Encoding') or self.headers.get_content_type() != 'application/json':
                raise ApiError(400)
            try:
                value = json.loads(self.rfile.read(int(lengths[0])).decode('utf-8'))
            except (ValueError, RecursionError, TimeoutError) as exc:
                raise ApiError(400) from exc
            if not isinstance(value, dict):
                raise ApiError(400)
            return value

        def idempotency_key(self):
            keys = self.headers.get_all('Idempotency-Key', [])
            if len(keys) != 1 or not valid_text(keys[0], 200):
                raise ApiError(400)
            return keys[0]

        def get_projection(self, url, actor, role):
            data = {'actor': actor, 'role': role, 'correlation': str(uuid4()),
                    'queue': 'synthetic-osc-queue' if role in ('agent', 'analyst') else None}
            path = url.path
            if path == '/cases':
                filters = parse_qs(url.query, keep_blank_values=True, max_num_fields=1)
                query = filters.get('q', [''])[0]
                if filters.keys() - {'q'} or (query and not valid_text(query, 200)):
                    raise ApiError(400)
                data.update(projection='search', query=query)
            elif path.startswith('/queues/'):
                if data['queue'] is None:
                    raise ApiError(403)
                if path != f"/queues/{data['queue']}":
                    raise ApiError(404)
                data['projection'] = 'queue'
            elif path.startswith('/analytics/cases/'):
                data.update(projection='drilldown', id=case_uuid(path.removeprefix('/analytics/cases/')))
            elif path.startswith('/cases/'):
                segments = path.removeprefix('/cases/').split('/')
                data['id'] = case_uuid(segments[0])
                match segments[1:]:
                    case []:
                        data['projection'] = 'detail'
                    case ['attachments']:
                        data['projection'] = 'attachments'
                    case ['attachments', attachment]:
                        data.update(projection='attachment', attachment=case_uuid(attachment))
                    case _:
                        raise ApiError(404)
            else:
                raise ApiError(404)
            result = postgres_fixture(database, READ, data)
            if result is None:
                raise ApiError(404)
            self.reply(200, result)

        def handle_workflow(self, case_id, actor, role):
            data = {'id': case_id, 'actor': actor, 'role': role, 'correlation': str(uuid4())}
            if self.command == 'POST':
                data.update(request=workflow_command(self.read_body(), role), key=self.idempotency_key())
            elif self.command != 'GET' or role not in ('agent', 'supervisor'):
                raise ApiError(404)

            lock = WORKFLOW_LOCKS[hash(case_id) % len(WORKFLOW_LOCKS)] if 'request' in data else nullcontext()
            with lock:
                result = self.workflow_result(data, role)
            self.reply(200, result)

        def workflow_result(self, data, role):
            record = postgres_fixture(database, READ_WORKFLOW, data)
            if record is None:
                raise ApiError(404)
            if 'replay' in record:
                return record['replay']
            version = record['version']
            at = datetime.fromisoformat(record['as_of'])
            workflow = load_workflow(record)

            if self.command == 'GET':
                return workflow.project(at, version)
            if data['request']['expected_version'] != version:
                raise ApiError(*DATABASE_ERRORS['HC005'])
            try:
                dispatch = workflow.apply(data['request'], at)
            except ValueError as exc:
                raise ApiError(*DATABASE_ERRORS['HC006']) from exc
            status = workflow.case.status.name
            if role in ('requester', 'delegate'):
                response = {'version': version + 1, 'status': status}
            else:
                projection = workflow.project(at, version + 1)
                response = (
                    {'version': version + 1, 'task': projection['tasks'][role]}
                    if department_name(role) else projection
                )
            result = postgres_fixture(database, APPEND_WORKFLOW, {
                **data, 'outcome': {'contract': 2}, 'as_of': at.isoformat(), 'status': status, 'response': response,
            })
            if result is None:
                raise ApiError(404)
            if dispatch:
                self.record_access_check(data, version + 1, len(workflow.previous_task_cycles), dispatch)
            return result

        def record_access_check(self, prior, origin_version, cycle, targets):
            observed = observe_access()
            scope = {'id': prior['id'], 'actor': 'synthetic-access-connector', 'role': 'connector',
                     'correlation': prior['correlation']}
            command = {'action': 'connector_result', 'cycle': cycle, 'targets': targets}
            outcome = {'contract': 3, 'timed_out': observed.timed_out, 'unavailable': observed.unavailable,
                       'completed_at': observed.completed_at.isoformat(), 'fact': observed.fact}
            for _ in range(3):
                current = postgres_fixture(database, READ_WORKFLOW, {**scope, 'request': command})
                if current is None:
                    raise ApiError(404)
                workflow = load_workflow(current)
                at = datetime.fromisoformat(current['as_of'])
                try:
                    result = postgres_fixture(database, APPEND_WORKFLOW, {
                        **scope, 'key': f'access-check-{origin_version}', 'outcome': outcome,
                        'request': {**command, 'expected_version': current['version']},
                        'as_of': at.isoformat(), 'status': workflow.case.status.name, 'response': {},
                    })
                except ApiError as exc:
                    if exc.body.get('reason') != 'stale_case_version':
                        raise
                else:
                    if result is None:
                        raise ApiError(404)
                    return
            raise ApiError(503)

        def handle_case(self):
            try:
                url = urlsplit(self.path)
                path = url.path
                workflow_path = (workflow_policy is not None and path.startswith('/cases/')
                                 and path.endswith('/workflow'))
                actor, role = verifier.verify(self.headers, allow_department=workflow_path)
                if workflow_path:
                    self.handle_workflow(case_uuid(path.removeprefix('/cases/').removesuffix('/workflow')),
                                         actor, role)
                    return
                if self.command == 'POST' and path == '/cases':
                    body = self.read_body()
                    required = {'text', 'category', 'on_behalf_of'} if role == 'delegate' else {'text', 'category'}
                    category = body.get('category')
                    route_key = 'general' if category == 'moodle-access' and workflow_policy is not None else category
                    requester = body.get('on_behalf_of') if role == 'delegate' else actor
                    if (body.keys() != required or not valid_text(body['text'], 4000)
                            or not valid_text(requester, 200)
                            or not isinstance(category, str) or route_key not in ROUTES):
                        raise ApiError(400)
                    if not verifier.is_requester(requester):
                        raise ApiError(403)
                    route, classification = ROUTES[route_key]
                    data = {
                        'actor': actor, 'role': role, 'requester': requester, 'key': self.idempotency_key(),
                        'submission': {'text': body['text'], 'category': category},
                        'route': route, 'classification': classification,
                        'correlation': str(uuid4()),
                    }
                    if category == 'moodle-access':
                        data['policy'] = {
                            'sla_version': SlaPolicy.version, 'sla': asdict(workflow_policy),
                            'ola_version': OlaPolicy.version, 'ola': asdict(ola_policy),
                            'tasks': {name: asdict(rule) for name, rule in rules.items()},
                            'remedy_department': remedy_department,
                        }
                    result = postgres_fixture(database, CREATE_WORKFLOW if category == 'moodle-access' else CREATE, data)
                    self.reply(201, {'id': result})
                    return
                if self.command == 'GET':
                    self.get_projection(url, actor, role)
                    return
                if self.command in ('DELETE', 'PATCH') and path.startswith('/cases/'):
                    case_id = case_uuid(path.removeprefix('/cases/'))
                    action, field, limit = ('correct', 'text', 4000) if self.command == 'PATCH' else (
                        'withdraw', 'reason', 400
                    )
                    body = self.read_body()
                    version = body.get('expected_version')
                    if (body.keys() != {field, 'expected_version'} or not valid_text(body[field], limit)
                            or type(version) is not int or not 1 <= version < 2**63 - 1):
                        raise ApiError(400)
                    result = postgres_fixture(database, CHANGE, {
                        'actor': actor, 'role': role, 'id': case_id, 'action': action, 'content': body[field],
                        'key': self.idempotency_key(), 'correlation': str(uuid4()), 'expected_version': version,
                    })
                    if result is not None:
                        self.reply(200, result)
                        return
                raise ApiError(404)
            except ApiError as exc:
                self.reply(exc.status, exc.body)
            except ValueError:
                self.reply(400, {'error': 400})

        do_GET = handle_case
        do_POST = handle_case
        do_DELETE = handle_case
        do_PATCH = handle_case

    return ThreadingHTTPServer(('127.0.0.1', port), Handler)


def case_uuid(value):
    try:
        return str(UUID(value))
    except ValueError as exc:
        raise ApiError(404) from exc


CREATE = 'SELECT to_json(case_ledger.submit_case(p)) FROM input'
READ = 'SELECT case_ledger.read_cases(p) FROM input'
CHANGE = 'SELECT case_ledger.change_case(p) FROM input'
CREATE_WORKFLOW = 'SELECT to_json(case_ledger.submit_local_workflow(p)) FROM input'
READ_WORKFLOW = 'SELECT case_ledger.read_local_workflow(p) FROM input'
APPEND_WORKFLOW = 'SELECT case_ledger.append_local_workflow(p) FROM input'


if __name__ == '__main__':
    if os.getenv('APP_ENV') != 'development' or os.getenv('HELP_SYNTHETIC_CASE_API') != '1':
        raise SystemExit('The synthetic case API requires explicit development opt-in')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=8081)
    parser.add_argument('--local-workflow', action='store_true')
    parser.add_argument('--pause-requester-information', action='store_true')
    parser.add_argument('--pause-third-party', action='store_true')
    parser.add_argument('--finance-ola-seconds', type=int, default=14400)
    parser.add_argument('--registry-ola-seconds', type=int, default=14400)
    parser.add_argument('--it-ola-seconds', type=int, default=7200)
    parser.add_argument('--workflow-config', type=argparse.FileType(encoding='utf-8'))
    parser.add_argument('--synthetic-connector-evidence', choices=FIXTURE_FACTS)
    args = parser.parse_args()
    sla = SlaPolicy(args.pause_requester_information, args.pause_third_party) if args.local_workflow else None
    ola = OlaPolicy(args.finance_ola_seconds, args.registry_ola_seconds, args.it_ola_seconds)
    config = {}
    if args.workflow_config:
        with args.workflow_config as source:
            config = json.load(source)
        if not isinstance(config, dict) or config.keys() - {'task_rules', 'remedy_department'}:
            parser.error('Workflow config accepts task_rules and remedy_department')
    with make_server('helpconnect_t004', args.port, workflow_policy=sla, ola_policy=ola,
                     access_check=lambda: args.synthetic_connector_evidence, **config) as server:
        server.serve_forever()
