"""Tests for `approval --test-lock` (decision 0013): the owner's verified signature is what
lets a change to a locked test pass the base comparison, and nothing else does.

Like test_approval.py, each test builds a throwaway git repo under tmp_path and signs with
freshly generated SSH keys. Nothing touches the real repo or network.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from vad.verify import approval, harness_lock, signoff, test_lock

pytestmark = pytest.mark.skipif(
    shutil.which("ssh-keygen") is None, reason="ssh-keygen is not installed; SSH signatures cannot be made"
)

AGENTS = "# AGENTS.md\n\nAgents must run the gate.\n"
LOCKED_TEST = "tests/test_x.py"
TEST_V1 = "def test_x():\n    assert 1 + 1 == 2\n"
TEST_V2 = "def test_x():\n    assert 2 + 2 == 4\n"


def git(repo: Path, *args: str, key: Path | None = None) -> str:
    cfg = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
    if key is not None:
        keygen = shutil.which("ssh-keygen")
        cfg += ["-c", "gpg.format=ssh", "-c", f"gpg.ssh.program={keygen}", "-c", f"user.signingkey={key}"]
    proc = subprocess.run(
        ["git", *cfg, *args], cwd=repo, env=approval.git_env(), capture_output=True, text=True, check=False
    )
    assert proc.returncode == 0, proc.stderr
    return proc.stdout


def write(repo: Path, rel: str, text: str) -> None:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def write_manifest(repo: Path) -> None:
    """A hand-written manifest; the real writer collects ids with pytest, not needed here."""
    digest = hashlib.sha256((repo / LOCKED_TEST).read_bytes()).hexdigest()
    manifest = {"files": {LOCKED_TEST: digest}, "tests": [f"{LOCKED_TEST}::test_x"]}
    write(repo, test_lock.MANIFEST_POSIX, json.dumps(manifest, indent=2, sort_keys=True) + "\n")


def regenerate(repo: Path) -> None:
    """What scripts/vad-approve (or a rogue agent) runs: rewrite sign-off and lock."""
    signoff.write_signoff(repo)
    harness_lock.write_lock(repo)


def commit_all(repo: Path, msg: str, key: Path | None = None) -> None:
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", msg, *(["-S"] if key else []), key=key)


@pytest.fixture
def keys(tmp_path: Path) -> dict[str, Path]:
    out = {}
    for name in ("owner", "agent"):
        path = tmp_path / "keys" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", name, "-f", str(path)], check=True
        )
        out[name] = path
    return out


@pytest.fixture
def repo(tmp_path: Path, keys) -> Path:
    """main: a minimal harness with one locked test and the owner's key allowed."""
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    write(root, "AGENTS.md", AGENTS)
    write(root, "CLAUDE.md", "@AGENTS.md\n")
    write(root, "scripts/verify", "#!/bin/sh\necho ok\n")
    write(root, "docs/decisions/0001-first.md", "# 0001\n\naccepted\n")
    write(root, ".github/workflows/ci.yml", "name: ci\n")
    pub = keys["owner"].with_suffix(".pub").read_text().strip()
    write(root, ".github/allowed_signers", f'owner@example.com namespaces="git" {pub}\n')
    sentence = harness_lock.rule_sentences(AGENTS)[0]
    rule = {"file": "AGENTS.md", "sha256": harness_lock.rule_hash(sentence), "text": sentence}
    write(root, harness_lock.RULES_PATH, json.dumps({"rules": [{**rule, "enforced_by": "scripts/verify"}]}))
    write(root, LOCKED_TEST, TEST_V1)
    write_manifest(root)
    regenerate(root)
    commit_all(root, "base", key=keys["owner"])
    git(root, "checkout", "-q", "-b", "feature")
    return root


def change_locked_test(repo: Path, key: Path | None) -> None:
    """Edit the locked test, update its manifest entry, then approve with `key` (or unsigned)."""
    write(repo, LOCKED_TEST, TEST_V2)
    write_manifest(repo)
    commit_all(repo, "change locked test")
    regenerate(repo)
    commit_all(repo, "approve", key=key)


def test_unchanged_repo_passes(repo):
    errors, _notes = approval.approve_with_test_lock(repo, "main")
    assert errors == []


def test_owner_signed_locked_test_change_passes(repo, keys):
    change_locked_test(repo, keys["owner"])
    errors, notes = approval.approve_with_test_lock(repo, "main")
    assert errors == []
    assert any("(owner-approved)" in n and "changed its hash" in n for n in notes)


def test_unsigned_locked_test_change_fails(repo):
    change_locked_test(repo, None)
    errors, _notes = approval.approve_with_test_lock(repo, "main")
    assert any("test_lock:" in e and "changed its hash" in e for e in errors)


def test_locked_test_change_signed_by_unlisted_key_fails(repo, keys):
    change_locked_test(repo, keys["agent"])
    errors, _notes = approval.approve_with_test_lock(repo, "main")
    assert any("test_lock:" in e and "changed its hash" in e for e in errors)


def test_any_approval_error_withholds_owner_approval(repo, keys):
    """Signed, but the same change rewrites a decision: the test lock is not owner-approved."""
    write(repo, "docs/decisions/0001-first.md", "# 0001\n\nrewritten\n")
    change_locked_test(repo, keys["owner"])
    errors, _notes = approval.approve_with_test_lock(repo, "main")
    assert any("append-only" in e for e in errors)
    assert any("test_lock:" in e and "changed its hash" in e for e in errors)


def test_head_tree_must_match_its_manifest(repo, keys):
    write(repo, LOCKED_TEST, TEST_V2)  # manifest left at the old hash
    commit_all(repo, "change locked test")
    regenerate(repo)
    commit_all(repo, "approve", key=keys["owner"])
    errors, _notes = approval.approve_with_test_lock(repo, "main")
    assert any("does not match manifest" in e for e in errors)


def test_approve_alone_leaves_the_test_lock_out(repo, keys):
    """Without --test-lock the gate is unchanged: a signed change passes on signatures alone."""
    write(repo, LOCKED_TEST, TEST_V2)  # manifest left at the old hash
    commit_all(repo, "change locked test")
    regenerate(repo)
    commit_all(repo, "approve", key=keys["owner"])
    errors, _notes = approval.approve(repo, "main")
    assert errors == []


def test_cli_test_lock_flag(repo, keys):
    change_locked_test(repo, keys["owner"])
    assert approval.main(["--test-lock", "--base", "main", "--root", str(repo)]) == 0
    write(repo, LOCKED_TEST, TEST_V2 + "\n\ndef test_y():\n    assert True\n")
    write_manifest(repo)
    regenerate(repo)
    commit_all(repo, "unsigned follow-up")
    assert approval.main(["--test-lock", "--base", "main", "--root", str(repo)]) == 1
