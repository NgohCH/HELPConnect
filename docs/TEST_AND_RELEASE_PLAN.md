# Mandatory Test and Release Evidence Plan

## Test matrix — NO SKIPPING
1. `UNIT`: rules, taxonomy, SLA calendars, ownership, permission helpers, workflow transitions.
2. `INTEGRATION`: isolated PostgreSQL and adapter fakes for Entra, Person Registry, Survey, EMS, email, legacy.
3. `CONTRACT`: OpenAPI/event versioning; JSON schema, backward compatibility, replay and idempotency.
4. `E2E`: student report → OSC case → department parallel/dependent tasks → verified resolution → notification and audit.
5. `SECURITY`: OWASP relevant tests, unauthenticated write denial, tenant/case-level IDOR, file scan, forged events, flood, secret exposure.
6. `PERFORMANCE`: p95/p99 for login, home, submission, case detail, search, workflow decisions and dashboard; realistic peak cohorts.
7. `ACCESSIBILITY`: WCAG 2.2 AA automated + manual keyboard/screen reader and mobile.
8. `RESILIENCE`: DB outage, connector timeout, crashed worker, stuck job, duplicate event, exhausted retries, restore, failover and reconciliation.
9. `MIGRATION`: two-system authority, no double notifications, mapping, rollback, case inventory counts.
10. `UAT`: real OSC and student representative tasks, difficult experiences, human-help escalation and verified closure.
11. `OPERATIONS`: fresh admin install using checklist, rollback drill, health dashboard, alert routing and disaster recovery.

## Acceptance traceability

Each row assigns a delivery ticket and a synthetic acceptance assertion. The T-002 traceability check verifies the mapping. Delivery tickets must implement and run the scenario tests before recording a pass.

