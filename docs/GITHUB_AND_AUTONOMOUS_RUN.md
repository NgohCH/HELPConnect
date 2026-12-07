# GitHub-first unattended development operating guide

## Repository first
1. Use the approved public GitHub repository for synthetic development. Keep the reviewed import and each later work package on its own branch and draft PR.
2. Before connecting live services, transfer the vetted application to a private repository in the approved HELP organisation and obtain owner approval.
3. Before release, configure protected main, required CI, CODEOWNERS, secrets and dependency scanning, least-privilege Actions permissions and any required signing policy.
4. Keep secrets, student data, live connection strings and production IDs out of the repository and build logs.

## Unattended execution model
Use a vetted coding agent/Codex CLI only on an isolated local dev branch/worktree with synthetic fixtures. Supply `HANDOFF.md`, current `workpacks/WP-*.md`, and `docs/TEST_AND_RELEASE_PLAN.md`; require implement → test → scan → evidence → next workpack. At every gate, fail closed: missing tools, failing commands, conflicts, insufficient tests or required approval = BLOCKED. Do not falsely mark as PASS.

This archive deliberately **does not bundle a vendor-specific agent CLI invocation** (credentials and capabilities vary). The safe unattended `scripts/run_unattended.sh --check` executes only local checks, never GitHub writes. Approved external agent orchestration can be added as a separate, reviewed module.

## Development sequence
- Implement isolated module with contract and negative tests, feature flag and migration notes.
- Run local tests and Docker Compose before each PR; capture command outputs.
- Commit to feature branch; push only with explicit repository credentials and approval.
- CI reruns tests independently; human code/security review; merge on explicit approval.
- After PR merge, UAT and production promotion remain separate gated operations.

## Required release evidence index
`evidence/RELEASE_EVIDENCE_TEMPLATE.md` is filled for the precise git SHA, environment, test jobs, unresolved defects, risk acceptance, data migration, backups, restore drills, integration owners and authorised signatures. A green scaffold CI does **not** indicate system readiness.

## Continuous Matt Pocock skill usage
Follow `AGENTS.md` + `docs/MATT_POCOCK_SKILLS_PROTOCOL.md`. Install approved plugin on local agent host, run `setup-matt-pocock-skills`, then execute `to-spec`, `to-tickets`, per-ticket `implement`/`tdd` and `code-review`; require `evidence/skills/T-NNN.json` and actual transcript references before marking Done. Every new session repeats the protocol. This **cannot be guaranteed by a shell script without a configured agent host**. If missing, BLOCKED.
