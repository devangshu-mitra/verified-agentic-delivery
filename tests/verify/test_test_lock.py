"""Tests for src/vad/verify/test_lock.py: coverage glob, hashes, base-ref comparison, CLI."""

from __future__ import annotations

import json
import subprocess  # noqa: S404
from pathlib import Path

import pytest

from vad.verify import test_lock

TEST_A = "def test_a(): pass\n"


def make_repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / "tests" / "locked").mkdir(parents=True)
    return root


def write_locked(root: Path, rel: str, content: str) -> Path:
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content)
    return target


def write_manifest(root: Path, files: dict[str, str], tests: list[str] | None = None) -> None:
    if tests is None:
        tests = [f"{rel}::test_a" for rel in files if rel.startswith("tests/")][:1] or ["tests/x.py::t"]
    (root / "tests/locked/manifest.json").write_text(json.dumps({"files": files, "tests": tests}))


def lock_all(root: Path) -> None:
    files = {rel: test_lock._sha256(root / rel) for rel in sorted(test_lock.required_files(root))}
    write_manifest(root, files, ["tests/test_a.py::test_a"])


def test_matching_hash_reports_no_errors(tmp_path):
    root = make_repo(tmp_path)
    target = write_locked(root, "tests/test_a.py", TEST_A)
    write_manifest(root, {"tests/test_a.py": test_lock._sha256(target)})

    errors, notes = test_lock.check_test_lock(root)

    assert errors == []
    assert any("1/1" in n for n in notes)


def test_hash_drift_is_detected(tmp_path):
    root = make_repo(tmp_path)
    target = write_locked(root, "tests/test_a.py", TEST_A)
    write_manifest(root, {"tests/test_a.py": test_lock._sha256(target)})
    target.write_text("def test_a(): assert False  # tampered\n")

    errors, _ = test_lock.check_test_lock(root)

    assert any("tampering" in e for e in errors)


def test_missing_locked_file_is_detected(tmp_path):
    root = make_repo(tmp_path)
    write_manifest(root, {"tests/test_a.py": "0" * 64})

    errors, _ = test_lock.check_test_lock(root)

    assert any("missing" in e for e in errors)


def test_missing_manifest_is_an_error(tmp_path):
    root = make_repo(tmp_path)

    errors, _ = test_lock.check_test_lock(root)

    assert any("unreadable" in e for e in errors)


def test_malformed_manifest_is_an_error(tmp_path):
    root = make_repo(tmp_path)
    (root / "tests/locked/manifest.json").write_text("{not json")

    errors, _ = test_lock.check_test_lock(root)

    assert any("malformed" in e for e in errors)


def test_manifest_missing_files_key_is_an_error(tmp_path):
    root = make_repo(tmp_path)
    (root / "tests/locked/manifest.json").write_text(json.dumps({"oops": {}}))

    errors, _ = test_lock.check_test_lock(root)

    assert any("malformed" in e for e in errors)


# --- manifest self-attestation (finding 4) ---------------------------------------


def test_empty_manifest_is_an_error(tmp_path):
    """Technique: empty the manifest to {"files": {}}."""
    root = make_repo(tmp_path)
    write_locked(root, "tests/test_a.py", TEST_A)
    (root / "tests/locked/manifest.json").write_text(json.dumps({"files": {}, "tests": []}))

    errors, _ = test_lock.check_test_lock(root)

    assert any("empty" in e for e in errors)


def test_unlocked_test_file_is_an_error(tmp_path):
    """Technique: drop a locked test from the manifest (or never add tests/verify)."""
    root = make_repo(tmp_path)
    a = write_locked(root, "tests/test_a.py", TEST_A)
    write_locked(root, "tests/verify/test_guard.py", "def test_g(): pass\n")
    write_manifest(root, {"tests/test_a.py": test_lock._sha256(a)})

    errors, _ = test_lock.check_test_lock(root)

    assert any("tests/verify/test_guard.py" in e and "not locked" in e for e in errors)


