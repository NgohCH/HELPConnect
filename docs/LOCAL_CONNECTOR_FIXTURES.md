# Local synthetic connector fixtures

T-007 covers SC-13 and SC-14. The fixture runs on loopback and uses only
synthetic identities, signatures and data.

## Start with a disposable ledger

Follow the [local case API fixture](LOCAL_CASE_API.md) through migration
003, then apply [migration 014](../db/migrations/014_synthetic_survey_referrals.sql).
Migration 014 installs private tables and the scoped command. It creates
no route or consent records.

Seed an enabled synthetic route and an independent, currently valid
follow-up permission as the disposable fixture operator:

~~~sql
INSERT INTO case_ledger.intake_routes
    (source_system, route_ref, data_classification, osc_owner_ref, policy_version, enabled)
VALUES ('survey-platform', 'synthetic-survey-referral', 'internal',
        'synthetic-osc-queue', 'synthetic-survey-v1', true);
INSERT INTO case_ledger.survey_followup_permissions (feedback_ref, person_ref, expires_at)
VALUES ('synthetic-feedback-a', 'synthetic-person-a', clock_timestamp() + interval '1 hour');
~~~

Set `APP_ENV=development`, `HELP_SYNTHETIC_CASE_API=1` and
`HELP_SYNTHETIC_CONNECTORS=1`, then run
`python -B -m app.case_api --port 8081`. The connector routes are off
unless the connector flag is set.

## Versioned contracts

| Local operation | Credential and permitted result |
| --- | --- |
| `POST /api/v1/integrations/survey-platform/events` | `X-Synthetic-Signature` contains the lower-case HMAC-SHA256 hex digest of the exact UTF-8 JSON body using the development-only key `synthetic-survey-signing-key`. A signed anonymous event returns `200 {"status":"received"}`. An eligible referral returns `201` and the case ID. |
| `GET /api/v1/integrations/person-registry/people/{person_ref}` | Use bearer `synthetic-registry-read-a` or `synthetic-registry-read-b` for the corresponding synthetic person. Returns the Person ID and lifecycle only. |
| `GET /api/v1/integrations/ems/context/{person_ref}` | Use bearer `synthetic-ems-read-a` or `synthetic-ems-read-b` for the corresponding synthetic person. Returns the Person ID and enrolment status only. |

[Survey event schema](../contracts/connectors/survey-events.v1.0.schema.json)
[Person Registry schema](../contracts/connectors/person-registry-context.v1.0.schema.json)
[EMS schema](../contracts/connectors/ems-context.v1.0.schema.json)

Use Draft 2020-12 with date-time format assertions enabled. The HTTP parser
rejects impossible calendar dates. The fixture uses UTC years 0001 to 9999,
hours 00 to 23 and minutes and seconds 00 to 59. Leap seconds are outside
this fixture profile. The integration tests exercise the published schema keywords against
accepted and rejected HTTP fixtures without adding a runtime dependency.

A signed anonymous event's optional identity hint is discarded without a
Registry lookup, receipt or case. Survey Platform retains the only record
of that submission. A trusted fixture operator provisions a referral
permission separately from the event. A permitted referral records an
immutable event-to-case receipt alongside the case, its acceptance audit
and outbox. The outbox payload stays empty. Matching retries remain
subject to current permissions. Mutated event content and a second event
ID for the same feedback return conflict.

## Local failure handling

| Concern | Synthetic behaviour |
| --- | --- |
| Timeout | The HTTP connection read limit is five seconds. Registry and EMS are in-memory reads. Survey has an eight-second local PostgreSQL command limit and returns a generic `503` on database failure. |
| Retry and backoff | There is no automatic retry. The fixture operator can restore the database or route and retry the same signed event. Matching authorised retries retain the case reference. |
| Dead-letter queue | The fixture has no connector worker or DLQ. The caller keeps responsibility for any unacknowledged event. |
| Health and alert owner | A failed local request is the fixture health signal. The fixture operator inspects the disposable database. No alert routing or separate readiness service is configured. |
| Data ownership and fallback | Providers own their source data. HELP Connect retains only the authorised referral and Case records. If Survey is unavailable, a test requester can use the ordinary local case API. No provider data is copied to enable that fallback. |

Real provider credentials, operational retry queues and institutional
consent governance are outside this fixture.

## Verify and reverse

Keep exclusive use of the PostgreSQL template during test runs.
Set `HELP_LEDGER_FIXTURE=helpconnect_t004` and run
`python -B scripts/run_required_tests.py integration_tests`.
The tests apply 014 to their own database clones and inject an outbox
failure to exercise atomic rollback and replay. The populated restore test
restores a custom-format dump into a fresh clone and verifies one case,
receipt, audit and outbox entry after a matching retry.

To reverse, clear `HELP_SYNTHETIC_CONNECTORS` and stop the local API.
The [reverse migration](../db/rollback/014_synthetic_survey_referrals.sql)
reverses an empty connector schema and refuses to remove permissions or
receipts. Keep a populated database with its matching revision. The
ordinary case API can serve its existing cases with connectors disabled.


## Combined receipt checks

Apply 017 and then 021 on an integrated synthetic ledger after migrations
011–016. A signed Survey replay requires current follow-up permission,
its event-to-case receipt and the matching case acceptance audit and outbox
event. A missing referral receipt aborts the entire new acceptance. Both
conditions return HTTP 503 without a reference. The original signed event
can be retried after the fixture fault is corrected. The T-008 worker
accepts HELP Connect origin only. A Survey follow-up commits one acceptance
event and produces zero synthetic deliveries.

To withdraw this change, stop the local API and disable both synthetic
intake and synthetic connectors. Restore the matching pre-upgrade fixture
snapshot before reverting application code. Keep the affected routes
disabled until their acceptance checks pass.
