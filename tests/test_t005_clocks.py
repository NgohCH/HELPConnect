from datetime import datetime, timedelta, timezone
import unittest

from app import workflow
from app.department_workflow import DepartmentWorkflow, OlaPolicy, task_catalogue


START = datetime(2026, 11, 27, 0, tzinfo=timezone.utc)


def hour(value):
    return START + timedelta(hours=value)


class CaseClockTest(unittest.TestCase):
    def test_sc_06_catalogue_rejects_invalid_dependencies_and_ola_values(self):
        for library in (
            {'ola_seconds': 0},
            {'ola_seconds': True},
            {'ola_seconds': 60, 'prerequisites': ['missing']},
            {'ola_seconds': 60, 'prerequisites': ['it']},
            {'ola_seconds': 60, 'connector': 'unknown'},
        ):
            with self.subTest(library=library), self.assertRaises(ValueError):
                task_catalogue({'library': library, 'it': {
                    'ola_seconds': 60, 'prerequisites': ['library'],
                }}, OlaPolicy(), 'it')

    def test_sc_09_active_and_gross_freeze_and_resume(self):
        self.assertTrue(hasattr(workflow, 'CaseClock'), 'Case SLA clock is missing')
        statuses = workflow.CaseStatus
        for previous, closure in (
            (statuses.PENDING_CONFIRMATION, statuses.CLOSED_RESOLVED),
            (statuses.IN_PROGRESS, statuses.CLOSED_UNRESOLVED),
            (statuses.IN_PROGRESS, statuses.WITHDRAWN),
        ):
            with self.subTest(closure=closure):
                clock = workflow.CaseClock(
                    hour(0), workflow.SlaPolicy(pause_requester_information=True),
                )
                clock = clock.advance(statuses.NEW, hour(1))
                clock = clock.advance(statuses.WAITING_USER, hour(2))
                clock = clock.advance(previous, hour(4))
                self.assertEqual(clock.elapsed(closure, hour(8)),
                                 (timedelta(hours=4), timedelta(hours=3)))
                if closure != statuses.WITHDRAWN:
                    clock = clock.advance(closure, hour(8))
                    self.assertEqual(clock.elapsed(statuses.REOPENED, hour(9)),
                                     (timedelta(hours=5), timedelta(hours=4)))

    def test_sc_09_pause_switches_are_independent(self):
        for requester in (False, True):
            for third_party in (False, True):
                with self.subTest(requester=requester, third_party=third_party):
                    clock = workflow.CaseClock(hour(0), workflow.SlaPolicy(requester, third_party))
                    clock = clock.advance(workflow.CaseStatus.WAITING_USER, hour(1))
                    clock = clock.advance(workflow.CaseStatus.WAITING_VENDOR, hour(3))
                    self.assertEqual(
                        clock.elapsed(workflow.CaseStatus.WAITING_DEPARTMENT, hour(7)),
                        (timedelta(hours=7), timedelta(hours=7 - requester - 2 * third_party)),
                    )

    def test_sc_09_exception_wait_is_visible_and_counts_as_active(self):
        self.assertTrue(hasattr(workflow.CaseClock, 'waiting'), 'Case waiting history is missing')
        statuses = workflow.CaseStatus
        clock = workflow.CaseClock(hour(0), workflow.SlaPolicy(True, True))
        clock = clock.advance(statuses.WAITING_VENDOR, hour(2))
        clock = clock.advance(statuses.WAITING_VENDOR, hour(5), force_active=True)
        self.assertEqual(clock.elapsed(statuses.CLOSED_UNRESOLVED, hour(10)),
                         (timedelta(hours=5), timedelta(hours=3)))
        self.assertEqual(clock.waiting(statuses.CLOSED_UNRESOLVED, hour(10))[statuses.WAITING_VENDOR],
                         timedelta(hours=5))

    def test_sc_09_ola_runs_through_case_pauses_and_stops_at_terminal_outcome(self):
        local_zone = timezone(timedelta(hours=8))
        slice_ = DepartmentWorkflow('case-1', 'osc', START.astimezone(local_zone),
                                    workflow.SlaPolicy(True, True), OlaPolicy())
        for target in ('triaged', 'assigned', 'in_progress', 'waiting_user'):
            slice_.apply({'action': 'transition', 'target': target}, hour(1))
        slice_.apply({'action': 'reject', 'department': 'finance', 'reason': 'Wrong owner'}, hour(5))
        result = slice_.project(hour(8), 6)
        finance = result['tasks']['finance']
        self.assertEqual(finance['deadline'], '2026-11-27T04:00:00+00:00')
        self.assertEqual(finance['elapsed_seconds'], 18000)
        self.assertTrue(finance['breached'])
        self.assertEqual(result['tasks']['registry']['elapsed_seconds'], 28800)
        self.assertEqual(result['sla']['active_seconds'], 14400)
        self.assertEqual(result['sla']['waiting_seconds']['waiting_user'], 25200)
