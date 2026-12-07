# HELPConnect campus coordination build and PR plan

**Public development scope.** Use synthetic identities, fixtures and connector doubles with the local Docker PostgreSQL database. Keep live Entra, Google, Keycloak and all other live authentication providers and integrations disconnected until the completed development work is transferred to HELP University’s private repository.

HELPConnect becomes the campus-wide point for intake, triage and coordination. Students, lecturers and staff can report an incident or raise a service request. Authorised staff and lecturers can propose planned campus work. A single case reference follows the outcome, with separately owned department tasks where teams contribute to the work.

This extends the four-stage rollout. Build the entire scope and leave later capabilities off until the Project Owner enables them for approved departments and users. The labels below are work package IDs. The GitHub PR number for each package will come from the repository when its branch is opened for review.

## What people will do

| Case type | Example | How HELPConnect handles it |
|---|---|---|
| Service request | Staff ask for access to a shared system. A student asks for a transcript. | Resolve the requester through the local synthetic identity provider during development, capture the category, confirm the case reference, route to the responsible team and publish the next action and outcome. |
| Incident | A lecturer reports that a teaching display stopped mid-class. Staff report a building access problem. | Capture the affected service or place, impact and urgency. Start the applicable response and resolution clocks, route to the responsible department, and notify affected people according to the approved process. |
| Planned campus work | Campus Operations requests a classroom renovation. | Name one accountable coordinator. Record location, intended work window, impact and required approvals. Assign dated tasks to Facilities, Timetabling, Security, Procurement or other relevant teams and follow dependencies and blockers through completion and handover. |

For example, Facilities confirms scope, Timetabling clears the room schedule, Procurement confirms contractor readiness and Security arranges access. The coordinator sees all task states under the renovation reference. Each department sees its own work and the case context it needs. The requester sees a plain-language progress update. Existing university budget, procurement and approval authorities determine whether work can start. HELPConnect records their decisions and references.

## Event coordination

### Start with an Event ticket in HELPConnect

An authorised team member opens **New Case → Event**. HELPConnect creates one case number and loads the full event checklist. Capture the event name, organiser, coordinator, date, times, setup and teardown windows, proposed venue, estimated attendance and required services. The coordinator manages the entire checklist from Stage 1, including naming the person responsible for each task. In Stage 2, participating departments can receive, update and hand back tasks through their queues.

| Checklist section | What the team needs to confirm |
|---|---|
| **Planning and approvals** | Confirm the event brief, organiser, coordinator, schedule, attendance, approvals and purchasing references where applicable. |
| **Venue** | Confirm availability for setup, the event and teardown with the venue team or reservation system. Check capacity, accessibility and layout. Record the booking reference or the venue team's confirmation. Flag a clash or unconfirmed venue as a blocker. |
| **Setup and rehearsal** | Assign leads and dates for the room layout, furniture, signage, AV, connectivity and equipment checks. Include access arrangements and the final setup check. |
| **People and standby** | Confirm the event lead, contacts, coverage hours and escalation route. When catering is included, assign a standby team and record acknowledgement. Flag any unfilled coverage for the coordinator. |
| **Catering** | When requested, confirm headcount, service times, supplier and delivery access. Limit access to sensitive dietary details to people who need them. |
| **Attendee arrangements** | Confirm registration or invitations, arrival instructions and any accessibility arrangements, as applicable. |
| **Event-day delivery** | Run the readiness check, brief the team, confirm contacts, and log issues and decisions as the event proceeds. |
| **Teardown and close-out** | Clear and hand back the venue, return equipment, complete supplier handovers where applicable, and record follow-up and sign-off. |

Show every checklist section on creation. Give each applicable item an owner, deadline, status and confirmation where needed. Mark optional items **Not applicable** with a reason. Require venue confirmation and completion or acknowledgement of mandatory pre-event items before marking the event **Ready**. Close the ticket after mandatory teardown and close-out tasks are complete. When the event moves, reopen affected checks on the same ticket. On cancellation, preserve the case history and route any outstanding bookings or supplier commitments to their owners.

### Add the event-system trigger later

When the Stage 3 connector is enabled, new events from the approved event system use the same Event ticket and checklist. Apply normal approvals before committing venue reservations or instructing suppliers. The event system owns its event details, the designated venue owner confirms bookings, and HELPConnect tracks tasks and readiness.

Use the source system and event ID to guard against repeated delivery. Allow an authorised coordinator to link an existing manual ticket by case number before a new ticket is created. Keep rescheduling and cancellation on the same ticket, alert affected owners and surface any sync or venue-check failure for reconciliation.

## Pull request sequence

