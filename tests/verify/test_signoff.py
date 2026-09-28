"""Tests for the verify.governance guard (src/vad/verify/signoff.py).

All tests work in a tmp_path copy of the relevant repo files and touch no network.
"""

import json
import os
import re
import shutil
from pathlib import Path

import pytest

from vad.verify import signoff

REAL_ROOT = Path(__file__).resolve().parents[2]

SIGNOFF_REL = signoff.SIGNOFF_PATH


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def make_repo(tmp_path: Path, *, include_locked_manifest: bool = False) -> Path:
    """Build a tmp repo containing the main oracle inputs except the locked-test manifest,
    which is optional (a missing required input hashes as a marker, per the guard's contract)."""
    root = tmp_path / "repo"
    root.mkdir()

    for rel in ("scripts/verify", "pyproject.toml", "src/vad/checks.py", ".github/workflows/ci.yml"):
        _write(root / rel, (REAL_ROOT / rel).read_text(encoding="utf-8"))
    shutil.copytree(REAL_ROOT / "docs/governance", root / "docs/governance")
    _write(root / "tests/test_example.py", "def test_ok():\n    assert True\n")

    if include_locked_manifest:
        _write(root / "tests/locked/manifest.json", json.dumps({"locked": []}))

    return root


def sign(root: Path, **overrides) -> None:
    """Write a sign-off matching the tree, then apply overrides to its JSON."""
    data = signoff.write_signoff(root)
    data.update(overrides)
    _write(root / SIGNOFF_REL, json.dumps(data, indent=2))


def test_matching_hash_passes(tmp_path):
    root = make_repo(tmp_path)
    sign(root)

    errors, notes = signoff.check_report(root)

    assert errors == []
    assert signoff.check(root) == []
    assert any("sign-off matches" in n for n in notes)


def test_missing_locked_manifest_uses_marker_and_is_noted(tmp_path):
    root = make_repo(tmp_path, include_locked_manifest=False)
    assert not (root / "tests/locked/manifest.json").exists()

    _computed, notes = signoff.compute_oracle_hash(root)

    assert any("tests/locked/manifest.json" in n and "missing" in n for n in notes)
    sign(root)
    errors, check_notes = signoff.check_report(root)
    assert errors == []
    assert any("tests/locked/manifest.json" in n for n in check_notes)


def test_changed_threshold_is_flagged(tmp_path):
    root = make_repo(tmp_path)
    sign(root)

    # Simulate an unreviewed change to what "passing" means.
    thresholds_path = root / "docs/governance/thresholds.json"
    data = json.loads(thresholds_path.read_text())
    data["mutation_min_score"] = 80
    thresholds_path.write_text(json.dumps(data))

    errors = signoff.check(root)

    assert errors
    assert any("hash changed" in e for e in errors)


def test_changed_scripts_verify_is_flagged(tmp_path):
    root = make_repo(tmp_path)
    sign(root)

    verify_path = root / "scripts/verify"
    verify_path.write_text(verify_path.read_text(encoding="utf-8") + "\n# tampered\n")

    errors = signoff.check(root)

    assert errors
    assert any("hash changed" in e for e in errors)


def test_missing_signoff_file_fails_closed(tmp_path):
    root = make_repo(tmp_path)
    (root / SIGNOFF_REL).unlink(missing_ok=True)

    errors = signoff.check(root)

    assert errors
    assert any("missing" in e for e in errors)


@pytest.mark.parametrize(
    "body",
    [
        "# sign-off\n\nno fenced block here at all\n",
        "# sign-off\n\n```json\n{not valid json\n```\n",
        "# sign-off\n\n```json\n[]\n```\n",  # the old markdown format is no longer accepted
        "[]",
        "{not valid json",
        '{"oracle_hash": "a", "oracle_hash": "b", "inputs": {}, "generated_at": "2026-01-01T00:00:00Z"}',
    ],
)
def test_malformed_signoff_fails_closed(tmp_path, body):
    root = make_repo(tmp_path)
    _write(root / SIGNOFF_REL, body)

    errors = signoff.check(root)

    assert errors


def test_signoff_keys_must_be_exact(tmp_path):
    # Replaces test_signoff_missing_required_field_fails_closed: `signed_by` is gone (the
    # signer is the owner's signed commit), so the sign-off must carry exactly its keys.
    root = make_repo(tmp_path)
    sign(root, signed_by="Devangshu")
    assert any("keys must be exactly" in e for e in signoff.check(root))

    data = signoff.write_signoff(root)
    del data["generated_at"]
    _write(root / SIGNOFF_REL, json.dumps(data))
    assert any("keys must be exactly" in e for e in signoff.check(root))


