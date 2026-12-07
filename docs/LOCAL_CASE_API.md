# Local authenticated case API

T-004 covers SC-04, SC-05 and SC-12. Run the HTTP API on `127.0.0.1` with synthetic fixture data and a disposable Docker PostgreSQL instance. The existing scaffold remains a separate entry point. The case API is off by default and its CLI requires `APP_ENV=development` and `HELP_SYNTHETIC_CASE_API=1`.

The synthetic verifier maps exact, opaque mock bearer tokens to fixed Person refs and roles. It represents the local trust boundary where the real OIDC verifier and Person Registry adapter will integrate. The request cannot set the acting identity, role, source, queue ownership or data classification. Category determines the synthetic route and its classification, and PostgreSQL resolves the accountable owner. An intake delegate supplies a target requester only through `on_behalf_of`. The synthetic registry must recognise the requester. PostgreSQL checks the grant for the actor, requester, source system, route reference and data classification before intake and replay. A separate case-specific grant authorises delegated withdrawal. Grants must remain current and unrevoked through the command. The audit stores the actor and requester separately. Audit records written before migration 002 retain their original representation and can be associated with the requester through the case ID.

| Operation | Scope and response |
| --- | --- |
| `POST /cases` | Requester submits `text` and `category`. A synthetic intake delegate also supplies `on_behalf_of`. Returns `201` and a stable case ID after case, audit and outbox commit. |
| `GET /cases` or `GET /cases?q=...` | Requester sees their cases. Ordinary OSC agent and analyst see internal cases of their assigned queue. The response contains up to 50 case IDs and statuses, ordered by case ID. |
| `GET /cases/{id}` | Owner requester or eligible internal queue agent reads the case detail, including the current version. |
| `GET /cases/{id}/attachments` or `GET /cases/{id}/attachments/{attachment_id}` | Same scope as case detail, with metadata limited to cleared synthetic attachments. File upload, scanning and delivery are outside this API. |
| `GET /queues/{queue}` and `GET /analytics/cases/{id}` | Eligible ordinary staff see IDs and statuses for internal cases in the assigned queue. Restricted cases and cases in other queues are omitted or return 404. |
| `PATCH /cases/{id}` | Requester corrects `text` in `NEW` using `expected_version`. The original submission is preserved for the acceptance replay comparison. |
| `DELETE /cases/{id}` | Requester or verified case-specific withdrawal delegate withdraws an eligible case with a `reason` and `expected_version`. This records a withdrawal and preserves case history. |

Use `Authorization: Bearer synthetic-a` or `synthetic-b` for the two requester fixtures. The staff fixtures are `synthetic-delegate`, `synthetic-agent` and `synthetic-analyst`. Missing or unknown credentials return 401. An absent or inaccessible case returns the same 404. Restricted case reads are audited before the response. Ordinary queue and drill-down responses exclude requester identifiers and text.

Use JSON and an `Idempotency-Key` header for writes. On intake, the server-authorised route forms part of the key scope. Within that scope, a matching replay returns the original case ID and a changed payload returns `idempotency_conflict`. The same key can create separate cases on different authorised routes. Corrections and withdrawals require the case version read by the caller. Authorised callers receive 409 with `stale_case_version`, `idempotency_conflict` or `ineligible_case_status` in the `reason` field. If the intake policy has no enabled route, the response is 503 with `no_eligible_intake_route`. An authorised replay with the same payload and expected version returns the stored result. Correction and withdrawal lock the case row and commit the change, new version, audit, replay data and outbox together. The local transport binds the request to fixed SQL over a Docker PostgreSQL 16 session. It disables parameter logging for the session and switches to a `NOLOGIN` role with execute privileges on the scoped functions only.

## SC-01 atomic intake

Apply migration 017_atomic_acceptance.sql to the local ledger before enabling intake.
An outbox insert that silently writes zero rows aborts the acceptance transaction.
The HTTP endpoint returns 503. The same idempotency key can be retried after
recovery. A replay of a historical case missing its acceptance event also returns
503. Investigate such records individually before enabling affected intake.

To roll back this repair, stop intake and restore the previously verified local
database snapshot and matching application revision. Keep intake disabled until
its transactional acceptance check passes.

## SC-21 local readiness

Apply [migration 016](../db/migrations/016_intake_readiness.sql) after
migrations 001–003 and seed the enabled synthetic intake route described
below. Use the case API's existing development opt-in and leave
`--local-workflow` unset.

- `GET /health/live` returns HTTP 200 with `{"status":"ok"}`. It makes no
  database call.
