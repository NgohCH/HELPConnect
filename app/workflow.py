"""Pure deterministic workflow primitives; NOT the complete workflow engine."""
from collections.abc import Set
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from enum import Enum


class CaseStatus(str, Enum):
    NEW = "new"
    TRIAGED = "triaged"
    ASSIGNED = "assigned"
    IN_PROGRESS = "in_progress"
    WAITING_USER = "waiting_user"
    WAITING_DEPARTMENT = "waiting_department"
    WAITING_VENDOR = "waiting_vendor"
    ESCALATED = "escalated"
    RESOLVED = "resolved"
    PENDING_CONFIRMATION = "pending_confirmation"
    CLOSED_RESOLVED = "closed_resolved"
    CLOSED_UNRESOLVED = "closed_unresolved"
    WITHDRAWN = "withdrawn"
    REOPENED = "reopened"


ACTIVE_EXITS = {CaseStatus.ESCALATED, CaseStatus.CLOSED_UNRESOLVED, CaseStatus.WITHDRAWN}
WAITING_EXITS = ACTIVE_EXITS | {CaseStatus.IN_PROGRESS}
ALLOWED = {
    CaseStatus.NEW: {CaseStatus.TRIAGED, CaseStatus.WITHDRAWN},
    CaseStatus.TRIAGED: ACTIVE_EXITS | {CaseStatus.ASSIGNED},
    CaseStatus.ASSIGNED: ACTIVE_EXITS | {CaseStatus.IN_PROGRESS},
    CaseStatus.IN_PROGRESS: ACTIVE_EXITS | {
        CaseStatus.WAITING_USER, CaseStatus.WAITING_DEPARTMENT,
        CaseStatus.WAITING_VENDOR, CaseStatus.RESOLVED,
    },
    CaseStatus.WAITING_USER: WAITING_EXITS,
    CaseStatus.WAITING_DEPARTMENT: WAITING_EXITS,
    CaseStatus.WAITING_VENDOR: WAITING_EXITS,
    CaseStatus.ESCALATED: {CaseStatus.IN_PROGRESS, CaseStatus.CLOSED_UNRESOLVED, CaseStatus.WITHDRAWN},
    CaseStatus.RESOLVED: {CaseStatus.PENDING_CONFIRMATION, CaseStatus.REOPENED, CaseStatus.WITHDRAWN},
    CaseStatus.PENDING_CONFIRMATION: {CaseStatus.CLOSED_RESOLVED, CaseStatus.REOPENED, CaseStatus.WITHDRAWN},
    CaseStatus.CLOSED_RESOLVED: {CaseStatus.REOPENED},
    CaseStatus.CLOSED_UNRESOLVED: {CaseStatus.REOPENED},
    CaseStatus.REOPENED: {CaseStatus.IN_PROGRESS},
}

TERMINAL_CASE_STATUSES = {
    CaseStatus.CLOSED_RESOLVED, CaseStatus.CLOSED_UNRESOLVED, CaseStatus.WITHDRAWN,
}
WAITING_STATUSES = (CaseStatus.WAITING_USER, CaseStatus.WAITING_DEPARTMENT, CaseStatus.WAITING_VENDOR)


@dataclass(frozen=True)
class SlaPolicy:
    pause_requester_information: bool = False
    pause_third_party: bool = False

    version = 'T005-SLA-LOCAL-v1'

    def pauses(self, status: CaseStatus) -> bool:
        return (
            (status == CaseStatus.WAITING_USER and self.pause_requester_information)
            or (status == CaseStatus.WAITING_VENDOR and self.pause_third_party)
        )


def utc_time(value: datetime) -> datetime:
    if value.utcoffset() is None:
        raise ValueError('Workflow timestamps require a time zone')
    return value.astimezone(timezone.utc)