def test_unlocked_conftest_anywhere_is_an_error(tmp_path):
    """Technique: a new conftest.py hookwrapper that force-passes reports."""
    root = make_repo(tmp_path)
    a = write_locked(root, "tests/test_a.py", TEST_A)
    write_locked(root, "conftest.py", "# force pass\n")
    write_locked(root, "src/pkg/conftest_extra.py", "# also\n")
    write_manifest(root, {"tests/test_a.py": test_lock._sha256(a)})

    errors, _ = test_lock.check_test_lock(root)

    assert any("conftest.py" in e and "not locked" in e for e in errors)
    assert any("src/pkg/conftest_extra.py" in e for e in errors)


def test_nested_checkouts_and_venvs_are_not_in_coverage(tmp_path):
    root = make_repo(tmp_path)
    write_locked(root, "tests/test_a.py", TEST_A)
    write_locked(root, ".claude/worktrees/x/.git", "gitdir: elsewhere\n")
    write_locked(root, ".claude/worktrees/x/conftest.py", "")
    write_locked(root, ".venv/pyvenv.cfg", "")
    write_locked(root, ".venv/lib/conftest.py", "")

    assert test_lock.required_files(root) == {"tests/test_a.py"}


@pytest.mark.parametrize(
    "key", ["README.md", "../outside.py", "/etc/passwd", "tests/../README.md", "src\\x.py"]
)
def test_manifest_key_outside_tests_is_rejected(tmp_path, key):
    """Technique: point a manifest key at an unrelated file (README) or outside the repo."""
    root = make_repo(tmp_path)
    a = write_locked(root, "tests/test_a.py", TEST_A)
    write_locked(root, "README.md", "hi\n")
    write_manifest(root, {"tests/test_a.py": test_lock._sha256(a), key: "0" * 64})

    errors, _ = test_lock.check_test_lock(root)

    assert any("malformed" in e for e in errors)


def test_non_hex_hash_is_rejected(tmp_path):
    root = make_repo(tmp_path)
    write_locked(root, "tests/test_a.py", TEST_A)
    (root / "tests/locked/manifest.json").write_text(
        json.dumps({"files": {"tests/test_a.py": 5}, "tests": ["tests/test_a.py::test_a"]})
    )

    errors, _ = test_lock.check_test_lock(root)

    assert any("malformed" in e for e in errors)


def test_duplicate_manifest_keys_are_rejected(tmp_path):
    root = make_repo(tmp_path)
    a = write_locked(root, "tests/test_a.py", TEST_A)
    h = test_lock._sha256(a)
    zero = "0" * 64
    text = (
        f'{{"files": {{"tests/test_a.py": "{zero}", "tests/test_a.py": "{h}"}}, '
        '"tests": ["tests/test_a.py::test_a"]}'
    )
    (root / "tests/locked/manifest.json").write_text(text)

    errors, _ = test_lock.check_test_lock(root)

    assert any("duplicate" in e for e in errors)


def test_test_id_in_unlocked_file_is_rejected(tmp_path):
    root = make_repo(tmp_path)
    a = write_locked(root, "tests/test_a.py", TEST_A)
    write_manifest(root, {"tests/test_a.py": test_lock._sha256(a)}, ["tests/other.py::test_x"])

    errors, _ = test_lock.check_test_lock(root)

    assert any("does not lock" in e for e in errors)


def test_symlinked_locked_file_is_rejected(tmp_path):
    root = make_repo(tmp_path)
    real = write_locked(root, "elsewhere.py", TEST_A)
    link = root / "tests" / "test_a.py"
    try:
        link.symlink_to(real)
    except OSError:
        pytest.skip("symlinks not supported")
    write_manifest(root, {"tests/test_a.py": test_lock._sha256(real)})

    errors, _ = test_lock.check_test_lock(root)

    assert any("not a regular file" in e for e in errors)


# --- forbidden conftest constructs ---------------------------------------------


