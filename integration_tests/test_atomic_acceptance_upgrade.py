"""SC-01 migration over healthy and incomplete pre-017 synthetic acceptances."""
import unittest

import test_case_acceptance as fixture


class AtomicAcceptanceUpgradeTest(unittest.TestCase):
    def test_sc_01_upgrade_preserves_healthy_replay_and_refuses_incomplete_receipt(self):
        ledger = fixture.CaseAcceptanceTest()
        self.addCleanup(ledger.doCleanups)
        ledger.create_fixture(upgrade=False)
        healthy = ledger.submit(key="healthy")
        ledger.query("""
            CREATE FUNCTION case_ledger.skip_fixture_event() RETURNS trigger
            LANGUAGE plpgsql AS $$ BEGIN RETURN NULL; END; $$;
            CREATE TRIGGER skip_fixture_event BEFORE INSERT ON case_ledger.outbox
            FOR EACH ROW EXECUTE FUNCTION case_ledger.skip_fixture_event();
        """)
        ledger.submit(key="incomplete")
        ledger.query("DROP TRIGGER skip_fixture_event ON case_ledger.outbox;")
        self.assertEqual(ledger.counts(), [2, 2, 1])

        ledger.apply_atomic_acceptance()
        self.assertEqual(ledger.submit(key="healthy"), healthy)
        replay = ledger.run_sql(fixture.SUBMIT, **ledger.submission_variables(key="incomplete"))
        self.assertNotEqual(replay.returncode, 0)
        self.assertIn("Incomplete case acceptance receipt", replay.stderr)
        self.assertEqual(ledger.counts(), [2, 2, 1])
