"""Loopback case API for the disposable synthetic PostgreSQL fixture."""

import argparse
from contextlib import nullcontext
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import re
import subprocess
from threading import Lock
from time import monotonic
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

from app import connector_fixtures
from app.department_workflow import (
    AccessCheckOutcome, COORDINATION_ACTIONS, FIXTURE_FACTS, TASK_ACTIONS, DepartmentWorkflow, HistoricalAssignment, OlaPolicy,
    department_name, task_catalogue,
)
from app.intake import ASSET_DIRECTORY, ASSETS, CATALOGUE, OSC_QUEUES, QUEUE_SERVICES, project_case, project_queue, valid_answers
from app.policy_preview import preview_policy
from app.service_settings import valid_service, validate_policy, validate_notice
from app import manager_reporting as reporting
from app.local_fixture import ledger_container
from app.workflow import CaseStatus, SlaPolicy, WAITING_STATUSES


MAX_BODY = 8192
NAMED_IT_TASK_ACTIONS = {'start', 'complete', 'reject', 'wait', 'resume_task', 'escalate_task'}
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
    'HC007': (409, 'notification_not_recoverable'),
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
        'synthetic-restricted-agent': ('synthetic-restricted-osc-agent', 'restricted-agent'),
        'synthetic-analyst': ('synthetic-osc-analyst', 'analyst'),
        'synthetic-supervisor': ('synthetic-osc-supervisor', 'supervisor'),
    }

    def verify(self, headers, *, allow_department=False, allow_restricted_agent=False, allow_executive=False, allow_service_admin=False, allow_colleague=False, allow_relief=False, allow_engineer=False, allow_it_coordinator=False):
        values = headers.get_all('Authorization', [])
        token = values[0][7:] if (
            len(values) == 1 and values[0][:7].lower() == 'bearer '
        ) else ''
        principal = self._subjects.get(token)
        if allow_engineer and token in ('synthetic-engineer:farah', 'synthetic-engineer:jason'):
            principal = (token, 'pilot-engineer')
        if allow_it_coordinator and token == 'synthetic-it-coordinator':
            principal = (token, 'pilot-it-coordinator')
        if allow_service_admin and token == 'synthetic-service-admin':
            principal = ('synthetic-service-admin', 'service-admin')
        if allow_executive and token == 'synthetic-executive':
            principal = ('synthetic-executive', 'executive')

        if allow_colleague and token == 'synthetic-agent-2':
            principal = ('synthetic-osc-agent-2', 'agent')
        if allow_relief and token.startswith('synthetic-relief:'):
            department = token.removeprefix('synthetic-relief:')
            if department_name(department):
                principal = (token, department)
        if principal is None and allow_department and token.startswith('synthetic-'):
            name = token.removeprefix('synthetic-')
            if department_name(name):
                principal = (f'synthetic-department-{name}', name)
        if principal is None or (principal[1] == 'restricted-agent' and not allow_restricted_agent):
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


def postgres_fixture(database, sql, arguments, *, role='helpconnect_case_api', statement_timeout_ms=None):
    """Send a bound parameter through psql with statement and parameter logging redacted."""
    if role not in {'helpconnect_case_api', 'helpconnect_notification_worker', 'helpconnect_notification_admin',
                    'helpconnect_mailbox_fixture', 'helpconnect_named_check_worker'}:
        raise ValueError('Unknown local fixture role')
    payload = json.dumps(arguments, ensure_ascii=True).encode('ascii').hex()
    statement = (
        'SET log_parameter_max_length = 0;\n'
        'SET log_parameter_max_length_on_error = 0;\n'
        'SET log_error_verbosity = terse;\n'
        f'SET ROLE {role};\n'
        "WITH input AS (SELECT convert_from(decode($1, 'hex'), 'UTF8')::jsonb AS p)\n"
        f'{sql}\n\\bind {payload}\n\\g\n'
    )
    if statement_timeout_ms is not None:
        statement = f'SET statement_timeout = {int(statement_timeout_ms)};\n' + statement
    docker_environment = os.environ.copy()
    docker_environment.pop('DOCKER_CONTEXT', None)
    docker_environment.pop('DOCKER_HOST', None)
    engine = ('npipe:////./pipe/docker_engine' if os.name == 'nt'
              else 'unix:///var/run/docker.sock')
    try:
        result = subprocess.run(
            ['docker', '--host', engine, 'exec', '-i', ledger_container('helpconnect_t004'), 'psql', '-XqAt',
             '-v', 'ON_ERROR_STOP=1', '-v', 'VERBOSITY=verbose',
             '-U', 'helpconnect_t004', '-d', database],
            env=docker_environment, input=statement, capture_output=True, encoding='utf-8', timeout=8,
        )
    except (OSError, subprocess.TimeoutExpired, UnicodeError) as exc:
        raise ApiError(503) from exc
    if result.returncode:
        sqlstate = result.stderr.partition('ERROR:  ')[2].partition(':')[0]
        raise ApiError(*DATABASE_ERRORS.get(sqlstate, (503, None)))
    return json.loads(result.stdout.strip() or 'null')


def workflow_command(body, role, *, coordination=False):
    action = body.get('action')
    version = body.get('expected_version')
    if not isinstance(action, str) or type(version) is not int or not 1 <= version < 2**63 - 1:
        raise ApiError(400)
    required = {'action', 'expected_version'}
    if (action in COORDINATION_ACTIONS or action == 'take_over_task') and coordination:
        if not department_name(role):
            raise ApiError(404)
        if action != 'resume_task':
            required.add('reason')
        if action in ('wait', 'escalate_task'):
            required.add('next_action')
    elif action in TASK_ACTIONS:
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
        if action == 'retry' and 'reason' in body:
            if role != 'supervisor':
                raise ApiError(404)
            required.add('reason')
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
    return {**body, 'department': role} if action in TASK_ACTIONS or action in COORDINATION_ACTIONS or action == 'take_over_task' else body


def replayed_observation(outcome, event_time):
    if 'timed_out' in outcome:
        return AccessCheckOutcome(
            outcome['timed_out'], datetime.fromisoformat(outcome['completed_at']),
            outcome.get('unavailable', False), outcome.get('fact'),
        )
    if 'connector_timeout' in outcome:
        return AccessCheckOutcome(outcome['connector_timeout'], event_time)
    return None


def remedy_cycles(actions):
    cycle = []
    for row in actions:
        if row['request'].get('target') == 'reopened':
            yield cycle
            cycle = []
        cycle.append(row)
    yield cycle


def recorded_contract_two_assignments(actions, workflow, cycle_start):
    starts, recorded = set(), {}
    for row in actions:
        action, outcome, response = row['request'], row['outcome'], row['assignment_response']
        if outcome.get('contract') != 2:
            continue
        if action['action'] == 'start':
            starts.add(action['department'])
        if not isinstance(response, dict) or response.get('version') != row['version']:
            continue
        tasks = response.get('tasks')
        if not isinstance(tasks, dict):
            continue
        occurred = datetime.fromisoformat(row['occurred_at'])
        for name, task in tasks.items():
            if name not in workflow.rules or not isinstance(task, dict):
                continue
            try:
                assigned = datetime.fromisoformat(task['assigned_at'])
                deadline = datetime.fromisoformat(task['deadline'])
            except (KeyError, TypeError, ValueError):
                continue
            if (assigned.tzinfo is not None and deadline.tzinfo is not None
                    and cycle_start <= assigned <= occurred
                    and deadline - assigned == timedelta(seconds=workflow.rules[name].ola_seconds)):
                recorded.setdefault(name, assigned)
    return starts - recorded.keys(), recorded


