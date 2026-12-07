"""CASE-02 parent and child case links through the authenticated local API."""
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
import unittest

import test_case_api
import test_t005_workflow as workflow_fixture
from app.workflow import SlaPolicy


class CaseFamilyTest(unittest.TestCase):
    create_ledger = test_case_api.CaseApiTest.create_ledger
    start_api = test_case_api.CaseApiTest.start_api
    request = test_case_api.CaseApiTest.request
    create_case = test_case_api.CaseApiTest.create_case

    def setUp(self):
        self.ledger = self.create_ledger()
        self.ledger.query(Path("db/migrations/020_case_families.sql").read_text(encoding="utf-8"))
        self.ledger.query(Path("db/migrations/024_family_closure.sql").read_text(encoding="utf-8"))
        with patch.dict("os.environ", {"HELP_SYNTHETIC_CASE_FAMILIES": "1"}):
            self.server = self.start_api(self.ledger.database)

    def link(self, parent, child, key="link"):
        return self.request("POST", f"/cases/{parent}/children", token="synthetic-agent",
                            key=key, body={"child_id": child})

    def test_case_02_link_is_durable_idempotent_scoped_and_acyclic(self):
        parent = self.create_case(key="parent")
        child = self.create_case(key="child")
        expected = (200, {"child_id": child})
        self.assertEqual(self.link(parent, child), expected)
        self.assertEqual(self.link(parent, child), expected)
        self.assertEqual(self.link(child, parent)[0], 409)
        self.assertEqual(self.link(parent, parent)[0], 409)
        secret = self.create_case(category="grievance", key="secret")
        self.assertEqual(self.link(parent, secret, "another"), (404, {"error": 404}))
        self.assertEqual(self.request("GET", f"/cases/{parent}/children", token="synthetic-agent"),
                         (200, [{"id": child, "status": "NEW"}]))

    def test_case_02_counts_visible_cases_and_distinct_visible_parent_incidents(self):
        parent = self.create_case(key="parent")
        child = self.create_case(key="child")
        grandchild = self.create_case(key="grandchild")
        self.create_case(category="grievance", key="hidden")
        self.assertEqual(self.link(parent, child)[0], 200)
        self.assertEqual(self.link(child, grandchild)[0], 200)
        self.assertEqual(self.request("GET", "/analytics/case-families", token="synthetic-agent"),
                         (200, {"cases": 3, "parent_incidents": 1}))

    def test_case_02_create_child_replays_with_its_own_owner_and_audit(self):
        parent = self.create_case(key="parent")
        path = f"/cases/{parent}/children"
        body = {"text": "Synthetic follow-up request"}
        status, child = self.request("POST", path, token="synthetic-agent", key="create", body=body)
        self.assertEqual(status, 200)
        self.assertNotEqual(child["child_id"], parent)
        self.assertEqual(self.request("POST", path, token="synthetic-agent", key="create", body=body),
                         (200, child))
        self.assertEqual(self.ledger.counts(), [2, 2, 2])
        self.assertEqual(self.ledger.query("SELECT osc_owner_ref FROM case_ledger.cases WHERE id=:'id'",
                                         id=child["child_id"]), "synthetic-osc-queue")

    def test_case_02_hidden_open_child_gives_neutral_closure_failure(self):
        parent = self.create_case(key="parent")
        hidden = self.create_case(token="synthetic-b", category="grievance", key="hidden")
        self.ledger.query("""
            INSERT INTO case_ledger.case_links(child_id,parent_id,actor_ref,idempotency_key)
            VALUES (:'child',:'parent','synthetic-cross-scope-fixture','scoped-link');
        """, child=hidden, parent=parent)
        self.assertEqual(self.request("GET", f"/cases/{parent}/children", token="synthetic-agent"),
                         (200, []))
        transition = self.ledger.run_sql("UPDATE case_ledger.cases SET status='RESOLVED' WHERE id=:'id'",
                                         id=parent)
        self.assertNotEqual(transition.returncode, 0)
        self.assertIn("HC006", transition.stderr)
        self.assertNotIn(hidden, transition.stderr)
        self.ledger.query("UPDATE case_ledger.cases SET status='CLOSED_RESOLVED' WHERE id=:'id'", id=hidden)
        self.ledger.query("UPDATE case_ledger.cases SET status='RESOLVED' WHERE id=:'id'", id=parent)

    def test_case_02_authorised_parent_withdrawal_preserves_open_children(self):
        parent = self.create_case(key="parent")
        ordinary = self.create_case(key="ordinary")
        restricted = self.create_case(token="synthetic-b", category="grievance", key="restricted")
        self.assertEqual(self.link(parent, ordinary)[0], 200)
        self.ledger.query("""
            INSERT INTO case_ledger.case_links(child_id,parent_id,actor_ref,idempotency_key)
            VALUES (:'child',:'parent','synthetic-cross-scope-fixture','restricted-link');
            INSERT INTO case_ledger.withdrawal_delegations(case_id,actor_ref,expires_at)
            VALUES (:'parent','synthetic-staff-delegate',now() + interval '1 hour');
        """, child=restricted, parent=parent)

        def child_records():
            return self.ledger.query("""
                SELECT c.id,c.osc_owner_ref,c.status,c.version FROM case_ledger.cases c
                JOIN case_ledger.case_links link ON link.child_id=c.id
                WHERE link.parent_id=:'parent' ORDER BY c.id
            """, parent=parent).splitlines()

        before = child_records()
        self.assertCountEqual(before, [ordinary+"|synthetic-osc-queue|NEW|1",
                                      restricted+"|synthetic-restricted-osc|NEW|1"])
        path = f"/cases/{parent}"
        command = {"reason":"Synthetic parent withdrawal","expected_version":1}
        expected = (200, {"id":parent,"status":"WITHDRAWN","version":2})
        for _ in range(2):
            self.assertEqual(self.request("DELETE", path, token="synthetic-delegate",
                                          key="withdraw-parent", body=command), expected)
        self.assertEqual(self.request("GET", path, token="synthetic-a")[1]["status"], "WITHDRAWN")
        self.assertEqual(child_records(), before)
        self.assertEqual(self.request("GET", path+"/children", token="synthetic-agent"),
                         (200, [{"id":ordinary,"status":"NEW"}]))
        self.assertEqual(self.ledger.query("""
            SELECT subject_ref FROM case_ledger.outbox WHERE event_type='case.withdrawn'
        """).splitlines(), [parent])

    def test_case_02_closed_parent_prevents_child_reopening(self):
        parent = self.create_case(key="parent")
        child = self.create_case(key="child")
        self.assertEqual(self.link(parent, child)[0], 200)
        self.ledger.query("UPDATE case_ledger.cases SET status='CLOSED_RESOLVED' WHERE id=:'id'", id=child)
        self.ledger.query("UPDATE case_ledger.cases SET status='RESOLVED' WHERE id=:'id'", id=parent)
        reopened = self.ledger.run_sql("UPDATE case_ledger.cases SET status='REOPENED' WHERE id=:'id'", id=child)
        self.assertNotEqual(reopened.returncode, 0)
        self.assertIn("HC006", reopened.stderr)

    def test_case_02_counts_beyond_queue_page(self):
        self.ledger.query("""
            SELECT case_ledger.accept_case('synthetic-person-a','requester','synthetic-person-a',
                'help-connect','synthetic-intake','many-' || n,'{"text":"Synthetic case"}'::jsonb,
                'synthetic-route','internal',gen_random_uuid()) FROM generate_series(1,53) n;
        """)
        self.assertEqual(self.request("GET", "/analytics/case-families", token="synthetic-agent"),
                         (200, {"cases": 53, "parent_incidents": 0}))

    def start_workflow_server(self):
        workflow_fixture.upgrade_workflow_fixture(self.ledger, after=3)
        with patch.dict("os.environ", {"HELP_SYNTHETIC_CASE_FAMILIES": "1", "HELP_SYNTHETIC_INTAKE": "0"}):
            workflow_fixture.WorkflowTest.start(self, workflow_policy=SlaPolicy())

    def transition(self, case_id, target, version):
        role = "agent" if target == "triaged" else "supervisor"
        body = {"action": "transition", "expected_version": version, "target": target}
        if target != "triaged":
            body["reason"] = "Synthetic case review"
        return self.request("POST", f"/cases/{case_id}/workflow", token=f"synthetic-{role}",
                            key=target, body=body)

    def test_case_02_http_closure_hides_open_and_withdrawn_child(self):
        self.start_workflow_server()
        parent = self.create_case(category="moodle-access", key="parent")
        terminal = "closed_unresolved"
        ordinary = self.transition(parent, terminal, 1)
        self.assertEqual(ordinary[0], 409)
        self.assertEqual(self.transition(parent, "triaged", 1)[0], 200)
        child = self.create_case(category="grievance", token="synthetic-b", key="restricted")
        self.ledger.query("""
            INSERT INTO case_ledger.case_links(child_id,parent_id,actor_ref,idempotency_key)
            VALUES (:'child',:'parent','synthetic-cross-scope-fixture','link');
        """, child=child, parent=parent)
        self.assertEqual(self.transition(parent, terminal, 2), ordinary)
        self.assertEqual(self.request("DELETE", f"/cases/{child}", token="synthetic-b", key="withdraw",
                                      body={"expected_version": 1, "reason": "Synthetic withdrawal"})[0], 200)
        self.assertEqual(self.transition(parent, terminal, 2), ordinary)
        self.assertEqual(self.request("GET", f"/cases/{parent}/children", token="synthetic-agent"), (200, []))
        self.assertEqual(self.ledger.query("""
            SELECT count(*) FROM case_ledger.outbox WHERE subject_ref = :'parent'
              AND (payload::text LIKE '%' || :'child' || '%' OR payload::text LIKE '%synthetic-person-b%');
        """, parent=parent, child=child), "0")

    def test_case_02_racing_link_and_close_preserves_family(self):
        self.start_workflow_server()
        parent = self.create_case(category="moodle-access", key="parent")
        child = self.create_case(key="child")
        self.assertEqual(self.transition(parent, "triaged", 1)[0], 200)
        with ThreadPoolExecutor(max_workers=2) as pool:
            close = pool.submit(self.transition, parent, "closed_unresolved", 2)
            link = pool.submit(self.link, parent, child)
            self.assertEqual(sorted([close.result()[0], link.result()[0]]), [200, 409])

    def test_case_02_racing_reopen_and_close_preserves_family(self):
        self.start_workflow_server()
        parent = self.create_case(category="moodle-access", key="parent")
        child = self.create_case(category="moodle-access", key="child")
        self.assertEqual(self.link(parent, child)[0], 200)
        for case_id in (parent, child):
            self.assertEqual(self.transition(case_id, "triaged", 1)[0], 200)
        self.assertEqual(self.transition(child, "closed_unresolved", 2)[0], 200)
        with ThreadPoolExecutor(max_workers=2) as pool:
            close = pool.submit(self.transition, parent, "closed_unresolved", 2)
            reopen = pool.submit(self.transition, child, "reopened", 3)
            self.assertEqual(sorted([close.result()[0], reopen.result()[0]]), [200, 409])

    def test_case_02_disabled_http_and_populated_rollback_preserve_closure(self):
        parent = self.create_case(key="parent")
        child = self.create_case(key="child")
        self.assertEqual(self.link(parent, child)[0], 200)
        with patch.dict("os.environ", {"HELP_SYNTHETIC_CASE_FAMILIES": "0"}):
            self.server = self.start_api(self.ledger.database)
        self.assertEqual(self.link(parent, child), (404, {"error": 404}))
        self.assertEqual(self.request("GET", "/analytics/case-families", token="synthetic-agent"),
                         (404, {"error": 404}))
        rollback = self.ledger.run_sql(Path("db/rollback/024_family_closure.sql").read_text())
        self.assertNotEqual(rollback.returncode, 0)
        self.assertIn("HC006", rollback.stderr)
        close = self.ledger.run_sql("UPDATE case_ledger.cases SET status='RESOLVED' WHERE id=:'id'", id=parent)
        self.assertIn("HC006", close.stderr)

    def test_case_02_family_notifications_stay_with_original_requesters(self):
        self.ledger.query(Path("db/migrations/015_synthetic_notifications.sql").read_text())
        parent = self.create_case(key="parent")
        child = self.create_case(key="child", token="synthetic-b")
        self.assertEqual(self.link(parent, child)[0], 200)
        self.ledger.query("""
            SELECT case_ledger.process_notification('{"outcome":"success"}');
            SELECT case_ledger.process_notification('{"outcome":"success"}');
        """)
        self.assertEqual(self.ledger.query("""
            SELECT case_id, recipient_ref FROM case_ledger.notification_fixture_receipts ORDER BY recipient_ref;
        """).splitlines(), [f"{parent}|synthetic-person-a", f"{child}|synthetic-person-b"])
        self.assertEqual(self.request("GET", f"/cases/{parent}/children", token="synthetic-a"), (200, []))
        self.assertEqual(self.request("GET", f"/cases/{parent}/children", token="synthetic-b"),
                         (404, {"error": 404}))

    def test_case_02_upgrade_refuses_inconsistent_legacy_links(self):
        self.ledger.query(Path("db/rollback/024_family_closure.sql").read_text())
        self.ledger.query(Path("db/migrations/020_case_families.sql").read_text())
        parent = self.create_case(key="parent")
        child = self.create_case(key="child")
        self.assertEqual(self.link(parent, child)[0], 200)
        self.ledger.query("""
            UPDATE case_ledger.cases SET status='WITHDRAWN' WHERE id=:'child';
            UPDATE case_ledger.cases SET status='CLOSED_RESOLVED' WHERE id=:'parent';
        """, child=child, parent=parent)
        upgrade = self.ledger.run_sql(Path("db/migrations/024_family_closure.sql").read_text())
        self.assertNotEqual(upgrade.returncode, 0)
        self.assertIn("HC006", upgrade.stderr)
        self.assertEqual(self.ledger.query("SELECT count(*) FROM case_ledger.case_links"), "1")

    def test_case_02_intake_offers_link_to_scoped_agent(self):
        from test_t006_intake import IntakeJourneyTest
        IntakeJourneyTest.apply_intake_migrations(self, self.ledger)
        with patch.dict("os.environ", {"HELP_SYNTHETIC_CASE_FAMILIES": "1"}):
            IntakeJourneyTest.start_intake(self, self.ledger.database)
        parent = self.create_case(key="parent")
        path = f"/intake/cases/{parent}"
        status, record = self.request("GET", path, token="synthetic-agent")
        self.assertEqual(status, 200)
        self.assertTrue(record["can_link_children"])
        self.assertNotIn("can_link_children", self.request("GET", path, token="synthetic-a")[1])
        self.assertEqual(self.request("GET", f"/cases/{parent}/workflow", token="synthetic-agent")[0], 404)
