# T-007 Synthetic connector specification

## Problem

The Survey Platform can refer eligible feedback to OSC. Anonymous survey
responses must stay anonymous. Providers also need small versioned contracts
that can be exercised locally before any real integration is authorised.

## Scope

- SC-13. Accept a valid signed anonymous event without looking up a person,
  retaining its identity hint or creating a case. Return a generic acknowledgement.
- SC-14. Accept a signed referral only when a trusted fixture grants current
  service-support follow-up permission for that feedback and person. Use the
  existing case ledger and publish one durable case, audit link and outbox
  record. Concurrent matching retries return the same reference.
- Provide versioned read-only Person Registry and EMS fixture projections.
  Separate synthetic credentials scope each provider to one synthetic person.
  Return only lifecycle or enrolment context and an opaque Person ID.

## Decisions

The local API validates the requested provider, the exact signed bytes and
the versioned envelope. Explicit follow-up permission in the request remains
subject to the separate fixture policy. An anonymous event can carry an
ignored identity hint for the privacy regression. It never enters the ledger.

A receipt maps the source event and feedback to one accepted case. Reuse of an
event ID with changed verified content or a new event ID for the same feedback
returns conflict. A matching authorised retry keeps the original reference.
Permission expiry and revocation deny replay disclosure. The receipt and
case acceptance commit together. The case uses a short policy-defined
description, and the outbox carries no provider payload or identity hint.

The connector switch is off by default. All credentials, identity records
and permissions in this ticket are synthetic. Real provider calls, production
consent policy, provider notification, queue workers and EMS writes are
outside the scope.

## Test interfaces

Use the loopback HTTP API and disposable PostgreSQL ledger. Inspect the
durable acceptance records to prove effect counts, rollback and least
privilege. Use a Registry spy only to establish that anonymous feedback
never requests a lookup. This is the design and test interface approved by
CH Ngoh in the local T-007 launch.
