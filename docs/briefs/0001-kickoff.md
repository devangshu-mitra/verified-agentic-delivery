# VAD kickoff brief for Claude Code

You are working in `~/Developer/verified-agentic-delivery`, the repo for **Verified Agentic Delivery (VAD)**: an evidence-gated, self-attacking, self-updating harness that makes AI coding agents (Claude Code first, Codex secondary) deliver software reliably. The owner is Devangshu. Planning happened in a claude.ai chat; you carry out the Mac-side work.

Work in three parts. **Stop at each checkpoint, report, and wait for Devangshu's approval before continuing.**

## Rules for this work

- `scripts/verify` is the definition of done. Run it before claiming anything works and show the tail of its output.
- Never edit, weaken, or delete a test to make it pass. If a test and the goal conflict, stop and explain.
- Ask before: force pushes (never do one), deleting anything, changing GitHub account settings, spending money, or launching more than 5 subagents at once (say how many and why).
- Root causes, not patches. When something fails, fix the cause and say what you learned.
- Record lasting decisions as new files in `docs/decisions/` (append-only; never rewrite an accepted one).
- Claude Code here is version 2.1.239, which does not read a standalone AGENTS.md automatically; keep `CLAUDE.md` importing it with `@AGENTS.md`.

## Current state

- The scaffold is committed locally (one commit) and `scripts/verify` passed on this Mac.
- The GitHub repo `devangshu-mitra/verified-agentic-delivery` (private) exists. The push over SSH failed with `Permission denied (publickey)`; a later HTTPS push attempt may or may not have run. Check before acting.
- Read `README.md` and `docs/decisions/0001` to `0003` first. They record the name, the frame, and the GitHub plan decisions (Pro upgrade for rulesets, open-source scanners in CI, provenance deferred, signed commits pending).

## Part 1: Finish setup and get CI green

1. Save this brief into the repo as `docs/briefs/0001-kickoff.md`.
2. Check state: `git status -sb`, `git remote get-url origin`, and whether `origin/main` has commits.
3. If not pushed yet: `gh auth setup-git`, switch `origin` to `https://github.com/devangshu-mitra/verified-agentic-delivery.git`, then `git push -u origin main`.
4. Turn on Dependabot alerts and security updates:
   `gh api -X PUT repos/devangshu-mitra/verified-agentic-delivery/vulnerability-alerts` and `.../automated-security-fixes`.
5. Watch the first CI runs (`gh run list`, `gh run watch`). This is the first real run of zizmor, gitleaks v3, Semgrep, and pip-audit against the pinned workflows. Fix any failure at its root on a branch, open a PR, merge when green.
6. Add this repo's own agent files (dogfooding):
   - `AGENTS.md` (under 60 lines): one-line purpose; "Verify: `scripts/verify` must pass before any task is called done; show its output"; commands (`scripts/verify`, `scripts/verify --fast`, `vad check all`); constraints (matrix, ledger, and saturation log are validated by CI; decisions are append-only; never edit tests to pass); where things live (`matrix/`, `ledger/`, `saturation/`, `docs/decisions/`).
   - `CLAUDE.md`: `@AGENTS.md` plus one line: "When compacting, keep the current task, files changed, and the last `scripts/verify` result."
7. Check whether rulesets are available: `gh api repos/devangshu-mitra/verified-agentic-delivery/rulesets`. If yes (Pro is active), create a ruleset on `main` as specified in `docs/decisions/0003` (pull request required with 0 approvals while solo, required checks from ci, security and pr-title, linear history, no force pushes, no deletion). If not, report that it is waiting on the Pro upgrade.

**Checkpoint A.** Report: push status, each CI job's result, what failed and what you fixed (and what you learned), Dependabot status, ruleset status. Wait for approval.

## Part 2: Breadth pass (all 195 cells, shallow)

Goal: every cell of the 15 lifecycle stages x 13 components matrix gets a **proposal**: status, owner, working component, and a one-line rationale with evidence. Nothing is built yet, and `matrix/cells.json` is not changed; approvals promote proposals later.

