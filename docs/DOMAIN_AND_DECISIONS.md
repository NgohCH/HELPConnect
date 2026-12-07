# Architecture decision records (proposed, pending governance approval)

## ADR-001: Modular monolith + adapters
Keep Case, Task, Rule, Notice, Improvement, Analytics and Policy boundaries independent with public contracts. Worker processes handle asynchronous jobs. PostgreSQL belongs solely to this platform. External systems retain their own databases and authority. No cross-DB joins.

## ADR-002: Case ownership separate from task ownership
Acceptance requires one accountable OSC owner resolved server-side from an approved service route or authorised OSC intake queue. A sensitive case requires an eligible restricted owner. If there is no eligible owner, intake fails before acknowledgement. An authorised OSC supervisor may transfer to another eligible owner in one audited transaction. The existing owner remains accountable on failure. An assignment to a department task changes only the task owner.

### Case transitions

| From | To |
| --- | --- |
| NEW | TRIAGED, WITHDRAWN |
| TRIAGED | ASSIGNED, ESCALATED, CLOSED_UNRESOLVED, WITHDRAWN |
| ASSIGNED | IN_PROGRESS, ESCALATED, CLOSED_UNRESOLVED, WITHDRAWN |
| IN_PROGRESS | WAITING_USER, WAITING_DEPARTMENT, WAITING_VENDOR, ESCALATED, RESOLVED, CLOSED_UNRESOLVED, WITHDRAWN |
| WAITING_USER, WAITING_DEPARTMENT, WAITING_VENDOR | IN_PROGRESS, ESCALATED, CLOSED_UNRESOLVED, WITHDRAWN |
| ESCALATED | IN_PROGRESS, CLOSED_UNRESOLVED, WITHDRAWN |
| RESOLVED | PENDING_CONFIRMATION, REOPENED, WITHDRAWN |
| PENDING_CONFIRMATION | CLOSED_RESOLVED, REOPENED, WITHDRAWN |
| CLOSED_RESOLVED, CLOSED_UNRESOLVED | REOPENED |
| REOPENED | IN_PROGRESS |
| WITHDRAWN | Terminal |

OSC or approved deterministic workflow records triage, assignment, progress, waiting and a proposed remedy with evidence. A requester or verified delegate can confirm or dispute a remedy. An authorised OSC actor may record verification with evidence allowed by the published policy. Silence alone cannot verify resolution. If the remedy failed, reopen before pursuing unresolved closure. An authorised supervisor must record a policy-allowed reason for unresolved closure. Withdrawal requires a requester or verified delegate request and an audited reason. OSC authorises reopening within published policy, retaining the case reference and timeline. A later request after withdrawal uses a new case reference. Human help requested at any stage creates a priority review with authorised existing context. For a closed or withdrawn case it does not change the outcome by itself.

Waiting and escalation record reason, time and next action. They never pause SLA automatically. Preserve elapsed and waiting time, apply clock adjustments only under an approved pause policy, and retain the policy version used. Scope and calendars require governance approval before activation.

### Department task transitions

| From | To |
| --- | --- |
| BLOCKED | ASSIGNED, REJECTED, CANCELLED |
| ASSIGNED | IN_PROGRESS, BLOCKED, REJECTED, CANCELLED |
| IN_PROGRESS | COMPLETED, BLOCKED, REJECTED, CANCELLED |
| COMPLETED, REJECTED, CANCELLED | Terminal |

Create an independent task as ASSIGNED and a task awaiting prerequisites as BLOCKED, each with an eligible owner. Track each task's OLA clock, deadline and approved policy version independently of the case SLA. Validate same-case prerequisites and reject cycles at the service boundary. Finance and Registry can work in parallel. IT may enter ASSIGNED, IN_PROGRESS or COMPLETED only while both current completion facts are valid and consistent. A timeout, missing fact or conflicting evidence keeps dependent work blocked, records the reason and exposes a next action to scoped OSC. Department rejection records a reason and raises an OSC review. It leaves the case owner in place and cannot satisfy a prerequisite.

Only authorised task owners can act on assigned work within their scope. OSC can cancel a task or transfer an active task to an eligible owner after checking authorisation and recording the reason. A rejected task stays in history. An authorised replacement requires an explicit, audited dependency update and reevaluation. Any downstream action already taken before invalidation goes to authorised human review.

The helpers in `app/workflow.py` enforce structural transitions. T-005
uses them in the scoped synthetic workflow. Queue eligibility, escalation
authority, reopening windows, SLA calendars, export scope, retention and
legal hold policy need named governance approval before real activation.

