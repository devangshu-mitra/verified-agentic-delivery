"""Evaluation harnesses for the build row. Not shipped, not wired into scripts/verify.

Everything under evals/ is an experiment rig for a `contested`/`scheduled` matrix cell,
not a guard: it is never run by `scripts/verify`, `vad check`, a hook, or CI. Run it by
hand, from the repo root, with the repo's dev venv active.
"""
