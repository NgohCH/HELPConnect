"""Configured synthetic department tasks, clocks and scoped OSC review."""
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
import re

from app.workflow import (
    Case, CaseClock, CaseStatus, SlaPolicy, TERMINAL_CASE_STATUSES, Task,
    TaskStatus, transition, transition_task, utc_time,
)


RESERVED_ROLES = {'a', 'b', 'requester', 'delegate', 'agent', 'analyst', 'supervisor', 'connector'}
FIXTURE_FACTS = ('fixture-a', 'fixture-b')
TERMINAL_TASKS = {TaskStatus.COMPLETED, TaskStatus.REJECTED, TaskStatus.CANCELLED}
TASK_ACTIONS = {
    'start': TaskStatus.IN_PROGRESS, 'complete': TaskStatus.COMPLETED,
    'reject': TaskStatus.REJECTED,
}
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
        self.facts = {}
        self.reviews = {}
        self.conflicts = {}
        self.conflict_blocked = set()
        self.incompatible_checks = {}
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
        self.facts.clear()
        self.reviews.clear()
        self.conflicts.clear()
        self.conflict_blocked.clear()
        self.incompatible_checks.clear()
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

    def join(self, at, observed):
        ready = {
            name: {item: self.facts[item] for item in rule.prerequisites}
            for name, rule in self.rules.items()
            if self.tasks[name].task.status is TaskStatus.BLOCKED
            and set(rule.prerequisites) <= self.facts.keys()
        }
        for name, facts in ready.items():
            if len(set(facts.values())) > 1 and name not in self.conflict_blocked:
                self.flag_conflict(name, at)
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
        self.apply_access_check(connector_tasks, at, observed)
        return False

    def apply_access_check(self, connector_tasks, at, observed):
        checked_at = max(at, utc_time(observed.completed_at))
        self.clock = self.clock.advance(
            self.case.status, checked_at, force_active=self.exception_keeps_clock_active(),
        )
        for code in ('connector_timeout', 'connector_unavailable', 'connector_evidence_missing'):
            self.reviews.pop(code, None)
        if observed.timed_out or observed.unavailable:
            self.flag('connector_timeout' if observed.timed_out else 'connector_unavailable', checked_at)
            return
        for name, facts in connector_tasks.items():
            if name in self.conflict_blocked:
                continue
            if self.rules[name].connector == 'evidence' and observed.fact is None:
                self.flag('connector_evidence_missing', checked_at)
            elif self.rules[name].connector == 'evidence' and facts and observed.fact not in facts.values():
                self.flag_conflict(name, checked_at)
            else:
                self.move_task(name, TaskStatus.ASSIGNED, checked_at)

    def apply_scoped_access_check(self, command, at, observed):
        matching = {}
        cycle = command['cycle']
        for name, prerequisites in command['targets'].items():
            if (cycle == len(self.previous_task_cycles) and self.case.status not in TERMINAL_CASE_STATUSES
                    and self.tasks[name].task.status is TaskStatus.BLOCKED and name not in self.conflict_blocked
                    and all(self.facts.get(item) == fact for item, fact in prerequisites.items())):
                matching[name] = prerequisites
            else:
                self.incompatible_checks.setdefault((cycle, name), at)
        if matching:
            self.apply_access_check(matching, at, observed)

    def apply(self, command, at, *, observed=None, legacy=False):
        """Apply a verified command, using an observed connector outcome during replay."""
        at = max(utc_time(at), self.clock.since)
        self.clock = self.clock.advance(
            self.case.status, at, force_active=self.exception_keeps_clock_active(),
        )
        action = command['action']
        if action == 'transition':
            target = CaseStatus(command['target'])
            if target == CaseStatus.RESOLVED and not legacy and (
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
        if action == 'connector_result' and 'targets' in command:
            self.apply_scoped_access_check(command, at, observed)
            return
        if self.case.status in TERMINAL_CASE_STATUSES:
            raise ValueError('The case is closed')
        if action == 'retry':
            if 'legacy_remedy_evidence_missing' in self.reviews:
                raise ValueError('Legacy remedy evidence requires OSC review')
            dispatch = self.join(at, observed)
            if dispatch is None:
                raise ValueError('There is no retryable access check')
            return dispatch
        elif action == 'connector_result':
            if observed is None or self.join(at, observed) is None:
                raise ValueError('There is no pending access check')
        elif action in ('confirm', 'dispute'):
            if (self.case.status is not CaseStatus.PENDING_CONFIRMATION or 'remedy_disputed' in self.reviews
                    or (action == 'confirm' and (
                        self.requester_confirmed or self.remedy_department in self.conflict_blocked
                        or (not legacy and (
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
            if action == 'complete' and name in self.required_facts and command.get('evidence') not in FIXTURE_FACTS:
                raise ValueError('The prerequisite requires completion evidence')
            self.move_task(name, TASK_ACTIONS[action], at, command.get('reason', ''))
            if action == 'reject':
                self.flag('ownership_rejected', at)
            elif action == 'complete' and name in self.required_facts:
                self.facts[name] = command['evidence']
                return self.join(at, observed)
        return None

    def project_reviews(self):
        return [
            {'reason': code, 'raised_at': timestamp(raised), 'next_action': NEXT_ACTIONS[code],
             **({'department': self.remedy_department} if code == 'legacy_remedy_evidence_missing' else {})}
            for code, raised in self.reviews.items()
        ] + [
            {'reason': 'conflicting_evidence', 'department': name, 'raised_at': timestamp(raised),
             'next_action': NEXT_ACTIONS['conflicting_evidence']}
            for name, raised in self.conflicts.items()
        ] + [
            {'reason': 'connector_result_incompatible', 'department': name, 'cycle': cycle,
             'raised_at': timestamp(raised), 'next_action': NEXT_ACTIONS['connector_result_incompatible']}
            for (cycle, name), raised in self.incompatible_checks.items()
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
