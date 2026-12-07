"""Configured synthetic department tasks, clocks and scoped OSC review."""
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
import re

from app.workflow import (
    Case, CaseClock, CaseStatus, SlaPolicy, TERMINAL_CASE_STATUSES, Task,
    TaskStatus, WAITING_STATUSES, transition, transition_task, utc_time,
)


RESERVED_ROLES = {'a', 'b', 'requester', 'delegate', 'agent', 'analyst', 'supervisor', 'connector'}
FIXTURE_FACTS = ('fixture-a', 'fixture-b')
TERMINAL_TASKS = {TaskStatus.COMPLETED, TaskStatus.REJECTED, TaskStatus.CANCELLED}
TASK_ACTIONS = {
    'start': TaskStatus.IN_PROGRESS, 'complete': TaskStatus.COMPLETED,
    'reject': TaskStatus.REJECTED,
}
COORDINATION_ACTIONS = {'delegate', 'return', 'wait', 'resume_task', 'escalate_task'}
NEXT_ACTIONS = {
    'ownership_rejected': 'Review the rejected assignment',
    'conflicting_evidence': 'Reconcile the prerequisite evidence',
    'connector_timeout': 'Retry the access check when the connector recovers',
    'connector_unavailable': 'Retry the access check when the connector recovers',
    'connector_evidence_missing': 'Obtain the required evidence from the connector',
    'connector_pending': 'Obtain the pending connector result',
    'missing_prerequisites': 'Verify outstanding prerequisite work',
    'remedy_disputed': 'Review the dispute with the requester',
    'legacy_remedy_evidence_missing': 'Review the legacy remedy evidence and reopen if needed',
    'connector_result_incompatible': 'Review the access check against the current case evidence',
    'historical_task_action_requires_review': 'Verify the recorded work with the department before repeating it',
}


@dataclass(frozen=True)
class OlaPolicy:
    finance: int = 14400
    registry: int = 14400
    it: int = 7200

    version = 'T005-OLA-LOCAL-v1'

    def __post_init__(self):
        for threshold in (self.finance, self.registry, self.it):
            if type(threshold) is not int or not 0 < threshold <= 31_536_000:
                raise ValueError('OLA thresholds must be positive whole seconds up to one year')


@dataclass(frozen=True)
class TaskRule:
    ola_seconds: int
    prerequisites: tuple[str, ...] = ()
    connector: str | None = None

    def __post_init__(self):
        if type(self.ola_seconds) is not int or not 0 < self.ola_seconds <= 31_536_000:
            raise ValueError('OLA thresholds must be positive whole seconds up to one year')
        if not isinstance(self.prerequisites, (list, tuple)) or any(
            not department_name(item) for item in self.prerequisites
        ):
            raise ValueError('Invalid prerequisite list')
        if len(set(self.prerequisites)) != len(self.prerequisites):
            raise ValueError('Duplicate prerequisite')
        if self.connector not in (None, 'check', 'evidence'):
            raise ValueError('Invalid connector mode')
        object.__setattr__(self, 'prerequisites', tuple(self.prerequisites))


def department_name(value):
    return (isinstance(value, str) and value not in RESERVED_ROLES
            and re.fullmatch(r'[a-z][a-z0-9-]{0,31}', value) is not None)


def task_catalogue(settings, ola, remedy_department):
    if settings is None:
        settings = {
            'finance': {'ola_seconds': ola.finance},
            'registry': {'ola_seconds': ola.registry},
            'it': {'ola_seconds': ola.it, 'prerequisites': ['finance', 'registry'], 'connector': 'check'},
        }
    if not isinstance(settings, dict) or not settings or any(not department_name(name) for name in settings):
        raise ValueError('Invalid department catalogue')
    if not department_name(remedy_department) or remedy_department not in settings:
        raise ValueError('Remedy department must be configured')
    try:
        rules = {name: TaskRule(**rule) for name, rule in settings.items()}
    except TypeError as exc:
        raise ValueError('Invalid task rule') from exc
    remaining = {name: set(rule.prerequisites) for name, rule in rules.items()}
    while remaining:
        ready = {name for name, dependencies in remaining.items() if not dependencies}
        if not ready:
            raise ValueError('Task dependencies must be configured and acyclic')
        remaining = {name: dependencies - ready for name, dependencies in remaining.items() if name not in ready}
    return rules


