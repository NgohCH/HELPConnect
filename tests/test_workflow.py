import unittest
from app.workflow import Case, CaseStatus, transition, require_human


class TestWorkflow(unittest.TestCase):
    def test_valid_transition(self):
        self.assertEqual(transition(Case("CASE-1", "OSC", CaseStatus.NEW), CaseStatus.TRIAGED).status, CaseStatus.TRIAGED)

    def test_no_skipping_to_closed(self):
        with self.assertRaises(ValueError):
            transition(Case("CASE-1", "OSC", CaseStatus.NEW), CaseStatus.CLOSED_RESOLVED)

    def test_must_have_owner(self):
        with self.assertRaises(ValueError):
            transition(Case("CASE-1", "", CaseStatus.NEW), CaseStatus.TRIAGED)

    def test_reopen(self):
        c = Case("CASE-1", "OSC", CaseStatus.RESOLVED)
        self.assertEqual(transition(c, CaseStatus.REOPENED).status, CaseStatus.REOPENED)

    def test_resolved_vs_unresolved(self):
        with self.assertRaises(ValueError):
            transition(Case("CASE-1", "OSC", CaseStatus.RESOLVED), CaseStatus.CLOSED_UNRESOLVED)

    def test_human_exception(self):
        self.assertTrue(require_human(False, False, True, False, False))
        self.assertTrue(require_human(True, False, False, False, False))
        self.assertFalse(require_human(False, False, False, False, False))


if __name__ == "__main__":
    unittest.main()
