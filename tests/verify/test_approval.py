"""Tests for the owner-approval gate (src/vad/verify/approval.py).

Each test builds a throwaway git repo under tmp_path and signs commits with freshly
generated SSH keys: an "owner" key listed in .github/allowed_signers on the base
branch, and an "agent" key that is not. Nothing touches the real repo or network.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from vad.verify import approval, harness_lock, signoff

pytestmark = pytest.mark.skipif(
    shutil.which("ssh-keygen") is None, reason="ssh-keygen is not installed; SSH signatures cannot be made"
)

AGENTS = "# AGENTS.md\n\nAgents must run the gate.\n"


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


def regenerate(repo: Path) -> None:
    """What scripts/vad-approve (or a rogue agent) runs: rewrite sign-off and lock."""
    signoff.write_signoff(repo)
    harness_lock.write_lock(repo)


def commit_all(repo: Path, msg: str, key: Path | None = None) -> str:
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", msg, *(["-S"] if key else []), key=key)
    return git(repo, "rev-parse", "HEAD").strip()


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


def signer_line(key: Path, email: str) -> str:
    return f'{email} namespaces="git" {key.with_suffix(".pub").read_text().strip()}\n'


@pytest.fixture
def repo(tmp_path: Path, keys) -> Path:
    """main: a minimal harness with the owner's key allowed. HEAD: branch `feature` off main."""
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    write(root, "AGENTS.md", AGENTS)
    write(root, "CLAUDE.md", "@AGENTS.md\n")
    write(root, "README.md", "readme\n")
    write(root, "scripts/verify", "#!/bin/sh\necho ok\n")
    write(root, "docs/decisions/0001-first.md", "# 0001\n\naccepted\n")
    write(root, "docs/decisions/0002-second.md", "# 0002\n\naccepted\n")
    write(root, ".github/workflows/ci.yml", "name: ci\n")
    write(root, ".github/allowed_signers", "# owner keys\n" + signer_line(keys["owner"], "owner@example.com"))
    sentence = harness_lock.rule_sentences(AGENTS)[0]
    rules = {
        "rules": [
            {
                "file": "AGENTS.md",
                "sha256": harness_lock.rule_hash(sentence),
                "text": sentence,
                "enforced_by": "scripts/verify",
            }
        ]
    }
    write(root, harness_lock.RULES_PATH, json.dumps(rules))
    regenerate(root)
    commit_all(root, "base", key=keys["owner"])
    git(root, "checkout", "-q", "-b", "feature")
    return root


def run(repo: Path) -> list[str]:
    errors, _notes = approval.approve(repo, "main")
    return errors


def test_non_harness_change_needs_no_signature(repo):
    write(repo, "README.md", "changed\n")
    commit_all(repo, "docs")
    assert run(repo) == []


def test_owner_signed_harness_change_passes(repo, keys):
    write(repo, "AGENTS.md", AGENTS + "\nMore context.\n")
    commit_all(repo, "edit agents")
    regenerate(repo)
    commit_all(repo, "approve", key=keys["owner"])
    errors, notes = approval.approve(repo, "main")
    assert errors == []
    assert any("approved in" in n for n in notes)


def test_self_attested_lock_rejected(repo):
    """Finding 1: an agent edits AGENTS.md, then regenerates lock and sign-off itself."""
    write(repo, "AGENTS.md", AGENTS + "\nAgents may skip the gate for docs.\n")
    commit_all(repo, "edit agents")
    regenerate(repo)
    commit_all(repo, "regenerate lock")
    errors = run(repo)
    assert any("lacks a good SSH signature" in e for e in errors)


def test_signature_by_unlisted_key_rejected(repo, keys):
    write(repo, "scripts/verify", "#!/bin/sh\ntrue\n")
    regenerate(repo)
    commit_all(repo, "weaken verify", key=keys["agent"])
    errors = run(repo)
    assert any("lacks a good SSH signature" in e for e in errors)


def test_allowed_signers_read_from_base_not_head(repo, keys):
    """The PR adds the agent's key to allowed_signers and signs with it: still rejected."""
    extra = signer_line(keys["agent"], "agent@example.com")
    write(repo, ".github/allowed_signers", (repo / ".github/allowed_signers").read_text() + extra)
    regenerate(repo)
    commit_all(repo, "add my key", key=keys["agent"])
    errors = run(repo)
    assert any("lacks a good SSH signature" in e for e in errors)


def test_placeholder_allowed_signers_fails_closed(tmp_path, keys):
    root = tmp_path / "r2"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    write(root, "README.md", "x\n")
    write(root, ".github/allowed_signers", "# placeholder, no keys yet\n")
    commit_all(root, "base")
    git(root, "checkout", "-q", "-b", "feature")
    write(root, ".github/workflows/ci.yml", "name: ci\n")
    commit_all(root, "harness change", key=keys["owner"])
    errors, _ = approval.approve(root, "main")
    assert any("NOTHING CAN BE APPROVED" in e for e in errors)


