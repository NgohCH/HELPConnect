# Run the local synthetic pilot

From the integrated worktree with Python, Docker Desktop and the cached postgres:16 image, run:

    python -B scripts/run_local_pilot.py

Open the printed loopback /pilot address. Select Student support or OSC agent and choose the matching test identity. Department lead opens the second listener on the same database. Choose IT to see a new Moodle case. OSC manager, Executive insights and Service administrator open their respective locally authenticated workspaces.

The launcher creates a temporary isolated database, applies numbered migrations, and publishes one synthetic Moodle service through the administration API. Student support ? access to an online service ? Moodle creates a case routed to IT. Use its reference in the agent queue and its task in the department board. The existing fixture accounts are synthetic. Stop with Ctrl+C to remove this launch’s container. Each launch starts fresh.

For a disposable check that uses free loopback ports, exercises the destinations and matches the student receipt to a department task, run:

    python -B scripts/run_local_pilot.py --verify

The ordinary intake listener keeps historical workflow replay disabled. The department listener authorises only cases enrolled in the new workspace.

### Named engineer handover

Start the local pilot with **python -B scripts/run_local_pilot.py --engineer-demo**. In the Department workspace, open **My IT assignments**. The demo prepares existing synthetic IT assignments so the **IT coordinator** can choose an incoming engineer and select **Hand over**. The two test engineer identities can then open My work. Use **Read case history** on the transferred reference. The outgoing engineer sees **Watching** and **Internal assistance**. A current assignee sees **Reply to student** when that assignment permits requester contact. After loading history, the current task assignee can start, wait, resume, complete, reject or escalate the IT task through the existing workflow. A task-only handover retains OSC case ownership. An existing whole-case assignment retains IT ownership.

Migration 055 adds the named transfer ledger, coordinator and history routes. The pilot enables them with the named IT demo. Set HELP_SYNTHETIC_ENGINEER_HANDOVER=0 and restart to pause new coordinator transfers. Existing participants keep authorised history and existing assignees can finish named work. Retain the migration on a populated database to preserve history and task authority. The rollback script removes the unused schema on an empty handover fixture. This procedure uses loopback listeners and synthetic identities.

### Recover a dependent check

A named task completion that starts a dependent check commits the case version, action, audit, outbox event and one pending check together. The receipt is available after commit. The check carries the original correlation and workflow version. It remains available to the worker across reload, process interruption and named reassignment.

On the development host, start the named engineer pilot and copy the full disposable container ID that it prints. Set APP_ENV=development and HELP_SYNTHETIC_ENGINEER_HANDOVER=1 (or 0 while new transfers are paused). Run python -B -m app.named_it_worker --container <full-container-ID>. The worker processes one pending synthetic check and reports completed or idle. Invoke it again after an interruption or to process the next check. The worker rejects a missing or partial container ID and uses the local Docker engine. Only the worker's database role can consume obligations. Cases outside their recorded requester and classification scope are ineligible. A completed check records its original correlation and can be consumed only once.

To create pending work in the pilot, publish a synthetic Moodle policy with IT as an initial task and Registry requiring IT with connector mode check. Open a new Moodle case under that version. The named engineer HTTP regression shows the case-owner fixture steps that establish the initial named assignment. Transfer that task as the IT coordinator, then complete it as the current engineer with fixture-a. Run the worker against that pilot. The ordinary Registry duty can start an eligible ordinary task. Restricted cases remain in the authorised restricted OSC scope, where the named engineer can read the dependent task state. Completion of the check does not grant a general Registry duty access to a restricted case.