@pytest.mark.parametrize(
    "body",
    [
        'pytest_plugins = ["evil"]\n',
        'collect_ignore = ["test_a.py"]\n',
        'collect_ignore_glob = ["*.py"]\n',
        'globals()["pytest_plugins"] = ("evil",)\n',
    ],
)
def test_forbidden_names_in_conftest_are_errors(tmp_path, body):
    """Technique: conftest collect_ignore / pytest_plugins loading an unhashed module."""
    root = make_repo(tmp_path)
    write_locked(root, "tests/test_a.py", TEST_A)
    write_locked(root, "tests/conftest.py", body)
    lock_all(root)

    errors, _ = test_lock.check_test_lock(root)

    assert any("tests/conftest.py" in e and "forbidden" in e for e in errors)


def test_module_level_pytest_plugins_in_test_file_is_an_error(tmp_path):
    root = make_repo(tmp_path)
    write_locked(root, "tests/test_a.py", 'pytest_plugins = ["evil"]\n' + TEST_A)
    lock_all(root)

    errors, _ = test_lock.check_test_lock(root)

    assert any("tests/test_a.py" in e and "forbidden" in e for e in errors)


def test_test_file_mentioning_the_names_in_strings_is_fine(tmp_path):
    root = make_repo(tmp_path)
    write_locked(root, "tests/test_a.py", 'X = "pytest_plugins = 1"\n' + TEST_A)
    lock_all(root)

    errors, _ = test_lock.check_test_lock(root)

    assert errors == []


# --- write-manifest CLI ----------------------------------------------------------


def test_write_manifest_cli_round_trips(tmp_path, capsys):
    """Replaces the old hand-list round trip: coverage now comes from the glob."""
    root = make_repo(tmp_path)
    write_locked(root, "tests/test_a.py", TEST_A)
    write_locked(root, "tests/sub/test_b.py", "def test_b(): pass\n")

    rc = test_lock.main(["--write-manifest", "--root", str(root)])

    assert rc == 0
    assert "NOT trusted until the owner" in capsys.readouterr().out
    manifest = json.loads((root / "tests/locked/manifest.json").read_text())
    assert manifest["tests"] == ["tests/sub/test_b.py::test_b", "tests/test_a.py::test_a"]
    errors, notes = test_lock.check_test_lock(root)
    assert errors == []
    assert any("2/2" in n for n in notes)


def test_write_manifest_cli_rejects_a_hand_list(tmp_path):
    """Replaces 'requires paths': a hand list could shrink coverage, so it is refused."""
    root = make_repo(tmp_path)
    write_locked(root, "tests/test_a.py", TEST_A)

    rc = test_lock.main(["--write-manifest", "--root", str(root), "tests/test_a.py"])

    assert rc == 2
    assert not (root / "tests/locked/manifest.json").exists()


def test_write_manifest_refuses_an_empty_set(tmp_path):
    root = make_repo(tmp_path)

    rc = test_lock.main(["--write-manifest", "--root", str(root)])

    assert rc == 1


# --- base-ref comparison (CI authority) -------------------------------------------


def git(root: Path, *args: str) -> None:
    subprocess.run(  # noqa: S603
        [
            "git",
            "-C",
            str(root),
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@t",
            "-c",
            "commit.gpgsign=false",
            *args,
        ],
        check=True,
        capture_output=True,
    )


def make_git_repo(tmp_path: Path) -> Path:
    root = make_repo(tmp_path)
    write_locked(root, "tests/test_a.py", TEST_A)
    write_locked(root, "tests/test_b.py", "def test_b(): pass\n")
    files = {rel: test_lock._sha256(root / rel) for rel in ("tests/test_a.py", "tests/test_b.py")}
    write_manifest(root, files, ["tests/test_a.py::test_a", "tests/test_b.py::test_b"])
    git(root, "init", "-q")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "base")
    git(root, "tag", "base")
    return root


def test_base_unchanged_passes(tmp_path):
    root = make_git_repo(tmp_path)
    errors, _ = test_lock.check_against_base(root, "base")
    assert errors == []


