# HANDOFF — Binding Build Instructions

## Mission
Build an independently maintainable, mobile-first, accessible, modular HELP Service Experience Platform for campus-wide service intake, ownership, departmental collaboration, recovery, complaint handling and institutional decision support. Legacy CIC ticketing remains authoritative during the initial shadow stage; pilot areas transfer authority one by one. Maintain **one authoritative case and one outbound notification controller** per case.

## Non-negotiable design rules
- **One case, one OSC accountable owner**, many internal department work items with separate owners and OLAs. Student never forced to coordinate departments.
- Identity: Entra OIDC authentication, Person Registry persistent person reference; no trust in browser-provided identity or role. Verified non-SSO guest pathway for applicants/alumni.
- Natural-language description + dynamic minimal follow-up questions; structured taxonomy via configured dropdowns. In-app feedback and notices for recent/current/upcoming relevant service events.
- Rule-based deterministic workflow engine for common cases; human-led exceptions, sensitive cases and deteriorating CX; anyone can request human help. Rules require versions, testing, approval and rollback.
- **AI optional, off by default:** summarise grounded case history, suggest articles/categories, explain validated statistics, assist daily/weekly insight reports. No AI authority for assignment, SLA, case closure, financial/academic actions, security changes, automatic communications or workflow changes. Disable for sensitive categories. Platform must work when AI is down.
- Role-specific TL;DR-first student, agent, supervisor, executive, admin portals; focused tables/charts/cards, universal authorised search, clear next action and activity timeline. Target WCAG 2.2 AA.
- Case outcomes include resolved, closed-unresolved, withdrawn and reopened; do not manipulate SLA with hidden pauses. Case and task state transitions are distinct.
- Preventive insights: academically aligned seasonal baselines, daily anomalies, weekly evidence-backed summaries, action register with human approval and effectiveness measures. No invented forecasts or unsupported causes.
- Secure intake: SSO, guest verification, rate limits, WAF/anti-abuse, upload quarantine/scanning, replay protection, idempotency, case-level authorisation, no broad database access. Repeated complaints are not automatically abuse.
- Resilient design: transactional commit before acknowledgement, durable outbox/worker, bounded retries, DLQ, circuit breakers, safe self-heal, fail-closed permissions, audit trail, observable restore drills and fallback intake. Self-heal action report in admin dashboard.
- API-first, independent adapters and service taxonomy; initial Person Registry, Survey Platform, EMS; later LMS and other apps. External systems remain system of record, avoid shared databases.
- Security, performance and usability release gates; no claims of bug-free code; measurable test evidence required.

## Reference architecture
Prefer **modular monolith + isolated integration workers + PostgreSQL** until evidence warrants microservices. Modules: Identity & Policy, Service Catalogue, Intake, Case Ledger, Workflow Rules, Department Tasks, Communications, Notices, Connectors, Knowledge Suggestions, Service Improvement, Insights, Admin Observability and Optional AI. See `architecture/ARCHITECTURE_DIAGRAMS.md` and `docs/INTEGRATION_CONTRACTS.md`.

## Default stack (proposal, subject to architecture review)
Backend Python/FastAPI or equivalent typed framework; PostgreSQL; transactional outbox; durable background queue; OIDC Entra adapter; React/TypeScript SPA/PWA; observability OpenTelemetry + vendor-neutral metrics; Docker Compose for isolated test; cloud deployment **not decided**. Do not connect to real providers without explicit written authorisation. The included zero-dependency HTTP scaffold is intentionally a bootstrap only, **not** the intended production API.

## Work order (strict)
WP-00 source control + requirements baseline; WP-01 secure runtime, database and identity; WP-02 case ledger and ownership; WP-03 workflow rules and task contracts; WP-04 intake UI and notices; WP-05 connector contracts and fakes; WP-06 agent/OSC workspace; WP-07 notifications, outbox and resilience; WP-08 management analytics/prevention; WP-09 admin performance/security/self-heal; WP-10 AI (optional off by default); WP-11 full test evidence, parallel pilot and cutover. See `workpacks/`.

## Approval boundaries
- Local, synthetic, isolated code/test changes: unattended **within a reviewable feature branch**.
- Real Entra, Person Registry, Survey, EMS or legacy writes; production data; new secrets; migrations in shared environments; network policy; deployment; paid services; merge/push: **STOP for human approval**.
- Security failures or failing tests: **STOP; report**, never suppress or skip.
- Do not create fabricated owners or timelines. OSC service authority requires executive governance signoff.

## Definition of done
Each workpack must produce implementation, focused tests, full regression results, static/security checks, documentation, migration implications, evidence files, operational rollback and a TL;DR. Only actual command exit statuses count; use `NOT_RUN` where the runtime is unavailable. Provide a test manifest proving all suites were attempted.

## Acceptance scenario
Student authenticates once, reports "I paid but cannot access Moodle," receives one durable case ID; rule creates independent Finance and Registry tasks, IT dependent on verified prerequisites; OSC owns the whole journey; risk/exception triggers human contact; student sees coherent updates; closure is verified; audit and dashboards capture elapsed/wait/step times. Same incident across many students links to major problem without exposing other identities. Verify all with synthetic fixtures before any live pilot.

## Persistent Matt Pocock engineering gates (v0.2)
Agent MUST read `AGENTS.md` and `docs/MATT_POCOCK_SKILLS_PROTOCOL.md` each session; use installed upstream skills through actual agent host: domain-modeling, to-spec, to-tickets, implement/tdd, code-review, diagnosing-bugs, retro, wizard as applicable. Every ticket requires genuine skill invocation evidence, TDD RED/GREEN, two-axis review and dependency verification; unavailable skill = BLOCKED. `tickets/` replaces coarse workpacks for implementation, while workpacks remain epics. See `docs/REVIEW_REMEDIATION.md`.
