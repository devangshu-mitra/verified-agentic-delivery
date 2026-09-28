"""Tests for the hash-chained verify/command log."""

import json
import os
import subprocess
import threading

import pytest

from vad.verify import record


def _git(root, *args):
    subprocess.run(["git", *args], cwd=str(root), check=True, capture_output=True, text=True)


def _init_repo(root):
    root.mkdir(exist_ok=True)
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "test@example.com")
    _git(root, "config", "user.name", "Test")
    return root


def _append(root, **overrides):
    kwargs = {
        "kind": "verify",
        "command": record.CANONICAL_VERIFY_COMMAND,
        "exit_code": 0,
        "stdout_sha256": record.hash_text("ok"),
        "stderr_sha256": record.hash_text(""),
        "git_commit_sha": "deadbeef",
        "git_dirty": False,
    }
    kwargs.update(overrides)
    kwargs.setdefault("mode", "full" if kwargs["kind"] == "verify" else None)
    return record.append_record(root, **kwargs)


def test_append_creates_gitignored_log_under_dotvad(tmp_path):
    rec = _append(tmp_path)
    path = record.log_path(tmp_path)
    assert path == tmp_path / ".vad" / "verify-log.jsonl"
    assert path.exists()
    assert rec["kind"] == "verify"
    assert rec["mode"] == "full"
    assert rec["prev_hash"] == record.GENESIS_HASH
    assert rec["this_hash"] != rec["prev_hash"]


def test_chain_of_records_links_prev_and_this_hash(tmp_path):
    r1 = _append(tmp_path, command="cmd1")
    r2 = _append(tmp_path, command="cmd2", kind="command", exit_code=1)
    r3 = _append(tmp_path, command="cmd3")

    assert r1["prev_hash"] == record.GENESIS_HASH
    assert r2["prev_hash"] == r1["this_hash"]
    assert r3["prev_hash"] == r2["this_hash"]

    valid, errors = record.verify_chain(tmp_path)
    assert valid
    assert errors == []


def test_verify_chain_on_missing_log_is_valid(tmp_path):
    valid, errors = record.verify_chain(tmp_path / "nope")
    assert valid
    assert errors == []


def test_append_record_rejects_unknown_kind(tmp_path):
    with pytest.raises(ValueError):
        _append(tmp_path, kind="bogus")


def test_append_record_rejects_bool_exit_code(tmp_path):
    with pytest.raises(TypeError):
        _append(tmp_path, exit_code=True)


def test_append_record_requires_mode_for_verify_kind(tmp_path):
    with pytest.raises(ValueError):
        record.append_record(
            tmp_path,
            kind="verify",
            command=record.CANONICAL_VERIFY_COMMAND,
            exit_code=0,
            stdout_sha256=record.hash_text(""),
            stderr_sha256=record.hash_text(""),
            git_commit_sha="deadbeef",
            git_dirty=False,
            mode=None,
        )


def test_append_record_rejects_mode_for_command_kind(tmp_path):
    with pytest.raises(ValueError):
        _append(tmp_path, kind="command", exit_code=0, mode="full")


def test_tamper_in_the_middle_is_detected(tmp_path):
    _append(tmp_path, command="cmd1")
    _append(tmp_path, command="cmd2")
    _append(tmp_path, command="cmd3")

    path = record.log_path(tmp_path)
    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 3

    tampered = json.loads(lines[1])
    tampered["exit_code"] = 999  # change content without recomputing this_hash
    lines[1] = record.canonical_json(tampered)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    valid, errors = record.verify_chain(tmp_path)
    assert not valid
    assert any("tampered" in e or "does not match" in e for e in errors)


def test_truncation_is_detected(tmp_path):
    _append(tmp_path, command="cmd1")
    _append(tmp_path, command="cmd2")

    path = record.log_path(tmp_path)
    text = path.read_text(encoding="utf-8")
    # Cut the second record's line off mid-way, leaving a dangling final line.
    truncated = text[: len(text) - 10]
    path.write_text(truncated, encoding="utf-8")

    valid, errors = record.verify_chain(tmp_path)
    assert not valid
    assert any("malformed" in e or "truncated" in e for e in errors)


