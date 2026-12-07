# Local student intake and OSC summary

T-006 implements SC-17 and SC-18, plus the local browser journey from
topic and description through a committed case reference, its status and
next action. The Access topic asks which service is affected. General
support and confidential grievances have no follow-up question. The server
validates the catalogue options, and the selected answers participate in
idempotent acceptance. The OSC summary uses the reported issue and recognised
answers. The summary clips long descriptions to 240 characters and offers
the full description on demand in the agent view.

The synthetic browser keeps outstanding opaque attempt keys in the tab's
session storage. Session storage is required before sending a new
request. If the handle cannot be saved, submission pauses and the draft
stays available. On loading the page, the browser moves any earlier fixture
handles into fixed slots for the two synthetic students. If older and newer
browser versions left distinct handles, the existing fixed-slot handle is
checked first. Resolving it promotes the next handle to that same slot when
writes are available. If a storage write fails, the browser can still
recover readable handles in their existing slots. Each student sees only
their own pending attempts.
**Check earlier request** uses the signed-in requester and the current key
to recover a committed receipt, including after an edit, topic change or
reload. It works independently of the recent case list. A lookup miss keeps
the attempt pending. **Continue with a new request** checks again under the
same database lock used by submission. It shows the receipt if acceptance
committed, or durably retires the key. Resolve any remaining earlier
attempts before sending a new request.
The server rejects a late submit with a retired key. The acceptance ledger
still authorises the selected route and rejects changed content on replay.
When an older key was accepted on both routes, each route returns its own
matching receipt without repeating acceptance. Receipt lookup and resolution
audit confidential references before disclosure.
If a committed reference is returned while detail is unavailable, the browser
shows the reference and indicates that the current status is unavailable.

## Run the synthetic journey

Use the disposable `helpconnect-t004-pg` fixture and synthetic routes
described in [Local case API](LOCAL_CASE_API.md). Apply migrations 001, 002,
003, 011, 012 and 013. Migrations 011 through 013 also apply to a fixture
that already has 004 through 010 installed. For a populated fixture
already on 012, stop the API and apply 013. It preserves the existing
cases, audit records, queue views and retired attempt keys.
Start the loopback server with `APP_ENV=development`,
`HELP_SYNTHETIC_CASE_API=1` and `HELP_SYNTHETIC_INTAKE=1` and run
`python -B -m app.case_api`. Open `http://127.0.0.1:8081/intake`.

Choose a synthetic student, describe a fixture issue and pick a topic.
Submit and read the case reference, status and next action. Request human
assistance from the case. Open an older case by its reference when it falls
outside the first 50 results. Sign out, choose the synthetic OSC agent and
open the priority case from the queue. Use **More cases** to page through
the agent queue. The server fixes the view's case references and order at
opening, checks current scope on every page, and supplies the continuation.
**Refresh queue** opens a new view using current priority. Both Back
controls clear the previous rows and check access before showing a fresh
view. Views expire after
30 minutes and are pruned when a new view opens. Use the separate synthetic restricted
OSC agent for confidential grievances. Its queue and detail reads are
audited. Restricted cases and reviews do not appear in the ordinary OSC
queue or summary. Fixture activation refuses
`--local-workflow` so the T-005 replay paths stay disabled during this
journey. The existing synthetic case API remains separately available.

The fixture operator can seed notices with a title, message, start and end
timestamp, optional verified requester reference, and action category.
`NULL` requester scope addresses all verified fixture requesters. The
database uses its own clock to enforce an inclusive start and exclusive
end. Expired notices automatically appear in the private
`case_ledger.intake_notice_archive` view with the expiry as the archival
time. The source notice row is retained. The browser receives only active
notices in the requester's scope and a catalogue topic for the action.

## Verify and roll back

Run `python -B scripts/run_required_tests.py integration_tests` against a
disposable fixture. The T-006 HTTP tests use fresh clones. They cover
scoped status and summary, priority request retries and concurrency,
transaction failure, lost and late acknowledgements, restricted cases and
auditing across pages, changing priority, notices and rollback.

Stop the loopback process and clear `HELP_SYNTHETIC_INTAKE`. Restarting
without it restores the original API surface. Apply the 013 rollback first
on a stopped disposable fixture to restore the previous receipt functions.
Keep the intake feature disabled with that policy. The 012 rollback
discards queue views and refuses if retired keys must be preserved. The
011 rollback may then be applied on a fixture with empty notice and
priority review tables.
Retain a matching fixture archive if needed for review, or remove the
disposable fixture. Original case submissions, including accepted answers,
remain readable by the original case API after the feature is disabled.

For a browser rollback, keep intake disabled while the earlier browser code
is served. Its single-handle reader cannot check every retained handle.
Keep the same tab and its session storage. To resume recovery, restore this
browser revision and its matching receipt policy, then re-enable intake
and reload that tab. Clear each earlier attempt before submitting again.


## Recovery of earlier acceptances

Migrations 017 and 021 require the matching acceptance audit and outbox
event before receipt lookup or retirement can return a case reference.
An incomplete historical receipt returns HTTP 503 and keeps the recovery
handle live. The operator must investigate the synthetic ledger before
retrying recovery. See the combined receipt checks in
[local connector fixtures](LOCAL_CONNECTOR_FIXTURES.md) for rollback.

During startup the page announces loading. The account selector enters the keyboard focus order after its sign-in handler is ready (SC-17).
