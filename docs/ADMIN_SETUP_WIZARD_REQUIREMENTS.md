# Administrator installation wizard — implementation acceptance
A guided wizard (using upstream `wizard` skill during development) must eventually walk the admin through: supported OS/runtime versions; Docker/Compose and resource sizing; DNS/TLS; secrets manager; Postgres backups/PITR; migration dry-run; Entra app/redirect/roles; Person Registry read scope; Survey event authentication and consent; EMS read scope; email routing; connector health; queue and outbox checks; scanner/WAF; admin MFA; notices; SLA/service governance; restore drill; synthetic submission; evidence export; cutover; fallback/reversal.

The local wizard uses yes/no decisions. The operator handles secrets in
the approved store outside the wizard. Live providers and production
activities remain manual handoffs under separate authorisation. The
project is blocked for production until a clean administrator completes
the guide on fresh infrastructure, verifies components and signs the test.

## Local synthetic administrator walkthrough

Use a clean checkout of the exact candidate, Bash, Git, Python 3.13 or
later, local Docker with Compose and a pre-cached approved `postgres:16`
image. On Windows use Git Bash with Docker Desktop. On Linux use the
default local Docker socket. Load the approved local image archive if
the image is absent. The wizard selects the local socket and ignores a
configured remote Docker context. Run one fixture at a time.

```sh
bash scripts/admin_setup_wizard.sh --preflight
bash scripts/admin_setup_wizard.sh --dry-run
bash scripts/admin_setup_wizard.sh
```

Preflight reads tools, version control and local Docker metadata. Dry-run
adds a plan and makes no changes. Confirm that the displayed full SHA
matches the reviewed candidate. The walkthrough uses yes/no prompts.
Open the approved secret store through the usual secure channel outside
the terminal. Confirm only that you verified the handoff route. The
disposable synthetic fixture needs no credentials.

Verification starts one disposable PostgreSQL instance with Docker
networking disabled and no published ports. It runs the T-009 readiness,
liveness, durable case/outbox and migration rollback checks through the
ordinary synthetic API with affected T-005 workflow replay disabled.
The database data directory uses temporary memory-backed storage.
Verification binds database commands to the full container ID. Final
rollback removes only the container labelled for this run. An occupied
fixture name stops verification.
`--verify` runs the automated check without a human handoff.

### Retry pending cleanup

Keep the displayed run ID and the ignored
`.evidence-local/t010-cleanup/<run-id>` receipt in the same checkout.
The receipt holds the local Docker engine identity and whether creation
has settled. Preflight and dry-run leave it untouched.

After the wizard returns, rerun cleanup on the original local engine.

```sh
bash scripts/admin_setup_wizard.sh --cleanup <run-id>
```

A lost create reply is uncertain. Cleanup polls briefly for the exact
run label and exits nonzero with the run ID if the outcome stays
pending. If the owned fixture appears, cleanup checks its label and
removes it by full container ID. An occupied name confirmed before
dispatch proves the run made no create request. Detecting a replacement
engine before dispatch establishes the same outcome. The wizard records a valid create reply before it requests
start, so losing the start reply preserves settlement evidence. A later
verified fixture can also establish settlement.
A successful exact-label listing must then confirm absence on the
original engine before rollback reports success. If retries overlap,
each successful absence check must follow settlement. Repeating cleanup
after confirmed absence is safe. Keep the receipt if verification
remains pending. Each fixture operation verifies the engine ID over the same local
Docker connection it uses for the request. A closed connection cannot reconnect.
A fixture operation has a four-second deadline and cleanup has a twelve-second
budget covering interpreter selection, platform setup and Docker calls. An
interrupted retry returns cleanup pending and prints the original run ID.
If the engine stalls or changes, keep the run ID and retry cleanup.

### Fresh-administrator evidence

Use a fresh Bash-capable machine or disposable VM with no prior project
checkout, configuration or reused volumes. Record the starting state,
OS and versions of Bash, Git, Python, Docker and Compose. Obtain the
reviewed commit from the authorised local source and record its full SHA.
Run the three commands above. Compare Git state and Docker container
and volume IDs before and after each of the first two commands. Capture
the timestamps, stage outcomes, exit statuses, successful synthetic
verification and removal of the owned fixture for the interactive run.
Record only whether the operator verified the approved handoff route.

The operator signs and dates their redacted checklist or transcript and
records their name and the exact SHA. Omit secret values, store contents
and account identifiers. Keep the evidence locally with the T-010
record. An automated run establishes fixture behaviour. A fresh
administrator signs the separate human walkthrough evidence.
