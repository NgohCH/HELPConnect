import unittest

from app.workflow import Case, CaseStatus, Task, TaskStatus, transition, transition_task


class TestCaseContract(unittest.TestCase):
    def test_intake_requires_an_osc_owner_on_creation(self):
        with self.assertRaisesRegex(ValueError, 'accountable owner'):
            Case('SYN-CASE-1', ' ', CaseStatus.NEW)

    def test_resolved_case_requires_confirmation_before_resolved_closure(self):
        case = Case('SYN-CASE-1', 'SYN-OSC', CaseStatus.RESOLVED)
        with self.assertRaisesRegex(ValueError, 'Invalid transition'):
            transition(case, CaseStatus.CLOSED_RESOLVED)

    def test_deserialised_target_cannot_bypass_verification(self):
        case = Case('SYN-CASE-1', 'SYN-OSC', CaseStatus.PENDING_CONFIRMATION)
        with self.assertRaisesRegex(ValueError, 'verified confirmation'):
            transition(case, 'closed_resolved')

    def test_closure_requires_verification_and_keeps_the_osc_owner(self):
        case = Case('SYN-CASE-1', 'SYN-OSC', CaseStatus.NEW)
        pending = case
        for state in (CaseStatus.TRIAGED, CaseStatus.ASSIGNED, CaseStatus.IN_PROGRESS,
                      CaseStatus.WAITING_VENDOR, CaseStatus.IN_PROGRESS, CaseStatus.RESOLVED,
                      CaseStatus.PENDING_CONFIRMATION):
            pending = transition(pending, state)
        with self.assertRaisesRegex(ValueError, 'verified confirmation'):
            transition(pending, CaseStatus.CLOSED_RESOLVED)
        closed = transition(pending, CaseStatus.CLOSED_RESOLVED, resolution_verified=True)
        self.assertEqual((closed.reference, closed.owner), (case.reference, case.owner))
        self.assertEqual(transition(closed, CaseStatus.REOPENED).status, CaseStatus.REOPENED)

    def test_distinct_non_resolution_outcomes_require_a_reason(self):
        case = Case('SYN-CASE-1', 'SYN-OSC', CaseStatus.IN_PROGRESS)
        for outcome in (CaseStatus.WITHDRAWN, CaseStatus.CLOSED_UNRESOLVED):
            with self.subTest(outcome=outcome):
                with self.assertRaisesRegex(ValueError, 'requires a reason'):
                    transition(case, outcome, reason=' ')
                self.assertEqual(transition(case, outcome, reason='SYN-REASON').status, outcome)


class TestDepartmentTaskContract(unittest.TestCase):
    def test_deserialised_task_statuses_have_enum_types(self):
        task = Task('SYN-FIN', 'SYN-CASE-1', 'SYN-FINANCE', 'assigned')
        started = transition_task(task, 'in_progress')
        self.assertIs(task.status, TaskStatus.ASSIGNED)
        self.assertIs(started.status, TaskStatus.IN_PROGRESS)

    def test_sc_06_to_08_dependency_join_fails_closed(self):
        finance = Task('SYN-FIN', 'SYN-CASE-1', 'SYN-FINANCE', TaskStatus.ASSIGNED)
        rejected = transition_task(finance, TaskStatus.REJECTED, reason='SYN-REFUSAL')
        self.assertEqual(rejected.status, TaskStatus.REJECTED)
        self.assertEqual(finance.status, TaskStatus.ASSIGNED)
        it = Task('SYN-IT', 'SYN-CASE-1', 'SYN-IT-TEAM', TaskStatus.BLOCKED, ('SYN-FIN', 'SYN-REG'))
        for facts, conflict in (({'SYN-REG'}, False), ({'SYN-FIN', 'SYN-REG'}, True)):
            with self.subTest(facts=facts, conflict=conflict):
                with self.assertRaisesRegex(ValueError, 'prerequisites'):
                    transition_task(it, TaskStatus.ASSIGNED, completed=facts, conflict=conflict)
        ready = transition_task(it, TaskStatus.ASSIGNED, completed={'SYN-FIN', 'SYN-REG'})
        self.assertEqual((ready.case_reference, ready.owner), (it.case_reference, it.owner))
        with self.assertRaisesRegex(ValueError, 'prerequisites'):
            transition_task(ready, TaskStatus.IN_PROGRESS)
        working = transition_task(ready, TaskStatus.IN_PROGRESS, completed={'SYN-FIN', 'SYN-REG'})
        with self.assertRaisesRegex(ValueError, 'prerequisites'):
            transition_task(working, TaskStatus.COMPLETED, completed={'SYN-REG'})
        blocked = transition_task(working, TaskStatus.BLOCKED, reason='SYN-FACT-REVOKED')
        self.assertEqual(blocked.status, TaskStatus.BLOCKED)


if __name__ == '__main__':
    unittest.main()
