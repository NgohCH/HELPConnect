# Local synthetic notifications

T-008 covers the notification part of SC-02, SC-10 and SC-19. The
implementation uses the ordinary case intake and a separate one-shot
worker. For COMM-01, migration 046 renders the configured reference and next step
in the student conversation when the acceptance audit is inserted. The existing
acceptance event is the sole notification obligation. Delivery can complete later.
Historical conversations retain the messages actually recorded. The case, its
receipt, audit and original outbox event commit together.

In the loopback pilot, sign in at `/service-admin` as the synthetic service
administrator, then choose **Load current receipt template**. Include both
`{reference}` and `{next_step}` before saving. Migration 049 records each edit
and its version. An older open editor must reload after a version conflict.
Previously rendered receipts retain their original wording. The existing
`HELP_SYNTHETIC_SERVICE_ADMIN` setting controls the editor. Rollback 049
refuses to discard recorded template revisions.

## Eligibility and privacy

The local worker handles committed HELP Connect `case.accepted` v1.0
events with an empty payload and a corroborating acceptance audit.
The case supplies its synthetic requester. Its immutable acceptance
audit must independently confirm the same requester. Records with changed
recipient data and pre-002 audit records that lack a requester stay
undelivered. The acceptance actor alone cannot establish the recipient.
Foreign source, unmatched audit, unexpected schema or payload, and
non-fixture recipients are ineligible. The provider double has no network transport. It stores one
private, content-free receipt per case and event. Worker output contains
event ID, state and attempt number. It has no student text or recipient.

The job's unique case reference prevents duplicate notifications even if
two copies of the acceptance event have different event IDs. A locked
outbox row serialises worker and recovery operations for an event. The
provider receipt, attempt history, job update and any escalation record
commit together in the local synthetic transaction. A lost provider
acknowledgement leaves the durable receipt and a retryable job. The next
attempt uses the same event ID and preserves the original receipt. A
future external provider would need its own durable idempotency contract.

## Run the local fixture

Follow [the disposable case API setup](LOCAL_CASE_API.md) through
migration 003, then apply [migration 015](../db/migrations/015_synthetic_notifications.sql).
Migration 015 can also be applied on the T-005 baseline. Keep the normal
case API's `--local-workflow` option unset. The worker never calls T-005
replay or the workflow API. Use the fixed disposable `helpconnect_t004`
database and its network-isolated PostgreSQL container.

Set `APP_ENV=development` and `HELP_SYNTHETIC_NOTIFICATIONS=1`.
Run `python -B -m app.notification_worker deliver` to handle one due
event. Add `--event-id EVENT_UUID` for a specific event.
`--outcome unavailable` and `--outcome lost_ack` inject synthetic
failures. The default outcome is success. An idle response means there
is no available eligible work. This command performs one pass, so a
fixture operator runs it again when a retry is due.

The local policy tries up to three automatic attempts with delays of one
and two seconds. Exhaustion puts the event in the Dead-letter queue and
writes one durable operator escalation. A trusted fixture operator can
set `HELP_SYNTHETIC_NOTIFICATION_RECOVERY=1` to run the following:

- `python -B -m app.notification_worker dead-letters` lists up to 50
  active entries that still satisfy the same recipient eligibility rule as
  delivery and recovery. The list filters for eligibility before ordering
  by event ID and applying the limit. Use `--after` with the last event ID
  to continue, even if that entry later loses eligibility. Private delivery
  and audit history is retained when an entry disappears from the list.
- `python -B -m app.notification_worker recover --event-id EVENT_UUID --command-id COMMAND_UUID --reason provider_restored`
  schedules one final attempt. `confirm_receipt` is the other supported
  reason. Save and reuse the command UUID if its acknowledgement is lost.
  An eligible event with a matching recovery command returns its original
  acknowledgement. Recovery checks event eligibility on every call before
  reading the stored result. An ineligible event returns a generic 404
  without requeueing or exposing the previous result. A changed reason
  conflicts. A different command cannot extend the budget.
- Run the delivery command to process the fourth attempt. Success clears
  the active queue entry. Failure returns it to the queue without another
  escalation. The original attempt, recovery and escalation records
  remain append-only.

The operator CLI is a local fixture command under trusted Docker access.
Its fixed synthetic actor is `synthetic-notification-admin`. Separate
database roles grant only their worker or operator functions. The case
API role has access to neither, and neither role reads private tables.

## Failure handling and rollback

The provider double yields an immediate synthetic outcome. Local database
commands have an eight-second timeout. On operation failure, the CLI
returns a redacted error and the fixture operator checks the disposable
database. If the result of a committed command was lost, retry the same
event or command identity. The delivery history and Dead-letter queue
are the local health signals. Escalations are stored for the fixture
operator to review. There is no automatic alert transport.

Stop the worker and clear both notification flags to disable delivery and
recovery. Existing ordinary intake remains available. On an empty
notification schema, apply the
[reverse migration](../db/rollback/015_synthetic_notifications.sql).
It refuses to discard populated notification history. Keep a populated
archive with its matching code and schema. The tests restore a populated
dump containing a lost acknowledgement and verify the next attempt uses
the same receipt.

Run the focused integration suite with
`python -B -m unittest -v test_t008_notifications` and
`PYTHONPATH=integration_tests;.` on Windows. Set
`HELP_LEDGER_FIXTURE=helpconnect_t004` and use the same isolated template
as the full suite. Keep one integration runner per template.

## COMM-01 / OPS-01 service notifications

Migration 030 extends the local worker to separately deduplicate each supported update and each service alert step. It keeps the original one-receipt rule for case acceptance. Conversation delivery requires an eligible staff-authored public message with corroborating case audit. Recipient or classification changes are checked again when the worker reads a pending event. Internal notes never enter this delivery path.

With the existing synthetic operator opt-ins, run python -m app.notification_worker alert schedule ALERT_UUID --case-id CASE_UUID --warn-at WARN_INSTANT --escalate-at ESCALATION_INSTANT. The observe, acknowledge and resolve actions take ALERT_UUID and --at INSTANT. Use offset-aware synthetic timestamps. The ordinary deliver command processes the resulting eligible events through the same bounded retry and recovery machinery. Stop the worker before restoring a pre-030 fixture snapshot.
