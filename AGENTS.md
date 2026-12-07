# Agent execution contract — HELP Service Experience Platform

Read `HANDOFF.md`, `GLOSSARY.md`, `docs/PRODUCT_SPEC.md`, `docs/DOMAIN_AND_DECISIONS.md`, `docs/TEST_AND_RELEASE_PLAN.md`, and the active `tickets/T-*.md` before editing code. British English; privacy-by-design; no live student data.

## Required Matt Pocock skills (continuously throughout development)
Upstream: https://github.com/mattpocock/skills. Install the appropriate **official plugin** on the coding agent host. Do not claim that merely linking to this repository executes the skills. Run `setup-matt-pocock-skills` once per repository, then use the actual installed skill invocations according to its host CLI. Do not invent slash commands in a host where they are not installed.

At each development ticket use:
1. `domain-modeling` when terminology or aggregate boundaries are touched; update glossary/ADRs.
2. `to-spec` for incomplete specification, then `to-tickets` for vertical tickets with blocking edges.
3. `implement` + `tdd`: demonstrate RED -> GREEN -> REFACTOR with reproducible commands and the failed initial test output (do not fabricate RED evidence).
4. `code-review`: independently challenge (a) repo/code quality and (b) fidelity to spec, with concrete counterexamples. Save review evidence. Independent reviewer must actually be invoked where configured; otherwise mark NOT_RUN and block critical gates.
5. `diagnosing-bugs` for regressions; `codebase-design` for module seams; `retro` at completion; `wizard` for admin-managed setup and cutover.

Each ticket's evidence file must identify skill name, execution mode/host, invocation or transcript reference, code revision, test commands/status, reviewer findings/disposition, risk/rollback and unresolved gaps. If a required skill is unavailable, STOP ticket advancement and mark `BLOCKED_SKILL_NOT_AVAILABLE`; do not substitute a promise to use it. `scripts/check_skill_evidence.py` validates recorded attestations but **cannot prove invocation**; review transcripts manually.

## Guardrails
- Use isolated local branch/worktree, approved repositories and synthetic fixture data only. No shared DB migration or live Entra/Person Registry/Survey/EMS writes.
- Never push, merge, deploy, set paid services, change access controls, or publish externally without explicit authorisation.
- Case-creation transaction + durable outbox before acknowledgement; all write paths idempotent, case-level auth server-side, strict privacy and audit.
- AI remains optional/off by default. Deterministic routing, SLA, permission and closure logic.
- Never weaken tests/skip CI or classify NOT_RUN as PASS. After 3 failed fix-review rounds stop for design reassessment.
- Every change requires docs and a test tied to a requirement ID; critical integration changes require independent evidence.
- Protect test code from accidental AI 'fixes' that simply remove or bypass assertions.

## Definition of done
Small vertical diff, schema/contract reviewed, failing test shown then fixed, focused + regression + relevant negative/security/concurrency checks, local Docker when available, two-axis review, evidence manifest, rollback, feature switch and TL;DR. Full release gate is separate from ticket completion.
