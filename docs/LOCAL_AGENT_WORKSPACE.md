# Local OSC agent workspace

For T-016 (CASE-01, BI-01), start the synthetic intake listener with
HELP_SYNTHETIC_INTAKE=1 and HELP_SYNTHETIC_AGENT_WORKSPACE=1 after applying
the intake migrations, conversation migration 022 and workspace migrations 025, 026, 034, 042, 050 and 051. Open /intake and choose a synthetic OSC agent. The ordinary
and restricted OSC queues follow the existing server-side case scope.
Leave local workflow replay disabled.

Migration 050 adds the Assignment filter for CASE-01. Team queue includes every
case the OSC agent can currently see. My work uses the latest individual
assignment to the signed-in agent. Unassigned shows cases without a current
individual assignee. Each page rechecks ownership, including claims or handoffs
made while another agent is paging. Concurrent claims on the same assignment
version leave one current assignee. Refresh the case after a conflicting claim.

Each case button shows up to 120 characters of the corrected or original
issue, the catalogue service, OSC queue, status, priority and next action.
Search by subject, service or reference and filter by status, service or human-assistance priority. The server applies the filters to the
whole permitted queue before paging. Continue with More cases. The original
ordering is stable until refresh. Continuation rechecks case access and filter
eligibility before returning rows. A restricted page requires a recorded
read audit for each disclosed case. The snapshot stores a per-view query digest. The browser resends the search text on continuation so corrected subjects and current statuses are checked before disclosure.

Unset HELP_SYNTHETIC_AGENT_WORKSPACE and restart the listener to restore
the compact queue. The migration preserves existing queue snapshots.

## Handoff and personal statistics

The OSC queue remains accountable for the case. An agent can open its detail,
select an agent in that queue (or Unassigned), enter internal handoff context,
and optionally give the new assignee a follow-up date and time in Malaysia time.
The queue shows that scheduled time separately from the case's wait state.
During reassignment, leaving the follow-up field blank carries forward the
current scheduled deadline. A new assignment without an existing deadline
has no scheduled follow-up. The HTTP interface also accepts an explicit
null to clear a scheduled follow-up. The server checks current case scope
and the assignment version.
A successful command commits one assignment event, one audit and one outbox
record. Retrying the same command returns its original sequence. The requester
has no assignment endpoint or access to the handoff note.

Open **My statistics**, choose inclusive Malaysia calendar dates and select
**Show my statistics**. The database uses Asia/Kuala_Lumpur midnight through
the midnight following the final date. All measures use the agent's current
permitted case list. Cases that have moved outside that scope contribute zero.
An empty period displays three zeros.

| Measure | Source and counting rule |
| --- | --- |
| Assignments received | Count incoming assignment events for the signed-in agent within the period. A later transfer or unassignment preserves the earlier event. An untouched case contributes zero. |
| First responses | Find the first student-visible OSC reply, information request or proposed resolution over each permitted case's lifetime. Count it for its author if its timestamp falls in the period. Student replies and internal notes contribute zero. |
| Resolutions recorded | Count audited transitions from a different recorded status into RESOLVED by the signed-in agent during the period. A later reopening preserves the initial outcome. A subsequent genuine resolution counts at its own time. Proposals and confirmations in the conversation alone do not create a lifecycle transition. |

Use the Test OSC colleague account to check a transferred case. For rollback,
disable the workspace flag and restart the local listener. Preserve populated
assignment history and restore a verified matching fixture snapshot before a
schema downgrade. Rollback 051 refuses to remove retry provenance after an
assignment has inherited a deadline.
