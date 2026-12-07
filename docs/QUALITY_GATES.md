# Evidence gates and scope
G0 requirements, domain vocabulary and ADRs agreed; upstream skills installed on agent host and setup transcript reviewed.
G1 each vertical ticket: RED/GREEN/REFACTOR, focused+negative tests, two-axis review, risk and rollback, evidence bound to SHA.
G2 local Docker integration: PostgreSQL atomic writes, fake identity and provider contracts, outbox retry, concurrency/idempotency and recovery.
G3 UAT/security: role/case access, survey consent, real-browser accessibility, realistic performance, restore/rollback, human-centred experience validation.
G4 parallel pilot: case-by-case authority, source reference mapping, accurate notifications, signed user/dept ownership and no missing cases.
G5 production: independent security review, fresh-admin wizard, reviewed test evidence by exact revision, authorised deployment and rollback signoff.

No check or stage is green when a required suite is NOT_RUN; no production approval from scaffold tests. A failed skill attestation or test report is BLOCKED, not silently skipped. Case-level authorisation and cross-system writes are high-impact, requiring independent challenge. If code rollback cannot reverse an external action or data migration, state that explicitly in review.
