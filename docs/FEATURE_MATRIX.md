# Feature and acceptance matrix

| ID | Capability | Priority | Acceptance evidence |
|---|---|---|---|
| ID-01 | Entra OIDC SSO + scoped roles, API and UI | P0 | forged tokens, expired tokens, horizontal privilege tests denied |
| ID-02 | Person Registry adapter, minimal authorised data | P0 | contract tests, outage fallback, no raw sensitive copy |
| CX-01 | conversational intake, dynamic selective fields | P0 | student usability tests; resume after interruption |
| CX-02 | accessible mobile portal, my cases, timeline, next update | P0 | WCAG AA and 5 core journey completion tests |
| CX-03 | audience-targeted past/current/future notices | P0 | publication/expiry/permission tests |
| CX-04 | human help any time, service recovery | P0 | escalation and handover preserving context |
| CASE-01 | single accountable owner, case/task split | P0 | no unowned case; independent OLA and SLA tests |
| CASE-02 | close-resolved / close-unresolved / reopen / cancel / merge / split | P0 | transition and audit coverage |
| WF-01 | deterministic versioned rule catalogue and branch/join | P0 | ordinary/exception/rollback simulation |
| WF-02 | accepted/rejected/blocked departmental tasks, escalation | P0 | conflict, leave, nonacceptance tests |
| COMM-01 | comms timeline, template, delivery evidence | P0 | no duplicate sends after retry or shadow sync |
| INT-01 | stable versioned case/event API and connectors | P0 | contract, schema, idempotency, timeouts |
| INT-02 | Survey feedback, consent and anonymity safeguards | P0 | anonymous respondent isolation and allowed referral tests |
| INT-03 | EMS read-only scoped context; write operations approval gated | P0 | least privilege and outage tests |
| LEG-01 | dual-run case mapping, one authority, reconciliation | P0 | reconciliation matches all pilot cases, zero duplicate outbound notice |
| SEC-01 | abuse controls, file quarantine, event validation | P0 | spam, replay, malformed payload, unsafe upload tests |
| OPS-01 | safe self-heal, admin recovery ledger, backup/restore | P0 | fault injection + restored workflow integrity |
| OPS-02 | performance admin dashboard + synthetic journey checks | P0 | p95/p99, submission success, queue lag, missing telemetry as unknown |
| BI-01 | service ops KPIs: ownership, SLA, repeat contact, CX | P0 | definitions agreed and queries verified |
| BI-02 | academic calendar baselines, daily/weekly insight and action ledger | P1 | tested against historical fixtures and evidence links |
| KB-01 | approved knowledge search and suggested solutions | P1 | document permission and sanitisation tests |
| AI-01 | optional grounded summarisation and trend narrative | P2 | disabled-by-default, redaction, validation, cost/quality tests |
| FUT-01 | future service connectors, no booking/activity logic | P1 | plugin contract extension test |

P0 is needed before pilot except where staged connector readiness is explicitly signed off; P1 before broader roll-out; P2 optional. No generated mock should be presented as a production capability.