| Scenario | Delivery ticket | Synthetic acceptance assertion |
| --- | --- | --- |
| SC-01 | T-003 | Commit with one OSC owner, audit and outbox. Inject an outbox failure and observe zero committed rows. |
| SC-02 | T-003 | Race identical submissions. Assert one case and one outbox event and the same reference. T-008 races replay of that event and checks one receipt for the intended requester, including when the same case has two eligible event IDs. Race identical submissions. Assert one case, one acceptance audit and one outbox event with the same reference. T-006 loses the acknowledgement, edits, reloads and changes topic, then recovers the receipt beyond the first 50 cases. A lookup racing acceptance must stay pending. A confirmed rollback allows a fresh key only after the earlier one is retired. Upgrade a populated earlier fixture and retry the same key on both original routes. Each must return its own reference with unchanged acceptance totals. Verify that failure to save the opaque recovery handle pauses submission. Seed distinct handles from earlier and current browser versions in one tab. Recover a receipt or retire the first attempt, reload and resolve the remaining attempt with unchanged case, acceptance audit and outbox counts. T-008 replays the acceptance event through the synthetic delivery adapter and asserts exactly one student notification. |
| SC-03 | T-003 | Replay the same key with changed content. Assert conflict and an unchanged original case, audit and outbox. |
| SC-04 | T-004 | Use a second requester to query case, attachment and search. Assert every projection denies or omits the record. |
| SC-05 | T-004 | Reject missing, expired, revoked and out-of-scope delegation. A shared route reference never extends authority across sources or classifications. Legacy grants awaiting scope assignment are inactive. Valid grants permit intake and retry on their own route and audit the actor and requester separately. |
| SC-06 | T-005 | Start Finance and Registry together. Verify IT remains blocked after either alone and starts only after both verified facts. Configure a fourth department with its own dependency and OLA, then exercise its task through HTTP. |
| SC-07 | T-005 | Reject Finance with a reason. Verify OSC ownership remains, IT stays blocked and an OSC review is raised once. |
| SC-08 | T-005 | Supply conflicting Finance and Registry evidence. Verify no automatic access restoration and a review for OSC. Report a conflict after closure and verify one scoped review with the closure record and frozen clocks preserved. |
| SC-09 | T-005 | Enter and leave waiting-user. Verify elapsed and waiting time and compare an approved pause category with ordinary wait. Assert each task keeps its own OLA clock and policy version. Verify a requester dispute, authorised delegate confirmation, fresh remedy evidence after reopening, and preservation of prior evidence. |
| SC-10 | T-008 | Fail a synthetic provider. Verify the case stays committed, the retry is due after backoff and uses the same event ID. Lose the acknowledgement, restore the fixture and verify that retry preserves its one receipt. |
| SC-11 | T-005 | Read the case while the synthetic connector is paused. Verify the prerequisite is already durable, the dependent task is blocked and concurrent replay dispatches one probe. Verify timeout, connection failure and missing connector-supplied evidence keep dependent work blocked with a scoped next action. Upgrade older writer data through two connector hops and check one scoped review, corroborated historical OLA values and no current OLA from discarded results. Verify local-only and mixed retries record decisions per department before any dispatch and matching duplicates have no additional effects. Verify an older timeout closure retains exact clocks and audited reopening excludes the closed interval. |
| SC-12 | T-004 | Query a restricted grievance as a general agent or analyst. Assert absence from queues, search and drill-down projections. For T-006, verify that requester receipt recovery and resolution audit each confidential disclosure, return no reference if the audit fails, and reveal no reference to denied callers. |
| SC-13 | T-007 | Submit signed anonymous feedback with a forged identity hint and subject. Assert no personal lookup, receipt, case, audit or outbox record is created. |
| SC-14 | T-007 | Replay one signed, eligible referral concurrently. Assert one follow-up case, one audit link and one outbox event. Deny changed events, misbound, revoked or expired permission, and cross-provider credentials. Inject an outbox failure and verify rollback followed by one committed retry. |
| SC-15 | T-012 | Replay a legacy shadow event with outbound delivery enabled for the authority. Assert the shadow path emits zero student notifications. |
| SC-16 | T-012 | Reconcile every synthetic pilot case and rehearse reversal. Assert ID, state, timestamps and authority match and gaps fail the gate. |
| SC-17 | T-006 | Request human assistance in a stalled case. Assert priority review with existing scoped information and no repeated intake. Reprioritise an unseen case and a page boundary between OSC page requests. Assert stable ordering, current scope and server-signalled continuation. Refresh to see current priority order. Revoke a previously visible row while case details are open. Return via each Back control and check that the row stays hidden during and after revalidation. |
| SC-18 | T-006 | Query before, during and after the effective interval with eligible and ineligible test identities. Assert server-side filtering and expiry archival. |
| SC-19 | T-008 | Exhaust three automatic attempts. Assert one Dead-letter queue entry and escalation. Replay a scoped recovery command and verify one audit record and one final attempt. Exercise success, repeated failure, scope denial and populated rollback refusal. After revoking recipient eligibility, verify that a dead letter disappears before pagination, its prior cursor still works, recovery returns a generic 404, and the worker records no new attempt. Preserve private history and verify audited recovery for an eligible control. |
| SC-20 | T-005 | Compare intake, routing and access results with AI off and with an unavailable AI adapter. They must match. |
| SC-21 | T-009 | Verify an ordinary synthetic case and matching outbox event commit. Independently refuse PostgreSQL connections, then reject, suppress, corrupt, duplicate or stall outbox inserts. For each fault assert readiness 503, process liveness 200 and recovery after clearing each fault. Verify the readiness probes leave no durable rows. |
| SC-22 | T-013 | Use small cohorts and intersecting filters. Assert suppression and that identities and case drill-down are absent. |
| SC-23 | T-013 | Supply uneven synthetic cohorts and missing periods. Assert denominators, provenance and uncertainty accompany estimates and insufficient data suppresses forecasts. |
| SC-24 | T-014 | Attempt export and disposal with permitted and denied roles. Assert scoped audited output, retention enforcement and legal hold preservation. |

## Test record
For every suite preserve: test name, command, git SHA, environment, timestamp, exit status, pass/fail/skip counts, logs/artifacts, reviewer and unresolved issues. **SKIP is a blocked gate**, unless explicitly documented and approved as not applicable.

## Local case-ledger integration