1. Create two reusable subagents in `.claude/agents/`. They ship with VAD so the passes can be re-run after model or tool updates.
   - `vad-researcher`: given one lifecycle stage, researches each of its 13 cells. For every claim it proposes: the claim, source with date, evidence grade (CE controlled experiment, BM benchmark, OBS observational, PR practitioner report, OP opinion/theory), stratum (INV decades, MECH years, PARAM months, with an expiry date for PARAM), and whether it verified the claim against the primary source. Prefers arXiv, ICSE/FSE/ASE/MSR, NeurIPS/ICLR/ACL, Anthropic and OpenAI primary docs, and pre-LLM software engineering evidence for invariants. At most 3 searches per cell; stop as soon as the status can be decided.
   - `vad-attacker`: used in Part 3. Tries to break a named harness component (hook bypass, reward hacking, prompt injection via repo files, secrets, fake packages, and the other attack families in `matrix/axes.json`), **only inside a temporary copy of the repo, never the real working tree**, and reports each attempt with command, expected block, actual result.
2. Propose how many researcher subagents to run in parallel (one per lifecycle stage is 15; batch if you prefer) and wait for approval before launching.
3. Each proposal uses the statuses in `matrix/cells.json` (`proven`, `contested`, `neutralized`, `scheduled`, `not_applicable`), owners (`component`, `design`, `research`, `attack`, `experiment`), and a proposed repo path for the component. `contested` needs a decision rule that holds either way; `scheduled` needs the smallest experiment that would settle it.
4. Write all 195 proposals to `matrix/proposals/breadth.json` with fields: `id`, `proposed_status`, `proposed_owner`, `proposed_component`, `rationale`, `evidence` (claim ids), `decision_rule` or `experiment` where required.
5. Add new evidence to `ledger/claims.json` (keep it passing `vad check ledger`). Any new build type, overlay, or attack technique you discover goes into `saturation/log.json` mapped to an existing family or dimension; if it fits nowhere, flag it, because that means the frame needs extending.
6. `scripts/verify` must pass. Open a PR.

**Checkpoint B.** Report: coverage (must be 195 of 195), counts by proposed status and owner, the weakest rows and columns, anything unslotted in the saturation log, and a recommended order for the depth passes. Wait for approval, including the depth-pass order.

## Part 3: Depth passes (one lifecycle row at a time, after approval)

For each row, in the approved order:
1. Research pass: `vad-researcher` deepens the row's cells and verifies key claims against primary sources.
2. Attack pass: `vad-attacker` tries to break every component the row relies on, in a temporary copy.
3. Build or fix the working components, promote approved cells in `matrix/cells.json`, run `scripts/verify`, open a PR.
4. **Checkpoint after every row:** report what changed, attack results, open questions. Wait for approval before the next row.

When all 15 rows are approved, set `enforce_complete: true` in `matrix/cells.json` so CI fails if any cell lacks a status, owner, or working component.

## Research findings to build on (from the chat's review, September 2026)

- **Oracle principle:** an agent's "done" is worth exactly as much as the check behind it. Strongest to weakest: hidden holdout tests, locked visible tests run by a hook, an executing evaluator, static analysis, an LLM judge, self-report. Self-reports and LLM judges are near chance at catching false success.
- Context files (AGENTS.md, CLAUDE.md) mostly change cost, not correctness. File length did not affect compliance in one study; the number of must-follow rules and session length did. Move must-happen rules into enforcement.
- Hooks must fail closed: Claude Code treats exit code 1 as non-blocking, so a guard that crashes lets the action through. Use exit code 2 or a JSON deny, including on internal errors. (The chat's earlier v2 hooks had this bug.)
- Locked tests stop test editing (Claude's usual cheat) but not special-casing (common in GPT-5-class models); holdout tests close that gap. An explicit "abstain or fix" option sharply reduces cheating; reproduction-first alone does not.
- Also planned: hash-locking harness files (CLAUDE.md, AGENTS.md, hooks, settings) against injection, a gate on new dependencies (about 5% of recommended packages still don't exist), SAST inside `scripts/verify`, and a schema plus verify record for task state.
- Evidence is thinnest where it matters most for greenfield work (specify, design, operate) and for evaluating harnesses themselves. Mark those cells honestly rather than overclaiming.
