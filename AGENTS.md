# AGENTS.md

Verified Agentic Delivery (VAD): an evidence-gated, self-attacking, self-updating harness that makes AI coding agents deliver software reliably.

## Verify

`scripts/verify` must pass before any task is called done. Show the tail of its output.

## Commands

- `scripts/verify`: lint, format, repo checks, tests (bootstraps `.venv`)
- `scripts/verify --fast`: same, without tests
- `vad check all`: the repo checks on their own (matrix, ledger, saturation, proposals)
- scripts/vad-approve: owner only; signs harness changes on the owner's Mac

## Constraints

- Decisions are append-only: add a new file in `docs/decisions/`; never rewrite an accepted one.
- Never edit, weaken, or delete a test to make it pass. If a test and the goal conflict, stop and explain.
- Work on a branch and open a draft PR; never push to main, force-push, or rewrite history; bring main in with a merge commit.
- Never write secrets to files or output; send code only to model providers that do not train on inputs.
- Harness files (locks, tests, hooks, CI, AGENTS.md) change only with the owner's signed approval; never run scripts/vad-approve or regenerate locks.

## Where things live

- `matrix/`: 15 lifecycle stages x 13 components = 195 cells (`axes.json`, `cells.json`); `matrix/proposals/` holds cell proposals awaiting approval
- `ledger/`: graded, dated evidence claims (`claims.json`)
- `saturation/`: build types, overlays, and attack techniques mapped to families and dimensions (`log.json`)
- The matrix, proposals, ledger, and saturation log are schema-checked by `vad check`.
- `docs/decisions/`: decision records; `docs/briefs/`: work briefs
- `docs/governance/`: harness lock, oracle sign-off, context rules, holdout pin
- `hooks/`: Claude Code hook scripts, registered in `.claude/settings.json`
- `tests/locked/`: the test-lock manifest
- `.claude/agents/`: the `vad-researcher` and `vad-attacker` subagents
- `scripts/`: `verify`, `merge_breadth.py`, `pin_actions.py`
- `src/vad/`: the `vad` CLI and checks; `tests/`: its tests