SC-01 to SC-03 run against a fresh synthetic PostgreSQL 16 container with no published port or external network. Use the cached image for local-only execution. Run these commands from the repository root in a shell with Docker access.

```sh
docker run --pull=never --detach --rm --name helpconnect-t003-pg --network none \
  --env POSTGRES_DB=helpconnect_t003 --env POSTGRES_USER=helpconnect_t003 \
  --env POSTGRES_PASSWORD=synthetic-t003-only postgres:16
docker exec helpconnect-t003-pg pg_isready -h 127.0.0.1 -U helpconnect_t003 -d helpconnect_t003
docker cp db/migrations/001_case_ledger.sql helpconnect-t003-pg:/tmp/001_case_ledger.sql
docker exec helpconnect-t003-pg psql -X -v ON_ERROR_STOP=1 -U helpconnect_t003 -d helpconnect_t003 -f /tmp/001_case_ledger.sql
python -m unittest discover -s integration_tests -p test_case_acceptance.py -v
docker stop helpconnect-t003-pg
```

Wait for `pg_isready` to succeed before applying the migration. Each test clones a fresh database from the migrated fixture, loads synthetic routes and drops the clone on cleanup. Use this disposable fixture only. The CI case-ledger job runs these checks with the T-004 checks in a single disposable fixture.

For SC-04, SC-05 and SC-12, use the [synthetic case API procedure](LOCAL_CASE_API.md). Its fixture also runs the T-003 regression suite. The case API tests apply migrations 002 and 003 only to disposable database clones.

For T-005, run the case-ledger CI command, `python scripts/run_required_tests.py
integration_tests`, with the same fixture. The required suite exercises
the pinned older writer at `98440b8b01a6d63a3fdee34af4dbcc8444a25bd6`.
The exact five source files needed by the test are pinned under
`integration_tests/fixtures/t005-98440b8/`. SC-11 includes matching
requests racing at the database append and scoped recovery after process
interruption. SC-09 checks older-writer clocks and audited reopening.

## Preliminary service-level engineering targets (review, do not promise)
- Dashboard P95 <= 2s; case submission P95 <= 2s for safe committed acknowledgement; case detail P95 <= 1s.
- UI navigation with cached data <= 500ms typical; typical search <= 1s; workflow rule evaluation <= 200ms.
- No acknowledged case lost; every case has accountable owner; zero duplicate consequential actions on replay.
- Synthetic critical-journey probes must work when an optional connector/AI is down.
- RTO/RPO/availability must be approved by institution following hosting and restore analysis.

## GitHub gates
Required PR reviews by code owner and separate security/integration reviewers for protected changes; required unit/integration/contract/e2e/security/load checks; branch protection; secrets scanning; dependency audit, SBOM; container image scan; signed artifacts or provenance; review of production configuration. **Green CI alone is not release approval.**

## Honest status (as packaged)
Local scope-specific evidence lives under `evidence/skills/`. Production readiness, real providers, public case API, UI, E2E, penetration, load and disaster recovery require separate evidence. Release readiness is **NO**.

## v0.2 check gates
See `docs/QUALITY_GATES.md`. Scaffold liveness is strictly process-level. CI covers the implemented development suites. Every ticket must provide red/green proof, skill logs, exact SHA and two-axis review. The negative test in `quality_tests/` verifies that the shell runner fails when tests fail.

## Named engineer handover (CASE-01, COMM-01, WF-02, SC-12)

Run the named engineer handover HTTP suite and the exact-candidate Windows Chrome journey in the disposable pilot. For whole-case and task transfers on ordinary and confidential cases, compare the original issue, stable message IDs, responsible team and deadline before and after handover. Record the incoming and outgoing identities in successful and denied operations. Check revoked assignment actions, task-action provenance, retries, competing handovers, audit, fault rollback and requester privacy. Record native Narrator observation separately.

For CASE-01 and WF-02 dependent checks, suppress the original case version advance and the pending-check insert separately. Require failure and an unchanged workflow. Interrupt the worker after the accepted task action, transfer the assignment and retry the worker concurrently. Compare the single observation and its audit correlation with the original obligation. Read the actual downstream task projection and verify it is actionable.