@dataclass(frozen=True)
class AccessCheckOutcome:
    timed_out: bool
    completed_at: datetime
    unavailable: bool = False
    fact: str | None = None


@dataclass(frozen=True)
class HistoricalAssignment:
    observation_version: int
    verified: bool
    assigned_at: datetime


@dataclass(frozen=True)
class HistoricalTask:
    assignment: HistoricalAssignment
    authorised_start: bool
    completed: bool = False


def recorded_completion(timed, stored, assignment, terminal_at):
    completed = replace(timed, task=replace(timed.task, status=TaskStatus.COMPLETED),
                        assigned_at=None, terminal_at=None)
    unavailable = completed.project(terminal_at)
    if (not isinstance(stored, dict) or assignment > terminal_at
            or type(stored.get('elapsed_seconds')) not in (int, float)
            or type(stored.get('threshold_seconds')) is not int):
        return unavailable
    try:
        expected = replace(completed, assigned_at=assignment, terminal_at=terminal_at).project(terminal_at)
    except OverflowError:
        return unavailable
    if stored.get('breached') is not expected['breached']:
        return unavailable
    return expected if all(stored.get(key) == value for key, value in expected.items()) else unavailable


@dataclass(frozen=True)
class TimedTask:
    task: Task
    assigned_at: datetime | None
    threshold: int
    terminal_at: datetime | None = None

    def project(self, at):
        deadline = elapsed = None
        if self.assigned_at is not None:
            deadline = self.assigned_at + timedelta(seconds=self.threshold)
            elapsed = ((self.terminal_at or at) - self.assigned_at).total_seconds()
        return {
            'status': self.task.status.value,
            'assigned_at': timestamp(self.assigned_at),
            'terminal_at': timestamp(self.terminal_at),
            'deadline': timestamp(deadline),
            'elapsed_seconds': elapsed,
            'threshold_seconds': self.threshold,
            'breached': elapsed is not None and elapsed > self.threshold,
        }


def timestamp(value):
    return utc_time(value).isoformat() if value is not None else None


