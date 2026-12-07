# System Administrator Setup, Installation and Cutover Checklist

The local guided wizard covers synthetic setup verification. Use this checklist for the wider administration and cutover scope. Use a separate form with named owners, timestamps and evidence for each environment.

## A. Inventory and prerequisites
- [ ] Approved architecture, deployment owner and environment classification (DEV/TEST/UAT/PROD).
- [ ] Server/cloud region, OS, CPU/RAM/storage sizing and autoscaling/load test evidence.
- [ ] DNS, TLS certs, network/WAF policy, public/internal endpoints, outbound connector allowlists.
- [ ] PostgreSQL version, encrypted storage, separate DB/role, migrations policy, backup/PITR, restore drill.
- [ ] Secret manager, key rotation owner, per-environment credentials and access logging.
- [ ] Entra app registration (OIDC), callbacks, scoped groups, user consent, logout and token checks.
- [ ] Person Registry API permissions, test person IDs, no cross-database joins or shared secrets.
- [ ] Survey Platform service credentials, consent safeguards and allowed feedback event types.
- [ ] EMS connector read-only permissions initially; validated integration fixtures.
- [ ] Mail sender/DKIM/DMARC, email intake mailbox and deliverability test.
- [ ] Object storage, attachment scanning/quarantine, retention and access policy.
- [ ] Metrics/log/trace sinks, security alerts, cost monitoring and on-call contacts.
- [ ] Approved service catalogue, owner/back-up/escalation, operational calendars and SLAs/OLAs.
- [ ] Academic calendar reference, timezone Asia/Kuala_Lumpur; retention and privacy policy.
- [ ] Legacy system API/export access, case-reference mapping and authority schedule.

## B. Local Docker setup
- [ ] Install Docker Engine/Desktop and Compose plugin; verify `docker version` and `docker compose version`.
- [ ] Obtain private GitHub repository through authorised clone; verify signed/approved baseline.
- [ ] Follow the README to generate a unique local database password in the ignored `.env`.
- [ ] Run `sh scripts/preflight.sh` and review all warnings.
- [ ] Run `python3 -m unittest discover -s tests -v`; no skipped suites.
- [ ] Run `docker compose -f compose.dev.yml build --no-cache`.
- [ ] Run `docker compose -f compose.dev.yml up -d`; inspect `ps`/logs/health.
- [ ] Run `sh scripts/test_local.sh` (includes unit, health, and optional Compose checks).
- [ ] Execute full contract/integration/E2E/security/performance suites once implemented; store evidence.
- [ ] Test failed submission, provider outage, retry/replay, backup restoration and workflow resume.

## C. Target deployment checklist (future implementation)
- [ ] Operator runbook and install wizard **or** complete documented manual installation tested with a fresh administrator.
- [ ] Application/container digest pinned; provenance and dependency/SBOM scans reviewed.
- [ ] DB provisioned privately; run migration dry-run and backup before approved apply.
- [ ] Entra claims/role mapping and Person Registry identity mapping validated.
- [ ] Configure service catalogue, routing rules, department ownership, calendars and SLA/OLA.
- [ ] Configure connectors in read-only/fake modes first; verify signatures, timeouts and retries.
- [ ] Configure notices, notification templates, recovery alert destinations and retention.
- [ ] Run synthetic student and agent journey checks; accessibility and mobile verification.
- [ ] Verify backups, encryption, least privilege, audit trails, break-glass, restore and fallback intake.

## D. Parallel running and cutover
- [ ] Record legacy baseline (volume, categories, SLA, outcomes, cases by semester).
- [ ] Identify pilot services, authoritative platform per service and effective switchover boundary.
- [ ] Generate stable legacy/new case mapping and immutable reconciliation ledger.
- [ ] Run shadow sync without duplicate notifications or unauthorised status writes.
- [ ] Pilot real cases only after privacy/security/contract tests and executive service governance approval.
- [ ] Compare counts, status, owner, evidence, resolution, communication and SLA for 100% pilot cases.
- [ ] Test rollback to legacy intake and reconcile outstanding/new cases.
- [ ] Confirm no open orphaned cases; ensure historic data accessible under retention rules.
- [ ] Approve cutover by OSC, CIO, business owners, DPO/security and executive sponsor as applicable.
- [ ] Perform production cutover only during approved change window; monitor and communicate.
- [ ] Sign off legacy decommission only after observation period and audit checks.

## E. Day-2 administrator review
- [ ] Check app and user journey availability, API p95/p99, DB, queue lag, connector health.
- [ ] Check failed jobs and dead-letter queue; run only approved retries.
- [ ] Review self-heal ledger (failure, actions, outcomes, operator follow-up).
- [ ] Review suspicious submissions and false-positive complaints without penalising legitimate users.
- [ ] Review backup, restore currency, capacity, certificate expiry, software advisories.
- [ ] Review daily service risk / weekly preventive insights and approved actions.

## Guided wizard requirement
Run `bash scripts/admin_setup_wizard.sh --preflight` for the local checks,
`--dry-run` for the synthetic plan, or run without an option for the
administrator walkthrough. Production approval requires separate evidence
and authorisation. [Wizard requirements and operator evidence](ADMIN_SETUP_WIZARD_REQUIREMENTS.md)
