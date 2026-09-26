# Verified Agentic Delivery (VAD)

**Evidence-gated, self-attacking, self-updating** delivery for AI coding agents. Claude Code first; Codex and others secondary.

## The frame

An agent's "done" is worth exactly as much as the oracle behind it. VAD makes the oracle
independent of the agent, non-optional, and tamper-evident, then keeps attacking and
re-researching its own guards so they stay load-bearing as models change.

| Structure | What it holds |
|---|---|
| `matrix/` | 15 lifecycle stages x 13 agent-system components = 195 cells. Each cell gets a status, an owner, and a working component. |
| `ledger/` | Evidence ledger: every claim graded (CE, BM, OBS, PR, OP), stratified (invariant, mechanism, parameter), dated; parameter claims expire. |
| `saturation/` | Saturation log: every build type and overlay mapped to one of 11 oracle families or 7 overlay dimensions. Anything that fits nowhere fails CI and extends the frame. |
| `docs/decisions/` | Append-only decision records. |

## Status

Scaffold. The 195-cell breadth pass runs next; cells are `pending` until then and
completeness enforcement is off (`matrix/cells.json: enforce_complete`).

## Verify

```bash
scripts/verify          # lint, format, repo checks, tests (bootstraps .venv)
scripts/verify --fast   # skip tests (used by pre-commit)
vad check all           # the repo checks on their own
```