class DepartmentWorkflow:
    def __init__(self, case_id, owner, accepted_at, sla, ola, *, task_rules=None, remedy_department='it'):
        accepted_at = utc_time(accepted_at)
        self.case = Case(case_id, owner, CaseStatus.NEW)
        self.accepted_at = accepted_at
        self.clock = CaseClock(accepted_at, sla)
        self.rules = task_catalogue(task_rules, ola, remedy_department)
        self.remedy_department = remedy_department
        self.required_facts = {name for rule in self.rules.values() for name in rule.prerequisites}
        self.tasks = self.initial_tasks(accepted_at)
        self.coordination = {}
        self.facts = {}
        self.reviews = {}
        self.conflicts = {}
        self.conflict_blocked = set()
        self.incompatible_checks = {}
        self.historical_reviews = {}
        self.historical_tasks = {}
        self.historical_facts = {}
        self.historical_remedy = False
        self.cycle_start = accepted_at
        self.follow_up = None
        self.requester_confirmed = False
        self.previous_task_cycles = []

    def start_remedy_cycle(self, at):
        self.cancel_open_tasks(at, 'A new remedy cycle was opened')
        self.previous_task_cycles.append({
            'tasks': {name: timed.project(at) for name, timed in self.tasks.items()},
            'completion_facts': dict(self.facts),
            'osc_reviews': self.project_reviews(),
        })
        self.tasks = self.initial_tasks(at)
        self.coordination.clear()
        self.facts.clear()
        self.reviews.clear()
        self.conflicts.clear()
        self.conflict_blocked.clear()
        self.incompatible_checks.clear()
        self.historical_reviews.clear()
        self.historical_tasks.clear()
        self.historical_facts.clear()
        self.historical_remedy = False
        self.cycle_start = at
        self.requester_confirmed = False

    def finish_legacy_history(self, reopened, delivery_recorded):
        if self.case.status in (CaseStatus.RESOLVED, CaseStatus.PENDING_CONFIRMATION):
            if (not delivery_recorded or self.tasks[self.remedy_department].task.status is not TaskStatus.COMPLETED
                    or self.remedy_department in self.conflict_blocked):
                self.requester_confirmed = False
                self.flag('legacy_remedy_evidence_missing', self.clock.since)
        elif reopened and self.case.status not in TERMINAL_CASE_STATUSES:
            self.start_remedy_cycle(self.clock.since)

    def cancel_open_tasks(self, at, reason):
        for name, timed in self.tasks.items():
            if timed.task.status not in TERMINAL_TASKS:
                self.move_task(name, TaskStatus.CANCELLED, at, reason)

    def initial_tasks(self, at):
        tasks = {}
        for name, rule in self.rules.items():
            blocked = bool(rule.prerequisites or rule.connector)
            status = TaskStatus.BLOCKED if blocked else TaskStatus.ASSIGNED
            tasks[name] = TimedTask(Task(name, self.case.reference, name, status, rule.prerequisites),
                                    None if blocked else at, rule.ola_seconds)
        return tasks

    def coordinate_task(self, name, action, command, at):
        if name not in self.tasks or self.tasks[name].task.status in TERMINAL_TASKS:
            raise ValueError('Task is unavailable')
        state = self.coordination.setdefault(name, {
            'on_relief': False, 'handoffs': 0, 'waiting': None, 'escalation': None,
        })
        if action in ('delegate', 'return'):
            if command.get('takeover') and self.tasks[name].task.status != TaskStatus.IN_PROGRESS:
                raise ValueError('Only in-progress work can be taken over')
            if state['on_relief'] == (action == 'delegate'):
                raise ValueError('The task already has this duty assignment')
            state['on_relief'] = action == 'delegate'
            state['handoffs'] += 1
        elif action == 'resume_task':
            if state['waiting'] is None:
                raise ValueError('The task is not waiting')
            state['waiting'] = None
        else:
            field = 'waiting' if action == 'wait' else 'escalation'
            if state[field] is not None:
                raise ValueError('Task already has this coordination state')
            state[field] = {'reason': command['reason'], 'next_action': command['next_action'],
                            'recorded_at': timestamp(at)}

    def exception_keeps_clock_active(self):
        return bool(self.conflicts or 'ownership_rejected' in self.reviews)

    def move_task(self, name, target, at, reason=''):
        timed = self.tasks[name]
        task = transition_task(
            timed.task, target, completed=self.facts.keys(),
            conflict=name in self.conflict_blocked, reason=reason,
        )
        self.tasks[name] = replace(
            timed, task=task, terminal_at=at if target in TERMINAL_TASKS else None,
            assigned_at=(timed.assigned_at or at) if target is TaskStatus.ASSIGNED else timed.assigned_at,
        )

    def flag(self, code, at):
        self.reviews.setdefault(code, at)

    def flag_conflict(self, department, at):
        self.conflicts.setdefault(department, at)
        affected = {department}
        while affected:
            self.conflict_blocked.update(affected)
            for name in affected:
                if self.tasks[name].task.status in {TaskStatus.ASSIGNED, TaskStatus.IN_PROGRESS}:
                    self.move_task(name, TaskStatus.BLOCKED, at, NEXT_ACTIONS['conflicting_evidence'])
            affected = {name for name, rule in self.rules.items()
                        if name not in self.conflict_blocked and affected.intersection(rule.prerequisites)}

    def join(self, at, observed, *, historical_assignments=None, approved_repeats=()):
        held = self.replay_retry_holds() - set(approved_repeats)
        ready = {
            name: {item: self.facts[item] for item in rule.prerequisites}
            for name, rule in self.rules.items()
            if self.tasks[name].task.status is TaskStatus.BLOCKED
            and name not in held
            and set(rule.prerequisites) <= self.facts.keys()
        }
        for name, facts in ready.items():
            if len(set(facts.values())) > 1 and name not in self.conflict_blocked:
                self.flag_conflict(name, at)
        if historical_assignments is not None and self.conflicts:
            # Early contract 2 held the join. Retain work the ledger proves was authorised.
            ready = {name: facts for name, facts in ready.items() if name in historical_assignments}
        connector_tasks = {}
        for name, facts in ready.items():
            if name in self.conflict_blocked:
                continue
            if self.rules[name].connector:
                connector_tasks[name] = facts
            else:
                self.move_task(name, TaskStatus.ASSIGNED, at)
        if not connector_tasks:
            return None
        if observed is None:
            return connector_tasks
        self.apply_access_check(connector_tasks, at, observed, historical_result=historical_assignments is not None)
        return False

    def apply_access_check(self, connector_tasks, at, observed, *, historical_result=False):
        checked_at = max(at, utc_time(observed.completed_at))
        self.clock = self.clock.advance(
            self.case.status, checked_at, force_active=self.exception_keeps_clock_active(),
        )
        for code in ('connector_timeout', 'connector_unavailable', 'connector_evidence_missing'):
            self.reviews.pop(code, None)
        if observed.timed_out or observed.unavailable:
            self.flag('connector_timeout' if observed.timed_out else 'connector_unavailable', checked_at)
            return
        contradictions = {name for name, facts in connector_tasks.items()
                          if self.contradicts_access_fact(name, facts, observed)}
        if historical_result and contradictions:
            # Contract 2 rejected all pending connector assignments on a contradiction.
            for name in connector_tasks:
                if name in contradictions:
                    self.flag_conflict(name, checked_at)
            return
        for name, facts in connector_tasks.items():
            if name in self.conflict_blocked:
                continue
            if self.rules[name].connector == 'evidence' and observed.fact is None:
                self.flag('connector_evidence_missing', checked_at)
            elif name in contradictions:
                self.flag_conflict(name, checked_at)
            else:
                self.move_task(name, TaskStatus.ASSIGNED, checked_at)

    def contradicts_access_fact(self, name, facts, observed):
        return (self.rules[name].connector == 'evidence' and facts
                and observed.fact is not None and observed.fact not in facts.values())

    def matching_access_targets(self, command, *, held=()):
        if (command['cycle'] != len(self.previous_task_cycles)
                or self.case.status in TERMINAL_CASE_STATUSES):
            return {}
        return {
            name: prerequisites for name, prerequisites in command['targets'].items()
            if self.tasks[name].task.status is TaskStatus.BLOCKED and name not in self.conflict_blocked
            and name not in held
            and all(self.facts.get(item) == fact for item, fact in prerequisites.items())
        }

    def discarded_access_targets(self, command, observed, cycle):
        if observed.timed_out or observed.unavailable:
            return set()
        # Scope identifies candidates for review even if its provenance is incomplete.
        # Use only current catalogue and prerequisite facts to identify affected tasks.
        claimed = command.get('targets')
        if not isinstance(claimed, dict):
            return set()
        candidates = {
            name: {item: self.facts[item] for item in rule.prerequisites}
            for name, rule in self.rules.items()
            if name in claimed and rule.connector and set(rule.prerequisites) <= self.facts.keys()
        }
        return {
            name for name, facts in self.matching_access_targets({'cycle': cycle, 'targets': candidates}).items()
            if (self.rules[name].connector != 'evidence' or observed.fact is not None)
            and not self.contradicts_access_fact(name, facts, observed)
        }

    def historical_connector_targets(self, candidates):
        facts = self.historical_facts | self.facts
        targets = {
            name: {item: facts[item] for item in rule.prerequisites}
            for name, rule in self.rules.items()
            if rule.connector and name not in candidates
            and set(rule.prerequisites) <= facts.keys()
            and self.tasks[name].task.status is TaskStatus.BLOCKED
            and name not in self.conflict_blocked
            and len({facts[item] for item in rule.prerequisites}) <= 1
        }
        historical = {name: scope for name, scope in targets.items() if scope.keys() - self.facts.keys()}
        current = {name: scope for name, scope in targets.items() if name not in historical}
        return historical, current

    def refer_historical_observation(self, targets, observed, version, assignment, candidates):
        origin, verified = assignment.observation_version, assignment.verified
        review = self.historical_reviews[origin]
        if not verified:
            review['verification'] = 'unverified'
        for name, facts in targets.items():
            review['actions'].append((name, 'connector_result', version))
            if name not in review['departments']:
                review['departments'].append(name)
            if (not observed.timed_out and not observed.unavailable
                    and (self.rules[name].connector != 'evidence' or observed.fact is not None)
                    and not self.contradicts_access_fact(name, facts, observed)):
                candidates.setdefault(name, assignment)

    def discarded_result(self, targets, version, at, verified):
        self.historical_reviews[version] = {
            'verification': 'verified' if verified else 'unverified',
            'departments': sorted(targets), 'actions': [], 'raised_at': at,
            'completed': {}, 'decisions': {},
        }

    def refer_historical_action(self, row, at, discarded_targets, writer_at):
        command = row['request']
        action, name = command['action'], command.get('department')
        if (action not in ('start', 'complete') or name not in self.tasks
                or self.case.status in TERMINAL_CASE_STATUSES or name in self.conflict_blocked
                or self.tasks[name].task.status is not TaskStatus.BLOCKED):
            return False
        authorised = (row.get('provenance') or {}).get('authorised', False)
        if action == 'start':
            candidate = discarded_targets.get(name)
            if not candidate or name in self.historical_tasks:
                return False
            version, verified = candidate.observation_version, candidate.verified
            review = self.historical_reviews[version]
            self.historical_tasks[name] = HistoricalTask(candidate, authorised)
            if not (verified and authorised):
                review['verification'] = 'unverified'
        else:
            prior = self.historical_tasks.get(name)
            if prior is None or prior.completed:
                return False
            if name in self.required_facts and command.get('evidence') not in FIXTURE_FACTS:
                return False
            version = prior.assignment.observation_version
            review = self.historical_reviews[version]
            self.historical_tasks[name] = replace(prior, completed=True)
            corroborated = prior.assignment.verified and prior.authorised_start and authorised
            review['completed'][name] = recorded_completion(
                self.tasks[name], row.get('completed_task_response') if corroborated else None,
                prior.assignment.assigned_at, writer_at,
            )
            if not authorised:
                review['verification'] = 'unverified'
            self.historical_remedy |= name == self.remedy_department
            if name in self.required_facts:
                self.historical_facts[name] = command['evidence']
                for dependent, rule in self.rules.items():
                    if (name in rule.prerequisites and not rule.connector
                            and set(rule.prerequisites) <= self.facts.keys() | self.historical_facts.keys()):
                        discarded_targets.setdefault(dependent, HistoricalAssignment(
                            version, review['verification'] == 'verified', writer_at,
                        ))
        if name not in review['departments']:
            review['departments'].append(name)
        review['actions'].append((name, action, row['version']))
        self.advance_clock(at)
        return True

    def replay_retry_holds(self):
        return {
            name for review in self.historical_reviews.values()
            for name in (review['departments'] if review['verification'] == 'unverified' else review['completed'])
        }

    def replay_approved_targets(self, origin_version):
        return {name for review in self.historical_reviews.values()
                for name, decision in review['decisions'].items() if decision == origin_version}

    def preserve_terminal_replay(self, frozen):
        for review in self.historical_reviews.values():
            review['terminal_history'] = True
        if frozen and isinstance(frozen.get('sla'), dict) and isinstance(frozen.get('tasks'), dict):
            sla = frozen['sla']
            self.clock = replace(
                self.clock, gross=timedelta(seconds=sla['gross_seconds']),
                active=timedelta(seconds=sla['active_seconds']),
                wait_totals=tuple(timedelta(seconds=sla['waiting_seconds'][status.value])
                                  for status in WAITING_STATUSES),
            )
            for name, projection in frozen['tasks'].items():
                timed = self.tasks[name]
                self.tasks[name] = replace(
                    timed, task=replace(timed.task, status=TaskStatus(projection['status'])),
                    assigned_at=datetime.fromisoformat(projection['assigned_at']) if projection['assigned_at'] else None,
                    terminal_at=datetime.fromisoformat(projection['terminal_at']) if projection['terminal_at'] else None,
                )
            return
        for name, historical in self.historical_tasks.items():
            timed = self.tasks[name]
            if timed.assigned_at is not None or not historical.completed:
                continue
            stored = self.historical_reviews[historical.assignment.observation_version]['completed'][name]
            self.tasks[name] = replace(
                timed, task=replace(timed.task, status=TaskStatus.COMPLETED),
                assigned_at=datetime.fromisoformat(stored['assigned_at']) if stored['assigned_at'] else None,
                terminal_at=datetime.fromisoformat(stored['terminal_at']) if stored['terminal_at'] else None,
            )

    def apply_scoped_access_check(self, command, at, observed, approved_repeats):
        matching = self.matching_access_targets(command, held=self.replay_retry_holds() - approved_repeats)
        cycle = command['cycle']
        for name in command['targets']:
            if name not in matching:
                self.incompatible_checks.setdefault((cycle, name), at)
        if matching:
            self.apply_access_check(matching, at, observed)

    def advance_clock(self, at):
        at = max(utc_time(at), self.clock.since)
        self.clock = self.clock.advance(
            self.case.status, at, force_active=self.exception_keeps_clock_active(),
        )
        return at

    def close_through_incident(self, at):
        """Close the case through its confirmed incident without a student confirmation."""
        self.advance_clock(at)
        if self.case.status in TERMINAL_CASE_STATUSES:
            raise ValueError('Incident closure requires an open case')
        self.case = replace(self.case, status=CaseStatus.CLOSED_RESOLVED)
        self.follow_up = None

    def apply(self, command, at, *, observed=None, legacy=False, historical_assignments=None,
              provenance=None, approved_repeats=frozenset()):
        """Apply a verified command, using an observed connector outcome during replay."""
        at = self.advance_clock(at)
        action = command['action']
        recorded_remedy = provenance and provenance.get('authorised') and self.historical_remedy
        if action == 'transition':
            target = CaseStatus(command['target'])
            if target == CaseStatus.RESOLVED and not legacy and not recorded_remedy and (
                self.tasks[self.remedy_department].task.status is not TaskStatus.COMPLETED
                or self.remedy_department in self.conflict_blocked
            ):
                raise ValueError('The access remedy has not been verified as delivered')
            if target == CaseStatus.CLOSED_RESOLVED and not legacy and (
                not self.requester_confirmed or 'remedy_disputed' in self.reviews
                or self.remedy_department in self.conflict_blocked
            ):
                raise ValueError('Current resolution requires consistent evidence and requester confirmation')
            self.case = transition(
                self.case, target, reason=command.get('reason', ''),
                resolution_verified=command.get('resolution_verified', False),
            )
            self.follow_up = (
                {'reason': command['reason'], 'next_action': command['next_action'], 'recorded_at': timestamp(at)}
                if 'next_action' in command else None
            )
            if target in (CaseStatus.PENDING_CONFIRMATION, CaseStatus.REOPENED):
                self.requester_confirmed = False
            if target is CaseStatus.REOPENED and not legacy:
                self.start_remedy_cycle(at)
            if target in TERMINAL_CASE_STATUSES:
                self.cancel_open_tasks(at, target.value)
            return

        if action == 'conflict':
            department = command.get('department', self.remedy_department)
            if (self.case.status is CaseStatus.WITHDRAWN
                    or department not in self.tasks
                    or not any(timed.task.status is TaskStatus.COMPLETED for timed in self.tasks.values())
                    or (department in self.conflicts and not legacy)):
                raise ValueError('There is no eligible new conflict review')
            self.flag_conflict(department, at)
            return
        if action == 'connector_result':
            if 'targets' in command:
                self.apply_scoped_access_check(command, at, observed, approved_repeats)
            elif (observed is None or self.case.status in TERMINAL_CASE_STATUSES
                  or self.join(at, observed, historical_assignments=historical_assignments or set()) is None):
                raise ValueError('There is no pending access check')
            return
        if self.case.status in TERMINAL_CASE_STATUSES:
            raise ValueError('The case is closed')
        if action in COORDINATION_ACTIONS:
            self.coordinate_task(command['department'], action, command, at)
            return
        if action == 'retry':
            if 'legacy_remedy_evidence_missing' in self.reviews:
                raise ValueError('Legacy remedy evidence requires OSC review')
            held = self.replay_retry_holds()
            decision = command.get('reason') and (provenance is None or provenance.get('retry_decision'))
            approved = held if decision else set()
            blocked = {name for name in approved if self.tasks[name].task.status is TaskStatus.BLOCKED}
            dispatch = self.join(at, observed, historical_assignments=historical_assignments,
                                 approved_repeats=approved)
            affected = approved.intersection(dispatch or {})
            affected.update(name for name in blocked if self.tasks[name].task.status is TaskStatus.ASSIGNED)
            if (dispatch is None or decision) and not affected:
                raise ValueError('There is no retryable access check')
            for review in self.historical_reviews.values():
                for name in affected.intersection(review['departments']):
                    review['decisions'][name] = command['expected_version'] + 1
            return dispatch
        if action in ('confirm', 'dispute'):
            if (self.case.status is not CaseStatus.PENDING_CONFIRMATION or 'remedy_disputed' in self.reviews
                    or (action == 'confirm' and (
                        self.requester_confirmed or self.remedy_department in self.conflict_blocked
                        or (not legacy and not recorded_remedy and (
                            'legacy_remedy_evidence_missing' in self.reviews
                            or self.tasks[self.remedy_department].task.status is not TaskStatus.COMPLETED
                        ))
                    ))):
                raise ValueError('There is no eligible remedy awaiting confirmation')
            self.requester_confirmed = action == 'confirm'
            if action == 'dispute':
                self.flag('remedy_disputed', at)
                self.follow_up = {'reason': command['reason'], 'next_action': NEXT_ACTIONS['remedy_disputed'],
                                  'recorded_at': timestamp(at)}
        else:
            name = command['department']
            if name not in self.tasks:
                raise ValueError('The department has no assigned task')
            if action in ('start', 'complete') and self.coordination.get(name, {}).get('waiting'):
                raise ValueError('Resume the task before continuing work')
            if action == 'complete' and name in self.required_facts and command.get('evidence') not in FIXTURE_FACTS:
                raise ValueError('The prerequisite requires completion evidence')
            self.move_task(name, TASK_ACTIONS[action], at, command.get('reason', ''))
            if action == 'reject':
                self.flag('ownership_rejected', at)
            elif action == 'complete' and name in self.required_facts:
                self.facts[name] = command['evidence']
                return self.join(at, observed, historical_assignments=historical_assignments)
        return None

    def project_reviews(self):
        return [
            {'reason': code, 'raised_at': timestamp(raised), 'next_action': NEXT_ACTIONS[code],
             **({'department': self.remedy_department} if code == 'legacy_remedy_evidence_missing' else {})}
            for code, raised in self.reviews.items()
        ] + [
            {'reason': 'department_escalation', 'department': name,
             'raised_at': duty['escalation']['recorded_at'], 'detail': duty['escalation']['reason'],
             'next_action': duty['escalation']['next_action']}
            for name, duty in self.coordination.items() if duty['escalation']
        ] + [
            {'reason': 'conflicting_evidence', 'department': name, 'raised_at': timestamp(raised),
             'next_action': NEXT_ACTIONS['conflicting_evidence']}
            for name, raised in self.conflicts.items()
        ] + [
            {'reason': 'connector_result_incompatible', 'department': name, 'cycle': cycle,
             'raised_at': timestamp(raised), 'next_action': NEXT_ACTIONS['connector_result_incompatible']}
            for (cycle, name), raised in self.incompatible_checks.items()
        ] + [
            {'reason': 'historical_task_action_requires_review',
             'department': review['actions'][0][0] if review['actions'] else review['departments'][0],
             'cycle': len(self.previous_task_cycles),
             'action': review['actions'][0][1] if review['actions'] else 'connector_result',
             'version': review['actions'][0][2] if review['actions'] else version,
             'observation_version': version,
             'verification': review['verification'], 'terminal_history': review.get('terminal_history', False),
             'actions': [{'action': action, 'version': number,
                          **({'department': name} if len(review['departments']) > 1 else {})}
                         for name, action, number in review['actions']],
             'raised_at': timestamp(review['raised_at']),
             'next_action': NEXT_ACTIONS['historical_task_action_requires_review'],
             **({'recorded_terminal_tasks': dict(review['completed'])} if review['completed'] else {}),
             **({'retry_decisions': dict(review['decisions'])} if review['decisions'] else {})}
            for version, review in self.historical_reviews.items()
            if review['actions'] or review['verification'] == 'unverified'
        ]

    def project(self, at, version):
        at = max(utc_time(at), self.clock.since)
        gross, active = self.clock.elapsed(
            self.case.status, at, force_active=self.exception_keeps_clock_active(),
        )
        tasks = {name: timed.project(at) for name, timed in self.tasks.items()}
        for name, timed in self.tasks.items():
            if timed.task.status is not TaskStatus.BLOCKED:
                continue
            rule = self.rules[name]
            cause = 'missing_prerequisites'
            if name in self.conflict_blocked:
                cause = 'conflicting_evidence'
            elif any(self.tasks[item].task.status is TaskStatus.REJECTED for item in rule.prerequisites):
                cause = 'ownership_rejected'
            elif rule.connector and set(rule.prerequisites) <= self.facts.keys():
                cause = next((code for code in NEXT_ACTIONS if code.startswith('connector_') and code in self.reviews),
                             'connector_pending')
            tasks[name]['block'] = {'reason': cause, 'next_action': NEXT_ACTIONS[cause]}
        return {
            'id': self.case.reference, 'status': self.case.status.name, 'version': version,
            'owner': self.case.owner, 'accepted_at': timestamp(self.accepted_at),
            'sla': {
                'policy': SlaPolicy.version, 'gross_seconds': gross.total_seconds(),
                'active_seconds': active.total_seconds(),
                'waiting_seconds': {
                    category.value: duration.total_seconds()
                    for category, duration in self.clock.waiting(self.case.status, at).items()
                },
                'pause_requester_information': self.clock.policy.pause_requester_information,
                'pause_third_party': self.clock.policy.pause_third_party,
            },
            'ola_policy': OlaPolicy.version,
            'follow_up': self.follow_up,
            'requester_confirmed': self.requester_confirmed,
            'tasks': tasks,
            'osc_reviews': self.project_reviews(),
            'previous_task_cycles': self.previous_task_cycles,
        }
