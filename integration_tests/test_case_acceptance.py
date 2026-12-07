"""SC-01 through SC-03 against the disposable PostgreSQL fixture."""

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import time
import unittest
from uuid import uuid4

from app.local_fixture import ledger_container


FIXTURE = os.getenv("HELP_LEDGER_FIXTURE", "helpconnect_t003")
if FIXTURE not in {"helpconnect_t003", "helpconnect_t004"}:
    raise ValueError("Expected a disposable HELP Connect ledger fixture")
PSQL = [
    "docker", "exec", "-i", ledger_container(FIXTURE), "psql", "-XqAt",
    "-v", "ON_ERROR_STOP=1", "-v", "VERBOSITY=verbose",
    "-U", FIXTURE,
]
TEMPLATE_DATABASE = FIXTURE
SUBMIT = """
SELECT case_ledger.accept_case(
    :'actor', 'requester', :'requester', 'help-connect', :'source_context',
    :'key', :'submission'::jsonb, :'route', :'classification',
    '12345678-1234-4321-9876-123456789abc'::uuid
);
"""


def psql_command(database, variables):
    command = PSQL + ["-d", database]
    for name, value in variables.items():
        command.extend(["-v", f"{name}={value}"])
    return command


def psql(sql, *, database=TEMPLATE_DATABASE, **variables):
    return subprocess.run(psql_command(database, variables), input=sql, text=True, encoding="utf-8",
                          capture_output=True, timeout=20)


