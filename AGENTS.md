# AGENTS.md

Verified Agentic Delivery (VAD): an evidence-gated, self-attacking, self-updating harness that makes AI coding agents deliver software reliably.

## Verify

`scripts/verify` must pass before any task is called done. Show the tail of its output.

## Commands

- `scripts/verify`: lint, format, repo checks, tests (bootstraps `.venv`)
- `scripts/verify --fast`: same, without tests
- `vad check all`: the repo checks on their own (matrix, ledger, saturation)

## Constraints

- The matrix, evidence ledger, and saturation log are validated by CI; keep them passing `vad check all`.
- Decisions are append-only: add a new file in `docs/decisions/`; never rewrite an accepted one.
- Never edit, weaken, or delete a test to make it pass. If a test and the goal conflict, stop and explain.
- When driving subagents, pick model and effort per task; never default everything to the top tier. Haiku, low effort: mechanical work (formatting, merging, counting). Sonnet, medium effort: breadth research, source checks, routine edits. Opus, high effort: adversarial attacks, design judgment, hard root-causing. Set it in the agent's frontmatter or per call. See `docs/decisions/0005`.

## Where things live

- `matrix/`: 15 lifecycle stages x 13 components = 195 cells (`axes.json`, `cells.json`)
- `ledger/`: graded, dated evidence claims (`claims.json`)
- `saturation/`: build types and overlays mapped to oracle families and dimensions (`log.json`)
- `docs/decisions/`: decision records; `docs/briefs/`: work briefs
- `src/vad/`: the `vad` CLI and checks; `tests/`: its tests