def connector_origin_version(row, dispatches):
    action = row['request']
    version = action.get('origin_version')
    if version is not None:
        return version if type(version) is int else None
    key = (row.get('provenance') or {}).get('connector_key')
    return next((number for number in dispatches if key == f'access-check-{number}'), None)


def verified_historical_dispatch(row, dispatches, cycle):
    action = row['request']
    provenance = row.get('provenance') or {}
    version = connector_origin_version(row, dispatches)
    if (version not in dispatches or provenance.get('connector_key') != f'access-check-{version}'
            or not provenance.get('authorised') or type(action.get('cycle')) is not int
            or action['cycle'] != cycle or version >= row['version']
            or (action.get('origin_version') is None and action.get('expected_version') != row['version'] - 1)):
        return False
    scope, origin = dispatches[version]
    return (
        origin.get('authorised') and origin.get('correlation') is not None
        and origin['correlation'] == provenance.get('correlation')
        and scope == {'cycle': cycle, 'targets': action.get('targets')}
    )


def historical_result_scope(row, dispatches):
    action = row['request']
    if isinstance(action.get('targets'), dict) and action['targets']:
        return action
    correlation = (row.get('provenance') or {}).get('correlation')
    possible = [scope['targets'] for scope, origin in dispatches.values()
                if correlation is not None and origin.get('correlation') == correlation]
    if len(possible) == 1:
        return {**action, 'targets': possible[0]}
    return action


@dataclass(frozen=True)
class HistoricalDispatch:
    observation_version: int
    historical_targets: dict
    current_targets: dict
    provenance: dict
    occurred_at: datetime

    def scope(self, cycle):
        return {'cycle': cycle, 'targets': self.historical_targets | self.current_targets}


def separate_historical_observation(workflow, row, observed, dispatches, candidates, cycle, writer_at):
    """Reconstruct the whole dispatch and replay each partition in its own scope."""
    action = row['request']
    version = connector_origin_version(row, dispatches)
    if version not in dispatches:
        correlation = (row.get('provenance') or {}).get('correlation')
        matches = [number for number, dispatch in dispatches.items()
                   if correlation is not None and dispatch.provenance.get('correlation') == correlation]
        version = matches[0] if len(matches) == 1 else None
    dispatch = dispatches.get(version)
    claimed_scope = {'cycle': action.get('cycle'), 'targets': action.get('targets')}
    if dispatch is None or dispatch.scope(cycle) != claimed_scope:
        # Scope can locate the affected historical work for review when audit
        # provenance points elsewhere. Verification still requires the audit.
        for number in reversed(dispatches):
            possible = dispatches[number]
            if number < row['version'] and possible.scope(cycle) == claimed_scope:
                version, dispatch = number, possible
                break
    if dispatch is None:
        return action, writer_at, False
    verified = (observed.completed_at >= dispatch.occurred_at
                and verified_historical_dispatch(row, {version: (dispatch.scope(cycle), dispatch.provenance)}, cycle))
    assignment_at = max(writer_at, observed.completed_at)
    if verified and action.get('origin_version') is None:
        writer_at = assignment_at
    review_targets = dispatch.historical_targets
    if not verified:
        # Any later actions the writer accepted on this result need review,
        # including actions for targets now blocked in the current projection.
        review_targets = review_targets | dispatch.current_targets
    workflow.refer_historical_observation(
        review_targets, observed, row['version'],
        HistoricalAssignment(dispatch.observation_version, verified, assignment_at),
        candidates,
    )
    if verified and dispatch.current_targets:
        return {**action, 'targets': dispatch.current_targets}, writer_at, True
    return None, writer_at, False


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
    legacy_history = legacy_reopened = legacy_delivery_recorded = legacy_remedy_completed = False
    scoped_joins = False
    for cycle, actions in enumerate(remedy_cycles(record['actions'])):
        cycle_start = datetime.fromisoformat(actions[0]['occurred_at']) if cycle else workflow.accepted_at
        writer_at = cycle_start
        starts, recorded = recorded_contract_two_assignments(actions, workflow, cycle_start)
        dispatches = {}
        historical_dispatches = {}
        discarded_targets = {}
        discarded_observation = False
        for row in actions:
            action, outcome = row['request'], row['outcome']
            at = datetime.fromisoformat(row['occurred_at'])
            contract = outcome.get('contract')
            # The older writer could advance its task clock past the ledger append time.
            # Reconstruct that clock solely to check historical task snapshots.
            writer_at = at if contract == 4 else max(writer_at, at)
            legacy = not contract and 'tasks' not in policy and action.get('target') != 'withdrawn'
            if not legacy and legacy_history:
                workflow.finish_legacy_history(legacy_reopened, legacy_delivery_recorded)
                legacy_history = False
            observed = replayed_observation(outcome, at)
            if contract == 4 or 'dispatch' in outcome or (contract == 3 and 'targets' in action):
                scoped_joins = True
            connector_result = action['action'] == 'connector_result'
            verified_dispatch = connector_result and verified_historical_dispatch(row, dispatches, cycle)
            verified_partition = False
            if connector_result and observed and not verified_dispatch:
                action, writer_at, verified_partition = separate_historical_observation(
                    workflow, row, observed, historical_dispatches, discarded_targets, cycle, writer_at,
                )
                if action is None:
                    workflow.advance_clock(at)
                    continue
            if connector_result and observed and observed.completed_at > at:
                discarded_observation = True
                verified = verified_partition or verified_dispatch
                scoped = historical_result_scope({**row, 'request': action}, dispatches)
                targets = workflow.discarded_access_targets(scoped, observed, cycle)
                if verified and action.get('origin_version') is None:
                    writer_at = max(writer_at, observed.completed_at)
                candidate = HistoricalAssignment(row['version'], verified, writer_at)
                for name in targets:
                    # Multiple unconsumed results could have enabled the same start.
                    prior = discarded_targets.get(name)
                    discarded_targets[name] = (
                        candidate if prior is None else HistoricalAssignment(
                            prior.observation_version, False, prior.assigned_at,
                        )
                    )
                if targets:
                    workflow.discarded_result(targets, row['version'], at, verified)
                continue
            if workflow.refer_historical_action(row, at, discarded_targets, writer_at):
                if action['action'] == 'complete':
                    name = action['department']
                    targets, current = workflow.historical_connector_targets(discarded_targets)
                    scope = {'cycle': cycle, 'targets': targets | current}
                    if targets and ('dispatch' not in outcome or outcome['dispatch'] == scope):
                        historical_dispatches[row['version']] = HistoricalDispatch(
                            workflow.historical_tasks[name].assignment.observation_version,
                            targets, current, row.get('provenance') or {}, at,
                        )
                continue
            assignments = None
            if contract == 2 and not scoped_joins:
                assignments = starts | {name for name, assigned_at in recorded.items() if assigned_at == at}
            approved = frozenset()
            if connector_result and action.get('origin_version') is not None:
                approved = workflow.replay_approved_targets(action['origin_version'])
                if approved and not verified_dispatch:
                    approved = frozenset()
            if action['action'] == 'incident_child_close' and outcome.get('incident') == 'child_close':
                workflow.close_through_incident(at)
                continue
            dispatch = workflow.apply(
                action, at, observed=observed, legacy=legacy, historical_assignments=assignments,
                provenance=row.get('provenance') or {}, approved_repeats=approved,
            )
            if outcome.get('incident') == 'parent_close' and action.get('target') == 'resolved':
                workflow.close_through_incident(at)
            if dispatch and action['action'] in ('complete', 'retry'):
                scope = {'cycle': cycle, 'targets': dispatch}
                if 'dispatch' not in outcome or outcome['dispatch'] == scope:
                    dispatches[row['version']] = (scope, row.get('provenance') or {})
            if discarded_observation and action.get('target') in ('closed_resolved', 'closed_unresolved', 'withdrawn'):
                workflow.preserve_terminal_replay(row.get('frozen_response'))
            if legacy:
                legacy_history = True
                if action.get('target') == 'reopened':
                    legacy_reopened = True
                    legacy_remedy_completed = legacy_delivery_recorded = False
                if action['action'] == 'complete' and action.get('department') == remedy:
                    legacy_remedy_completed = True
                if action.get('target') == 'resolved':
                    legacy_delivery_recorded = (
                        legacy_remedy_completed and action.get('evidence') == 'synthetic-access-restored'
                    )
    if legacy_history:
        workflow.finish_legacy_history(legacy_reopened, legacy_delivery_recorded)
    return workflow


