---
name: research
description: Dispatches the vad-researcher subagent to research one VAD lifecycle row across its 13 component cells and return a graded, sourced proposal per cell. Use for the matrix breadth pass, a depth pass on one lifecycle stage, or a re-run after a model or tool update.
allowed-tools: Task
---

## What this does

Runs one scoped research pass with the `vad-researcher` subagent defined in
`.claude/agents/vad-researcher.md`. That subagent reads `matrix/axes.json`,
`ledger/claims.json`, `saturation/log.json`, `README.md`, and
`docs/decisions/` before searching, proposes a status for each of the 13
cells in the named lifecycle row, and never edits `matrix/cells.json`,
`ledger/claims.json`, or `saturation/log.json` itself.

## Steps

1. Work out the two inputs to dispatch with:
   - **lifecycle id**: one row from `matrix/axes.json`'s `lifecycle` list
     (e.g. `build`, `verify`, `specify`). Ask if the user did not name one.
   - **mode**: `breadth` (shallow, at most 3 searches per cell, decide a
     status) or `depth` (deepen and verify key claims against primary
     sources). Default to `breadth` unless the user asks for a depth pass or
     names a specific cell that needs re-verification.

2. Dispatch **one** subagent call (per decision 0008: one scoped call per
   invocation) via the Task tool with `subagent_type: vad-researcher`, giving
   it the lifecycle id and mode from step 1 in the prompt.

3. The subagent returns only
   `{"lifecycle": ..., "cells": [...13 cells...], "new_claims": [...], "saturation": [...]}`.
   Relay this faithfully:
   - Do not edit `matrix/cells.json`, `ledger/claims.json`, or
     `saturation/log.json` yourself -- this output is a proposal awaiting the
     owner's merge (via `scripts/merge_breadth.py`), not a direct write.
   - If asked to save the output, write it under the location the caller
     names for `scripts/merge_breadth.py` to pick up (one `<lifecycle>.json`
     file per stage in a scratch/working directory), not into `matrix/` or
     `ledger/` directly.
   - Flag any cell whose `evidence` cites a claim id that does not already
     exist in `ledger/claims.json` and is not in this run's own `new_claims`
     -- that is a dangling citation and should be caught before merge, not
     after (see `docs/decisions/0012-build-row.md` for a worked example of
     what that cleanup looks like).
   - Surface `saturation` entries for the owner/merge step; do not add them
     to `saturation/log.json` yourself.

## Out of scope

- Never dispatches more than one `vad-researcher` call per invocation of this
  skill.
- Never writes to `matrix/cells.json`, `ledger/claims.json`, or
  `saturation/log.json` -- only `scripts/merge_breadth.py`, run by the owner
  or an explicitly separate merge step, does that.
- Never treats the subagent's `proposed_status` as final; it is a proposal
  the owner reviews, same as every other cell in `matrix/proposals/`.