### Approved T-005 local policies

`T005-SLA-LOCAL-v1` starts at the durable `case.accepted` event. Measure
gross time across open intervals and count requester, department and third-party
waits separately. The requester-information and third-party settings independently
control deductions from active time. Department waits and time awaiting OSC review
for current rejected ownership or conflicting evidence count towards active time.
Archived reviews stay in history and approved pauses apply in the new cycle. A delivered
remedy and pending confirmation also count. Freeze both totals at resolved closure,
unresolved closure or withdrawal. An authorised reopening resumes those totals
without adding the closed interval. Withdrawal stays terminal.

`T005-OLA-LOCAL-v1` measures UTC elapsed time from the first assignment for
actionable work to its terminal task outcome. Finance and Registry start together
at acceptance. IT starts after both current completion facts agree and the
synthetic access check succeeds. Later blocking leaves the original task clock
running. The synthetic defaults are four hours for Finance and Registry and two for IT.
The ledger fixes the policy versions and settings per accepted case.

The local access workflow assigns only the synthetic `moodle-access` category.
Closure and withdrawal cancel outstanding tasks. Reopening starts a new remedy
cycle using the case's pinned department catalogue. The old tasks, completion
facts and OSC reviews remain visible to eligible OSC staff. A dispute blocks
resolved closure until OSC reopens the case and a fresh remedy is delivered and
verified. A case-scoped remedy delegation allows confirmation and dispute.
A conflict invalidates the affected task and its transitive dependants. A
conflict found after closure can open one OSC review for that task in the
current cycle. The closure event, outcome and frozen clocks are preserved.

Departments, task dependencies and OLA thresholds are pinned at acceptance.
The configured prerequisites form a directed acyclic graph. A connector check
is dispatched only after the authorising workflow action commits. A connector
outcome commits once against its recorded dispatch under the case row lock.
The ledger uses the current case version and status, including after
correction or withdrawal. An observation applies to the authorising remedy
cycle and the tasks still waiting on the recorded prerequisite facts. OSC
reviews incompatible results for their original targets. Where policy
requires a completion fact from the connector, successful transport alone
leaves the task blocked. Historical outcomes preserve the assignments those
outcomes authorised. Early contract 2 joins held new assignments after a
prerequisite or connector conflict. Replay retains that decision where the
ledger lacks evidence of a scoped join or an accepted task start proving
the department was assigned in that cycle. A rejection alone leaves the OLA
unstarted. A stored OSC response or the department's own rejection response
can establish the original assignment when its version matches the ledger
row and its assignment and deadline match the join and policy in that
remedy cycle. A new scoped join can assign
eligible independent work and starts its OLA at the new assignment.
A matching replay of a historical confirmation remains
available to its authorised actor. New resolved closure requires delivery
evidence from the current remedy cycle.

Connector completion must fall between the dispatch and the database append,
inclusive. A future completion is rejected before the case version, audit or
outbox changes. If an earlier local schema persisted a completion later than
its append, replay retains the ledger version and disregards that observation
for workflow and clock calculations. A valid scoped retry remains available.
Replay verifies early scoped dispatches using the stored connector key,
the authorised origin and correlated audit, and the remedy cycle and
prerequisite facts recomputed at dispatch. A recorded start and completion
that depended on a discarded observation retain their versions and appear
together in a scoped historical action review. Ambiguous attribution is
marked unverified. New task work uses current evidence and clocks. A
verified read-only recheck may run where its result cannot repeat completed
work. A retry that could reassign such work, or relies on unverified
attribution, needs a scoped OSC supervisor decision and an audited reason.
Each fresh consequential retry needs its own decision. The valid result
assigns eligible work at the new observation's append time.

Audit one retry decision against each affected department. Eligible local
assignments commit with that decision, including when there is no connector
dispatch. A mixed retry commits the local assignments and connector dispatch
together. Only the request that committed the dispatch calls the connector.
A matching retry returns the original stored response without further effects.
The locked append reports whether it inserted the action. If the process
ends after commit and before observing a result, a scoped OSC retry uses a
fresh key and the current case version. The retry keeps assignments already
committed by the earlier action.