DEPARTMENT_ASSETS = {
    '/department': ('department.html', 'text/html'),
    '/department/style.css': ('department.css', 'text/css'),
    '/department/workspace.js': ('department.js', 'text/javascript'),
}


def department_board(records, department, actor, work=None, cover_enabled=False):
    rows = []
    totals = {'backlog': 0, 'overdue': 0, 'handoffs': 0, 'waiting': 0}
    for record in records:
        workflow = load_workflow(record)
        view = workflow.project(datetime.fromisoformat(record['as_of']), record['version'])
        task = view['tasks'][department]
        active = task['status'] not in ('completed', 'rejected', 'cancelled')
        duty = workflow.coordination.get(department, {})
        primary, relief = 'synthetic-department-' + department, 'synthetic-relief:' + department
        named = record.get('named_assignment')
        duty_assignee = relief if duty.get('on_relief') else primary
        assignee = named['assignee'] if named else duty_assignee
        mine = assignee == actor
        if (work == 'team' and not active) or (work == 'mine' and (not active or not mine)):
            continue
        totals['backlog'] += active
        totals['overdue'] += active and task['breached']
        totals['waiting'] += active and (task['status'] == 'blocked' or bool(duty.get('waiting')))
        totals['handoffs'] += duty.get('handoffs', 0) + (named['handoffs'] if named else 0)
        actions = []
        if active and mine:
            actions = ['return' if duty.get('on_relief') else 'delegate', 'reject']
            if duty.get('waiting'):
                actions.append('resume_task')
            else:
                actions.append('wait')
                if task['status'] == 'assigned':
                    actions.append('start')
                if task['status'] == 'in_progress':
                    actions.append('complete')
            if not duty.get('escalation'):
                actions.append('escalate_task')
        elif not named and cover_enabled and work == 'team' and task['status'] == 'in_progress':
            actions = ['take_over_task']
        updates = [row for row in record['actions'] if row['request'].get('department') == department]
        last_update = datetime.fromisoformat(updates[-1]['occurred_at'] if updates else record['accepted_at'])
        assigned_at = workflow.tasks[department].assigned_at
        if assigned_at is not None:
            last_update = max(last_update, assigned_at)
        handoff = None
        if named:
            last_update = max(last_update, datetime.fromisoformat(named['recorded_at']))
            handoff = {key: named[key] for key in ('actor','assignee','previous_assignee','reason','recorded_at')}
        elif duty.get('handoffs'):
            entry = next(row for row in reversed(updates) if row['request']['action'] in ('delegate', 'return'))
            previous = primary if duty_assignee == relief else relief
            handoff = {'actor': assignee if entry['request'].get('takeover') else previous,
                       'assignee': assignee, 'previous_assignee': previous,
                       'reason': entry['request']['reason'], 'recorded_at': entry['occurred_at']}
        rows.append({**({'service_targets': record['service_targets']} if 'service_targets' in record else {}),
                     **({'assignee_name': named['name']} if named else {}),
                     'actions': actions, 'completion_evidence': department in workflow.required_facts,
                     'case_id': record['id'], 'version': record['version'], 'status': task['status'],
                     'assignee': assignee, 'handoff': handoff,
                     'last_update': last_update.isoformat(),
                     'case_elapsed_seconds': view['sla']['gross_seconds'], 'on_relief': duty.get('on_relief', False),
                     'waiting': duty.get('waiting'), 'escalated': bool(duty.get('escalation')),
                     'escalation': duty.get('escalation'),
                     'ola': {k: task[k] for k in ('threshold_seconds','elapsed_seconds','deadline','breached')}})
    return {'department': department, 'tasks': rows, 'totals': totals}


