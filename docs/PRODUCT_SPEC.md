# Specification v0.2 — executable design baseline
Status: Proposed engineering baseline; business owner must approve policies before real pilot. Feature scope: `docs/FEATURE_MATRIX.md` and `HANDOFF.md`.

## Primary journey
Given an authenticated student and validated Person ID, when they describe an issue and submit a request, then the system commits a Case, audit entry and outbox event atomically, returns a stable case reference, and creates approved-rule department work items. No email or AI call blocks acknowledgement.

## Behavioural invariants
- At most one authoritative source and notification controller per case in parallel-run mode.
- One OSC accountable owner for accepted/active case, task owners independent; no invisible transfers.
- Case/task events append immutable timeline entries with actor/role/source/reason/time; corrections append, never overwrite audit.
- Waiting times remain measurable; only explicitly policy-authorised SLA pause categories change clock calculation.
- Closed-unresolved, resolved, withdrawn and reopened are distinct reportable outcomes.
- Users can request human support at any stage. High-risk confidential cases bypass ordinary agent queues.
- Student notices are targeted, effective-dated, action-linked and separate from activity/facility management.
- Read and write permissions enforced server side on all objects and exports.
- Submit retry uses the idempotency key within the verified requester context and server-authorised route. Within that scope, changed content with the same key returns a conflict and leaves the original case intact.
- For the local student journey, a receipt lookup recovers the original case reference after a lost acknowledgement, including outside the first case page. The student can edit the form, change topic or reload without abandoning the outstanding attempt. A lookup miss keeps the attempt pending. Starting another submission requires a confirmed receipt or a retired attempt that cannot commit later.
- The browser stores only opaque recovery handles in session storage and pauses submission with a clear message when a handle cannot be saved. The synthetic students use separate fixed slots that contain no bearer token. If a tab contains distinct handles after using different browser versions, the student resolves them one at a time. After a receipt is recovered or an attempt is retired, the next handle remains recoverable after reload. A successful confidential receipt lookup or resolution records a restricted read before returning the reference. Matching submissions for keys accepted on two historical routes each return the original route's reference without repeating acceptance.
- An open OSC queue view keeps its initial priority order, rechecks access on each page and provides server-signalled continuation. Returning from case details opens a fresh view and keeps the previous rows hidden while access is checked. A fresh view reflects current priority and scope.
- Integration calls carry version, correlation ID, origin, schema and event ID; no unverified browser-supplied identity/context.

## Case state contract (proposed)
An accepted case starts at NEW with an OSC owner. The normal path is
NEW → TRIAGED → ASSIGNED → IN_PROGRESS → RESOLVED → PENDING_CONFIRMATION →
CLOSED_RESOLVED. Withdrawal and unresolved closure are distinct outcomes.
The [case and department task contracts](DOMAIN_AND_DECISIONS.md#adr-002-case-ownership-separate-from-task-ownership)
define the full transition paths, authorisation and audit requirements.

## Acceptance examples (must become executable tests)
The [acceptance traceability matrix](TEST_AND_RELEASE_PLAN.md#acceptance-traceability)
assigns each scenario to a delivery ticket and states what its synthetic fixture must prove.
SC-01 Valid student submit persists case+audit+outbox or none of them.
SC-02 Network retry same idempotency key returns same case, no duplicate notification.
SC-03 Same key, changed payload is rejected without altering original case.
SC-04 Student A cannot read Student B case, attachments or search snippets.
SC-05 Staff acting for student requires recorded delegation; access scoped.
SC-06 Parallel Finance/Registry tasks; IT waits on both completion facts.
SC-07 One department rejects task; case remains with OSC and exception escalates.
SC-08 Conflicting Finance/Registry evidence blocks automatic access restoration.
SC-09 Waiting-user retains elapsed-time history; SLA pause only with published policy.
SC-10 Failed notification provider creates retry event without losing case.
SC-11 Failed connector is isolated; dependent task blocks with visible next action.
SC-12 Sensitive grievance cannot appear in general OSC queue or analytics drill-down.
SC-13 Survey anonymous data cannot be used to identify respondent.
SC-14 Survey referral creates one follow-up for repeated signed events.
SC-15 Legacy shadow-mode events never send duplicate student notifications.
SC-16 Legacy cutover mapping reconciles every pilot case and has reversal plan.
SC-17 Human assistance request creates priority review without making user repeat input.
SC-18 Notice audience/dates are enforced on server and archived after expiry.
SC-19 Admin recovery event is logged, bounded, and repeated failures escalate.
SC-20 AI off/unavailable has no impact on intake, rules or access.
SC-21 Failure of database or event outbox makes readiness fail, never falsely green.
SC-22 Executive dashboard aggregates service events without leaking identities.
SC-23 Seasonal forecasting includes population denominator and uncertainty; no invented data.
SC-24 Data export and retention process respects role and retention policy.

## System quality budgets (initial, to measure)
- p95 dashboard under 2s; ordinary case detail under 1s; successful submission confirmation under 2s in defined production-like load.
- p95 rule computation under 200ms excluding external I/O; search under 1s on specified fixture volumes.
- WCAG 2.2 AA, mobile keyboard and screen-reader journey checks; zero skipped required release tests.
- Thresholds are provisional until hosting and peak load assumptions are approved.