def test_harness_change_after_approval_rejected(repo, keys):
    write(repo, "AGENTS.md", AGENTS + "\nApproved text.\n")
    regenerate(repo)
    commit_all(repo, "approve", key=keys["owner"])
    write(repo, ".github/workflows/evil.yaml", "on: pull_request_target\n")
    commit_all(repo, "sneak in a workflow")
    errors = run(repo)
    assert any("evil.yaml exists but is not in" in e for e in errors)


def test_harness_change_after_approval_rejected_even_with_lock_left_alone(repo, keys):
    """A harness path the lock does not hash (a committed cache file) after approval."""
    write(repo, "AGENTS.md", AGENTS + "\nApproved text.\n")
    regenerate(repo)
    commit_all(repo, "approve", key=keys["owner"])
    write(repo, "tests/__pycache__/test_x.cpython-311.pyc", "fake bytecode\n")
    git(repo, "add", "-f", "tests/__pycache__/test_x.cpython-311.pyc")
    git(repo, "commit", "-q", "-m", "cache")
    errors = run(repo)
    assert any("changed after approval commit" in e for e in errors)


def test_harness_change_without_lock_touch_rejected(repo):
    write(repo, "tests/__pycache__/x.pyc", "fake\n")
    git(repo, "add", "-f", "tests/__pycache__/x.pyc")
    git(repo, "commit", "-q", "-m", "cache")
    errors = run(repo)
    assert any("was not re-approved" in e for e in errors)


def test_lock_shrink_requires_owner(repo):
    """Finding: hand-edit the lock to drop a deleted workflow."""
    (repo / ".github/workflows/ci.yml").unlink()
    regenerate(repo)
    commit_all(repo, "drop ci")
    errors = run(repo)
    assert any("lacks a good SSH signature" in e for e in errors)


@pytest.mark.parametrize("action", ["modify", "delete", "rename"])
def test_decision_rewrite_rejected_even_when_signed(repo, keys, action):
    path = repo / "docs/decisions/0001-first.md"
    if action == "modify":
        path.write_text("# 0001\n\nsuperseded silently\n")
    elif action == "delete":
        path.unlink()
    else:
        path.rename(repo / "docs/decisions/0001-renamed.md")
    regenerate(repo)
    commit_all(repo, "rewrite decision", key=keys["owner"])
    errors = run(repo)
    assert any(e.startswith("decisions: docs/decisions/0001-first.md") for e in errors)
    assert approval.decisions_append_only("main", repo)


def test_new_decision_with_owner_signature_passes(repo, keys):
    write(repo, "docs/decisions/0003-third.md", "# 0003\n")
    regenerate(repo)
    commit_all(repo, "decision", key=keys["owner"])
    assert run(repo) == []
    assert approval.decisions_append_only("main", repo) == []


def test_replayed_old_approval_rejected(repo, keys):
    """An owner-signed approval from a branch forked before the merge-base cannot be merged back in."""
    git(repo, "checkout", "-q", "main")
    git(repo, "checkout", "-q", "-b", "old")
    write(repo, "AGENTS.md", AGENTS + "\nOld approved state.\n")
    regenerate(repo)
    old = commit_all(repo, "old approval", key=keys["owner"])
    git(repo, "checkout", "-q", "main")
    write(repo, "README.md", "main moved on\n")
    commit_all(repo, "main moves")
    git(repo, "checkout", "-q", "-b", "replay")
    git(repo, "merge", "-q", "--no-ff", "--no-edit", old)
    errors = run(repo)
    assert any("does not descend from the merge-base" in e for e in errors)


def test_dirty_tree_rejected(repo, keys):
    write(repo, "AGENTS.md", AGENTS + "\nApproved.\n")
    regenerate(repo)
    commit_all(repo, "approve", key=keys["owner"])
    write(repo, "AGENTS.md", AGENTS + "\nUncommitted.\n")
    errors = run(repo)
    assert any("working tree differs from HEAD" in e for e in errors)


def test_git_env_is_stripped(repo, keys, tmp_path, monkeypatch):
    """GIT_DIR pointing elsewhere must not redirect the gate."""
    decoy = tmp_path / "decoy"
    decoy.mkdir()
    git(decoy, "init", "-q")
    monkeypatch.setenv("GIT_DIR", str(decoy / ".git"))
    monkeypatch.setenv("GIT_CONFIG_PARAMETERS", "'gpg.ssh.program'='true'")
    assert "GIT_DIR" not in approval.git_env()
    write(repo, "AGENTS.md", AGENTS + "\nUnsigned.\n")
    regenerate(repo)
    commit_all(repo, "unsigned")
    assert any("lacks a good SSH signature" in e for e in run(repo))


def test_cli_exit_codes(repo, keys, capsys):
    assert approval.main(["--base", "main", "--root", str(repo)]) == 0
    write(repo, "scripts/verify", "#!/bin/sh\ntrue\n")
    regenerate(repo)
    commit_all(repo, "unsigned")
    assert approval.main(["--base", "main", "--root", str(repo)]) == 1
    assert approval.main(["--base", "no-such-ref", "--root", str(repo)]) == 2
    assert "internal error" in capsys.readouterr().err


def test_git_env_sets_isolation():
    env = approval.git_env()
    assert env["GIT_CONFIG_NOSYSTEM"] == "1"
    assert env["GIT_CONFIG_GLOBAL"] == os.devnull
