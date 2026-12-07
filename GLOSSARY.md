# Shared domain language (provisional; proposed contracts)
- **Person ID**: stable reference obtained through authorised Person Registry integration; never an authentication credential.
- **Requester**: person seeking help; may be authenticated or an authorised verified guest.
- **Actor**: the verified person performing an action. An actor may act for a different requester only within a recorded delegation.
- **Intake delegation**: a time-limited, revocable grant for a staff actor to submit a case for one requester on one explicitly assigned intake route. It grants intake only. A legacy grant awaiting route assignment is inactive.
- **Intake route**: the server-authorised path for case acceptance, identified by its source system, reference and data classification. The route forms part of the scope of delegation and intake retries.
- **Intake attempt**: one browser submission identified by an opaque requester-scoped key. It remains pending until the student recovers its committed case reference or the service retires the key and prevents late acceptance.
- **Withdrawal delegation**: a time-limited, revocable grant for a staff actor to withdraw one specified case. It grants withdrawal only.
- **Case**: one requester-visible issue with a stable ID and one accountable OSC service owner.
- **Case owner** is the single authorised OSC officer or queue accountable from acceptance, including during department refusal, waiting and reopening.
- **Department task** (work item) is an internal assignment contributing to a case. It has its own state, owner and OLA.
- **Task owner** is the department team or officer responsible for a department task.
- **Completion fact** is a current, verified record that a named prerequisite task on the same case completed. Missing or rejected evidence blocks dependent work. Conflicting evidence invalidates the affected task and the work that depends on it.
- **Remedy cycle** starts at case acceptance or an authorised reopening. It has its own task outcomes and remedy verification, while previous outcomes and evidence stay in the case history.
- **Historical action review** is a scoped OSC review of recorded work whose original authorisation depends on discarded or unverified evidence. Related actions stay together within their remedy cycle.
- **Remedy delegation** is a time-limited, revocable grant for a staff actor to confirm or dispute the remedy for one specified case.
- **Resolution** records that the proposed remedy was delivered in the current remedy cycle. **Pending confirmation** means that delivery is awaiting verification.
- **Resolved closure** records verified resolution. **Unresolved closure** records that an authorised supervisor ended work without a solution and supplied a reason.
- **Withdrawal** records that the requester or a verified delegate asked to end the case. **Reopening** resumes the same case after a failed or disputed resolution or an eligible closure under policy.
- **Sensitive case** is a restricted case whose detail, search results, files, audit and task projections require explicit scope.
- **Service**: catalogue definition for classifying an issue and connecting responsibility/SLAs.
- **Rule**: versioned, deterministic condition and action, approved and tested before publishing.
- **SLA**: outward-facing service commitment; **OLA**: internal department task commitment. Time spent waiting remains visible.
- **Gross case time** is elapsed time while a case is open, including time in waits.
- **Active case time** is gross case time after applying the approved SLA pause policy.
- **Task actionability** begins when a department is assigned work and all its prerequisites allow it to act. Later blocking does not erase the original assignment.
- **Incident**: disruption to a service; **Major incident**: significant multi-user disruption under controlled escalation.
- **Problem**: investigated underlying cause linking multiple incidents/cases.
- **Improvement action**: separately owned preventive/corrective action, not a case closure.
- **Survey referral**: policy-authorised summary of feedback requiring action, not raw confidential survey data.
- **Service notice**: audience-scoped published information with valid dates and owner; source systems own event/activity records.
- **Parallel authority**: exactly one platform may originate changes/notifications for a specific case at a given point in migration.
- **Notification receipt**: the delivery provider's durable acknowledgement of a notification identity.
- **Dead-letter queue**: notifications that reached their attempt limit and await operator triage.
- **Notification recovery**: an authorised, audited attempt to resolve one dead-lettered notification without changing its identity.
- **Experience at risk**: rule-detected repeat contact, stalled progress, failed resolution or explicit human-assistance request; not solely AI sentiment.
- **Readiness**: dependency-aware capability check, not HTTP liveness. Bootstrap server is NOT ready for business operations.

Open decisions requiring named owner approval: actual department OLA calendar; service category taxonomy; confidentiality/legal retention; provider consent scope; cost/hosting; executive power of OSC to escalate; pilot mapping to legacy references.
- **Priority human assistance review**: a requester's durable request for OSC attention on an existing case. It uses the case's scope and existing information, and leaves its recorded status and accountable owner in place.
- **OSC queue view**: a short-lived set of case references in the priority order at opening. Each page shows current status and priority for cases still in the agent's scope.
- **Survey follow-up permission**: a current authorisation linking one feedback record to a Person ID for service-support follow-up.
- **Survey referral receipt**: the durable link between an accepted Survey event and its resulting Case.


A **child case** has its own reference, OSC owner, lifecycle, audit and acceptance event. Its parent link records coordination across separate cases. In the scoped family report, a **parent incident** is a visible root with at least one visible child. A single case with no visible link counts towards cases only. A department task has its own OLA within a case.


- **Seasonal demand rate**: cases accepted for a service in a defined academic window per 100 people in the eligible service population. Repeat cases contribute to demand; disclosure checks count different requesters.


- **Retention record**: a separately governed item linked to a case, with a disposal date and legal-hold status.
- **Legal hold**: a direction to preserve a record even after its disposal date.

- **Closed child**: A linked child case whose outcome is closed-resolved or closed-unresolved. Each child needs one of these outcomes before its parent can resolve or close.

- **Agent assignment**: a dated allocation of an individual OSC agent to work on a case within its accountable OSC queue. A later handoff or unassignment preserves the earlier allocation.

- **Department duty assignment**: the staff duty responsible for an existing department task. A within-department handoff transfers the duty to relief staff and a return restores the primary duty. Both retain the department, OSC case owner and task deadline.
- **Takeover**: a handoff initiated by the eligible teammate accepting ongoing work. It records the previous and current assignee and the reason while preserving the reference, progress and clocks.

- **As-of backlog**: permitted cases accepted before a stated cutoff whose last case status at that cutoff was nonterminal. Reopened cases can return to the backlog.
- **First response**: the first student-visible OSC reply, information request or proposed resolution after case acceptance.
- **First-response objective**: the permitted elapsed time from acceptance to first response, according to the service policy effective at acceptance.

- **Comparable academic week**: the same seven-day offset from a named service period in adjacent academic years, each with a supplied population and complete local coverage.

A **confirmed shared-incident member** is a child case explicitly identified as affected by the same incident as its parent. Its own requester, reference, owner and history remain intact. A **parent-driven closure** records that the shared fix closed the member's issue. A requester can report that the fix failed for their own case and reopen it independently. Ordinary family links continue to record coordination.

- **Named engineer handover** transfers an existing whole-case or department-task assignment to an eligible named engineer. It retains the case reference, responsible team, work status and deadlines. The handover grants the named participants access to the full case history, including on a confidential case.
- **Engineer watcher** is the former named assignee recorded by the handover. Within that handover scope they can follow the history and add internal assistance. The active assignee holds assignment-dependent actions. A watcher who takes the assignment again regains those actions.