class CaseAcceptanceTest(unittest.TestCase):
    def setUp(self):
        self.create_fixture()

    def create_fixture(self, *, upgrade=True):
        self.database = f"t003_{uuid4().hex}"
        result = psql(f"CREATE DATABASE {self.database} TEMPLATE {TEMPLATE_DATABASE};")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.addCleanup(self.drop_fixture)
        if upgrade:
            self.apply_atomic_acceptance()
        self.query("""
            INSERT INTO case_ledger.intake_routes (
                source_system, route_ref, data_classification, osc_owner_ref,
                policy_version, enabled
            ) VALUES
                ('help-connect', 'synthetic-route', 'internal', 'synthetic-osc-queue',
                    'synthetic-route-v1', true),
                ('help-connect', 'synthetic-restricted-route', 'restricted',
                    'synthetic-restricted-osc', 'synthetic-restricted-v1', true);
        """)

    def apply_atomic_acceptance(self):
        self.query(Path("db/migrations/017_atomic_acceptance.sql").read_text(encoding="utf-8"))

    def drop_fixture(self):
        result = psql(f"DROP DATABASE {self.database} WITH (FORCE);")
        self.assertEqual(result.returncode, 0, result.stderr)

    def run_sql(self, sql, **variables):
        return psql(sql, database=self.database, **variables)

    def query(self, sql, **variables):
        result = self.run_sql(sql, **variables)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def submission_variables(self, **overrides):
        variables = {
            "actor": "synthetic-person-a",
            "requester": "synthetic-person-a",
            "route": "synthetic-route",
            "key": "key-001",
            "classification": "internal",
            "source_context": "synthetic-intake",
            "submission": json.dumps({"text": "Synthetic Moodle access request"}),
        }
        variables.update(overrides)
        return variables

    def submit(self, sql=SUBMIT, **overrides):
        return self.query(sql, **self.submission_variables(**overrides))

    def counts(self):
        return json.loads(self.query("""
            SELECT jsonb_build_array(
                (SELECT count(*) FROM case_ledger.cases),
                (SELECT count(*) FROM case_ledger.audit),
                (SELECT count(*) FROM case_ledger.outbox)
            );
        """))

    def snapshot(self):
        return self.query("""
            SELECT jsonb_build_array(to_jsonb(c), to_jsonb(a), to_jsonb(o))
            FROM case_ledger.cases c
            JOIN case_ledger.audit a ON a.case_id = c.id
            JOIN case_ledger.outbox o ON o.subject_ref = c.id;
        """)

    def test_sc_01_commits_owned_case_audit_and_outbox(self):
        case_id = self.submit()
        record = self.query("""
            SELECT jsonb_build_array(
                c.id, c.status, c.osc_owner_ref, a.case_id, a.actor_ref,
                a.acting_role, a.source_system, a.new_status, a.policy_version,
                o.subject_ref, o.event_type, o.schema_version, o.payload,
                a.correlation_id = o.correlation_id, a.occurred_at = o.occurred_at
            )
            FROM case_ledger.cases c
            JOIN case_ledger.audit a ON a.case_id = c.id
            JOIN case_ledger.outbox o ON o.subject_ref = c.id
            WHERE c.id = :'case_id'::uuid;
        """, case_id=case_id)
        self.assertEqual(json.loads(record), [
            case_id, "NEW", "synthetic-osc-queue", case_id, "synthetic-person-a",
            "requester", "help-connect", "NEW", "synthetic-route-v1",
            case_id, "case.accepted", "1.0", {}, True, True,
        ])
        self.assertEqual(self.counts(), [1, 1, 1])

    def test_sc_01_outbox_failure_rolls_back_and_allows_retry(self):
        self.query("""
            ALTER TABLE case_ledger.outbox
            ADD CONSTRAINT synthetic_outbox_failure CHECK (false) NOT VALID;
        """)
        try:
            failure = self.run_sql(SUBMIT, **self.submission_variables())
            self.assertNotEqual(failure.returncode, 0)
            self.assertEqual(failure.stdout.strip(), "")
            self.assertIn("23514", failure.stderr)
            self.assertIn("synthetic_outbox_failure", failure.stderr)
            self.assertEqual(self.counts(), [0, 0, 0])
        finally:
            self.query("ALTER TABLE case_ledger.outbox DROP CONSTRAINT synthetic_outbox_failure;")
        case_id = self.submit()
        self.assertEqual(self.submit(), case_id)
        self.assertEqual(self.counts(), [1, 1, 1])

    def test_sc_01_rejects_missing_osc_owner(self):
        failure = self.run_sql(SUBMIT, **self.submission_variables(route=" \t"))
        self.assertNotEqual(failure.returncode, 0)
        self.assertIn("22023", failure.stderr)
        self.assertEqual(self.counts(), [0, 0, 0])

    def test_sc_01_rejects_ordinary_route_for_restricted_case(self):
        failure = self.run_sql(SUBMIT, **self.submission_variables(classification="restricted"))
        self.assertNotEqual(failure.returncode, 0)
        self.assertIn("HC002", failure.stderr)
        self.assertEqual(self.counts(), [0, 0, 0])

    def test_sc_01_selects_restricted_owner_from_approved_route(self):
        case_id = self.submit(classification="restricted", route="synthetic-restricted-route")
        record = self.query("""
            SELECT jsonb_build_array(c.osc_owner_ref, o.data_classification, o.payload)
            FROM case_ledger.cases c JOIN case_ledger.outbox o ON c.id = o.subject_ref
            WHERE c.id = :'case_id'::uuid;
        """, case_id=case_id)
        self.assertEqual(json.loads(record), ["synthetic-restricted-osc", "restricted", {}])

    def test_sc_01_new_route_is_disabled_by_default(self):
        self.query("""
            INSERT INTO case_ledger.intake_routes (
                source_system, route_ref, data_classification, osc_owner_ref, policy_version
            ) VALUES ('help-connect', 'inactive-route', 'internal', 'synthetic-osc',
                      'synthetic-inactive-v1');
        """)
        failure = self.run_sql(SUBMIT, **self.submission_variables(route="inactive-route"))
        self.assertNotEqual(failure.returncode, 0)
        self.assertIn("HC002", failure.stderr)
        self.assertEqual(self.counts(), [0, 0, 0])

    def test_sc_01_rejects_oversized_context_without_leaking_submission(self):
        failure = self.run_sql(SUBMIT, **self.submission_variables(source_context="x" * 201))
        self.assertNotEqual(failure.returncode, 0)
        self.assertIn("22023", failure.stderr)
        self.assertNotIn("Synthetic Moodle access request", failure.stderr)
        self.assertNotIn("synthetic-person-a", failure.stderr)
        self.assertEqual(self.counts(), [0, 0, 0])

    def test_sc_01_audit_cannot_be_rewritten_or_removed(self):
        self.submit()
        original = self.snapshot()
        for sql in ("UPDATE case_ledger.audit SET reason = 'rewritten';",
                    "DELETE FROM case_ledger.audit;", "TRUNCATE case_ledger.audit;"):
            with self.subTest(sql=sql):
                failure = self.run_sql(sql)
                self.assertNotEqual(failure.returncode, 0)
                self.assertIn("55000", failure.stderr)
        self.assertEqual(self.snapshot(), original)

    def test_sc_02_returns_committed_result_when_route_is_no_longer_eligible(self):
        case_id = self.submit()
        self.query("UPDATE case_ledger.intake_routes SET enabled = false;")
        self.assertEqual(self.submit(), case_id)
        failure = self.run_sql(SUBMIT, **self.submission_variables(key="new-key"))
        self.assertNotEqual(failure.returncode, 0)
        self.assertIn("HC002", failure.stderr)
        self.assertEqual(self.counts(), [1, 1, 1])

    def test_sc_02_concurrent_replay_returns_one_committed_reference(self):
        first = subprocess.Popen(
            psql_command(self.database, self.submission_variables()),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8",
        )
        with first, ThreadPoolExecutor(max_workers=2) as workers:
            try:
                first.stdin.write(
                    "SET application_name = 't003-original';\nBEGIN;\n" + SUBMIT
                )
                first.stdin.flush()
                case_id = workers.submit(first.stdout.readline).result(timeout=8).strip()
                self.assertTrue(case_id)
                self.assertEqual(self.counts(), [0, 0, 0])
                replay = workers.submit(
                    self.submit, "SET application_name = 't003-replay';\n" + SUBMIT
                )
                deadline = time.monotonic() + 8
                while self.query("""
                    SELECT EXISTS (
                        SELECT 1
                        FROM pg_stat_activity replay, pg_stat_activity original
                        WHERE replay.application_name = 't003-replay'
                          AND original.application_name = 't003-original'
                          AND original.pid = ANY (pg_blocking_pids(replay.pid))
                    );
                """) != "t":
                    self.assertLess(time.monotonic(), deadline, "Replay never overlapped the first write")
                    time.sleep(0.05)
                first.stdin.write("COMMIT;\n\\q\n")
                first.stdin.flush()
                self.assertEqual(first.wait(timeout=8), 0, first.stderr.read())
                self.assertEqual(replay.result(timeout=8), case_id)
            finally:
                if first.poll() is None:
                    first.stdin.close()
                    try:
                        first.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        first.kill()
        self.assertEqual(self.counts(), [1, 1, 1])

    def test_sc_02_actor_requester_and_source_context_scope_the_key(self):
        separate_scopes = [
            self.submit(),
            self.submit(actor="synthetic-person-b"),
            self.submit(requester="synthetic-person-b"),
            self.submit(source_context="synthetic-other-intake"),
        ]
        self.assertEqual(len(set(separate_scopes)), 4)
        self.assertEqual(self.counts(), [4, 4, 4])

    def test_sc_02_equivalent_json_replays_the_original_reference(self):
        case_id = self.submit(submission='{"text":"Synthetic request","service_hint":"access"}')
        retry = self.submit(submission='{ "service_hint": "access", "text": "Synthetic request" }')
        self.assertEqual(retry, case_id)
        self.assertEqual(self.counts(), [1, 1, 1])

    def test_sc_01_write_command_is_unavailable_to_database_readers(self):
        self.assertEqual(self.query("""
            SELECT has_function_privilege(
                'pg_read_all_data',
                'case_ledger.accept_case(text,text,text,text,text,text,jsonb,text,text,uuid)',
                'EXECUTE'
            );
        """), "f")

    def test_sc_01_intake_role_can_accept_without_table_write_privileges(self):
        result = self.submit("""
            BEGIN;
            CREATE ROLE t003_synthetic_intake NOLOGIN;
            GRANT USAGE ON SCHEMA case_ledger TO t003_synthetic_intake;
            GRANT EXECUTE ON FUNCTION
                case_ledger.accept_case(text,text,text,text,text,text,jsonb,text,text,uuid)
                TO t003_synthetic_intake;
            SET LOCAL ROLE t003_synthetic_intake;
            """ + SUBMIT + """
            SELECT has_table_privilege('case_ledger.cases', 'INSERT')
                OR has_table_privilege('case_ledger.audit', 'INSERT')
                OR has_table_privilege('case_ledger.audit', 'UPDATE')
                OR has_table_privilege('case_ledger.audit', 'DELETE')
                OR has_table_privilege('case_ledger.audit', 'TRUNCATE')
                OR has_table_privilege('case_ledger.intake_routes', 'UPDATE')
                OR has_table_privilege('case_ledger.outbox', 'INSERT');
            RESET ROLE;
            SELECT count(*) FROM case_ledger.audit;
            ROLLBACK;
        """).splitlines()
        self.assertEqual(result[1:], ["f", "1"])

    def test_sc_03_changed_payload_conflicts_without_changing_original_rows(self):
        case_id = self.submit()
        original = self.snapshot()
        changed = self.submission_variables(
            submission=json.dumps({"text": "Synthetic change to the submission"})
        )
        failure = self.run_sql(SUBMIT, **changed)
        self.assertNotEqual(failure.returncode, 0)
        self.assertIn("HC001", failure.stderr)
        self.assertEqual(self.submit(), case_id)
        self.assertEqual(self.snapshot(), original)
        self.assertEqual(self.counts(), [1, 1, 1])