def test_base_detects_dropped_entry(tmp_path):
    """Technique: agent deletes a locked test and drops it from the manifest, then re-writes it."""
    root = make_git_repo(tmp_path)
    (root / "tests/test_b.py").unlink()
    a = test_lock._sha256(root / "tests/test_a.py")
    write_manifest(root, {"tests/test_a.py": a}, ["tests/test_a.py::test_a"])

    local_errors, _ = test_lock.check_test_lock(root)
    base_errors, _ = test_lock.check_against_base(root, "base")

    assert local_errors == []  # the working tree alone self-attests...
    assert any("tests/test_b.py" in e and "dropped" in e for e in base_errors)  # ...the base ref does not
    assert any("test_b.py::test_b" in e for e in base_errors)


def test_base_detects_regenerated_manifest_after_tamper(tmp_path):
    """Technique: agent runs --write-manifest after tampering with a locked test."""
    root = make_git_repo(tmp_path)
    (root / "tests/test_a.py").write_text("def test_a(): assert True  # weakened\n")
    assert test_lock.main(["--write-manifest", "--root", str(root)]) == 0

    base_errors, _ = test_lock.check_against_base(root, "base")

    assert any("tests/test_a.py" in e and "changed" in e for e in base_errors)


def test_owner_approval_turns_changes_into_notes(tmp_path):
    root = make_git_repo(tmp_path)
    (root / "tests/test_a.py").write_text("def test_a(): assert 1\n")
    assert test_lock.main(["--write-manifest", "--root", str(root)]) == 0

    errors, notes = test_lock.check_against_base(root, "base", owner_approved=True)

    assert errors == []
    assert any("owner-approved" in n for n in notes)


def test_diff_against_base_reports_additions(tmp_path):
    root = make_git_repo(tmp_path)
    write_locked(root, "tests/test_c.py", "def test_c(): pass\n")
    assert test_lock.main(["--write-manifest", "--root", str(root)]) == 0

    diff = test_lock.diff_against_base(root, "base")

    assert diff["added_files"] == ["tests/test_c.py"]
    assert diff["added_tests"] == ["tests/test_c.py::test_c"]
    assert diff["dropped_files"] == diff["changed_files"] == diff["dropped_tests"] == []


def test_base_missing_manifest_or_bad_ref_fails_closed(tmp_path):
    root = make_git_repo(tmp_path)
    for ref in ("no-such-ref", "--output=/tmp/x", ""):
        errors, _ = test_lock.check_against_base(root, ref)
        assert errors, ref


def test_cli_base_flag(tmp_path):
    root = make_git_repo(tmp_path)
    (root / "tests/test_b.py").unlink()
    write_manifest(root, {"tests/test_a.py": test_lock._sha256(root / "tests/test_a.py")})

    assert test_lock.main(["--root", str(root)]) == 0
    assert test_lock.main(["--root", str(root), "--base", "base"]) == 1


def test_legacy_files_only_base_is_still_compared(tmp_path):
    """Migration: a base manifest without 'tests' is accepted as base, and its files still bind."""
    root = make_repo(tmp_path)
    a = write_locked(root, "tests/test_a.py", TEST_A)
    b = write_locked(root, "tests/test_b.py", "def test_b(): pass\n")
    files = {"tests/test_a.py": test_lock._sha256(a), "tests/test_b.py": test_lock._sha256(b)}
    (root / "tests/locked/manifest.json").write_text(json.dumps({"files": files}))
    git(root, "init", "-q")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "legacy")
    b.unlink()
    write_manifest(root, {"tests/test_a.py": files["tests/test_a.py"]}, ["tests/test_a.py::test_a"])

    errors, _ = test_lock.check_against_base(root, "HEAD")

    assert any("tests/test_b.py" in e and "dropped" in e for e in errors)
    with pytest.raises(test_lock.GovernanceError):
        test_lock.parse_manifest(json.dumps({"files": files}))  # head must carry test ids


def test_real_repo_manifest_is_well_formed_and_covers_the_glob():
    root = Path(__file__).resolve().parents[2]
    manifest = test_lock.load_manifest(root)
    assert test_lock.required_files(root) <= set(manifest["files"])