An observation reached through a historical completion stays in the same
scoped OSC review as the earlier actions. Historical completion facts serve
only to trace that dependency. They cannot start current work or its OLA.
For a mixed result, verify the historical prerequisites and current
prerequisites against their respective scopes at dispatch. Apply the current
partition only after verifying the recorded dispatch.
Use the recorded assignment and completion sequence to corroborate the
stored OLA clocks, including the older writer's effective clock when it
advanced on a discarded observation. Expose only defined task clock fields.
Where those clocks cannot be corroborated, show the recorded action and
leave the clock values unavailable.

Replay preserves recorded resolution, confirmation and closure, and flags
reviews that affected terminal history. Frozen SLA and OLA values stay
available with that history, including when a discarded timeout affected
the older writer's clocks. Authorised reopening keeps the historical cycle
and resumes from the frozen totals, excluding the closed interval.
Live policy approval remains subject to the service contract above.

## ADR-003: Transactional outbox and inbound idempotency
Case write + audit event + outbox event must commit atomically. Event retries can duplicate delivery; consumers must deduplicate by event ID, scope and origin. No acknowledgement before case transaction commits. Preserve failed events and provide dead-letter triage.

T-008 assigns one synthetic acceptance notification to each eligible HELP Connect case. The worker keeps event identity across retries and stores delivery attempts and dead-letter history separately from the case ledger's original acceptance records. Operator recovery is bounded and audited. See [local synthetic notifications](LOCAL_NOTIFICATION_FIXTURES.md).

