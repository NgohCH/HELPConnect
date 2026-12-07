# Integration contracts and data boundaries

## Versioned endpoints to implement (not live)
- `POST /api/v1/cases` authenticated + idempotency-key; fields: text, optional service_hint, source_context opaque verified reference, attachment handles; returns durable case id/status.
- `GET /api/v1/cases/{id}` requester/authorised agent only; projection filtered by role.
- `POST /api/v1/cases/{id}/messages` separate external vs internal channels and permissions.
- `POST /api/v1/cases/{id}/tasks` OSC or authorised workflow only; department task contract, dependencies and deadline.
- `GET /api/v1/me/cases`, `GET /api/v1/notices` audience filtered.
- `POST /api/v1/integrations/{source}/events` verified service auth, versioned payload and event ID for replay protection.
- `GET /api/v1/admin/health` scoped live metrics and connector state.
- `GET /api/v1/insights` only aggregated role-approved data with period and provenance.

## Service contracts

### Case and department task service commands

The following internal service contracts govern the versioned endpoints above and future mutation endpoints. They are proposed for T-003 through T-005. The HTTP scaffold has no business API.

| Command | Server inputs and preconditions | Result |
| --- | --- | --- |
| Accept case | Verified requester, scoped delegation where applicable, validated request and authorised owner and classification from the active service route. | Atomically commit case reference, NEW and owner, audit and outbox. Acknowledge after commit. |
| Transition or transfer case | Case reference and expected version, active authority, actor scope, target or eligible new OSC owner, reason and evidence reference where required. Apply ADR-002 and the active policy version. | Commit new version and audit with previous and new values. A transfer leaves case status and department ownership intact. |
| Create or transition department task | Case reference and version, task reference and version for edits, eligible department owner, approved OLA policy and same-case dependency references. Validate actor scope, current completion facts, authority and conflict in the write transaction. | Commit task, its independent OLA clock, deadline and policy version, and audit. Record a blocked or rejected reason and enqueue required OSC review in the same transaction. Task actions preserve case ownership. |
| Transfer or replace department task | Scoped OSC actor, expected versions, reason and eligible new owner. For replacement, check the rejected task and proposed dependency changes for same-case scope and cycles. | Audit old and new owner on transfer. On replacement, preserve the rejected task, audit the superseding reference and explicit edge changes, and reevaluate affected tasks atomically. |
| Request human assistance | Case reference and verified requester, delegate or scoped staff actor. Use the case's classification and routing scope. | Commit a priority review linked to the existing case, with a requester-safe acknowledgement. |

Every command is idempotent within its actor, requester context and operation scope. Authorise first, then check the key. A repeated key with the same canonical payload returns the committed result, even if that command advanced the version. A repeated key with a changed payload returns conflict. For new keys, stale expected versions return conflict. Recheck authority, versions and dependency evidence at commit using a consistent transaction. Commit state, immutable audit and any resulting outbox events as one unit. Rejected permissions disclose no case or task existence to out-of-scope callers. A policy failure returns a safe reason to an authorised caller.

Resolve actor, role, delegation, case and task scope server-side. Verify access on every projected queue, search result, attachment, timeline and export. Department task viewers receive only task-required fields. Restrict grievance records and derived events to the authorised sensitive scope. Keep free text, identities and attachment content out of ordinary outbox events and telemetry. Audit authorised sensitive reads. Insights expose only approved aggregates and enforce disclosure controls across filters. Export requires scope and purpose at generation and retrieval. Disposal follows the approved schedule and preserves active legal holds.

