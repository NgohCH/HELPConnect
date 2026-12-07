# HELPConnect staged requirements and activation

**Public development scope.** Use synthetic identities, fixtures and connector doubles with the local Docker PostgreSQL database. Keep live Entra, Google, Keycloak and all other live authentication providers and integrations disconnected until the completed development work is transferred to HELP University’s private repository.

All four stages can be built and tested upfront. The Project Owner enables one stage at a time for an approved group of users and services. Move forward when the current stage is complete, OSC can run it as part of normal work, and the next stage has passed its acceptance checks. The stages below rank complexity by the change to both the software and the way people work.

## Stages and activation gates

| Stage | Complexity | Enable for the approved scope | Evidence before progressing |
|---|---|---|---|
| **1. Core case handling** | **1 of 4 · Foundation** | Student portal intake, clear case references and categories, OSC queue, manual assignment within OSC, basic notifications, case history and closure, and coordinator-managed Event tickets. | The Project Owner accepts an observed intake-to-closure journey, including interrupted submission recovery and reply privacy. A representative student and OSC agent complete common tasks without coaching. Daily OSC handover uses the dashboard to review pending cases. |
| **2. Department workflow and SLA** | **2 of 4 · Coordinated operations** | Department assignments and handbacks, separate waiting reasons, response and resolution clocks, secure attachments, due-soon and overdue signals, and internal escalation. | The participating departments complete normal handoffs, reassignment and exception handling without CIC stepping in. Sample SLA results reconcile to the event history. Staff can explain who owns the next action and how the clocks work. |
| **3. Connected services** | **3 of 4 · Cross-system** | HELP Person Registry, HELPInsights named referrals and progress updates, email intake and threading, and the event management trigger and venue integration. Activate each connection individually. | Each connector passes staging checks for scoped access, retries, duplicate prevention and recovery. OSC can reconcile failed or delayed records and follow the agreed fallback. Anonymity and case visibility checks pass before real referrals are accepted. |
| **4. Service improvement and automation** | **4 of 4 · Advanced operations** | Recurring issue analysis, links to problem records, cross-service reporting, corrective-action tracking, and agreed automated workflows. | Source data and KPI calculations reconcile. Supervisors can explain the results and use them in service reviews. Any automation has an agreed owner, exception handling and a tested pause or recovery procedure. |

The numbering describes rollout complexity. Some Stage 1 requirements, particularly reliable submission and record access, still need substantial engineering and evidence before the first pilot.

## Requirement ratings