- `GET /health/ready` returns HTTP 200 with `{"status":"ready"}` when the
  ordinary synthetic intake writer can produce a case with exactly one
  acceptance audit record and one compatible `case.accepted` v1.0 outbox event. PostgreSQL rolls back the
  probe before responding. A missing migration, unavailable database,
  rejected, incompatible or duplicate outbox record, or probe deadline yields HTTP
  503 with `{"status":"not_ready"}`. The local PostgreSQL statement
  deadline is four seconds.

The two loopback endpoints require no bearer token and return only the
health status. The rollback-only probe tests the local PostgreSQL write
path. The acceptance test separately uses ordinary `POST /cases` to
prove that a case and its outbox record persist after acknowledgement.
The standalone Docker scaffold still reports process liveness only
and stays unavailable for readiness.

To roll back the readiness database change, apply
[the reverse migration](../db/rollback/016_intake_readiness.sql). It
removes the probe function and its grant and preserves existing ledger
records. Roll back the application commit to remove both new case API
routes.

## Repeat the local integration suite

From the repository root in a POSIX shell with Docker access, use the cached PostgreSQL image. Run `pg_isready` until it succeeds before applying the migration.

For the route-scoped schema, recreate the disposable fixture from the revised migration 001. Existing archives made against the earlier schema retain that schema and must be restored with the matching local revision. A populated upgrade would need a reviewed source for each original route identity.

```sh
docker run --pull=never --detach --rm --name helpconnect-t004-pg --network none \
  --env POSTGRES_DB=helpconnect_t004 --env POSTGRES_USER=helpconnect_t004 \
  --env POSTGRES_PASSWORD=synthetic-t004-only postgres:16
docker exec helpconnect-t004-pg pg_isready -h 127.0.0.1 -U helpconnect_t004 -d helpconnect_t004
docker exec -i helpconnect-t004-pg psql -X -v ON_ERROR_STOP=1 -U helpconnect_t004 -d helpconnect_t004 < db/migrations/001_case_ledger.sql
HELP_LEDGER_FIXTURE=helpconnect_t004 python scripts/run_required_tests.py integration_tests
docker stop helpconnect-t004-pg
```

For manual HTTP checks, apply `db/migrations/002_case_api.sql` and `db/migrations/003_intake_delegation_scope.sql` to the fixture after migration 001. Seed enabled `help-connect` intake routes `synthetic-route` (`internal`, `synthetic-osc-queue`) and `synthetic-restricted-route` (`restricted`, `synthetic-restricted-osc`) as in the integration fixture. Set both development flags and run `python -m app.case_api --port 8081`. Use synthetic text and test identities only.

For the T-006 journey, apply intake migrations 011, 012 and 013 in order.
To upgrade a disposable fixture already on 012, stop the intake API and
apply migration 013. It replaces two receipt functions and preserves
existing cases, audit records, queue views and retired attempt keys.
For rollback, clear `HELP_SYNTHETIC_INTAKE` and stop the API before
reversing 013. Keep the feature off when the earlier receipt policy is
installed. Reverse 012 before 011 only where their data guards allow
it. Preserve populated archives with their matching schema.

Stop the API before upgrading an existing disposable 002 fixture. Migration 003 preserves legacy rows, including expiry and revocation, with null source and classification. Every legacy row needs explicit assignment because its original scope was never stored. An authorised fixture operator may assign both fields together against a configured route after verifying the original intent, or leave the row inactive. Revocation and expiry still apply after assignment. Provision new synthetic grants with both fields set.

## Rollback

Stop the local case API and clear `HELP_SYNTHETIC_CASE_API`. The disposable Docker fixture can be stopped and recreated from migration 001. For a schema reversal on an isolated database, run `db/rollback/002_case_api.sql` after stopping the API. It removes the empty API schema from either migration 002 or 003 and refuses reversal if data from T-004 would be lost. It leaves the shared, unprivileged no-login fixture role in the disposable cluster. Keep populated archives with their matching schema and leave the API off if restoring a pre-003 snapshot. The integration suite restores a populated archive into a fresh database within the same fixture cluster and verifies case scope, audit and outbox. The T-003 gate commit `35cf29f813b18b8842af497dfb106fbae6968426` is the code rollback reference for the whole API.

## T-005 synthetic workflow