def make_server(database, port=8081, *, workflow_policy=None, ola_policy=OlaPolicy(),
                access_check=lambda: None, task_rules=None, remedy_department='it', executive_insights=False, local_governance=False,
                manager_reporting=False):
    department_workspace = workflow_policy is not None and os.getenv('HELP_SYNTHETIC_DEPARTMENT_WORKSPACE') == '1'
    department_cover_enabled = department_workspace and os.getenv('HELP_SYNTHETIC_TASK_COVER') == '1'
    engineer_enabled = department_workspace and os.getenv('HELP_SYNTHETIC_NAMED_IT') == '1'
    handover_mode = os.getenv('HELP_SYNTHETIC_ENGINEER_HANDOVER')
    handover_enabled = engineer_enabled and handover_mode == '1'
    handover_continuity = engineer_enabled and handover_mode in ('0', '1')
    verifier = SyntheticOidcVerifier()
    observations = reporting.Observations() if manager_reporting else None
    connector_enabled = os.getenv('HELP_SYNTHETIC_CONNECTORS') == '1'
    settings_enabled = os.getenv('HELP_SYNTHETIC_SERVICE_ADMIN') == '1'
    preview_enabled = os.getenv('HELP_SYNTHETIC_POLICY_PREVIEW', '1' if settings_enabled else '0') == '1'
    department_enrolment = settings_enabled and os.getenv('HELP_SYNTHETIC_DEPARTMENT_ENROLMENT') == '1'
    department_origin = os.environ.get('HELP_PILOT_DEPARTMENT_URL', '')
    pilot_enabled = (department_enrolment and manager_reporting and executive_insights and
                     re.fullmatch(r'http://127[.]0[.]0[.]1:[0-9]{1,5}', department_origin))
    clock_policy = {'sla_version': SlaPolicy.version, 'sla': asdict(workflow_policy or SlaPolicy()),
                    'ola_version': OlaPolicy.version, 'ola': asdict(ola_policy)}
    families_enabled = os.getenv('HELP_SYNTHETIC_CASE_FAMILIES') == '1'
    incidents_enabled = families_enabled and os.getenv('HELP_SYNTHETIC_SHARED_INCIDENTS') == '1'
    workspace_enabled = os.getenv('HELP_SYNTHETIC_AGENT_WORKSPACE') == '1'
    manager_work_enabled = (manager_reporting and workspace_enabled
                            and os.getenv('HELP_SYNTHETIC_MANAGER_TEAM_WORK', '1') == '1')
    intake_enabled = os.getenv('HELP_SYNTHETIC_INTAKE') == '1'
    if intake_enabled and workflow_policy is not None:
        raise ValueError('Synthetic intake requires T-005 workflow replay to be disabled')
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
            if observations is not None and self.observe_submission:
                observations.submitted(status, (monotonic() - self.request_started) * 1000)
                self.observe_submission = False
            body = json.dumps(payload).encode('utf-8')
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            if status == 401:
                self.send_header('WWW-Authenticate', 'Bearer')
            self.end_headers()
            self.wfile.write(body)

        def serve_asset(self, asset, directory):
            filename, media_type = asset
            body = (directory / filename).read_bytes()
            if handover_enabled and filename == 'engineer.html':
                body = body.replace(b'<!-- IT coordinator -->',
                    b'<option value="synthetic-it-coordinator">IT coordinator</option>')
            if engineer_enabled and filename == 'department.html':
                body = body.replace(b'<!-- named IT workspace -->', b'<p><a href="/department/engineer">My IT assignments</a></p>')
            if filename == 'pilot.html':
                body = body.replace(b'DEPARTMENT_ORIGIN', department_origin.encode('ascii'))
            if workspace_enabled and filename == 'intake.html':
                body = body.replace(b'<!-- workspace test accounts -->',
                                    b'<option value="synthetic-agent-2">Test OSC colleague</option>')
            if manager_work_enabled and filename == 'reports.html':
                body = body.replace(b'id="team-work" class="panel" hidden', b'id="team-work" class="panel" hidden data-enabled')
            self.send_response(200)
            self.send_header('Content-Type', f'{media_type}; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Content-Security-Policy',
                             "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(body)

        def read_json_bytes(self):
            lengths = self.headers.get_all('Content-Length', [])
            if len(lengths) != 1 or not lengths[0].isascii() or not lengths[0].isdigit():
                raise ApiError(400)
            if (len(lengths[0]) > 5 or int(lengths[0]) > MAX_BODY):
                raise ApiError(413)
            if self.headers.get('Transfer-Encoding') or self.headers.get_content_type() != 'application/json':
                raise ApiError(400)
            length = int(lengths[0])
            try:
                body = self.rfile.read(length)
            except TimeoutError as exc:
                raise ApiError(400) from exc
            if len(body) != length:
                raise ApiError(400)
            return body

        def read_body(self):
            try:
                value = json.loads(self.read_json_bytes().decode('utf-8'))
            except (ValueError, RecursionError) as exc:
                raise ApiError(400) from exc
            if not isinstance(value, dict):
                raise ApiError(400)
            return value

        def idempotency_key(self):
            keys = self.headers.get_all('Idempotency-Key', [])
            if len(keys) != 1 or not valid_text(keys[0], 200):
                raise ApiError(400)
            return keys[0]

        def submit_intake(self, actor, role):
            if role != 'requester':
                raise ApiError(404)
            body = self.read_body()
            category = body.get('category')
            if (body.keys() != {'category', 'text', 'answers'}
                    or not valid_service(category) or (category not in CATALOGUE and not settings_enabled)
                    or not valid_text(body['text'], 4000)
                    or not (valid_answers(category, body['answers']) if category in CATALOGUE else body['answers'] == {})):
                raise ApiError(400)
            route, classification = ROUTES['grievance' if category == 'grievance' else 'general']
            self.observe_submission = classification == 'internal'
            operation = CONFIGURED_INTAKE if settings_enabled else SUBMIT_INTAKE_ATTEMPT
            if department_enrolment and (category == 'moodle-access' or
                    (category == 'access' and body['answers'].get('affected_service') == 'moodle')):
                operation = PUBLISHED_DEPARTMENT_INTAKE
            result = postgres_fixture(database, operation, {
                'policy': clock_policy,
                'actor': actor, 'role': role, 'requester': actor, 'key': self.idempotency_key(),
                'submission': body, 'route': route, 'classification': classification,
                'correlation': str(uuid4()),
            })
            self.reply(201, {'id': result})

        def handle_settings(self, url, actor, role):
            if role != 'service-admin':
                raise ApiError(403)
            parts = url.path.split('/')
            if not url.query and parts[2:] == ['receipt-template']:
                data = {'actor': actor, 'role': role}
                if self.command == 'POST':
                    command = self.read_body()
                    if (set(command) != {'body', 'expected_version'}
                            or not isinstance(command['body'], str)
                            or type(command['expected_version']) is not int
                            or not 1 <= command['expected_version'] < 2**31 - 1):
                        raise ApiError(400)
                    data.update(command=command, key=self.idempotency_key())
                elif self.command != 'GET':
                    raise ApiError(405)
                result = postgres_fixture(database, 'SELECT case_ledger.admin_receipt_template(p) FROM input', data)
                if result is None:
                    raise ApiError(400)
                self.reply(200, result)
                return
            if not url.query and parts[2:3] in (['notices'], ['notifications']):
                data = {'actor': actor, 'role': role}
                if self.command == 'GET' and parts[2:] == ['notifications']:
                    data['action'] = 'rules'
                elif self.command == 'POST':
                    command = self.read_body()
                    if parts[2:] == ['notices']:
                        validate_notice(command)
                        data['action'] = 'notice'
                    elif len(parts) == 4 and parts[2] == 'notifications' and set(command) == {'enabled'} and type(command['enabled']) is bool:
                        command['kind'] = parts[3]
                        data['action'] = 'rule'
                    else:
                        raise ApiError(400)
                    data.update(key=self.idempotency_key(), command=command)
                else:
                    raise ApiError(404)
                self.reply(201 if data['action'] == 'notice' else 200,
                           postgres_fixture(database, 'SELECT case_ledger.admin_service_action(p) FROM input', data))
                return
            if url.query or parts[:3] != ['', 'admin', 'services'] or len(parts) not in (3, 4):
                raise ApiError(404)
            service = parts[3] if len(parts) == 4 else None
            if service is not None and not valid_service(service):
                raise ApiError(400)
            data = {'actor': actor, 'role': role, 'service': service}
            if self.command == 'GET':
                data['action'] = 'history' if service else 'list'
            elif self.command == 'POST' and service:
                cmd = self.read_body()
                if type(cmd.get('expected_version')) is not int or not 0 <= cmd['expected_version'] < 2**31-1:
                    raise ApiError(400)
                if set(cmd) == {'expected_version', 'policy'}:
                    validate_policy(service, cmd['policy'])
                elif set(cmd) != {'expected_version', 'restore_version'} or type(cmd['restore_version']) is not int or not 1 <= cmd['restore_version'] <= cmd['expected_version']:
                    raise ApiError(400)
                data.update(action='publish', key=self.idempotency_key(), command=cmd)
            else:
                raise ApiError(404)
            self.reply(201 if self.command == 'POST' else 200, postgres_fixture(database, SERVICE_SETTINGS, data))

        def handle_intake(self, url, actor, role):
            path = url.path
            data = {'actor': actor, 'role': role, 'correlation': str(uuid4()), 'queue': OSC_QUEUES.get(role)}
            if settings_enabled and self.command == 'GET' and path == '/intake/knowledge':
                params = parse_qs(url.query, keep_blank_values=True, strict_parsing=True, max_num_fields=2)
                if set(params) not in ({'service'}, {'service', 'q'}) or any(len(v) != 1 for v in params.values()):
                    raise ApiError(400)
                service = params['service'][0]
                query = params.get('q', [''])[0]
                if not valid_service(service) or len(query) > 100:
                    raise ApiError(400)
                self.reply(200, postgres_fixture(database, SERVICE_SETTINGS, dict(data, service=service, query=query, action='knowledge')))

            if workspace_enabled and path == '/intake/activity':
                if self.command != 'GET' or role not in OSC_QUEUES:
                    raise ApiError(404)
                dates = parse_qs(url.query, keep_blank_values=True, max_num_fields=2)
                if dates.keys() != {'from', 'through'} or any(len(values) != 1 for values in dates.values()):
                    raise ApiError(400)
                days = {key: date.fromisoformat(values[0]).isoformat() for key, values in dates.items()}
                if any(days[key] != dates[key][0] for key in days) or days['from'] > days['through']:
                    raise ApiError(400)
                result = postgres_fixture(database, 'SELECT case_ledger.agent_activity(p) FROM input', data | days)
                if result is None:
                    raise ApiError(404)
                self.reply(200, result)
                return
            if url.query:
                if path != '/intake/queue':
                    raise ApiError(400)
                options = parse_qs(url.query, keep_blank_values=True, max_num_fields=5)
                if not options or any(len(values) != 1 for values in options.values()):
                    raise ApiError(400)
                allowed = {'after'}
                if workspace_enabled:
                    allowed.update({'q', 'status', 'service', 'priority', 'work'})
                if options.keys() - allowed or ('after' in options and options.keys() - {'after', 'q'}):
                    raise ApiError(400)
                if 'work' in options:
                    work = options['work'][0]
                    if work not in ('mine', 'unassigned'):
                        raise ApiError(400)
                    data['work'] = work
                if 'q' in options:
                    search = options['q'][0].strip()
                    if not valid_text(search, 120):
                        raise ApiError(400)
                    data['query'] = search
                if 'status' in options:
                    status = options['status'][0]
                    if status not in CaseStatus.__members__:
                        raise ApiError(400)
                    data['status_filter'] = status
                if 'service' in options:
                    if not valid_service(options['service'][0]):
                        raise ApiError(400)
                    data['service'] = options['service'][0]
                if 'priority' in options:
                    if options['priority'] != ['review']:
                        raise ApiError(400)
                    data['priority_only'] = True
                if 'after' in options:
                    view, separator, position = options['after'][0].partition(':')
                    if not separator or not position.isascii() or not position.isdecimal() or len(position) > 9:
                        raise ApiError(400)
                    data.update(view=case_uuid(view), after=int(position))
            match self.command, path, role:
                case 'GET', '/intake/questions', 'requester':
                    catalogue = dict(CATALOGUE)
                    if settings_enabled:
                        labels = postgres_fixture(database, SERVICE_SETTINGS, dict(data, action='catalogue'))
                        for service, label in labels.items():
                            catalogue[service] = {**catalogue.get(service, {'questions': []}), 'label': label, 'knowledge_enabled': True}
                    self.reply(200, catalogue)
                case 'GET', '/intake/notices', 'requester':
                    self.reply(200, postgres_fixture(database, READ_INTAKE_NOTICES, data))
                case 'GET', '/intake/queue', _ if role in OSC_QUEUES:
                    data['workspace'] = workspace_enabled
                    if workspace_enabled:
                        data['base_services'] = QUEUE_SERVICES
                    projection = PAGE_AGENT_QUEUE if workspace_enabled else PAGE_INTAKE_QUEUE
                    if 'work' in data:
                        projection = 'SELECT case_ledger.published_work_queue_page(p) FROM input'
                    page = postgres_fixture(database, projection, data)
                    if page is None:
                        raise ApiError(404)
                    if page.get('invalid_service'):
                        raise ApiError(400)
                    self.reply(200, project_queue(page, role) if workspace_enabled else page)
                case 'POST', '/intake/cases', 'requester':
                    self.submit_intake(actor, role)
                case ('GET' | 'POST'), '/intake/receipt', 'requester':
                    retire = self.command == 'POST'
                    if retire and self.read_body():
                        raise ApiError(400)
                    data.update(key=self.idempotency_key(), retire=retire)
                    self.reply(200, postgres_fixture(database, RESOLVE_INTAKE_ATTEMPT, data))
                case _:
                    self.handle_intake_case(path, data, role)

        def handle_intake_case(self, path, data, role):
            if not path.startswith('/intake/cases/'):
                raise ApiError(404)
            segments = path.removeprefix('/intake/cases/').split('/')
            data['id'] = case_uuid(segments[0])
            if incidents_enabled and segments[1:] == ['reopen-incident'] and self.command == 'POST':
                if role != 'requester':
                    raise ApiError(404)
                if self.read_body():
                    raise ApiError(400)
                data['key'] = self.idempotency_key()
                receipt = postgres_fixture(database, 'SELECT case_ledger.reopen_incident_child(p) FROM input', data)
                if receipt is None:
                    raise ApiError(404)
                self.reply(200, receipt)
                return
            if workspace_enabled and role in OSC_QUEUES and segments[1:] == ['assignment'] and self.command in ('GET', 'POST'):
                self.handle_assignment(data)
                return
            if segments[1:] == ['conversation'] and self.command in ('GET', 'POST'):
                if self.command == 'POST':
                    body = self.read_body()
                    kind = body.get('kind')
                    if kind not in ('reply', 'internal_note', 'request_information', 'propose_resolution', 'confirm', 'dispute'):
                        raise ApiError(400)
                    fields = {'kind', 'text', 'proposal'} if kind in ('confirm', 'dispute') else {'kind', 'text'}
                    if set(body) != fields or not valid_text(body.get('text'), 4000):
                        raise ApiError(400)
                    if 'proposal' in fields:
                        if not isinstance(body['proposal'], str):
                            raise ApiError(400)
                        data['proposal'] = case_uuid(body['proposal'])
                    data.update(kind=kind, text=body['text'], key=self.idempotency_key())
                result = postgres_fixture(database, 'SELECT case_ledger.case_conversation(p) FROM input', data)
                if result is None:
                    raise ApiError(404)
                if self.command == 'GET':
                    for message in result:
                        if message['kind'] == 'acknowledgement':
                            message['author'] = 'Automatic service'
                self.reply(201 if self.command == 'POST' else 200, result)
                return
            if self.command == 'GET' and len(segments) == 1 and (role == 'requester' or role in OSC_QUEUES):
                result = postgres_fixture(database, READ_INTAKE_CASE, data)
                if result is not None:
                    projection = project_case(result, role)
                    if incidents_enabled and role == 'requester' and projection['status'] == 'CLOSED_RESOLVED':
                        if postgres_fixture(database, INCIDENT_ACTION, data) == 'reopen':
                            projection['can_reopen_incident'] = True
                            projection['next_action'] = 'If the incident fix did not resolve your issue, reopen this case.'
                    if families_enabled and role == 'agent' and data['actor'] == 'synthetic-osc-agent':
                        projection['can_link_children'] = True
                    self.reply(200, projection)
                    return
            if self.command == 'POST' and segments[1:] == ['assistance'] and role == 'requester':
                self.idempotency_key()
                if self.read_body():
                    raise ApiError(400)
                result = postgres_fixture(database, REQUEST_INTAKE_ASSISTANCE, data)
                if result is not None:
                    self.reply(200, result)
                    return
            raise ApiError(404)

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

        def handle_engineer_work(self, url, actor, role):
            if url.query or role not in ('pilot-engineer', 'pilot-it-coordinator'):
                raise ApiError(404)
            command = {'role': role, 'actor': actor, 'correlation': str(uuid4())}
            query = 'SELECT case_ledger.pilot_engineer_work(p) FROM input'
            status = 200
            if self.command == 'GET' and url.path == '/department/my-work':
                if role == 'pilot-it-coordinator':
                    query = 'SELECT case_ledger.pilot_it_handover(p) FROM input'
                elif handover_continuity:
                    query = 'SELECT case_ledger.pilot_engineer_continuity(p) FROM input'
                    command['operation'] = 'work'
            else:
                parts = url.path.split('/')
                if len(parts) != 5 or parts[2] != 'assignments':
                    raise ApiError(404)
                operation = parts[4]
                command['assignment'] = case_uuid(parts[3])
                if handover_enabled and role == 'pilot-it-coordinator' and (self.command, operation) == ('POST', 'handover'):
                    body = self.read_body()
                    if (set(body) != {'assignee', 'reason'} or not valid_text(body.get('assignee'), 128)
                            or not valid_text(body.get('reason'), 400)):
                        raise ApiError(400)
                    command.update(assignee=body['assignee'], reason=body['reason'], key=self.idempotency_key())
                    query = 'SELECT case_ledger.pilot_it_handover(p) FROM input'
                elif role != 'pilot-engineer':
                    raise ApiError(404)
                elif handover_continuity and operation == 'workflow' and self.command in ('GET', 'POST'):
                    self.handle_named_it_task(command)
                    return
                elif handover_continuity and (self.command, operation) == ('GET', 'conversation'):
                    command['operation'] = operation
                    query = 'SELECT case_ledger.pilot_engineer_continuity(p) FROM input'
                elif self.command == 'POST' and (operation in ('reply', 'receipt')
                                                  or (handover_continuity and operation == 'assistance')):
                    body = self.read_body()
                    command['key'] = self.idempotency_key()
                    if operation == 'receipt' and body == {}:
                        command['receipt'] = True
                    elif operation != 'receipt' and set(body) == {'text'} and valid_text(body['text'], 4000):
                        command['text'] = body['text']
                        status = 201
                        if operation == 'assistance':
                            command['operation'] = operation
                            query = 'SELECT case_ledger.pilot_engineer_continuity(p) FROM input'
                    else:
                        raise ApiError(400)
                else:
                    raise ApiError(404)
            result = postgres_fixture(database, query, command)
            if result is None:
                raise ApiError(404)
            self.reply(status, result)

        def handle_named_it_task(self, permission):
            assignment = permission['assignment']
            data = {'actor': permission['actor'], 'role': 'it', 'department_workspace': '1',
                    'correlation': permission['correlation'], 'named_assignment': assignment}
            if self.command == 'POST':
                body = self.read_body()
                action = body.get('action')
                if not isinstance(action, str) or action not in NAMED_IT_TASK_ACTIONS:
                    raise ApiError(404)
                data['request'] = workflow_command(body, 'it', coordination=True)
                data['key'] = self.idempotency_key()
            else:
                data['request'] = {'action': 'workspace', 'department': 'it'}
            data['request']['named_assignment'] = assignment
            result = postgres_fixture(database, 'SELECT case_ledger.pilot_engineer_continuity(p) FROM input',
                                      dict(permission, operation='task'))
            if result is None:
                raise ApiError(404)
            data['id'] = result['case_id']
            self.reply_workflow(data, 'it')

        def handle_assignment(self, data):
            if self.command == 'POST':
                body = self.read_body()
                if set(body) - {'due_at'} != {'expected_sequence', 'assignee', 'context'}:
                    raise ApiError(400)
                if data['role'] == 'supervisor' and (body['assignee'] is None or 'due_at' in body):
                    raise ApiError(400)
                if body.get('due_at') is not None:
                    if not isinstance(body['due_at'], str) or body['assignee'] is None:
                        raise ApiError(400)
                    due = datetime.fromisoformat(body['due_at'])
                    if due.tzinfo is None:
                        raise ApiError(400)
                    body['due_at'] = due.isoformat()
                expected = body['expected_sequence']
                if (not isinstance(expected, str) or not expected.isascii() or not expected.isdecimal()
                        or len(expected) > 19 or int(expected) > 2**63-1
                        or body['assignee'] is not None and not valid_text(body['assignee'], 100)
                        or not valid_text(body['context'], 1000)):
                    raise ApiError(400)
                data.update(body, key=self.idempotency_key())
            result = postgres_fixture(database, 'SELECT case_ledger.agent_assignment(p) FROM input', data)
            if result is None:
                raise ApiError(404)
            self.reply(201 if self.command == 'POST' else 200, result)

        def handle_manager_team_work(self, url, actor, role):
            if role != 'supervisor':
                raise ApiError(403)
            data = {'actor': actor, 'role': role}
            if url.path != '/reports/team-work':
                if url.query or self.command not in ('GET', 'POST'):
                    raise ApiError(400)
                reference = case_uuid(url.path.removeprefix('/reports/team-work/'))
                self.handle_assignment(dict(data, id=reference, queue='synthetic-osc-queue', correlation=str(uuid4())))
                return
            if self.command != 'GET':
                raise ApiError(405)
            filters = parse_qs(url.query, keep_blank_values=True, strict_parsing=True, max_num_fields=4)
            if (filters.keys() - {'assignee', 'status', 'deadline', 'offset'}
                    or any(len(values) != 1 for values in filters.values())):
                raise ApiError(400)
            options = {key: values[0] for key, values in filters.items()}
            if ('status' in options and options['status'] not in CaseStatus.__members__
                    or 'assignee' in options and not reporting.FILTER.fullmatch(options['assignee'])
                    or 'deadline' in options and options['deadline'] not in ('soon', 'overdue')
                    or 'offset' in options and not re.fullmatch(r'[0-9]{1,7}', options['offset'])):
                raise ApiError(400)
            result = postgres_fixture(database, 'SELECT case_ledger.manager_team_work(p) FROM input', data | options)
            if result is None:
                raise ApiError(404)
            self.reply(200, result)

        def handle_workflow(self, case_id, actor, role):
            data = {'id': case_id, 'actor': actor, 'role': role, 'correlation': str(uuid4())}
            if department_workspace:
                data['department_workspace'] = '1'
            if self.command == 'POST':
                command = workflow_command(self.read_body(), role, coordination=department_workspace)
                if command['action'] == 'take_over_task':
                    if not department_cover_enabled:
                        raise ApiError(404)
                    command.update(action='delegate' if actor.startswith('synthetic-relief:') else 'return', takeover=True)
                data.update(request=command, key=self.idempotency_key())
            elif self.command != 'GET' or role not in ('agent', 'supervisor'):
                raise ApiError(404)

            self.reply_workflow(data, role)

        def reply_workflow(self, data, role):
            lock = WORKFLOW_LOCKS[hash(data['id']) % len(WORKFLOW_LOCKS)] if 'request' in data else nullcontext()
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
                projection = workflow.project(at, version)
                if 'service_targets' in record:
                    projection['sla']['service_targets'] = record['service_targets']
                return projection
            if data['request']['expected_version'] != version:
                raise ApiError(*DATABASE_ERRORS['HC005'])
            try:
                dispatch = workflow.apply(data['request'], at)
            except ValueError as exc:
                raise ApiError(*DATABASE_ERRORS['HC006']) from exc
            append_sql = APPEND_WORKFLOW
            if department_cover_enabled and data['request']['action'] in ('delegate', 'return'):
                append_sql = 'SELECT case_ledger.append_department_handoff(p) FROM input'
            if (incidents_enabled and role == 'agent' and data['request'].get('target') == 'resolved'
                    and postgres_fixture(database, INCIDENT_ACTION, data) == 'close'):
                workflow.close_through_incident(at)
                append_sql = 'SELECT case_ledger.close_shared_incident(p) FROM input'
            status = workflow.case.status.name
            if role in ('requester', 'delegate'):
                response = {'version': version + 1, 'status': status}
            else:
                projection = workflow.project(at, version + 1)
                response = (
                    {'version': version + 1, 'task': projection['tasks'][role]}
                    if department_name(role) else projection
                )
            outcome = {'contract': 4}
            if dispatch:
                outcome['dispatch'] = {'cycle': len(workflow.previous_task_cycles), 'targets': dispatch}
            result = postgres_fixture(database, append_sql, {
                **data, 'outcome': outcome, 'as_of': at.isoformat(), 'status': status, 'response': response,
                'report_insert': True,
            })
            if result is None:
                raise ApiError(404)
            if (not isinstance(result, dict) or type(result.get('inserted')) is not bool
                    or not isinstance(result.get('response'), dict)):
                raise ApiError(503)
            if dispatch and result['inserted'] and 'named_assignment' not in data:
                self.record_access_check(data, version + 1, outcome['dispatch'])
            return result['response']

        def record_access_check(self, prior, origin_version, dispatch):
            observed = observe_access()
            scope = {'id': prior['id'], 'actor': 'synthetic-access-connector', 'role': 'connector',
                     'correlation': prior['correlation']}
            if department_workspace:
                scope['department_workspace'] = '1'
            command = {'action': 'connector_result', 'origin_version': origin_version, **dispatch}
            outcome = {'contract': 3, 'timed_out': observed.timed_out, 'unavailable': observed.unavailable,
                       'completed_at': observed.completed_at.isoformat(), 'fact': observed.fact}
            result = postgres_fixture(database, APPEND_WORKFLOW, {
                **scope, 'key': f'access-check-{origin_version}', 'outcome': outcome, 'request': command,
            })
            if result is None:
                raise ApiError(404)

        def handle_connector(self, url):
            if not connector_enabled or url.query:
                raise ApiError(404)
            if url.path != connector_fixtures.SURVEY_EVENTS:
                result = connector_fixtures.read_context(self.command, url.path, self.headers)
                self.reply(200, result)
                return
            if self.command != 'POST':
                raise ApiError(405)
            event = connector_fixtures.signed_event(self.headers, self.read_json_bytes())
            if event['event_type'] == connector_fixtures.ANONYMOUS:
                self.reply(200, connector_fixtures.receive_anonymous(event))
                return
            parameters = connector_fixtures.referral_parameters(event)
            reference = postgres_fixture(database, ACCEPT_REFERRAL, parameters)
            self.reply(201, {'id': reference})

        def handle_governance(self, segments, actor, role):
            if self.command == 'POST' and segments == ['governance', 'export-expiry']:
                if self.read_body():
                    raise ApiError(400)
                result = postgres_fixture(database, GOVERNANCE, {'actor': actor, 'role': role, 'action': 'observe_expiry'})
                if result is None:
                    raise ApiError(404)
                self.reply(200, result)
                return True
            match self.command, segments:
                case 'POST', ['cases', case_id, 'exports']:
                    action = 'create'
                case 'POST', ['cases', case_id, 'exports', export_id, 'download']:
                    action = 'download'
                case 'DELETE', ['cases', case_id, 'retention-record']:
                    action = 'dispose'
                case _:
                    return False
            body = self.read_body()
            if body.keys() != {'purpose'} or not valid_text(body['purpose'], 100):
                raise ApiError(400)
            data = {'case_id': case_uuid(case_id), 'actor': actor, 'role': role,
                    'action': action, 'purpose': body['purpose']}
            if action == 'download':
                data['export_id'] = case_uuid(export_id)
            else:
                data['key'] = self.idempotency_key()
            result = postgres_fixture(database, GOVERNANCE, data)
            if result is None:
                raise ApiError(404)
            if result.get('expired'):
                raise ApiError(410)
            self.reply(201 if action == 'create' else 200, result)
            return True

        def handle_case(self):
            self.observe_submission = False
            self.request_started = monotonic()
            try:
                url = urlsplit(self.path)
                path = url.path
                if self.command == 'GET' and path == '/health/live':
                    self.reply(200, {'status': 'ok'})
                    return
                if self.command == 'GET' and path == '/health/ready':
                    try:
                        ready = postgres_fixture(database, CHECK_READINESS, {}, statement_timeout_ms=4000) is True
                    except (ApiError, ValueError):
                        ready = False
                    if observations is not None:
                        observations.readiness(ready)
                    self.reply(200 if ready else 503, {'status': 'ready' if ready else 'not_ready'})
                    return
                if pilot_enabled and path == '/pilot' and self.command == 'GET':
                    self.serve_asset(('pilot.html', 'text/html'), ASSET_DIRECTORY)
                    return
                if path.startswith(connector_fixtures.PREFIX):
                    self.handle_connector(url)
                    return
                if path == '/service-admin' and not settings_enabled:
                    raise ApiError(404)
                if engineer_enabled and self.command == 'GET' and path in ('/department/engineer', '/department/engineer.js'):
                    asset = ('engineer.html', 'text/html') if path.endswith('/engineer') else ('engineer.js', 'text/javascript')
                    self.serve_asset(asset, ASSET_DIRECTORY)
                    return
                if department_workspace and self.command == 'GET' and path in DEPARTMENT_ASSETS:
                    self.serve_asset(DEPARTMENT_ASSETS[path], ASSET_DIRECTORY)
                    return
                if intake_enabled and self.command == 'GET' and path in ASSETS:
                    self.serve_asset(ASSETS[path], ASSET_DIRECTORY)
                    return
                if self.command == 'GET' and path in reporting.ASSETS and (manager_reporting or executive_insights):
                    if (path == '/reporting/manager' and not manager_reporting
                            or path == '/reporting/executive' and not executive_insights):
                        raise ApiError(404)
                    self.serve_asset(reporting.ASSETS[path], reporting.ASSET_DIRECTORY)
                    return
                department_path = department_workspace and path == '/department/tasks' and self.command == 'GET'
                engineer_path = engineer_enabled and (path == '/department/my-work' or path.startswith('/department/assignments/'))
                workflow_path = (workflow_policy is not None and path.startswith('/cases/')
                                 and path.endswith('/workflow'))
                intake_path = intake_enabled and path.startswith('/intake/')
                executive_path = executive_insights and self.command == 'GET' and path == '/analytics/executive'
                preview_path = path == '/admin/policy-preview' or path.startswith('/admin/policy-preview/')
                actor, role = verifier.verify(self.headers, allow_department=workflow_path or department_path,
                                              allow_engineer=engineer_path,
                                              allow_it_coordinator=engineer_path and handover_enabled,
                                              allow_relief=department_workspace and (workflow_path or department_path),
                                              allow_colleague=intake_path and workspace_enabled,
                                              allow_restricted_agent=intake_path, allow_executive=executive_path,
                                              allow_service_admin=(settings_enabled and path.startswith('/admin/'))
                                              or (preview_enabled and preview_path))
                if engineer_path:
                    self.handle_engineer_work(url, actor, role)
                    return
                if preview_path:
                    if not preview_enabled or url.query:
                        raise ApiError(404)
                    if role != 'service-admin':
                        raise ApiError(403)
                    if self.command == 'GET' and path == '/admin/policy-preview':
                        self.reply(200, {'scenarios': ['ordinary', 'refusal']})
                        return
                    service = path.removeprefix('/admin/policy-preview/')
                    if self.command != 'POST' or not valid_service(service):
                        raise ApiError(404)
                    self.reply(200, preview_policy(service, self.read_body()))
                    return
                if settings_enabled and path.startswith('/admin/'):
                    self.handle_settings(url, actor, role)
                    return
                if manager_work_enabled and (path == '/reports/team-work' or path.startswith('/reports/team-work/')):
                    self.handle_manager_team_work(url, actor, role)
                    return
                if manager_reporting and path == '/reports/improvements':
                    if role != 'supervisor':
                        raise ApiError(403)
                    if self.command not in ('GET','POST'):
                        raise ApiError(405)
                    body = self.read_body() if self.command == 'POST' else None
                    params = reporting.improvement_parameters(url.query, body)
                    if body is not None:
                        params['key'] = self.idempotency_key()
                    params.update(actor=actor, role=role)
                    report = postgres_fixture(database, 'SELECT case_ledger.improvement_register(p) FROM input', params)
                    self.reply(201 if body is not None else 200, report)
                    return
                if manager_reporting and path in reporting.REPORTS:
                    if role != 'supervisor':
                        raise ApiError(403)
                    projection = reporting.REPORTS[path]
                    if self.command != ('POST' if projection == 'export' else 'GET'):
                        raise ApiError(405)
                    params = reporting.parameters(url.query, projection)
                    if projection == 'export':
                        params['key'] = self.idempotency_key()
                    params.update(actor=actor, role=role, projection=projection)
                    if projection == 'operations':
                        try:
                            delivery = postgres_fixture(database, MANAGER_REPORT, params)
                        except ApiError as exc:
                            if exc.status != 503:
                                raise
                            delivery = {'state': 'unknown', 'observed_at': None}
                        self.reply(200, {**observations.report(), 'delivery': delivery})
                    else:
                        self.reply(200, postgres_fixture(database, MANAGER_REPORT, params))
                    return
                if department_path:
                    if not department_name(role):
                        raise ApiError(404)
                    work = {'work=mine': 'mine', 'work=team': 'team', '': None}.get(url.query, '')
                    if work == '':
                        raise ApiError(400)
                    records = postgres_fixture(database, 'SELECT case_ledger.department_workspace(p) FROM input',
                                               {'actor': actor, 'role': role,
                                                'team_cover': '1' if department_cover_enabled and work == 'team' else '0'})
                    if records is None:
                        raise ApiError(404)
                    self.reply(200, department_board(records, role, actor, work, department_cover_enabled))
                    return
                if executive_path:
                    if role != 'executive':
                        raise ApiError(403)
                    filters = parse_qs(url.query, keep_blank_values=True, strict_parsing=True, max_num_fields=2)
                    if filters.keys() != {'service', 'period'}:
                        raise ApiError(400)
                    service, year = filters['service'][0], filters['period'][0]
                    if service not in ('general', 'moodle-access') or not (
                        year.isascii() and len(year) == 4 and year.isdigit() and 2000 <= int(year) <= 2100
                    ):
                        raise ApiError(400)
                    self.reply(200, postgres_fixture(database, EXECUTIVE, {'year': int(year), 'service': service}))
                    return
                if intake_path:
                    self.handle_intake(url, actor, role)
                    return
                if self.command == 'GET' and path == '/analytics/case-families':
                    if not families_enabled or role not in ('agent', 'analyst'):
                        raise ApiError(404)
                    data = {'role': role, 'actor': actor, 'queue': 'synthetic-osc-queue',
                            'correlation': str(uuid4())}
                    self.reply(200, postgres_fixture(database, 'SELECT case_ledger.case_family_counts(p) FROM input', data))
                    return
                parts = path.strip('/').split('/')
                if len(parts) == 3 and parts[0] == 'cases' and parts[2] == 'children':
                    if not families_enabled:
                        raise ApiError(404)
                    data = {'id': case_uuid(parts[1]), 'actor': actor, 'role': role,
                            'queue': 'synthetic-osc-queue' if role in ('agent', 'analyst') else None,
                            'correlation': str(uuid4())}
                    if self.command == 'POST':
                        body = self.read_body()
                        if set(body) == {'child_id'} and isinstance(body['child_id'], str):
                            data['child'] = case_uuid(body['child_id'])
                        elif set(body) == {'text'} and valid_text(body['text'], 4000):
                            data['text'] = body['text']
                        else:
                            raise ApiError(400)
                        data['key'] = self.idempotency_key()
                    elif self.command != 'GET':
                        raise ApiError(404)
                    result = postgres_fixture(database, 'SELECT case_ledger.case_children(p) FROM input', data)
                    if result is None:
                        raise ApiError(404)
                    self.reply(200, result)
                    return
                if local_governance and self.handle_governance(path.split('/')[1:], actor, role):
                    return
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
                    self.observe_submission = classification == 'internal'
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
                        if department_workspace:
                            data['policy']['department_workspace'] = '1'
                    operation = CREATE
                    if category == 'moodle-access':
                        operation = PUBLISHED_DEPARTMENT_INTAKE if department_workspace and settings_enabled else CREATE_WORKFLOW
                    result = postgres_fixture(database, operation, data)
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
            except connector_fixtures.ConnectorError as exc:
                self.reply(exc.status, {'error': exc.status})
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


ACCEPT_REFERRAL = 'SELECT to_json(case_ledger.accept_survey_referral(p)) FROM input'

MANAGER_REPORT = 'SELECT case_ledger.scoped_manager_report(p) FROM input'
EXECUTIVE = "SELECT case_ledger.executive_report((p->>'year')::integer, p->>'service') FROM input"

GOVERNANCE = 'SELECT case_ledger.synthetic_governance(p) FROM input'
CHECK_READINESS = 'SELECT to_json(case_ledger.probe_intake_readiness()) FROM input WHERE p IS NOT NULL'
CREATE = 'SELECT to_json(case_ledger.submit_case(p)) FROM input'
READ = 'SELECT case_ledger.read_cases(p) FROM input'
CHANGE = 'SELECT case_ledger.change_case(p) FROM input'
CREATE_WORKFLOW = 'SELECT to_json(case_ledger.submit_local_workflow(p)) FROM input'
READ_WORKFLOW = 'SELECT case_ledger.read_local_workflow(p) FROM input'
INCIDENT_ACTION = 'SELECT to_json(case_ledger.incident_action(p)) FROM input'
APPEND_WORKFLOW = 'SELECT case_ledger.append_local_workflow(p) FROM input'
READ_INTAKE_NOTICES = 'SELECT case_ledger.read_intake_notices(p) FROM input'
READ_INTAKE_CASE = 'SELECT case_ledger.read_intake_case(p) FROM input'
SERVICE_SETTINGS = 'SELECT case_ledger.service_settings(p) FROM input'
PUBLISHED_DEPARTMENT_INTAKE = 'SELECT to_json(case_ledger.submit_published_department_case(p)) FROM input'
CONFIGURED_INTAKE = 'SELECT to_json(case_ledger.submit_configured_intake(p)) FROM input'
SUBMIT_INTAKE_ATTEMPT = 'SELECT to_json(case_ledger.submit_intake_attempt(p)) FROM input'
RESOLVE_INTAKE_ATTEMPT = 'SELECT case_ledger.resolve_intake_attempt(p) FROM input'
PAGE_AGENT_QUEUE = 'SELECT case_ledger.published_agent_queue_page(p) FROM input'
PAGE_INTAKE_QUEUE = 'SELECT case_ledger.page_intake_queue(p) FROM input'
REQUEST_INTAKE_ASSISTANCE = 'SELECT case_ledger.request_intake_assistance(p) FROM input'


if __name__ == '__main__':
    if os.getenv('APP_ENV') != 'development' or os.getenv('HELP_SYNTHETIC_CASE_API') != '1':
        raise SystemExit('The synthetic case API requires explicit development opt-in')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=8081)
    parser.add_argument('--local-manager-reporting', action='store_true')
    parser.add_argument('--local-executive-insights', action='store_true')

    parser.add_argument('--local-governance', action='store_true')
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
                     access_check=lambda: args.synthetic_connector_evidence, executive_insights=args.local_executive_insights, manager_reporting=args.local_manager_reporting,
                     local_governance=args.local_governance, **config) as server:
        server.serve_forever()