| Work package | Proposed branch | Stage | Scope and dependency | Acceptance evidence |
|---|---|---:|---|---|
| **HC-CAMPUS-01** | `feat/campus-requesters` | 1 | Generalise requester identity from student to student, lecturer and staff. Exercise identity and membership rules with synthetic personas. Connect institutional sign-in after transfer. Add service request and incident types, categories, location and impact. Preserve existing case references, receipts and requester access during migration. | A student, lecturer and staff member each raise and follow a case. Users in one group have access only to their own or otherwise authorised records. Existing student cases keep their references and history. |
| **HC-CAMPUS-02** | `feat/campus-department-routing` | 2 | Add department directory, configurable category-to-team routing, named owner, handoffs, reassignment and return to OSC. Depends on 01. | An IT or Facilities incident moves between approved teams under one reference. The receiving team sees the appropriate record and the former assignee loses access when required. History records who changed ownership and when. |
| **HC-CAMPUS-03** | `feat/campus-planned-work` | 2 | Add the planned-work case type and same-reference coordination. Include approval state, work window, location, coordinator, tasks, dates, dependencies, blockers and sign-off. Reuse existing task and audit models where they support the required behaviour. Depends on 02. | Run a renovation through Facilities, Timetabling, Procurement and Security. A prerequisite or required approval blocks the affected transition. Each team updates its assigned work, and the coordinator closes the case after mandatory tasks and sign-off. |
| **HC-CAMPUS-04** | `feat/campus-queues-and-sla` | 1–2 | Extend dashboards, search and bell for all requester types. Enable basic counters and notifications in Stage 1. Turn on Stage 2 team queues, escalation and response/resolution SLA indicators for applicable cases. Show target dates and milestones for planned work. Depends on 01 for core and 02–03 for department and planned-work views. | Queue counters match their drill-down results, including department and waiting stages. Incident clocks reconcile to history. Planned work shows its target date. Alerts reach only authorised recipients. |
| **HC-CAMPUS-05** | `feat/campus-service-integrations` | 3 | Connect Person Registry, then scoped HELPInsights named referrals and case outcomes, and approved email intake. Prefer existing contracts, connect each surface separately and preserve the anonymous survey boundary. Depends on 01–04 and staging provider contracts. | Reconcile stable identity, one durable case per referral, scoped outcomes, email threading and retry recovery with synthetic cross-service fixtures before activation. |
| **HC-CAMPUS-06** | `feat/campus-service-improvement` | 4 | Add approved cross-department trends, recurring issues, corrective actions and automation with owner-controlled pause. Depends on verified operational data and 01–05 within the chosen scope. | Reconcile reports to the case history. Demonstrate automation on approved scenarios, including a manual fallback and a pause with in-flight records accounted for. |
| **HC-CAMPUS-07A** | `feat/campus-event-checklist` | 1–2 | Add authorised manual Event intake and the full checklist. Reuse 01 and existing case controls in Stage 1. Use 02–04 for department queue assignments and handbacks in Stage 2. | An event team member creates a ticket and runs venue confirmation, setup, event delivery and close-out without an event system. Mandatory tasks control readiness and closure. Catering requires a standby assignment. |
| **HC-CAMPUS-07B** | `feat/campus-event-integration` | 3 | Connect the event trigger and venue availability checks to the 07A workflow. Verify provider contracts and support linking an existing manual ticket. | A new event creates one ticket using the same checklist or links to the supplied case. Retries reuse the case reference. Rescheduling and cancellation update the same ticket and notify affected teams. |

The Project Owner’s activation controls apply to every package. Use a narrow pilot by department and capability. Record each change of scope, approver, reason, configuration version and date. Enforce access and activation settings through the server, APIs, notifications and workers. Preserve open work and case history when a capability is paused.

## Integration and evidence

- Inspect the integrated schema, API routes, acceptance tickets and outstanding changes before choosing a branch or migration. Existing case and task functionality may already cover part of a package. Keep its tested paths and implement the gaps.
- Preserve one durable reference per case. Track requester, coordinating owner, assigned department, task owner, dates, updates and decisions in the audit trail. Capture notification targets and keep private notes and task details out of requester views and cross-app responses.
- Have OSC and the affected departments witness their workflows on the approved build. Verify role boundaries after handoff, counters, notifications, pause behaviour, migration of existing cases and recovery using synthetic data.
- The clickable preview demonstrates account switching, case-type intake and filtering, multi-department task coordination, progress updates and examples of incident versus planned deadlines. It uses sample data and browser state. Approval rules, durable storage, Entra, actual SLAs and cross-system delivery require the integrated checkout and its normal tests.
- Use the approved, reviewed Windows baseline or a source snapshot with its commit SHA when the integrated code is imported. Link actual GitHub PR numbers to their work packages as they are opened.
