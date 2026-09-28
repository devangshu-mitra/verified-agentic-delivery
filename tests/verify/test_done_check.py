"""Tests for done_check: what the local log can (and cannot) corroborate."""

import subprocess

import pytest

from vad.verify import done_check, record


def _git(root, *args):
    subprocess.run(["git", *args], cwd=str(root), check=True, capture_output=True, text=True)


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "test@example.com")
    _git(root, "config", "user.name", "Test")
    (root / "README.md").write_text("hello\n", encoding="utf-8")
    _git(root, "add", "README.md")
    _git(root, "commit", "-q", "-m", "initial")
    return root


def _commit(root, name, content):
    (root / name).write_text(content, encoding="utf-8")
    _git(root, "add", name)
    _git(root, "commit", "-q", "-m", f"add {name}")


def _head(root):
    sha = record.current_commit_sha(root)
    assert sha is not None
    return sha


def _append_verify(root, *, exit_code, git_dirty, commit_sha=None, mode="full", command=None):
    return record.append_record(
        root,
        kind="verify",
        command=command or record.CANONICAL_VERIFY_COMMAND,
        exit_code=exit_code,
        stdout_sha256=record.hash_text("out"),
        stderr_sha256=record.hash_text(""),
        git_commit_sha=commit_sha if commit_sha is not None else _head(root),
        git_dirty=git_dirty,
        mode=mode,
    )


def test_missing_record_for_the_given_commit_is_an_error(repo):
    errors, notes = done_check.check(repo, _head(repo))
    assert errors
    assert any("no verify record" in e for e in errors)
    assert notes == []


def test_clean_passing_full_record_for_the_given_commit_is_accepted(repo):
    _append_verify(repo, exit_code=0, git_dirty=False)
    errors, notes = done_check.check(repo, _head(repo))
    assert errors == []
    assert notes


def test_dirty_tree_record_is_not_accepted(repo):
    _append_verify(repo, exit_code=0, git_dirty=True)
    errors, notes = done_check.check(repo, _head(repo))
    assert errors
    assert any("dirty" in e for e in errors)


def test_failing_verify_is_not_accepted(repo):
    _append_verify(repo, exit_code=1, git_dirty=False)
    errors, notes = done_check.check(repo, _head(repo))
    assert errors
    assert any("exit_code" in e for e in errors)


def test_record_for_a_different_commit_does_not_count(repo):
    _append_verify(repo, exit_code=0, git_dirty=False, commit_sha="0" * 40)
    errors, notes = done_check.check(repo, _head(repo))
    assert errors
    assert any("no verify record" in e for e in errors)


def test_broken_chain_is_an_error_even_with_a_good_looking_record(repo):
    _append_verify(repo, exit_code=0, git_dirty=False)
    path = record.log_path(repo)
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace('"exit_code":0', '"exit_code":0,"tampered":1', 1), encoding="utf-8")

    errors, notes = done_check.check(repo, _head(repo))
    assert errors
    assert any("chain" in e for e in errors)


def test_fast_mode_record_does_not_count_as_done(repo):
    _append_verify(repo, exit_code=0, git_dirty=False, mode="fast")
    errors, notes = done_check.check(repo, _head(repo))
    assert errors
    assert any("mode" in e and "full" in e for e in errors)


def test_non_canonical_command_does_not_count_as_done(repo):
    _append_verify(repo, exit_code=0, git_dirty=False, command="echo not-verify")
    errors, notes = done_check.check(repo, _head(repo))
    assert errors
    assert any("command" in e for e in errors)


def test_empty_commit_sha_is_rejected_without_touching_the_log(repo):
    errors, notes = done_check.check(repo, "")
    assert errors
    assert any("explicit delivered commit sha" in e for e in errors)


def test_unknown_commit_sha_is_rejected(repo):
    _append_verify(repo, exit_code=0, git_dirty=False)
    errors, notes = done_check.check(repo, "not-a-real-commit")
    assert errors
    assert any("does not name a commit" in e for e in errors)


def test_tree_changed_after_recording_is_caught_at_claim_time(repo):
    # The record says exit_code 0 / git_dirty False, but the file was edited
    # after that record was written -- done_check must re-check content now,
    # not trust the stored flag.
    _append_verify(repo, exit_code=0, git_dirty=False)
    (repo / "README.md").write_text("edited after recording\n", encoding="utf-8")

    errors, notes = done_check.check(repo, _head(repo))
    assert errors
    assert any("no longer matches" in e for e in errors)


def test_detaching_to_an_older_verified_commit_does_not_clear_a_newer_broken_tip(repo):
    # c1 is verified; c2 (the actual delivered tip) is not. Checking HEAD out
    # to c1 must not make done_check(c2) pass just because *something*
    # verified is currently checked out -- the caller names the commit it
    # actually cares about.
    c1 = _head(repo)
    _append_verify(repo, exit_code=0, git_dirty=False, commit_sha=c1)
    _commit(repo, "second.txt", "more work, never verified\n")
    c2 = _head(repo)
    assert c2 != c1

    _git(repo, "checkout", "-q", c1)
    assert _head(repo) == c1

    errors, notes = done_check.check(repo, c2)
    assert errors  # no verify record for c2, and/or the tree no longer matches it