Case acceptance checks idempotency within the server-authorised intake route as well as the existing actor and requester context. A key collision on a different route has no effect on the current route. This prevents a caller authorised only for general intake from learning about an earlier restricted acceptance through a conflict. See the [PostgreSQL acceptance contract](INTEGRATION_CONTRACTS.md#case-ledger-acceptance-in-postgresql).

## ADR-004: Rules-first, AI-off
Version deterministic state transitions, routing and permissions. AI provides optional suggestions/summaries only; no direct case or external system mutations. Sensitive categories excluded by default. An AI outage cannot block case intake.

In the T-006 synthetic journey, a priority human assistance review belongs to
the existing case. The requester can ask at any case status. The first
request records one review, audit entry and outbox event in the same
transaction. Repeated requests return the same acknowledgement. The review
keeps the case's disclosure scope and does not change ownership, status or
remedy history. The ordinary OSC queue prioritises visible reviews.

## ADR-005: Parallel legacy migration
Maintain source-of-truth mapping and per-case authority flag; mirror read-only events only where approved; ensure single notification controller per case. Reconcile IDs, statuses, counts, timestamps, skipped/out-of-order events before promotion. Never dual-write as peers.

## ADR-006: Security, consent and student context
Authenticate with OIDC/verified guest pathways; authorise every case/work item/attachment on server; allow only least-privilege Person Registry fields. Survey follow-ups only with survey-purpose-compatible consent/policy; never deanonymise. Audit read of sensitive records.

T-007's synthetic Survey referral requires a separate current permission for the feedback and Person ID. The event signature establishes its synthetic source. The permission governs case creation and replay disclosure. Anonymous events never enter the Case ledger. The acceptance transaction also records the referral receipt. See [local connector fixtures](LOCAL_CONNECTOR_FIXTURES.md).

Intake delegation binds one actor and requester to the server-verified source, route reference and data classification. Verify the active grant before acceptance, replay or conflict detection. Preserve legacy grants with missing scope as inactive until an authorised decision assigns their route. A current route catalogue cannot establish the intended scope of a historical grant.

## ADR-007: Operations and observability
Liveness is process-only. Readiness checks DB + essential durable work mechanism once implemented, with redacted output. Synthetic transaction proves persisted case + audit + outbox + scoped retrieval. Recovery is bounded and logged in the admin control centre.

## ADR-008: External actions have separate approval gates
Agent may run local tests in isolated environments; provider writes, push, merge, release and migrations require a named human and explicit evidence. Version/schema changes require migration forward/back and restore tests.

## Parent and child cases

CH Ngoh approved this closure rule on 29 November 2026. Before resolving or closing a parent, check the authoritative outcome of every linked child in the same transaction as the parent transition. An open child prevents the transition even when the acting person cannot read that child. Return the ordinary ineligible-transition outcome. Apply case-level permissions before returning link details, counts or notifications. A hidden child supplies no identifying information or separate reason. Record the decision in the parent case's normal audit only within the actor's authorised scope.

A **closed child** has the outcome closed-resolved or closed-unresolved. Withdrawal is a separate terminal outcome. A withdrawn child still prevents its parent from resolving or closing. Reopen a resolved or closed parent through its authorised workflow before reopening a closed child. Pending confirmation follows resolution and keeps the same child-closure requirement. The case link itself generates no student notification. Existing acceptance notifications retain their own case reference and requester.

### Local per-record export and retention (SC-24)

A disposable record requires explicit enrolment against one case. The operator must still hold the prescribed purpose and case scope when obtaining its content. A legal hold supersedes the disposal date. Retention applies to the enrolled record and preserves the case ledger and audit. Production roles, schedules, legal holds, export content and case-ledger retention require named governance decisions.

T-016 uses append-only individual agent assignments for personal activity. The case retains one OSC accountable owner. The latest assignment in the permitted queue identifies the agent doing the work, while a resolution is credited to the actor of the audited transition into RESOLVED.

## T-017 local department coordination

An enrolled synthetic department workflow records each duty handoff, return, escalation and wait as an idempotent, versioned workflow action. The case lock protects the duty check through append. The current duty may perform task work. The primary department can see handed-off work in its lead view. With task cover enabled, each duty can discover in-progress work in the same permitted department and take it over with an internal reason. Task execution remains scoped to the current duty. A new remedy cycle starts with the primary duty. A task wait keeps its OLA running, records its reason and next action, and prevents starting or completing the task until resumed. Escalation appears in the OSC review history. OSC retains the case. A task refusal retains its existing terminal status and review behaviour.

## T-021 historical reporting and current permissions

The manager report reconstructs case status from dated case history and assignments from the matching accountable queue. Current classification and queue scope determine whether a case may contribute at all. The same eligible rows feed manager metrics and drill-down. An aggregate export pins its cutoff and rechecks the permitted result on retry. A later revocation or source correction that changes the result invalidates the receipt for replay. This preserves historical measurement without retaining personal data in exports. Executive reporting has its separate, disclosure-controlled aggregate scope.

Synthetic first-response objectives measure gross elapsed time. Configured pauses in a case workflow and independent department OLA clocks remain with their original policies. A deployment without matching objective evidence shows unknown. Institutional targets require named approval.

## Proposed service policy preview

A preview is a fresh synthetic simulation of the proposed department policy. It applies the same scoped task transitions as a newly accepted workflow. A refusal keeps the OSC accountable and the dependent task blocked. Preview can compare a previous policy submitted from history with a current proposal. The administrator needs a separate named governance decision before operational publication. Simulation results grant no approval or delegation.

## Synthetic academic comparisons and improvement decisions

A closed service week starts at the same whole-week offset from a named period in each of two consecutive academic years. The trusted local fixture supplies each period start, exclusive coverage end and positive population. Installation supplies no observations. For the OSC manager, each dated numerator counts eligible cases accepted in the internal queue in the campus time zone. Dividing cases by the service population gives cases per 100. A daily flag compares the two unrounded rates. Missing coverage or denominators withhold the comparison. The two-week comparison is descriptive.

A proposed preventive measure has its own identifier, accountable supervisor, due date, source period and stored aggregate evidence. An authenticated explicit decision creates a separate append-only event. Approval checks the same current permitted evidence. The improvement register is manager-only. Actual academic calendars, real human decisions, executive publication and institutional governance remain separate gates.

## T-006/T-017 named engineer handover

CH Ngoh approved full case history for the named incoming engineer and the outgoing engineer who becomes a watcher. Apply this to whole-case and department-task handovers, including confidential cases. OSC remains accountable for task-only cases. The assignment ledger records both assignees, the coordination actor and the transfer time. Conversation access is case-scoped and depends on the authenticated participant and current handover. Restricted history reads are audited. The watcher writes internal notes. The current assignee holds the existing named assignment actions under the recorded message audience.

The local synthetic service records a transfer against the previous assignment ID and the command key. Retrying the same transfer returns the original result. Applying an action from a stale assignment is rejected. The transfer leaves the case, department task and their clock records in place. Task alert timing, events, channel and fallback remain service-owner decisions.

### Durable dependent checks for named task work

Under CASE-01 and WF-02, a named task action that dispatches a dependent check persists one case-owned obligation in the same PostgreSQL transaction as its version advance, action, audit and outbox event. The original case workflow version and correlation identify it. The synthetic worker claims one case at a time and records the observation, accompanying audit and outbox event, and completion marker together. A failed write leaves the obligation pending. An assignment-specific retry returns the original receipt. The worker's permission comes from the committed case obligation, with the case scope rechecked at execution. Task-alert policy remains separately owned.
