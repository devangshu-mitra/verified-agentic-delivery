"""Oracle sign-off guard for cell `verify.governance`.

Humans sign off on the *oracle specification*: the checked-in inputs that decide
whether verify passes. They never sign off on individual generated assertions or on
an agent's summary of what it tested (matrix cell `verify.governance`).

The sign-off is pure JSON, docs/governance/verify-signoff.json, with exactly three keys:

    {"generated_at": "<UTC time>", "oracle_hash": "<sha256>", "inputs": {"<path>": "<sha256>", ...}}

`inputs` lists every oracle input and its digest so a reviewer can see in the diff
which input changed; `oracle_hash` is the hash of that mapping; `generated_at` makes every
regeneration a real change, so the owner's signed commit always touches the file. Both must equal what
is computed from the tree. The file carries no identity: who signed it is established
by the owner's SSH-signed commit that last changed it (vad.verify.approval).

Oracle inputs (everything that decides pass/fail):
  - REQUIRED_INPUTS below (hashed as a fixed marker, with a note, if missing)
  - every file under tests/ and src/vad/verify/ (tool caches excluded)
  - pytest.ini, setup.cfg, tox.ini and conftest*.py at any depth
  - every repo-root *.py module (it would shadow `python -m pytest` and friends)

Exit codes: 0 ok, 1 check failed, 2 internal error.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

from vad.verify import harness_lock, strict_json

SIGNOFF_PATH = "docs/governance/verify-signoff.json"
SIGNOFF_KEYS = frozenset({"generated_at", "oracle_hash", "inputs"})

REQUIRED_INPUTS: tuple[str, ...] = (
    "scripts/verify",
    "pyproject.toml",
    "src/vad/__init__.py",
    "src/vad/checks.py",
    ".pre-commit-config.yaml",
    ".github/workflows/ci.yml",
    ".github/workflows/approval.yml",
    "docs/governance/thresholds.json",
    "docs/governance/holdout.ref.json",
    "tests/locked/manifest.json",
)
_TREE_PREFIXES = ("tests/", "src/vad/verify/")
_CONFIG_BASENAMES = frozenset({"pytest.ini", "setup.cfg", "tox.ini"})

# A fixed, documented marker for a missing input: never "trust the absence", and never
# a value that could collide with a real file's hash.
_MISSING_MARKER = hashlib.sha256(b"vad:verify-signoff:missing-input").hexdigest()


class SignoffError(Exception):
    """Missing or malformed sign-off file. Always treated as a failure."""


def _is_oracle_input(rel: str) -> bool:
    folded = rel.casefold()
    base = folded.rsplit("/", 1)[-1]
    return (
        folded.startswith(_TREE_PREFIXES)
        or base in _CONFIG_BASENAMES
        or (base.startswith("conftest") and base.endswith(".py"))
        or ("/" not in folded and folded.endswith(".py"))
    )


def oracle_inputs(root: Path) -> tuple[dict[str, str], list[str], list[str]]:
    """(path -> digest, notes, errors) for every oracle input on disk."""
    files, walk_errors = harness_lock.walk_files(root)
    errors = [e.replace("harness_lock:", "governance:", 1) for e in walk_errors]
    notes: list[str] = []
    present = set(files)
    digests: dict[str, str] = {}
    for rel in REQUIRED_INPUTS:
        if rel in present:
            digests[rel] = hashlib.sha256(harness_lock._read_regular(root / rel)).hexdigest()
        else:
            digests[rel] = _MISSING_MARKER
            notes.append(f"missing oracle input {rel!r}; hashed as fixed marker")
    for rel in files:
        if rel not in digests and _is_oracle_input(rel):
            digests[rel] = hashlib.sha256(harness_lock._read_regular(root / rel)).hexdigest()
    return dict(sorted(digests.items())), notes, errors


def _hash_inputs(digests: dict[str, str]) -> str:
    canonical = json.dumps(digests, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def compute_oracle_hash(root: Path) -> tuple[str, list[str]]:
    """Hash of every oracle input. Returns (hash, notes)."""
    digests, notes, errors = oracle_inputs(root)
    return _hash_inputs(digests), notes + errors


def read_signoff(root: Path) -> dict:
    """Parse the sign-off strictly: pure JSON, exactly SIGNOFF_KEYS, no duplicate keys."""
    path = root / SIGNOFF_PATH
    if not path.is_file() or path.is_symlink():
        raise SignoffError(f"{SIGNOFF_PATH} is missing")
    try:
        data = strict_json.load(path)
    except strict_json.GovernanceError as exc:
        raise SignoffError(str(exc)) from exc
    if set(data) != SIGNOFF_KEYS:
        raise SignoffError(f"{SIGNOFF_PATH} keys must be exactly {sorted(SIGNOFF_KEYS)}, got {sorted(data)}")
    if not isinstance(data["oracle_hash"], str) or not isinstance(data["inputs"], dict):
        raise SignoffError(f"{SIGNOFF_PATH}: oracle_hash must be a string and inputs an object")
    if not isinstance(data["generated_at"], str) or not harness_lock.TIMESTAMP_RE.fullmatch(
        data["generated_at"]
    ):
        raise SignoffError(f"{SIGNOFF_PATH}: generated_at must be a UTC timestamp like 2026-01-31T12:00:00Z")
    return data


def check_report(root: Path) -> tuple[list[str], list[str]]:
    """(errors, notes). Fails closed: there is no code path that passes by default."""
    digests, notes, errors = oracle_inputs(root)
    computed = _hash_inputs(digests)
    notes.append(f"computed oracle hash: {computed}")
    try:
        signed = read_signoff(root)
    except SignoffError as exc:
        return [*errors, f"governance: {exc}"], notes

    if signed["inputs"] != digests:
        changed = sorted(
            k for k in set(digests) | set(signed["inputs"]) if digests.get(k) != signed["inputs"].get(k)
        )
        errors.append(f"governance: oracle inputs changed since sign-off: {changed}")
    if signed["oracle_hash"] != computed:
        errors.append(
            f"governance: oracle hash changed since sign-off (signed {signed['oracle_hash']}, computed "
            f"{computed}); the owner must re-sign {SIGNOFF_PATH} with scripts/vad-approve"
        )
    if not errors:
        notes.append("governance: sign-off matches the computed oracle hash")
    return errors, notes


def check(root: Path) -> list[str]:
    """verify.governance errors. Empty means the oracle matches the sign-off."""
    return check_report(root)[0]


def write_signoff(root: Path) -> dict:
    """Regenerate the sign-off from the tree. UNTRUSTED until committed with the owner's signature."""
    digests, _notes, errors = oracle_inputs(root)
    if errors:
        raise SignoffError("refusing to write the sign-off:\n  " + "\n  ".join(errors))
    data = {
        "generated_at": harness_lock.generated_at(),
        "oracle_hash": _hash_inputs(digests),
        "inputs": digests,
    }
    (root / SIGNOFF_PATH).write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return data


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="VAD oracle sign-off guard (verify.governance)")
    parser.add_argument("--root", default=".", help="repo root (default: current directory)")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--print-hash", action="store_true", help="print the current oracle hash and exit 0")
    group.add_argument(
        "--write", action="store_true", help="regenerate the sign-off (UNTRUSTED until signed)"
    )
    args = parser.parse_args(argv)
    root = Path(args.root)
    try:
        if args.print_hash:
            oracle_hash, notes = compute_oracle_hash(root)
            for note in notes:
                print(f"note: {note}")
            print(oracle_hash)
            return 0
        if args.write:
            data = write_signoff(root)
            print(f"wrote {SIGNOFF_PATH} ({len(data['inputs'])} inputs, oracle hash {data['oracle_hash']})")
            print("UNTRUSTED until signed: commit it with the owner's SSH signature (scripts/vad-approve).")
            return 0
        errors, notes = check_report(root)
    except Exception as exc:  # internal error: never report pass
        print(f"governance: internal error: {exc!r}", file=sys.stderr)
        return 2
    for note in notes:
        print(note)
    for error in errors:
        print(f"ERROR {error}", file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