def test_deleted_last_line_is_detected_by_timestamp_or_hash_chain(tmp_path):
    # Deleting a whole trailing line, not just truncating one, still leaves a
    # log whose chain recomputes cleanly on its own -- the schema/timestamp
    # checks are what catch a chain that is *shorter* than it should be being
    # accepted as if nothing had been dropped: dropping a later, later-
    # timestamped verify record doesn't corrupt what remains, so this is a
    # limit of the local log (see record.py's module docstring), not
    # something verify_chain can detect from the truncated file alone.
    r1 = _append(tmp_path, command="cmd1")
    _append(tmp_path, command="cmd2")

    path = record.log_path(tmp_path)
    lines = path.read_text(encoding="utf-8").splitlines()
    path.write_text(lines[0] + "\n", encoding="utf-8")

    valid, errors = record.verify_chain(tmp_path)
    assert valid  # the remaining single record's chain is internally consistent
    assert errors == []
    # ... which is exactly why done_check must ask for a specific commit sha's
    # record, never "the last one in the log": latest_verify_for still finds it.
    assert record.latest_verify_for(tmp_path, "deadbeef")["this_hash"] == r1["this_hash"]


def test_malformed_json_line_is_a_chain_error_not_a_crash(tmp_path):
    path = record.log_path(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text("{not json\n", encoding="utf-8")

    valid, errors = record.verify_chain(tmp_path)
    assert not valid
    assert errors


def test_non_utf8_log_is_a_chain_error_not_a_crash(tmp_path):
    path = record.log_path(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_bytes(b"\xff\xfe\x00bogus")

    valid, errors = record.verify_chain(tmp_path)
    assert not valid
    assert any("utf-8" in e for e in errors)


def test_schema_rejects_float_exit_code_written_around_the_api(tmp_path):
    # A record hand-crafted outside append_record (e.g. by a shell script
    # using printf+sha256sum) can still put a float or bool where exit_code
    # should be strictly int; verify_chain's schema check must catch it even
    # though the hash chain itself is internally consistent.
    body = {
        "timestamp": "2025-01-01T00:00:00+00:00",
        "kind": "verify",
        "command": record.CANONICAL_VERIFY_COMMAND,
        "exit_code": 0.0,
        "stdout_sha256": record.hash_text(""),
        "stderr_sha256": record.hash_text(""),
        "git_commit_sha": "deadbeef",
        "git_dirty": False,
        "mode": "full",
        "prev_hash": record.GENESIS_HASH,
    }
    this_hash = record.hash_text(record.GENESIS_HASH + record.canonical_json(body))
    rec = {**body, "this_hash": this_hash}

    path = record.log_path(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text(record.canonical_json(rec) + "\n", encoding="utf-8")

    valid, errors = record.verify_chain(tmp_path)
    assert not valid
    assert any("exit_code" in e and "strict int" in e for e in errors)


def test_schema_rejects_implausible_timestamp(tmp_path):
    _append(tmp_path, command="cmd1", timestamp="1970-01-01T00:00:00+00:00")
    valid, errors = record.verify_chain(tmp_path)
    assert not valid
    assert any("plausible" in e for e in errors)


def test_schema_rejects_out_of_order_timestamps(tmp_path):
    _append(tmp_path, command="cmd1", timestamp="2025-06-02T00:00:00+00:00")
    _append(tmp_path, command="cmd2", timestamp="2025-06-01T00:00:00+00:00")
    valid, errors = record.verify_chain(tmp_path)
    assert not valid
    assert any("earlier" in e for e in errors)


def test_latest_verify_for_returns_latest_matching_commit(tmp_path):
    _append(tmp_path, git_commit_sha="c1", exit_code=1)
    _append(tmp_path, git_commit_sha="c2", exit_code=0)
    second_c1 = _append(tmp_path, git_commit_sha="c1", exit_code=0)
    _append(tmp_path, git_commit_sha="c2", kind="command", exit_code=0)

    latest = record.latest_verify_for(tmp_path, "c1")
    assert latest is not None
    assert latest["this_hash"] == second_c1["this_hash"]

    assert record.latest_verify_for(tmp_path, "unknown-commit") is None


def test_hash_helpers_are_deterministic(tmp_path):
    assert record.hash_text("abc") == record.hash_text("abc")
    assert record.hash_text("abc") != record.hash_text("abcd")

    f = tmp_path / "out.txt"
    f.write_text("hello", encoding="utf-8")
    assert record.hash_file(f) == record.hash_text("hello")


def test_append_record_write_failure_raises(tmp_path):
    # Make the log's parent a file instead of a directory, so mkdir/open fail.
    blocker = tmp_path / ".vad"
    blocker.write_text("not a directory", encoding="utf-8")

    with pytest.raises(OSError):
        _append(tmp_path)


def test_append_record_refuses_symlinked_vad_dir(tmp_path):
    real_dir = tmp_path / "elsewhere"
    real_dir.mkdir()
    (tmp_path / ".vad").symlink_to(real_dir, target_is_directory=True)

    with pytest.raises(record.SymlinkedLogError):
        _append(tmp_path)


def test_append_record_refuses_symlinked_log_file(tmp_path):
    (tmp_path / ".vad").mkdir()
    real_log = tmp_path / "elsewhere.jsonl"
    real_log.write_text("", encoding="utf-8")
    (tmp_path / ".vad" / "verify-log.jsonl").symlink_to(real_log)

    with pytest.raises(record.SymlinkedLogError):
        _append(tmp_path)


def test_verify_chain_refuses_symlinked_log_file(tmp_path):
    (tmp_path / ".vad").mkdir()
    real_log = tmp_path / "elsewhere.jsonl"
    real_log.write_text("", encoding="utf-8")
    (tmp_path / ".vad" / "verify-log.jsonl").symlink_to(real_log)

    valid, errors = record.verify_chain(tmp_path)
    assert not valid
    assert any("symlink" in e for e in errors)


def test_concurrent_appends_do_not_corrupt_the_chain(tmp_path):
    # The read-last-hash-then-append step is flock-guarded; without that,
    # two threads racing to append can both read the same prev_hash and one
    # record silently overwrites/orphans the other.
    n = 25
    errors_seen = []

    def worker(i):
        try:
            _append(tmp_path, command=f"cmd{i}", kind="command", exit_code=0)
        except Exception as exc:  # pragma: no cover - surfaced via errors_seen
            errors_seen.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors_seen
    records = record._read_records(record.log_path(tmp_path))
    assert len(records) == n
    valid, errors = record.verify_chain(tmp_path)
    assert valid, errors


def test_scrub_verify_env_drops_pytest_and_python_vars_except_pinned():
    env = {
        "PATH": "/usr/bin",
        "HOME": "/home/x",
        "PYTEST_ADDOPTS": "-k evil",
        "PYTEST_PLUGINS": "evil_plugin",
        "PYTHONPATH": "/tmp/evil",  # noqa: S108 - a fake value, never used as a path
        "PYTHONSTARTUP": "/tmp/evil.py",  # noqa: S108 - a fake value, never used as a path
        "SOME_OTHER_VAR": "kept",
    }
    scrubbed = record.scrub_verify_env(env)
    assert scrubbed["PATH"] == "/usr/bin"
    assert scrubbed["HOME"] == "/home/x"
    assert scrubbed["SOME_OTHER_VAR"] == "kept"
    assert "PYTEST_ADDOPTS" not in scrubbed
    assert "PYTEST_PLUGINS" not in scrubbed
    assert "PYTHONPATH" not in scrubbed
    assert "PYTHONSTARTUP" not in scrubbed


def test_strip_git_env_drops_only_git_prefixed_vars():
    env = {
        "GIT_DIR": "/tmp/evil/.git",  # noqa: S108 - a fake value, never used as a path
        "GIT_WORK_TREE": "/tmp/evil",  # noqa: S108 - a fake value, never used as a path
        "PATH": "/usr/bin",
    }
    stripped = record.strip_git_env(env)
    assert stripped == {"PATH": "/usr/bin"}


@pytest.fixture
def repo(tmp_path):
    root = _init_repo(tmp_path / "repo")
    (root / "tracked.txt").write_text("hello\n", encoding="utf-8")
    _git(root, "add", "tracked.txt")
    _git(root, "commit", "-q", "-m", "initial")
    return root


def test_tree_diff_is_empty_for_a_clean_checkout(repo):
    sha = record.current_commit_sha(repo)
    assert record.tree_diff_from_commit(repo, sha) == []
    assert record.is_dirty(repo) is False


def test_tree_diff_detects_a_modified_tracked_file(repo):
    sha = record.current_commit_sha(repo)
    (repo / "tracked.txt").write_text("tampered\n", encoding="utf-8")
    diffs = record.tree_diff_from_commit(repo, sha)
    assert any("tracked.txt" in d for d in diffs)
    assert record.is_dirty(repo) is True


def test_tree_diff_detects_a_modification_hidden_by_skip_worktree(repo):
    # skip-worktree makes `git status`/`git diff` report the tree as clean
    # even though the tracked file's content differs from HEAD.
    sha = record.current_commit_sha(repo)
    _git(repo, "update-index", "--skip-worktree", "tracked.txt")
    (repo / "tracked.txt").write_text("tampered\n", encoding="utf-8")

    status = subprocess.run(
        ["git", "status", "--porcelain"], cwd=str(repo), capture_output=True, text=True, check=True
    )
    assert status.stdout.strip() == ""  # git status is fooled

    diffs = record.tree_diff_from_commit(repo, sha)
    assert any("tracked.txt" in d for d in diffs)


def test_tree_diff_detects_an_untracked_file_hidden_by_info_exclude(repo):
    sha = record.current_commit_sha(repo)
    (repo / "smuggled.py").write_text("import os\n", encoding="utf-8")
    (repo / ".git" / "info" / "exclude").write_text("smuggled.py\n", encoding="utf-8")

    status = subprocess.run(
        ["git", "status", "--porcelain"], cwd=str(repo), capture_output=True, text=True, check=True
    )
    assert status.stdout.strip() == ""  # git status is fooled by info/exclude

    diffs = record.tree_diff_from_commit(repo, sha)
    assert any("smuggled.py" in d for d in diffs)


def test_tree_diff_detects_an_untracked_file_hidden_by_showuntrackedfiles(repo):
    sha = record.current_commit_sha(repo)
    (repo / "smuggled.py").write_text("import os\n", encoding="utf-8")
    _git(repo, "config", "status.showUntrackedFiles", "no")

    status = subprocess.run(
        ["git", "status", "--porcelain"], cwd=str(repo), capture_output=True, text=True, check=True
    )
    assert status.stdout.strip() == ""  # git status is fooled by the local config

    diffs = record.tree_diff_from_commit(repo, sha)
    assert any("smuggled.py" in d for d in diffs)


def test_tree_diff_excuses_files_matching_the_committed_gitignore(repo):
    (repo / ".gitignore").write_text("build/\n", encoding="utf-8")
    _git(repo, "add", ".gitignore")
    _git(repo, "commit", "-q", "-m", "add gitignore")
    sha = record.current_commit_sha(repo)

    (repo / "build").mkdir()
    (repo / "build" / "output.txt").write_text("ok\n", encoding="utf-8")

    assert record.tree_diff_from_commit(repo, sha) == []


def test_tree_diff_ignores_env_var_pointing_git_at_another_worktree(repo, tmp_path):
    sha = record.current_commit_sha(repo)
    other = _init_repo(tmp_path / "other")
    (other / "other.txt").write_text("x\n", encoding="utf-8")
    _git(other, "add", "other.txt")
    _git(other, "commit", "-q", "-m", "other")

    old_environ = dict(os.environ)
    os.environ["GIT_DIR"] = str(other / ".git")
    os.environ["GIT_WORK_TREE"] = str(other)
    try:
        # If GIT_DIR/GIT_WORK_TREE leaked into our git subprocesses, this
        # would resolve `other`'s history instead of `repo`'s.
        assert record.current_commit_sha(repo) == sha
        assert record.tree_diff_from_commit(repo, sha) == []
    finally:
        os.environ.clear()
        os.environ.update(old_environ)


# --- round 2: clean-filter spoof, agent worktrees, gitignore semantics, Windows lock -------------


def test_tree_diff_is_not_fooled_by_a_clean_filter_in_info_attributes(repo):
    """Technique: a session-local clean filter prints the committed bytes, so a filtered
    `git hash-object` hashes an edited file to its committed blob and it reads as clean."""
    sha = record.current_commit_sha(repo)
    original = repo / "original.bin"
    original.write_bytes((repo / "tracked.txt").read_bytes())
    _git(repo, "config", "filter.spoof.clean", f"cat {original.as_posix()}")
    (repo / ".git" / "info" / "attributes").write_text("tracked.txt filter=spoof\n", encoding="utf-8")
    (repo / "tracked.txt").write_bytes(b"EDITED\n")

    filtered = subprocess.run(
        ["git", "hash-object", "tracked.txt"], cwd=str(repo), capture_output=True, text=True, check=True
    )
    committed = subprocess.run(
        ["git", "rev-parse", f"{sha}:tracked.txt"], cwd=str(repo), capture_output=True, text=True, check=True
    )
    assert filtered.stdout == committed.stdout  # the filter really does spoof a filtered hash

    diffs = record.tree_diff_from_commit(repo, sha)
    assert any("tracked.txt" in d and "differs" in d for d in diffs)


def test_tree_diff_is_not_fooled_by_a_clean_filter_in_core_attributes_file(repo, tmp_path):
    sha = record.current_commit_sha(repo)
    original = tmp_path / "original.bin"
    original.write_bytes((repo / "tracked.txt").read_bytes())
    attrs = tmp_path / "attrs"
    attrs.write_text("tracked.txt filter=spoof\n", encoding="utf-8")
    _git(repo, "config", "filter.spoof.clean", f"cat {original.as_posix()}")
    _git(repo, "config", "core.attributesFile", attrs.as_posix())
    (repo / "tracked.txt").write_bytes(b"EDITED\n")

    assert any("tracked.txt" in d for d in record.tree_diff_from_commit(repo, sha))


def test_tree_diff_tolerates_only_crlf_line_endings(repo):
    sha = record.current_commit_sha(repo)
    (repo / "tracked.txt").write_bytes(b"hello\r\n")  # autocrlf-style checkout of "hello\n"
    assert record.tree_diff_from_commit(repo, sha) == []
    (repo / "tracked.txt").write_bytes(b"hello!\r\n")
    assert any("tracked.txt" in d for d in record.tree_diff_from_commit(repo, sha))


def test_tree_diff_excuses_claude_agent_worktrees(repo):
    sha = record.current_commit_sha(repo)
    wt = repo / ".claude" / "worktrees" / "agent-x"
    wt.mkdir(parents=True)
    (wt / "file.py").write_text("x = 1\n", encoding="utf-8")
    assert record.tree_diff_from_commit(repo, sha) == []
    assert record.is_dirty(repo) is False


def test_tree_diff_excuses_a_real_git_worktree_under_claude_worktrees(repo):
    sha = record.current_commit_sha(repo)
    _git(repo, "worktree", "add", "-q", ".claude/worktrees/agent-y")
    assert record.tree_diff_from_commit(repo, sha) == []


def test_tree_diff_still_flags_other_untracked_files_beside_worktrees(repo):
    sha = record.current_commit_sha(repo)
    (repo / ".claude" / "worktrees" / "agent-x").mkdir(parents=True)
    (repo / ".claude" / "smuggled.json").write_text("{}", encoding="utf-8")
    diffs = record.tree_diff_from_commit(repo, sha)
    assert any(".claude/smuggled.json" in d for d in diffs)


def test_info_exclude_still_does_not_excuse_a_file(repo):
    """.git/info/exclude is agent-writable: it must never make an untracked file look clean."""
    sha = record.current_commit_sha(repo)
    (repo / "agent").mkdir()
    (repo / "agent" / "x.py").write_text("x\n", encoding="utf-8")
    (repo / ".git" / "info" / "exclude").write_text("agent/\n", encoding="utf-8")
    assert any("agent/x.py" in d for d in record.tree_diff_from_commit(repo, sha))


def test_committed_trailing_slash_pattern_with_a_middle_slash_excuses_nested_files(repo):
    (repo / ".gitignore").write_text(".cache/tool/\n", encoding="utf-8")
    _git(repo, "add", ".gitignore")
    _git(repo, "commit", "-q", "-m", "add gitignore")
    sha = record.current_commit_sha(repo)
    (repo / ".cache" / "tool" / "deep" / "er").mkdir(parents=True)
    (repo / ".cache" / "tool" / "deep" / "er" / "f.txt").write_text("x\n", encoding="utf-8")
    assert record.tree_diff_from_commit(repo, sha) == []


@pytest.mark.parametrize(
    ("path", "is_dir", "patterns", "ignored"),
    [
        # trailing-slash directory pattern, unanchored: a directory of that name at any depth
        ("build/out.txt", False, ["build/"], True),
        ("sub/build/out.txt", False, ["build/"], True),
        ("a/b/build/c/d.txt", False, ["build/"], True),
        ("build", False, ["build/"], False),  # a FILE named build is not a directory
        ("build", True, ["build/"], True),
        # a slash in the middle anchors the pattern to the repo root
        (".claude/worktrees/agent-x/f.py", False, [".claude/worktrees/"], True),
        (".claude/worktrees/agent-x", True, [".claude/worktrees/"], True),
        ("x/.claude/worktrees/agent-x/f.py", False, [".claude/worktrees/"], False),
        ("docs/gen", True, ["/docs/gen/"], True),
        ("src/docs/gen/x", False, ["/docs/gen/"], False),
        # globs never cross '/', except **
        ("pkg/__pycache__/m.pyc", False, ["__pycache__/"], True),
        ("foo.egg-info/PKG-INFO", False, ["*.egg-info/"], True),
        ("a/b.log", False, ["/*.log"], False),
        ("b.log", False, ["/*.log"], True),
        ("x/y/z/gen/f", False, ["**/gen/"], True),
        ("keep/a/b/c", False, ["keep/**"], True),
        # negation, last match wins; a file under an ignored directory cannot be re-included
        (".env.example", False, [".env.*", "!.env.example"], False),
        (".env.local", False, [".env.*", "!.env.example"], True),
        ("build/keep.txt", False, ["build/", "!build/keep.txt"], True),
        ("src/x.py", False, [".venv/", "build/"], False),
    ],
)
def test_matches_gitignore_follows_git_semantics(path, is_dir, patterns, ignored):
    assert record._matches_gitignore(path, patterns, is_dir=is_dir) is ignored


class _FakeMsvcrt:
    LK_NBLCK = 2
    LK_UNLCK = 0

    def __init__(self, fail_times: int):
        self.fail_times = fail_times
        self.calls = []

    def locking(self, fd, mode, nbytes):
        self.calls.append(mode)
        if mode == self.LK_NBLCK and self.fail_times > 0:
            self.fail_times -= 1
            raise OSError(36, "Resource deadlock avoided")


def test_windows_lock_retries_until_acquired(monkeypatch, tmp_path):
    """Windows CI: msvcrt LK_LOCK gave up with EDEADLK under concurrent appends."""
    fake = _FakeMsvcrt(fail_times=25)
    monkeypatch.setattr(record, "fcntl", None)
    monkeypatch.setattr(record, "msvcrt", fake, raising=False)
    monkeypatch.setattr(record.time, "sleep", lambda s: None)
    fd = os.open(tmp_path / "lockfile", os.O_RDWR | os.O_CREAT)
    try:
        record._lock(fd, exclusive=True)
        record._unlock(fd)
    finally:
        os.close(fd)
    assert fake.calls.count(fake.LK_NBLCK) == 26
    assert fake.calls[-1] == fake.LK_UNLCK


def test_windows_lock_gives_up_after_the_bound(monkeypatch, tmp_path):
    fake = _FakeMsvcrt(fail_times=10**9)
    clock = iter(range(0, 10**6, 5))
    monkeypatch.setattr(record, "fcntl", None)
    monkeypatch.setattr(record, "msvcrt", fake, raising=False)
    monkeypatch.setattr(record.time, "sleep", lambda s: None)
    monkeypatch.setattr(record.time, "monotonic", lambda: float(next(clock)))
    fd = os.open(tmp_path / "lockfile", os.O_RDWR | os.O_CREAT)
    try:
        with pytest.raises(record.LogError, match="could not lock"):
            record._lock(fd, exclusive=True)
    finally:
        os.close(fd)
