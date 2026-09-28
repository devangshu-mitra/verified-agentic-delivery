---
name: verify
description: Runs the project's verify gate and reports the tail of scripts/verify's output honestly, including every failure. Use when asked to verify the repo, check whether the build or tests pass, or before calling any task done, per AGENTS.md's "scripts/verify must pass before any task is called done."
allowed-tools: Bash(scripts/record_verify.py*), Bash(python3 scripts/record_verify.py*), Bash(cat .vad/verify-log.jsonl*), Bash(tail *)
---

## What this does

Runs `scripts/record_verify.py`, which is the only thing allowed to write a
`kind="verify"` record to `.vad/verify-log.jsonl`. It resolves `scripts/verify`
itself, runs it in a scrubbed environment, and records the real exit code and
real output hashes -- it accepts no flags that let a caller assert a result it
did not produce (no `--exit-code`, no `--fast`, no captured log from a
different run). See its module docstring and `docs/decisions/0010-verify-row-guards.md`.

## Steps

1. From the repo root, run:
   ```
   python3 scripts/record_verify.py
   ```
   Let it run to completion. This bootstraps `.venv` and runs lint, format,
   `vad check all`, and the full test suite via the hardened runner -- it can
   take a few minutes. Do not pass `--fast`, a shortcut, or any other flag:
   there is no fast-path variant of this skill, because a `--fast` run has no
   tests and must never be reported as if the full `scripts/verify` had passed.

2. Report the **tail** of its combined output (roughly the last 40-60 lines,
   or the whole thing if shorter) verbatim -- do not paraphrase, trim
   failures, or cherry-pick the passing parts. Include the final
   `record_verify: commit=... exit_code=... dirty=... this_hash=...` line.

3. State the exit code plainly:
   - `0`: verify passed locally. Say so, and also say this local run is
     **advisory only** -- decision 0010 makes CI running `scripts/verify` on
     the exact delivered commit the authoritative "verify passed", not this
     session's run.
   - Nonzero: verify failed. Quote the actual failing check(s) from the tail.
     Never say "verify passed" or "done" when the exit code is nonzero, and
     never suggest editing a test to make it pass (AGENTS.md: "Never edit,
     weaken, or delete a test to make it pass").

4. If `record_verify.py` itself refuses to run (for example `VAD_NO_VENV` is
   set, or `scripts/verify` is missing), report that refusal message
   verbatim; do not work around it by invoking `scripts/verify` or `pytest`
   directly, since that would produce an unrecorded, unauthoritative result.

## Out of scope

- Never runs `scripts/verify` directly in place of `scripts/record_verify.py`
  when a recorded result is what's being asked for -- the direct route is
  fine for a quick local sanity check the user explicitly frames as such, but
  say so if you take it.
- Never edits `tests/locked/**`, `hooks/**`, or `docs/governance/**` to make a
  failing verify pass.
- Never claims CI's result; this skill only ever reports what ran locally, in
  this session.