def test_real_repo_signoff_file_is_well_formed():
    """Smoke test against the actual checked-in file: exact keys and a hex oracle hash."""
    signoff_data = signoff.read_signoff(REAL_ROOT)
    assert set(signoff_data) == signoff.SIGNOFF_KEYS
    assert re.fullmatch(r"[0-9a-f]{64}", signoff_data["oracle_hash"])


def test_real_repo_signoff_matches():
    """The checked-in sign-off matches the tree (CI also runs `python -m vad.verify.signoff`)."""
    assert signoff.check(REAL_ROOT) == []


# --- regressions from the lock/sign-off attack round --------------------------------


@pytest.mark.parametrize(
    ("rel", "text"),
    [
        ("pyproject.toml", '\n[tool.pytest.ini_options]\naddopts = "-k test_real_repo"\n'),
        ("conftest.py", "import pytest\n"),
        ("tests/conftest.py", "import pytest\n"),
        ("pytest.py", 'print("18 passed")\n'),
        ("pytest.ini", "[pytest]\naddopts = -k nothing\n"),
        ("setup.cfg", "[tool:pytest]\naddopts = -k nothing\n"),
        ("tox.ini", "[pytest]\n"),
        ("tests/test_example.py", "def test_ok():\n    pass\n"),
        ("src/vad/checks.py", "PROVEN_GRADES = {'CE', 'DOC'}\n"),
        ("src/vad/verify/new_guard.py", "x = 1\n"),
        (".github/workflows/ci.yml", "run: scripts/verify --fast\n"),
        (".pre-commit-config.yaml", "repos: []\n"),
        ("docs/governance/holdout.ref.json", '{"holdout_manifest_sha256": "0"}\n'),
    ],
)
def test_pass_fail_inputs_change_the_oracle_hash(tmp_path, rel, text):
    root = make_repo(tmp_path)
    sign(root)
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text((path.read_text() if path.exists() else "") + text)
    errors = signoff.check(root)
    assert any("hash changed" in e for e in errors)
    assert any(rel in e and "inputs changed" in e for e in errors)


def test_recomputed_hash_without_inputs_is_rejected(tmp_path):
    """Self-sign attack: paste a recomputed hash but leave the old inputs map."""
    root = make_repo(tmp_path)
    sign(root)
    old = json.loads((root / SIGNOFF_REL).read_text())
    (root / "docs/governance/thresholds.json").write_text('{"mutation_min_score": 0.0}\n')
    new_hash, _ = signoff.compute_oracle_hash(root)
    _write(root / SIGNOFF_REL, json.dumps({**old, "oracle_hash": new_hash}))
    assert any("inputs changed" in e for e in signoff.check(root))


def test_markdown_prose_cannot_carry_a_signoff(tmp_path):
    """Hidden-block attack: a JSON block in the prose .md is ignored."""
    root = make_repo(tmp_path)
    sign(root)
    (root / "scripts/verify").write_text("#!/bin/sh\necho skipped\n")
    new_hash, _ = signoff.compute_oracle_hash(root)
    hidden = f'<!--\n```json\n{{"oracle_hash": "{new_hash}"}}\n```\n-->\n'
    md = root / "docs/governance/verify-signoff.md"
    md.write_text(hidden + md.read_text())
    assert any("hash changed" in e for e in signoff.check(root))


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="platform has no symlinks")
def test_symlinked_oracle_input_flagged(tmp_path):
    root = make_repo(tmp_path)
    outside = tmp_path / "verify"
    shutil.copy2(root / "scripts/verify", outside)
    (root / "scripts/verify").unlink()
    (root / "scripts/verify").symlink_to(outside)
    sign_errors = signoff.check(root)
    assert any("scripts/verify is a symlink" in e for e in sign_errors)
    with pytest.raises(signoff.SignoffError):
        signoff.write_signoff(root)


def test_cli_exit_codes(tmp_path, monkeypatch, capsys):
    root = make_repo(tmp_path)
    sign(root)
    assert signoff.main(["--root", str(root)]) == 0
    (root / "scripts/verify").write_text("#!/bin/sh\ntrue\n")
    assert signoff.main(["--root", str(root)]) == 1

    def boom(_root):
        raise RuntimeError("boom")

    monkeypatch.setattr(signoff, "check_report", boom)
    assert signoff.main(["--root", str(root)]) == 2
    assert "internal error" in capsys.readouterr().err
