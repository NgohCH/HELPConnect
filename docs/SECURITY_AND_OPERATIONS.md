# Security, resilience, controlled AI and observability

## Trust boundaries
Entra authenticates, Person Registry resolves authorised persistent identity; application enforces case-level authorisation server-side. API connectors require distinct scoped service principals/keys, authenticated webhooks, source verification and replay/nonce protection. Do not trust client-supplied roles, requester IDs or source reference IDs.

## Intake
Rate limits per principal/IP/channel with safeguards for shared campus NAT; risk-adaptive challenges for guests; verification of guest contact; input limits; HTML sanitisation; file size/type validation and malware quarantine; no unrestricted file fetch; no unaudited emergency priority changes. Repeated user complaints should not be automatically blocked as spam. Retain human fallback.

## Durable work
PostgreSQL transactions, outbox event record in same commit as case; queue processing at least once with idempotent consumers and dedupe keys; bounded exponential retries/jitter; circuit breakers; dead letter queue with supervised replay; separate notification authority for parallel legacy/new runs.

## Self-healing
Allow preapproved process/container restart, transient retry, queue reconnect, cache rebuilding and healthy worker replacement. Limit frequency; verify restored service journey and report each event to the admin control centre. Never auto-change RBAC, delete records, alter schema, bypass security controls, patch production untested or perform destructive repair.

## Admin telemetry
Dashboards for request p50/p95/p99, case submission success, synthetics, per-connector latency/error, queue depth/age, DB health, storage/CPU, security alarms, recovery ledger, vulnerability updates, backup status and restore test freshness. Missing telemetry = UNKNOWN, not green. Correlate trace/case ID without leaking content or secrets.

## AI boundary
Off by default; no direct database writes, outbound correspondence, priority decisions, routing authority, closure or infrastructure actions. Only redacted scoped inputs; validated structured outputs with source references; sensitive queues excluded; track cost and sampled accuracy. If unavailable, rules and human work continue.

## Privacy and audit
Data minimisation; differentiated retention; encrypted evidence and backups; immutable/tamper-evident logs; authorised exports/deletion with litigation hold where appropriate; incident response playbook; periodic access reviews and tested backup/restore.