@dataclass(frozen=True)
class CaseClock:
    since: datetime
    policy: SlaPolicy
    gross: timedelta = timedelta()
    active: timedelta = timedelta()
    wait_totals: tuple[timedelta, ...] = (timedelta(),) * len(WAITING_STATUSES)

    def interval(self, at: datetime) -> timedelta:
        interval = utc_time(at) - utc_time(self.since)
        if interval < timedelta():
            raise ValueError('Workflow time cannot go backwards')
        return interval

    def elapsed(
        self, status: CaseStatus, at: datetime, *, force_active: bool = False,
    ) -> tuple[timedelta, timedelta]:
        if status in TERMINAL_CASE_STATUSES:
            return self.gross, self.active
        interval = self.interval(at)
        active = interval if force_active or not self.policy.pauses(status) else timedelta()
        return self.gross + interval, self.active + active

    def waiting(self, status: CaseStatus, at: datetime) -> dict[CaseStatus, timedelta]:
        interval = self.interval(at)
        return {
            category: total + (interval if category == status else timedelta())
            for category, total in zip(WAITING_STATUSES, self.wait_totals)
        }

    def advance(self, previous_status: CaseStatus, at: datetime, *, force_active: bool = False) -> 'CaseClock':
        gross, active = self.elapsed(previous_status, at, force_active=force_active)
        return replace(self, since=at, gross=gross, active=active,
                       wait_totals=tuple(self.waiting(previous_status, at).values()))


@dataclass(frozen=True)
class Case:
    reference: str
    owner: str
    status: CaseStatus

    def __post_init__(self) -> None:
        if not self.owner.strip():
            raise ValueError("Every case must have an accountable owner")
        object.__setattr__(self, "status", CaseStatus(self.status))


def transition(
    case: Case, target: CaseStatus | str, *,
    resolution_verified: bool = False, reason: str = "",
) -> Case:
    """Apply structural guards. The caller supplies authorised, server-verified facts."""
    target = CaseStatus(target)
    if target not in ALLOWED.get(case.status, set()):
        raise ValueError(f"Invalid transition: {case.status.value} -> {target.value}")
    if target is CaseStatus.CLOSED_RESOLVED and resolution_verified is not True:
        raise ValueError("Resolved closure requires verified confirmation")
    if target in {CaseStatus.CLOSED_UNRESOLVED, CaseStatus.WITHDRAWN} and not reason.strip():
        raise ValueError("This outcome requires a reason")
    return replace(case, status=target)


class TaskStatus(str, Enum):
    BLOCKED = "blocked"
    ASSIGNED = "assigned"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    REJECTED = "rejected"
    CANCELLED = "cancelled"


TASK_TRANSITIONS = {
    TaskStatus.BLOCKED: {TaskStatus.ASSIGNED, TaskStatus.REJECTED, TaskStatus.CANCELLED},
    TaskStatus.ASSIGNED: {TaskStatus.IN_PROGRESS, TaskStatus.BLOCKED, TaskStatus.REJECTED, TaskStatus.CANCELLED},
    TaskStatus.IN_PROGRESS: {TaskStatus.COMPLETED, TaskStatus.BLOCKED, TaskStatus.REJECTED, TaskStatus.CANCELLED},
}


@dataclass(frozen=True)
class Task:
    reference: str
    case_reference: str
    owner: str
    status: TaskStatus
    prerequisites: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.owner.strip():
            raise ValueError("Every task must have an owner")
        if self.reference in self.prerequisites:
            raise ValueError("A task cannot depend on itself")
        object.__setattr__(self, "status", TaskStatus(self.status))


def transition_task(
    task: Task, target: TaskStatus | str, *, completed: Set[str] = frozenset(),
    conflict: bool = False, reason: str = "",
) -> Task:
    """Use current, same-case completion facts from the authorised caller."""
    target = TaskStatus(target)
    if target not in TASK_TRANSITIONS.get(task.status, set()):
        raise ValueError(f"Invalid task transition: {task.status.value} -> {target.value}")
    if target in {TaskStatus.ASSIGNED, TaskStatus.IN_PROGRESS, TaskStatus.COMPLETED}:
        if conflict or not all(reference in completed for reference in task.prerequisites):
            raise ValueError("Task prerequisites must be complete and consistent")
    if target in {TaskStatus.BLOCKED, TaskStatus.REJECTED, TaskStatus.CANCELLED} and not reason.strip():
        raise ValueError("This task transition requires a reason")
    return replace(task, status=target)


def require_human(unknown_rule: bool, contradictory_records: bool,
                  explicit_help: bool, repeated_failure: bool, sensitive: bool) -> bool:
    """Exception conditions take precedence over routine automation."""
    return any((unknown_rule, contradictory_records, explicit_help, repeated_failure, sensitive))
