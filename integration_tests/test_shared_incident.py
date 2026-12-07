"""CASE-02: fixture-confirmed Moodle incident exercised through authenticated product operations."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import UUID

from app.notification_worker import deliver_next
from scripts.run_local_pilot import DB, pilot, request


def fixture_sql(statement, **parameters):
    args = ["docker", "exec", "-i", os.environ["HELP_LEDGER_CONTAINER_ID"],
            "psql", "-XqAt", "-v", "ON_ERROR_STOP=1", "-U", DB, "-d", DB]
    for name, value in parameters.items():
        args.extend(["-v", f"{name}={value}"])
    return subprocess.run(args, input=statement, text=True, encoding="utf-8",
                          capture_output=True, check=True).stdout.strip()


def submit(base, who, issue):
    return request(base, "/intake/cases", who, {
        "category": "access", "answers": {"affected_service": "moodle"}, "text": issue,
    })["id"]


def post(base, path, who, body, key):
    headers = {"Authorization": "Bearer " + who, "Content-Type": "application/json",
               "Idempotency-Key": key}
    with urlopen(Request(base + path, data=json.dumps(body).encode(), headers=headers), timeout=25) as response:
        return json.load(response)



def prepare_resolution(workflow, parent):
    route = f"/cases/{parent}/workflow"
    for target in ("triaged", "assigned", "in_progress"):
        version = request(workflow, route, "synthetic-agent")["version"]
        request(workflow, route, "synthetic-agent",
                {"action": "transition", "target": target, "expected_version": version})
    for action in ("start", "complete"):
        version = request(workflow, route, "synthetic-agent")["version"]
        request(workflow, route, "synthetic-it", {"action": action, "expected_version": version})
    return route, {"action": "transition", "target": "resolved", "evidence": "synthetic-access-restored",
                   "expected_version": request(workflow, route, "synthetic-agent")["version"]}

class SharedIncidentTest(unittest.TestCase):
    def test_case_02_confirmed_incident_closes_40_and_one_requester_reopens(self):
        with patch.dict(os.environ, {"HELP_SYNTHETIC_SHARED_INCIDENTS": "1"}), pilot(0, 0) as (intake, workflow):
            parent = submit(intake, "synthetic-a", "Synthetic confirmed Moodle outage")
            children = []
            for number in range(40):
                owner = ("synthetic-a", "synthetic-b")[number % 2]
                child = submit(intake, owner, f"Synthetic Moodle outage report {number + 1}")
                self.assertEqual(request(intake, f"/cases/{parent}/children", "synthetic-agent",
                                         {"child_id": child}), {"child_id": child})
                children.append(child)
            self.assertEqual(len(set(children)), 40)
            self.assertEqual(fixture_sql("SELECT to_regclass('case_ledger.confirmed_incident_members') IS NOT NULL;"),
                             "t", "Missing durable fixture-only incident membership")
            fixture_sql("""
                INSERT INTO case_ledger.confirmed_incident_members(parent_id, child_id)
                SELECT parent_id, child_id FROM case_ledger.case_links WHERE parent_id=:'parent';
            """, parent=str(UUID(parent)))
            route, cmd = prepare_resolution(workflow, parent)
            receipt = post(workflow, route, "synthetic-agent", cmd, "incident-resolved")
            self.assertEqual(receipt["status"], "CLOSED_RESOLVED")
            links = f"/cases/{parent}/children"
            self.assertEqual({row["id"]: row["status"] for row in request(intake, links, "synthetic-agent")},
                             dict.fromkeys(children, "CLOSED_RESOLVED"))
            child_path = f"/intake/cases/{children[0]}"
            child = request(intake, child_path, "synthetic-a")
            self.assertTrue(child["can_reopen_incident"])
            child_workflow = f"/cases/{children[0]}/workflow"
            closed = request(workflow, child_workflow, "synthetic-agent")
            self.assertFalse(closed["requester_confirmed"])
            closure_events = fixture_sql("""
                SELECT o.event_id FROM case_ledger.outbox o
                JOIN case_ledger.confirmed_incident_members m ON m.child_id=o.subject_ref
                WHERE m.parent_id=:'parent' AND o.payload ? 'notice';
            """, parent=parent).splitlines()
            self.assertEqual(len(closure_events), 40)
            for event_id in closure_events:
                self.assertEqual(deliver_next(DB, event_id=event_id)["state"], "delivered")
            # A normal duplicate worker run cannot create a second provider receipt.
            deliver_next(DB, event_id=closure_events[0])
            self.assertEqual(fixture_sql("""
                SELECT count(*),count(DISTINCT r.case_id),
                       count(*) FILTER (WHERE r.incident_notice->>'case'=r.case_id::text
                          AND r.incident_notice->>'path'='/intake'
                          AND r.incident_notice->>'text' LIKE '%Reopen my case%'
                          AND r.recipient_ref=c.requester_ref)
                FROM case_ledger.notification_fixture_receipts r JOIN case_ledger.cases c ON c.id=r.case_id
                JOIN case_ledger.confirmed_incident_members m ON m.child_id=c.id WHERE m.parent_id=:'parent';
            """, parent=parent), "40|40|40")
            self.assertEqual(request(workflow, child_workflow, "synthetic-agent")["sla"], closed["sla"])
            with self.assertRaises(HTTPError) as denied:
                post(intake, child_path + "/reopen-incident", "synthetic-b", {}, "someone-else")
            self.assertEqual(denied.exception.code, 404)
            denied.exception.close()
            self.assertEqual(post(intake, child_path + "/reopen-incident", "synthetic-a", {},
                                  "fix-failed")["status"], "REOPENED")
            self.assertEqual(post(intake, child_path + "/reopen-incident", "synthetic-a", {},
                                  "fix-failed")["status"], "REOPENED")
            queue = request(intake, "/intake/queue?status=REOPENED", "synthetic-agent")
            self.assertIn(children[0], {case["id"] for case in queue["cases"]})
            self.assertEqual(post(workflow, route, "synthetic-agent", cmd, "incident-resolved"), receipt)
            expected = dict.fromkeys(children, "CLOSED_RESOLVED")
            expected[children[0]] = "REOPENED"
            self.assertEqual({row["id"]: row["status"] for row in request(intake, links, "synthetic-agent")}, expected)
            self.assertEqual(request(workflow, route, "synthetic-agent")["status"], "CLOSED_RESOLVED")
            self.assertEqual(request(workflow, f"/cases/{children[0]}/workflow", "synthetic-agent")["status"], "REOPENED")
            counts = fixture_sql("""
                SELECT count(*), count(DISTINCT c.id), count(*) FILTER (WHERE e.recipient_ref=c.requester_ref)
                FROM case_ledger.notification_events e JOIN case_ledger.cases c ON e.case_id=c.id
                JOIN case_ledger.confirmed_incident_members m ON m.child_id=c.id
                JOIN case_ledger.outbox o ON o.event_id=e.event_id
                JOIN case_ledger.audit a ON a.case_id=c.id AND a.correlation_id=o.correlation_id
                WHERE m.parent_id=:'parent' AND a.reason='Closure through parent incident'
                  AND a.new_status='CLOSED_RESOLVED';
            """, parent=parent)
            self.assertEqual(counts, "40|40|40")
            resumed = request(workflow, child_workflow, "synthetic-agent")
            expected_elapsed = float(fixture_sql("""
                SELECT extract(epoch FROM now()-a.occurred_at)
                FROM case_ledger.local_workflow_actions a JOIN case_ledger.incident_child_reopenings r
                  ON r.child_id=a.case_id AND r.version=a.version WHERE r.child_id=:'child';
            """, child=children[0]))
            delta = resumed["sla"]["gross_seconds"] - closed["sla"]["gross_seconds"]
            self.assertGreaterEqual(delta, 0)
            self.assertLessEqual(delta, expected_elapsed)
            self.assertFalse(resumed["requester_confirmed"])
            self.assertEqual(resumed["owner"], closed["owner"])
            self.assertEqual(fixture_sql("""
                SELECT count(*) FROM case_ledger.local_workflow_actions
                WHERE request->>'action'='confirm';
            """), "0")


            # The original incident remains closed while OSC handles the individual remedy cycle.
            for token, action in (
                ("synthetic-agent", {"action":"transition","target":"in_progress"}),
                ("synthetic-it", {"action":"start"}),
                ("synthetic-it", {"action":"complete"}),
                ("synthetic-agent", {"action":"transition","target":"resolved","evidence":"synthetic-access-restored"}),
                ("synthetic-agent", {"action":"transition","target":"pending_confirmation"}),
                ("synthetic-a", {"action":"confirm"}),
                ("synthetic-supervisor", {"action":"transition","target":"closed_resolved",
                                         "resolution_verified":True,"evidence":"synthetic-requester-confirmation"}),
            ):
                version = request(workflow,child_workflow,"synthetic-agent")["version"]
                request(workflow,child_workflow,token,{**action,"expected_version":version})
            completed = request(workflow,child_workflow,"synthetic-agent")
            self.assertEqual(completed["status"], "CLOSED_RESOLVED")
            self.assertTrue(completed["requester_confirmed"])
            self.assertEqual(request(workflow,route,"synthetic-agent")["version"],receipt["version"])
            self.assertEqual({r["status"] for r in request(intake,links,"synthetic-agent")},{"CLOSED_RESOLVED"})
            self.assertEqual(fixture_sql("""
                SELECT count(*) FROM case_ledger.local_workflow_actions
                WHERE request->>'action'='confirm' AND actor_ref='synthetic-person-a' AND case_id=:'child';
            """, child=children[0]), "1")

    def test_case_02_mixed_and_withdrawn_families_preserve_every_case(self):
        with patch.dict(os.environ, {"HELP_SYNTHETIC_SHARED_INCIDENTS": "1"}), pilot(0, 0) as (intake, workflow):
            self.assertEqual(fixture_sql("""
                SELECT has_table_privilege('helpconnect_case_api','case_ledger.confirmed_incident_members','INSERT');
            """), "f")
            for excluded in ("ordinary", "withdrawn"):
                with self.subTest(excluded=excluded):
                    parent = submit(intake, "synthetic-a", "Synthetic Moodle outage")
                    cases = [submit(intake, "synthetic-a", "Synthetic Moodle incident report"),
                             submit(intake, "synthetic-b", "Synthetic further Moodle request")]
                    for child in cases:
                        request(intake, f"/cases/{parent}/children", "synthetic-agent", {"child_id": child})
                    fixture_sql("""
                        INSERT INTO case_ledger.confirmed_incident_members(parent_id,child_id)
                        VALUES(:'parent',:'child');
                    """, parent=parent, child=cases[0])
                    if excluded == "withdrawn":
                        fixture_sql("""
                            INSERT INTO case_ledger.confirmed_incident_members(parent_id,child_id)
                            VALUES(:'parent',:'child');
                        """, parent=parent, child=cases[1])
                        withdraw = Request(intake + "/cases/" + cases[1], method="DELETE",
                            data=b'{"expected_version":1,"reason":"Student withdrew their request"}',
                            headers={"Authorization":"Bearer synthetic-b","Content-Type":"application/json",
                                     "Idempotency-Key":"withdraw"})
                        with urlopen(withdraw, timeout=25) as response:
                            self.assertEqual(json.load(response)["status"], "WITHDRAWN")
                    route, cmd = prepare_resolution(workflow, parent)
                    with self.assertRaises(HTTPError) as refused:
                        post(workflow, route, "synthetic-agent", cmd, "resolve")
                    self.assertEqual(refused.exception.code, 409)
                    refused.exception.close()
                    self.assertEqual(request(workflow, route, "synthetic-agent")["status"], "IN_PROGRESS")
                    states = {r["id"]:r["status"] for r in request(intake, f"/cases/{parent}/children", "synthetic-agent")}
                    self.assertEqual(states,{cases[0]:"NEW",cases[1]:"WITHDRAWN" if excluded=="withdrawn" else "NEW"})
            failed = False
            try:
                fixture_sql(Path("db/rollback/048_confirmed_incident.sql").read_text(encoding="utf-8-sig"))
            except subprocess.CalledProcessError as error:
                self.assertIn("Preserve confirmed incident history", error.stderr)
                failed = True
            self.assertTrue(failed, "Populated incident rollback must refuse")
            self.assertEqual(fixture_sql("SELECT count(*) FROM case_ledger.confirmed_incident_members"), "3")
            self.assertEqual(fixture_sql("SELECT count(*) FROM case_ledger.incident_child_closures"), "0")

    def test_case_02_empty_incident_schema_rolls_back_and_upgrades(self):
        with patch.dict(os.environ), pilot(0, 0):
            fixture_sql(Path("db/rollback/048_confirmed_incident.sql").read_text(encoding="utf-8-sig"))
            self.assertEqual(fixture_sql("SELECT to_regclass('case_ledger.confirmed_incident_members') IS NULL;"), "t")
            fixture_sql(Path("db/migrations/048_confirmed_incident.sql").read_text(encoding="utf-8-sig"))
            self.assertEqual(fixture_sql("SELECT count(*) FROM case_ledger.confirmed_incident_members;"), "0")

    def test_case_02_racing_independent_link_and_incident_closure(self):
        with patch.dict(os.environ, {"HELP_SYNTHETIC_SHARED_INCIDENTS": "1"}), pilot(0, 0) as (intake, workflow):
            parent = submit(intake, "synthetic-a", "Confirmed Moodle issue")
            member = submit(intake, "synthetic-b", "Affected by confirmed issue")
            ordinary = submit(intake, "synthetic-b", "Independent work")
            links = f"/cases/{parent}/children"
            request(intake, links, "synthetic-agent", {"child_id": member})
            fixture_sql("INSERT INTO case_ledger.confirmed_incident_members VALUES(:'parent',:'child')",
                        parent=parent, child=member)
            route, cmd = prepare_resolution(workflow, parent)

            def attempt(base, path, command, key):
                try:
                    post(base, path, "synthetic-agent", command, key)
                    return 200
                except HTTPError as error:
                    error.close()
                    return error.code

            with ThreadPoolExecutor(max_workers=2) as pool:
                closing = pool.submit(attempt, workflow, route, cmd, "close")
                linking = pool.submit(attempt, intake, links, {"child_id": ordinary}, "link-independent")
                outcome = closing.result(), linking.result()
            self.assertIn(outcome, ((200, 409), (409, 200)))
            expected = "CLOSED_RESOLVED" if outcome[0] == 200 else "NEW"
            self.assertEqual(request(intake, f"/intake/cases/{member}", "synthetic-b")["status"], expected)
            self.assertEqual(request(intake, f"/intake/cases/{ordinary}", "synthetic-b")["status"], "NEW")

    def test_case_02_marker_write_failure_rolls_back_entire_command_and_allows_retry(self):
        with patch.dict(os.environ, {"HELP_SYNTHETIC_SHARED_INCIDENTS":"1"}), pilot(0,0) as (intake,workflow):
            parent = submit(intake, "synthetic-b", "Synthetic confirmed outage")
            children = [submit(intake, "synthetic-a", f"Member {n}") for n in range(2)]
            links = f"/cases/{parent}/children"
            for child in children:
                request(intake, links, "synthetic-agent", {"child_id":child})
            fixture_sql("""INSERT INTO case_ledger.confirmed_incident_members
                           SELECT parent_id,child_id FROM case_ledger.case_links WHERE parent_id=:'parent'""",parent=parent)
            route, cmd = prepare_resolution(workflow,parent)
            fixture_sql("""ALTER TABLE case_ledger.incident_child_closures ADD CONSTRAINT test_unavailable_marker
                           CHECK(child_id <> :'last'::uuid)""",last=max(children))
            with self.assertRaises(HTTPError) as unavailable:
                post(workflow,route,"synthetic-agent",cmd,"complete")
            self.assertEqual(unavailable.exception.code,503)
            unavailable.exception.close()
            self.assertEqual(request(workflow,route,"synthetic-agent")["version"],cmd["expected_version"])
            self.assertEqual({r["status"] for r in request(intake,links,"synthetic-agent")},{"NEW"})
            self.assertEqual(fixture_sql("""SELECT (SELECT count(*) FROM case_ledger.incident_child_closures),
                       (SELECT count(*) FROM case_ledger.audit WHERE policy_version='CASE-02-shared-incident-v1'),
                       (SELECT count(*) FROM case_ledger.outbox WHERE payload ? 'notice')"""),"0|0|0")
            fixture_sql("ALTER TABLE case_ledger.incident_child_closures DROP CONSTRAINT test_unavailable_marker")
            self.assertEqual(post(workflow,route,"synthetic-agent",cmd,"complete")["status"],"CLOSED_RESOLVED")
            child_route = f"/intake/cases/{children[0]}/reopen-incident"
            fixture_sql("""ALTER TABLE case_ledger.incident_child_reopenings ADD CONSTRAINT test_unavailable_marker
                           CHECK(child_id <> :'child'::uuid)""",child=children[0])
            with self.assertRaises(HTTPError) as unavailable:
                post(intake,child_route,"synthetic-a",{},"reopen")
            self.assertEqual(unavailable.exception.code,503)
            unavailable.exception.close()
            self.assertEqual(request(intake,f"/intake/cases/{children[0]}","synthetic-a")["status"],"CLOSED_RESOLVED")
            self.assertEqual(fixture_sql("SELECT count(*) FROM case_ledger.incident_child_reopenings"),"0")
            fixture_sql("ALTER TABLE case_ledger.incident_child_reopenings DROP CONSTRAINT test_unavailable_marker")
            self.assertEqual(post(intake,child_route,"synthetic-a",{},"reopen")["status"],"REOPENED")


    def test_case_02_zero_row_marker_writes_raise_and_preserve_retry(self):
        """Exercise the two checked-write guards on the disposable pilot database."""
        with patch.dict(os.environ, {"HELP_SYNTHETIC_SHARED_INCIDENTS":"1"}), pilot(0,0) as (intake,workflow):
            parent = submit(intake,"synthetic-b","Synthetic Moodle outage")
            members = [submit(intake,"synthetic-a",f"Affected case {number}") for number in range(2)]
            links = f"/cases/{parent}/children"
            for member in members:
                request(intake,links,"synthetic-agent",{"child_id":member})
            fixture_sql("""INSERT INTO case_ledger.confirmed_incident_members
                           SELECT parent_id,child_id FROM case_ledger.case_links WHERE parent_id=:'parent'""",parent=parent)
            route,command = prepare_resolution(workflow,parent)
            # The isolated test fixture acknowledges no row for one named synthetic member.
            # Keep the first child writable so a partial family closure would be observable.
            fixture_sql("""
                CREATE FUNCTION public.case02_fixture_marker() RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN
                    IF NEW.child_id::text=TG_ARGV[0] THEN RETURN NULL; END IF;
                    RETURN NEW;
                END;
                $$;
                CREATE TRIGGER fixture_marker BEFORE INSERT ON case_ledger.incident_child_closures
                FOR EACH ROW EXECUTE FUNCTION public.case02_fixture_marker(:'member');
            """,member=max(members))

            def expect_storage_failure(base,path,actor,body,key,diagnostic):
                with self.assertRaises(HTTPError) as unavailable:
                    post(base,path,actor,body,key)
                self.assertEqual(unavailable.exception.code,503)
                unavailable.exception.close()
                log = subprocess.run(["docker","logs",os.environ["HELP_LEDGER_CONTAINER_ID"]],
                                     capture_output=True,text=True,encoding="utf-8",check=True)
                self.assertIn(diagnostic,log.stdout+log.stderr)

            expect_storage_failure(workflow,route,"synthetic-agent",command,"local-closure",
                                   "Missing incident closure marker")
            self.assertEqual(request(workflow,route,"synthetic-agent")["version"],command["expected_version"])
            self.assertEqual({row["status"] for row in request(intake,links,"synthetic-agent")},{"NEW"})
            self.assertEqual(fixture_sql("""SELECT (SELECT count(*) FROM case_ledger.incident_child_closures),
                   (SELECT count(*) FROM case_ledger.audit WHERE policy_version='CASE-02-shared-incident-v1'),
                   (SELECT count(*) FROM case_ledger.outbox WHERE payload ? 'notice'),
                   (SELECT count(*) FROM case_ledger.local_workflow_actions WHERE outcome ? 'incident')"""),"0|0|0|0")
            fixture_sql("DROP TRIGGER fixture_marker ON case_ledger.incident_child_closures")
            receipt = post(workflow,route,"synthetic-agent",command,"local-closure")
            self.assertEqual(receipt["status"],"CLOSED_RESOLVED")
            child = members[0]
            child_path = f"/intake/cases/{child}/reopen-incident"
            fixture_sql("""CREATE TRIGGER fixture_marker BEFORE INSERT ON case_ledger.incident_child_reopenings
                           FOR EACH ROW EXECUTE FUNCTION public.case02_fixture_marker(:'member')""",member=child)
            expect_storage_failure(intake,child_path,"synthetic-a",{},"local-reopen","Missing incident reopening marker")
            self.assertEqual(request(intake,f"/intake/cases/{child}","synthetic-a")["status"],"CLOSED_RESOLVED")
            self.assertEqual(fixture_sql("""SELECT (SELECT count(*) FROM case_ledger.incident_child_reopenings),
                    (SELECT count(*) FROM case_ledger.audit WHERE new_status='REOPENED'),
                    (SELECT count(*) FROM case_ledger.local_workflow_actions WHERE outcome->>'incident'='child_reopen')"""),
                             "0|0|0")
            fixture_sql("DROP TRIGGER fixture_marker ON case_ledger.incident_child_reopenings")
            self.assertEqual(post(intake,child_path,"synthetic-a",{},"local-reopen")["status"],"REOPENED")
            self.assertEqual(post(workflow,route,"synthetic-agent",command,"local-closure"),receipt)
            self.assertEqual({r["id"]:r["status"] for r in request(intake,links,"synthetic-agent")},
                             {child:"REOPENED",members[1]:"CLOSED_RESOLVED"})
