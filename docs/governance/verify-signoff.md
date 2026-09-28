# Verify sign-off (cell `verify.governance`)

The sign-off itself is [`verify-signoff.json`](verify-signoff.json). This file only explains it.

The owner signs off on the **oracle specification**: every checked-in input that decides whether
`scripts/verify` passes, hashed together. Nobody signs off on individual generated assertions or on
an agent's summary of what it tested.

`verify-signoff.json` has exactly three keys:

- `inputs`: each oracle input's path and sha256, so a diff shows which input changed.
- `oracle_hash`: the hash of `inputs`.
- `generated_at`: when it was regenerated. Every regeneration changes the file, so the owner's
  signed commit always touches it.

The oracle inputs are listed in `src/vad/verify/signoff.py`. They are `scripts/verify`,
`pyproject.toml`, `src/vad/__init__.py`, `src/vad/checks.py`, everything under `src/vad/verify/` and
`tests/` (including `tests/locked/manifest.json`), `.pre-commit-config.yaml`,
`.github/workflows/ci.yml`, `docs/governance/thresholds.json`, `docs/governance/holdout.ref.json`,
any `pytest.ini`, `setup.cfg`, `tox.ini` or `conftest*.py`, and any repo-root `*.py` module.

The JSON names no signer. The signer is whoever made the SSH-signed commit that last changed it.
CI (`python -m vad.verify.approval --base origin/main`) accepts a harness change only when that
commit verifies against `.github/allowed_signers` as it is on the base branch. Regenerate and sign
with `scripts/vad-approve` on the owner's machine. Anyone can run
`python -m vad.verify.signoff --write`, but its output is untrusted until the owner signs it.