Apply workflow migrations 004 through 010 in order after migration 003 on the
disposable fixture. With the existing development flags set, start
`python -m app.case_api --local-workflow`. The workflow is opt-in and its
fixture-only intake category is `moodle-access`. The pause switches are
`--pause-requester-information` and `--pause-third-party`, both off by
default. Set independent task thresholds in whole UTC elapsed seconds with
`--finance-ola-seconds`, `--registry-ola-seconds` and `--it-ola-seconds`.
A task breaches its threshold when elapsed time exceeds its deadline.
New settings apply on acceptance and matching intake replays retain the
original settings. See [ADR-002](DOMAIN_AND_DECISIONS.md#approved-t-005-local-policies).

Load a different catalogue using `--workflow-config PATH`. Each named
synthetic department owns one task per remedy cycle. Configure the task's OLA
in seconds, list its prerequisites, and set a connector mode when needed.
For example, this JSON assigns a fourth department, Library, after Registry.

```json
{
  "remedy_department": "it",
  "task_rules": {
    "finance": {"ola_seconds": 14400},
    "registry": {"ola_seconds": 14400},
    "library": {"ola_seconds": 10800, "prerequisites": ["registry"]},
    "it": {
      "ola_seconds": 7200,
      "prerequisites": ["finance", "registry"],
      "connector": "evidence"
    }
  }
}
```

The fixture department token is `synthetic-<department>`, for example
`synthetic-library`. Membership is checked against the case's pinned
catalogue. Department tokens are confined to this opt-in workflow. The
`check` connector mode requires a successful access check. The `evidence`
mode also requires a fixture fact that agrees with the task's prerequisite
facts. `--synthetic-connector-evidence fixture-a` supplies a synthetic fact.
Without this option the check runs without a fact.

Use `GET /cases/{id}/workflow` as `synthetic-agent` or
`synthetic-supervisor` for an internal case in the synthetic OSC queue.
The result includes case totals, active and historical task cycles, and
OSC reviews. The department task actions are `start`, `complete` and
`reject`. The response includes only that task and the command's committed
case version. Completion of a prerequisite requires `evidence` of
`fixture-a` or `fixture-b`. Rejecting ownership requires a `reason`.

OSC can post `transition` with a lower-case `target`, `conflict` against
existing evidence, or `retry` for pending or failed connector work. Wait and
escalation commands require a `reason` and `next_action`. Unresolved
closure and reopening require a `reason`. The supervisor records closures
and reopenings. A `conflict` can name the affected `department` and defaults
to the configured remedy department. It blocks the affected task and its
dependants and raises one OSC review for that department per remedy cycle.
Completed work stays in the record. A review after closure preserves the
closure and frozen clocks. Only current ownership rejection and evidence
conflict reviews override approved SLA pauses.

The remedy department must complete its current task before OSC can record
`resolved` with `evidence: synthetic-access-restored`. In pending
confirmation, the requester can post `confirm` or `dispute`. A dispute
requires a reason and blocks resolved closure. The synthetic delegate can
also confirm or dispute with a current, unrevoked grant in
`case_ledger.remedy_delegations` for that case. Seed grants only as the
disposable fixture operator. Intake and withdrawal grants confer separate
permissions. Resolved closure requires current, consistent evidence,
verification of the remedy by the requester or delegate, and the
supervisor's `resolution_verified: true` and
`evidence: synthetic-requester-confirmation`.
Reopening retains prior evidence in history and issues fresh tasks. When
upgrading a populated 004 fixture, an open recorded remedy with delivery and
confirmation from the current cycle remains usable. Authorised matching
retries return the original response. Missing evidence, including delivery
from before the last reopen, goes to scoped OSC review. OSC can reopen the
case for a fresh remedy. Replay reads both stored 004 outcome formats and
honours contract 2 join decisions so an old result cannot start an OLA
retroactively. The action ledger records new non-connector commands as
contract 4, with scoped joins. A current independent assignment starts its
OLA when that action actually assigns it. Replay performs zero connector calls.
Withdraw through the existing requester or delegated `DELETE` operation.
Every workflow mutation requires `expected_version` and an `Idempotency-Key`.

The read-only synthetic connector runs after the prerequisite or retry
commits with its audit and outbox. The connector outcome has a separate
case version. Use the latest OSC projection before issuing a follow-up
command. While the connector runs, reads can see the committed prerequisite
and the blocked dependent task. A failure or missing required fact leaves a
scoped next action. Each dispatch records its remedy cycle, connector targets
and completion facts. PostgreSQL validates the observation against that
dispatch and appends it once under the case row lock using the current version
and status. The recorded completion time must be between dispatch and append.
A rejected future completion leaves the dispatch eligible for a valid outcome.
For disposable fixtures already at 007, stop the loopback API, ensure the
current 007 append function is installed, then apply 008 through 010 in order
before restarting with the matching code. A populated 004 fixture upgrades
through 005 to 010. A disposable fixture seeded under 006 upgrades through
007 to 010. The 004 and 006 append functions return the stored response
directly. Migration 007 retains that response shape, and 008 and 009 update
the reader. Migration 009 adds private replay
provenance from the existing workflow and audit rows, including the older
connector's stored dispatch key. Replay disregards observations whose
completion is later than their append. The scoped OSC projection groups
affected starts and completions by observation and remedy cycle, identifies
unverified attribution and flags affected terminal history. Recorded
closure, confirmation and frozen clocks remain available.
For SC-09 and SC-11, a mixed observation with missing or misdirected audit
provenance stays in scoped review. Its recorded scope can locate historical
work for review, including starts and completions recorded for current
targets. Only verified dispatch provenance lets the observation assign
eligible current targets and start their OLAs. A fresh, verified dispatch
can advance a target even if an earlier historical dispatch had the same scope.
Migration 010 lets the workflow API request the locked append result,
which includes whether this request inserted the action and the stored
response. Callers that omit `report_insert` still receive the response
directly. Install 010 before enabling the matching API. A malformed
append result returns HTTP 503. Only an explicit boolean `inserted: true`
establishes dispatch ownership. A duplicate retains
its original HTTP response. If the API ends before recording the connector
outcome, scoped OSC can issue the existing retry with a fresh key and
current version. That retry keeps committed local assignments.

A verified, read-only recheck can recover a task that has no recorded
completion. To retry work that could be repeated or whose attribution is
unverified, an OSC supervisor sends `retry` with the current
`expected_version`, a fresh `Idempotency-Key` and a `reason`. The reason
and actor are audited in the new retry transaction. A matching duplicate
returns the original response. A later fresh retry of held work needs a new
decision. The task stays blocked until a compatible new outcome commits.
Authorised text corrections can commit while the check runs.
Matching pending tasks can use the result. A withdrawn case or changed
workflow context receives a scoped OSC review for the affected target. A
contradictory connector fact follows the task conflict rules. If an outcome
cannot commit, a fresh scoped OSC retry can resume pending work. The loopback
process serialises workflow mutations per case within one process.

The workflow and case API have no AI dependency.
The SC-20 comparison runs the same journey with AI off and with a synthetic
outage that makes every outbound adapter connection time out. The test
keeps only its own loopback API connection available.

Stop the API or restart it without `--local-workflow` to disable the workflow.
The 004 rollback script removes the empty 004–009 workflow schema and refuses
reversal on a populated one. Preserve populated archives at their matching revision or
stop and discard the disposable synthetic fixture. Run the complete integration
suite with the same command above to exercise SC-06, SC-07, SC-08, SC-09, SC-11 and SC-20.

## CASE-02 local case families

Apply migration 020 after the scoped case API and atomic acceptance migrations. An authorised OSC agent uses POST /cases/{id}/children with an idempotency key and either a child_id or text. The text form creates a child for the parent's requester and intake route. Read the permitted list with GET on the same path. GET /analytics/case-families counts cases in the actor's queue and visible groups of linked cases. Independent standalone cases contribute to the case count. A parent with only hidden children appears as a standalone case in this projection. Stop the synthetic API and restore the pre-migration snapshot to roll back.

## SC-24 per-record governance exercise

On the disposable T-004 ledger, apply migration 019 after migrations 001 to 003 and start the development API with `--local-governance`. A fixture administrator enrols a synthetic record for one internal case assigned to the synthetic OSC queue. See `integration_tests/test_t014_governance.py` for fixture setup and expected HTTP results. Installation alone enrols zero cases. These roles, dates and purposes are synthetic examples pending named governance approval.

The retained object is a disposable record linked to a case. Case text, identity, audit, attachments and outbox events stay outside the export. The authenticated synthetic agent supplies the JSON purpose `synthetic-record-review` on each request. The database checks the current case classification, queue, record enrolment, actor and purpose in the same transaction as the operation.

| Request | Behaviour |
| --- | --- |
| `POST /cases/{id}/exports` | With an Idempotency-Key, create a case-scoped receipt valid for 15 minutes. A replay returns the original expiry. |
| `POST /cases/{id}/exports/{receipt}/download` | Reauthorise and return the single enrolled payload. Return 410 for an authorised expired receipt. Record successful access and first observed expiry. |
| `DELETE /cases/{id}/retention-record` | With an Idempotency-Key, clear only that enrolled payload when due and free of legal hold. Record disposal once. All its receipts cease to serve content. |

Unauthorised scope returns 404. Disable the exercise by restarting without the flag. The empty schema can be reversed using `db/rollback/019_synthetic_governance.sql`. The rollback refuses populated governance tables to preserve records and audit. Governance owners must determine real operator roles, record classes, schedules and legal holds before any expansion to service case retention.

A receipt binds to the SHA-256 fingerprint of the enrolled payload at creation. Replacing the content requires a fresh receipt. Reapplying 019 to the original local schema preserves records, holds and audit; older receipts lack a verified fingerprint and cannot be downloaded. Disposal checks the stored tombstone and checks the audit event before confirming success. Download confirms its access audit in the same transaction.

The synthetic supervisor can POST an empty JSON object to `/governance/export-expiry`. Each call records at most 32 due receipt expiries and returns only the number recorded. Repeat until zero. The sweep can run after disposal or loss of download eligibility because it processes receipt metadata and serves no record content. The fixture does not schedule a background job.

## COMM-01 case conversation

With synthetic intake enabled, apply migration 022 after the intake migrations. Open a case and choose **View conversation**. Students can reply and confirm or dispute a specific proposal. OSC can request information, reply, propose a resolution or add a private note. The server checks case scope for every read, update and retry. The student's response records remedy evidence for OSC. Lifecycle closure still uses the approved workflow. Preserve the local database snapshot for rollback and disable synthetic intake before restoring.

## INT-01 local mailbox

Apply migrations 022 and 027 after 001–017 and the intake migrations. Populate the synthetic sender and recipient mapping tables with the approved fixture addresses. The local receiver accepts one JSON envelope on standard input. In development set HELP_SYNTHETIC_MAILBOX=1 and run python -m app.synthetic_mailbox. The envelope fields are message_id, sender, recipient, text, attachments and optionally in_reply_to. Addresses use the fixture.invalid domain. A reply references the original message ID. A held message returns no case reference. Attachment names enter the quarantine register. Only separately cleared case attachments appear in the requester view. Stop the receiver and restore the pre-migration snapshot for rollback.

## WF-01, CX-03 and KB-01 service administration

On the disposable synthetic fixture, enable HELP_SYNTHETIC_SERVICE_ADMIN=1 with HELP_SYNTHETIC_INTAKE=1 after migrations 030 and 031. Open /service-admin and sign in using the named synthetic administrator. Publish a service and set its first-response and resolution targets, department OLAs and prerequisites. The publisher validates the rule graph, checks the previous version and retains the actor and all revisions. Restoring an earlier policy publishes a new revision. Existing accepted cases keep their recorded version.

The student topic selector reads published names and exposes approved plain-text knowledge in the requester's audience. Only the administrator can publish notices or toggle service notification rules. Notice display uses server-side audience and effective-date checks. The local intake pins the service policy at acceptance. The ordinary and grievance route scopes remain separate. Turn off service administration and restore the pre-migration snapshot for rollback.
Operations backlog counts one eligible delivery per case and delivery key. Equivalent acceptance envelopes share one delivery. A later public reply has its own delivery until the worker processes it. Migration 043 rollback preserves worker history and disables stale report execution until reapplied.


With local manager reporting enabled, open **Academic demand and improvement actions** in the manager portal. Select service, academic period, academic year and week. The authenticated /reports/improvements resource accepts service, term, year and week. GET returns scoped daily counts and weekly rates or insufficient data. POST needs an Idempotency-Key and either a proposed catalogue measure with due date or an explicit approval of an existing proposal. The signed-in synthetic supervisor owns the proposal. No command closes a case or contacts another service.

The disposable fixture operator can supply trusted rows in improvement_periods, with term orientation, teaching or assessment, positive service population, inclusive start and exclusive complete_until in Asia/Kuala_Lumpur. No calendar or decision is installed as sample truth. Downgrade 044 removes execution and retains the calendar and decision history. Restore 044 to read it again. Use the existing manager reporting switch to disable this pilot path.

Migration 045 preserves each decision's original aggregate measurements and internal evidence membership. The manager can expand **Decision history and original evidence** to distinguish the figures seen at the decision from the current figures. Reclassification, loss of permitted queue/service or unproven pre-045 membership withholds original evidence. The API never returns internal membership identifiers. A waiting approval takes a fresh measurement after the proposal lock. A suppressed or altered history insert fails the transaction. Rolling back 045 revokes access and keeps the evidence for reapplication.
