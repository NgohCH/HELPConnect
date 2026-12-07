# Matt Pocock engineering skills — persistent usage protocol
Source: https://github.com/mattpocock/skills (upstream, changing). This package **references** upstream; it does not vendor the repository or represent skills as already installed.

## Install on the autonomous coding host
Official Codex plugin setup per upstream README:
```
codex plugin marketplace add mattpocock/skills
codex plugin add mattpocock-skills@mattpocock
```
For Claude Code:
```
claude plugin install mattpocock-skills@claude-plugins-official
```
Alternative manual/other agents: consult upstream README before using `npx skills@latest add mattpocock/skills -a <agent>`; avoid installing plugin and copied skills simultaneously to prevent duplicates. Verify plugin commands on the actual host; don't silently fetch unpinned code in CI. Run `setup-matt-pocock-skills` once per repository and record setup evidence. Pin upstream version/commit where tooling allows; review upstream upgrades in a separate PR.

## Every ticket, every development session
1. Locate active ticket and requirement IDs; check dependencies and run `domain-modeling` if concepts are unclear.
2. Run actual `to-spec` and `to-tickets` whenever refining scope/plan. Don't claim prior docs alone prove the skills executed.
3. Use `implement`/`tdd` with failing test captured before implementation and successful test after. Where a host exposes a skill under different invocation, use its advertised actual entrypoint.
4. Run `code-review` on both axes: coding standards and spec faithfulness. For security seams obtain real independent reviewer evidence.
5. Diagnose regressions with `diagnosing-bugs`; run `retro` after each ticket/milestone; `codebase-design` during module reviews.
6. For install, credentials and migration paths use `wizard` to produce a human-guided wizard; no automated production secrets.
7. Record in `evidence/skills/<ticket>.json` and link transcripts/PR evidence. Attestation of skill use is not proof; reviewer verifies source transcripts.

## Missing skill behaviour
If a required skill isn't installed or cannot be invoked, mark `BLOCKED_SKILL_NOT_AVAILABLE`; do not advance or quietly imitate. Installation requires separately authorised host access. Automated scripts only verify evidence structure and prerequisites; they do not launch agents or establish that plugins ran.

## Permanent acceptance requirements
No task marked Done without spec mapping, RED/GREEN evidence, two-axis review, negative test, exact revision and reproducible commands. No production or remote writes until explicit approval. CI never accepts NOT_RUN for mandatory release suites.

## Stop-before-next-ticket enforcement
Call `python3 scripts/ticket_gate.py T-NNN` before marking a ticket complete or starting its dependants. It checks blocking dependencies, skill evidence structure and human reviewer completion record. This is **not** a substitute for actual host-side skill invocation or code review. Missing evidence fails closed.