| Requirement group | First active stage | What becomes available |
|---|---|---|
| Student sign-in, accessibility and approved role access | **1** | Sign in and see your own cases. Validate desktop and mobile, keyboard use, screen-reader behaviour, focus, errors and status announcements for every active workflow. |
| Branding, case references and category labels | **1** | University logo above HELPConnect, prominent stable case numbers, and categories such as Campus Experience, Classroom Facilities and Internet Connectivity. |
| Portal intake and durable receipt | **1** | Submit, receive a durable case number and recover it after an interrupted submission. Route manually to the agreed OSC queue. |
| Student conversation and routine resolution | **1** | See status, the next action and who needs to act. Reply, view the outcome and confirm resolution or request further help as allowed by policy. |
| OSC triage and queue navigation | **1** | Search by reference, filter by stage or category, set urgency with a colour and text label, assign within OSC and return to the same filtered queue. |
| Dashboard and personal notifications | **1** | Count open, new, in-review and waiting cases and drill down to the matching queue. Show basic acknowledgements, assignments and replies in the signed-in user’s bell. Add SLA counters and department-specific waiting breakdowns in Stage 2. |
| Audit trail, access, visibility and retention | **1** | Capture case reference, actor, timestamp and timezone, action, relevant before-and-after values, reason where required, channel and correlation ID. Protect the audit trail, apply retention and redaction, and support scoped auditor access and evidence export. Extend the same controls to every later capability. |
| Service catalogue and operating procedures | **1** | Agree pilot services, categories, queues, accountable teams and intake options. Publish controlled procedures, acknowledgement templates and agent guidance. |
| Basic reporting, complaints and feedback handling | **1** | Reconcile stage counters to individual cases. Review backlog, case age and outcomes. Use the approved manual route for complaints and feedback that need separate handling. |
| Department and supplier coordination | **2** | Assign, transfer, return or reassign work, with clear ownership and history. Distinguish waiting for a student, department or third party. Start with manual handoffs to suppliers where in scope and verify existing supplier responsibilities. |
| Attachments | **2** | Accept supporting evidence once access, storage, retention, quarantine and notification visibility are verified. Enable as a separate capability. |
| SLA clocks and escalation | **2** | Track first response and resolution separately. Apply approved business hours, timezone, acknowledgement rules, waiting pauses and reopen rules. Show urgency and SLA as separate colour-coded indicators with text. Use due-soon and overdue notifications and reconciled reports. |
| Supervisor and auditor reporting | **2** | Reconcile SLA totals and denominators, ageing and scoped exports to history. Reconstruct a sampled case with only the case information needed for the review. |
| HELP Person Registry | **3** | Resolve a stable HELP Person ID and verify access and identity reconciliation. An approved standalone pilot can use its existing identity authority. Enable the Registry from day one of the connected student journey, before enabling named referrals that depend on it. |
| HELPInsights referrals and case updates | **3** | Accept authorised named referrals, return durable case references and publish scoped progress or outcomes. Keep anonymous survey responses outside student-linked cases. Verify retry and reconciliation across both systems. |
| Email intake and portal reconciliation | **3** | Open or update cases from approved mailboxes, thread replies correctly and reconcile email with portal intake. Agree which channel and system own each open case before switching. |
| Manual Event tickets and delivery checklist | **1** | Open an Event ticket in HELPConnect with the full checklist from planning through venue confirmation, setup, catering and standby when applicable, event-day delivery, teardown and sign-off. Department queues and handbacks become available in Stage 2. |
| Event management trigger and venue integration | **3** | Use the same Event checklist when a new event arrives from the event system. Link existing manual tickets when identified. Verify conflicts, retries, rescheduling and cancellation before enabling the connector. |
| Trend analysis, problem linkage and improvement | **4** | Group recurring issues, link them to problem records, report service trends, track corrective actions and verify follow-through in management reviews. |
| Advanced automation | **4** | Enable approved rule-based routing, escalation or closure individually once the equivalent manual workflow is understood and the consequences of a mistaken action can be managed. |

Availability monitoring, recovery and continuity, security controls, capacity checks, and change and release oversight apply to the first active service and each expansion. University-level policy, supplier agreements, management review and service improvement ownership need an accountable university role and operational evidence. Use the existing ISO crosswalk to record that evidence for each stage.

## Activation and recovery

1. **Build and verify every stage.** Keep Stages 2–4 off by default for pilot users. Test each stage in the intended combination as well as the earlier stages with later features off. Use synthetic records or an approved staging environment for work that has yet to be activated. For later SLAs, a trial calculation can run without generating operational breach alerts or official reports.
2. **Record readiness separately from activation.** For each capability, record its stage, build and test evidence, prerequisites, current scope, and which configuration switch controls it. Review an actual shift handover and common exceptions before asking the Project Owner to activate the next stage. The Project Owner and OSC agree the observation period and evidence needed for their pilot scope.
3. **Give the Project Owner scoped controls.** Show what will switch on, the affected services and user groups, and prerequisites. Enforce dependencies on the server. Record the approver, scope, time, reason and configuration version in the audit trail. Allow only authorised roles to change settings. A disabled feature must block new actions through the UI, APIs, notifications and background processing for the affected scope.
4. **Provide a safe pause for every capability.** Stop initiating new work for the disabled capability. Preserve case numbers, history, permissions and previously accepted work. Define whether OSC finishes, hands back or queues open tasks and pending deliveries. Reconcile those items before resuming. Keep SLA history under the rule version used at the time, with any transition recorded.
5. **Recheck the effects after activation.** Confirm that the first live records, queue counts, notifications and integrations match the agreed behaviour. If staff cannot handle the new flow or the evidence no longer reconciles, use the documented pause and confirm that the earlier workflow still works for the affected users.

## How to use this in the HELPConnect review

Add **Complexity stage**, **Required before activation**, **Built and verified**, **Enabled scope**, **Gate evidence**, and **Pause or fallback** to the feature inventory. Keep the existing ISO and app-support fields. A feature can be built, verified and deliberately disabled. A stage is ready to enable when its dependencies and acceptance evidence are complete. It becomes operational after the Project Owner enables it for the agreed scope.
