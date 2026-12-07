# Unattended development workpacks — ordered

| WP | Result | Depends on |
|---|---|---|
| 00 | Repository and acceptance baseline | none |
| 01 | Runtime + DB + Entra OIDC + authorisation | 00 |
| 02 | Case ledger, persistence, audit and ownership | 01 |
| 03 | Versioned deterministic workflow, departmental tasks | 02 |
| 04 | Student UI, notices, forms and accessibility | 02-03 |
| 05 | Connector framework, fakes and contracts | 02 |
| 06 | Agent/OSC work queue and human exception | 03-04 |
| 07 | Notifications, outbox, recovery and security | 02-06 |
| 08 | Role dashboards, insights, preventive action | 02-07 |
| 09 | System admin metrics, security, self-heal and DR | 07 |
| 10 | Optional AI summaries and grounded insight | 08-09 |
| 11 | E2E, performance, UAT, parallel-run, runbooks | all |

Each WP ends with independent review, tests and blockers. Never treat the index as proof that a workpack was completed.