Audit data includes actor and acting role, source, correlation and aggregate references, previous/new state or owner, policy version, reason or scoped evidence reference, and server time. Outbox consumers verify origin, version, authority and schema and deduplicate before acting. See [ADR-002](DOMAIN_AND_DECISIONS.md#adr-002-case-ownership-separate-from-task-ownership).

### Case ledger acceptance in PostgreSQL

[T-003](../tickets/T-003.md) implements the internal `case_ledger.accept_case` command in [migration 001](../db/migrations/001_case_ledger.sql). The trusted caller verifies the actor, acting role, requester and any delegation and validates the submission before calling, including on retry. Use a stable verified source context and a fresh correlation UUID for each attempt. Only the validated request fields belong in the submission JSON. The caller derives the requested route and classification from server policy. For a new case, the command looks up and locks the enabled configuration for the source, route and classification. It takes the eligible OSC owner and policy version from that record.

Use a parameterised call in a PostgreSQL `READ COMMITTED` transaction, one acceptance command per transaction. Wait for a successful commit before returning the case UUID to the requester. The command serialises concurrent submissions for the same actor, requester, source system, source context, server-authorised route and idempotency key. The route identity within a source consists of its reference and classification. The same key can create separate cases on different authorised routes. The caller must verify route-specific authority before replay or conflict detection.

The synthetic case API resolves classification and route reference from server policy. Its PostgreSQL submission command binds the source system and requires an unexpired, unrevoked grant for the actor, requester and that exact source, route reference and classification. It locks the grant while accepting or replaying and rechecks expiry before returning. A grant without an explicit source and classification confers no authority. SQLSTATE `HC003` maps to the same HTTP 403 for delegated intake without authority, whether or not a case or key already exists.

PostgreSQL JSONB equality ignores object key order and formatting. Within the same scope, an authorised matching retry returns the committed UUID even if its original route has been disabled. A changed validated payload within that scope returns SQLSTATE `HC001` without modifying the committed case. SQLSTATE `HC002` indicates no enabled eligible route for a new case, and `22023` indicates invalid mandatory inputs. Preserve the acceptance submission and key fields, including the original route identity, for replay. Redact database diagnostics and bind values in caller logs.

The case begins at `NEW`. One append-only audit event and one `case.accepted` v1.0 outbox row share the case reference, server time and correlation. The outbox carries classification and an empty payload, keeping case text, identities and attachment references in their restricted stores. The worker and delivery controls belong to T-008.

The feature switch is `case_ledger.intake_routes.enabled`. New routes default to disabled and migration 001 ships with an empty route table. Each enabled restricted route must be separately approved with an eligible restricted queue. The scaffold has no HTTP intake or database connection. Any future shared installation needs a dedicated non-login ledger owner and a reviewed grant for the trusted intake role. Grant that role schema usage and execution of the acceptance function only. Route management and direct table reads or writes use separately governed roles.

For local code rollback, return to the pre-T-003 branch. The [reverse migration](../db/rollback/001_case_ledger.sql) removes an empty schema and refuses to run when any of its tables contain records, including route configuration. Preserve populated ledgers and review a separate migration and recovery plan before any shared use.

## Event envelope proposal
```json
{
  "schema_version": "1.0",
  "event_id": "uuid",
  "source_system": "survey-platform",
  "event_type": "feedback.followup.requested",
  "occurred_at": "2026-11-25T12:00:00Z",
  "correlation_id": "uuid",
  "subject_ref": "opaque-authorised-reference",
  "data_classification": "internal",
  "payload": {"feedback_ref": "opaque", "followup_allowed": true}
}
```

Reject unknown event schemas by default and fail safely. Never accept user identity or consent from arbitrary browser fields. Validate sensitive source references server-side.

## Initial connectors
1. **Person Registry** — lookup authorised stable person reference and minimal lifecycle context; handle unavailable registry and stale cached context according to security policy.
2. **Survey Platform** — intake only explicitly permitted follow-ups; anonymous/academic research feedback stays anonymous and out of individual person cases unless lawful consent/authorisation exists.
3. **EMS** — read-only context initially, separate scoped write action with explicit approval if added; no direct database sharing.
4. **Legacy CIC ticketing** — shadow events, reference mapping, authority flag, reconciliation; only designated platform can send to student and mutate authoritative case.
5. **Future providers** — pluggable adapters with owner, scopes, health telemetry, contract tests and versioned mappings.

See [local synthetic notification fixtures](LOCAL_NOTIFICATION_FIXTURES.md) for the T-008 delivery, retry and operator recovery contract.

## Failure contract
Every adapter must specify timeout, retry/backoff, DLQ, idempotency, health state, data ownership, human fallback and alert owner. No connector failure may roll back a successfully committed unrelated case.

See the [local synthetic connector fixture](LOCAL_CONNECTOR_FIXTURES.md) for SC-13 and SC-14.
