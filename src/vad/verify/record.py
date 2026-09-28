"""Append-only, hash-chained JSONL log of verify and command runs.

**This log is local evidence only, for fast in-session feedback. It is not
authoritative.** The agent that runs `scripts/verify` and writes this log is
the same agent whose work is being graded, and it can read and execute this
module's own source -- there is no secret it does not have. A determined
forger can always regenerate the whole hash chain from scratch, run
`record.append_record` directly with fabricated inputs, or delete the log
entirely. The fixes in this module close the *sloppy* ways a record could be
wrong (a stray `--exit-code 0` flag, a truncated last line, a symlinked log
directory, a race between two writers, an implausible timestamp) -- they do
not, and cannot, make a local log adversary-proof. The authoritative evidence
that verify passed is a CI job that checks out the exact delivered commit
fresh and runs `scripts/verify` there; see docs/decisions/ for that design.
`done_check` treats this log accordingly: as one input to look at, not as
proof of anything on its own.

Every `scripts/verify` run (via `scripts/record_verify.py`) and every Bash
tool call (via `hooks/record_command.py`) gets one record appended to
`<root>/.vad/verify-log.jsonl`, gitignored and local to the machine that ran
it.

Each record holds: timestamp, kind ("verify" or "command"), command,
exit_code, mode (kind="verify" only: "full" or "fast"), stdout_sha256,
stderr_sha256, git_commit_sha, git_dirty, prev_hash, this_hash -- where
this_hash = sha256(prev_hash + canonical_json(record without this_hash)).
Recomputing the chain from the first entry (verify_chain) detects any edit,
reordering, or truncation after the fact, and also enforces the record
schema (strict field types, sane/increasing timestamps) so a hand-crafted or
sloppily forged line fails the same way a tampered one does.

A write failure here always raises -- callers (the record_verify wrapper, the
record_command hook) are responsible for turning that into a fail-closed
exit.
"""

from __future__ import annotations

import datetime as dt
import errno
import hashlib
import json
import os
import re
import subprocess
import time
from collections.abc import Mapping
from pathlib import Path

try:  # POSIX
    import fcntl
except ImportError:  # Windows: no fcntl; fall back to msvcrt byte-range locks
    fcntl = None  # type: ignore[assignment]
    import msvcrt

# O_NOFOLLOW does not exist on Windows; there the symlink checks in
# _reject_symlinked (lstat-based) are the only guard.
_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_O_BINARY = getattr(os, "O_BINARY", 0)


# How long a Windows writer waits for the log lock before giving up. msvcrt's own blocking
# mode (LK_LOCK) retries only 10 times, 1 s apart, then raises EDEADLK ("resource deadlock
# avoided") -- which a burst of concurrent appends hits easily -- so we poll LK_NBLCK instead.
_WIN_LOCK_TIMEOUT_S = 30.0
_WIN_LOCK_POLL_S = 0.01


def _lock(fd: int, exclusive: bool) -> None:
    if fcntl is not None:
        fcntl.flock(fd, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
        return
    deadline = time.monotonic() + _WIN_LOCK_TIMEOUT_S
    while True:
        os.lseek(fd, 0, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)  # exclusive only (msvcrt has no shared lock)
            return
        except OSError as exc:
            if time.monotonic() >= deadline:
                raise LogError(
                    f"could not lock the verify log within {_WIN_LOCK_TIMEOUT_S:.0f}s: {exc}"
                ) from exc
            time.sleep(_WIN_LOCK_POLL_S)


def _unlock(fd: int) -> None:
    if fcntl is not None:
        fcntl.flock(fd, fcntl.LOCK_UN)
        return
    os.lseek(fd, 0, os.SEEK_SET)
    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)


LOG_RELATIVE_PATH = Path(".vad") / "verify-log.jsonl"
# Where Claude Code puts agent worktrees (same prefix as harness_lock.WORKTREES_PREFIX). An
# untracked path under it is another checkout, excused like the log's own .vad/ directory.
WORKTREES_PREFIX = ".claude/worktrees/"
GENESIS_HASH = "0" * 64
KINDS = frozenset({"verify", "command"})
MODES = frozenset({"full", "fast"})

# The only command string done_check will accept for a "verify" record that is
# meant to satisfy it. Anyone can still write a record.append_record(kind="verify",
# command="whatever") call directly (see the module docstring: this is local,
# forgeable evidence) -- this constant only stops the laziest forgeries
# ("echo not-verify") and keeps the wrapper honest about what it ran.
CANONICAL_VERIFY_COMMAND = "scripts/verify"

# Timestamps outside this window fail the schema check: a record claiming to
# be from before this project existed, or from further in the future than any
# plausible clock skew, is not a plausible verify run.
_MIN_SANE_TIMESTAMP = dt.datetime(2024, 1, 1, tzinfo=dt.UTC)
_MAX_FUTURE_SKEW = dt.timedelta(days=1)

# Verify-run environment scrubbing (used by scripts/record_verify.py). Kept
# here, not in scripts/record_verify.py, so it is unit-testable without
# spawning a real scripts/verify subprocess.
_ENV_DROP_EXACT = frozenset({"PYTEST_ADDOPTS", "PYTEST_PLUGINS"})
_ENV_DROP_PREFIX = "PYTHON"
_ENV_PINNED: frozenset[str] = frozenset()  # PYTHON*-prefixed names kept anyway; none pinned today

_READ_CHUNK = 1 << 20


class LogError(Exception):
    """The verify log could not be read, or a record fails the strict schema.

    Raised by `verify_chain`'s internals and caught there, turning any decode
    or OS error while reading the log into a chain error rather than an
    unhandled exception -- a corrupt, unreadable, or truncated log is exactly
    the situation `done_check` must fail closed on.
    """


class SymlinkedLogError(LogError):
    """Refuse a `.vad` directory or log file that is (or has become) a symlink.

    A symlinked `.vad` or log file would let the log be swapped for a forged
    one, or point recording at a directory the agent does not actually
    control. Every reader and writer in this module refuses it.
    """


def log_path(root: str | Path) -> Path:
    """The hash-chained log's path under `root`."""
    return Path(root) / LOG_RELATIVE_PATH


def canonical_json(obj: dict) -> str:
    """A deterministic JSON encoding used both to hash and to store records."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def hash_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def hash_text(text: str) -> str:
    return hash_bytes(text.encode("utf-8"))


def hash_file(path: str | Path) -> str:
    return hash_bytes(Path(path).read_bytes())


def scrub_verify_env(base_env: Mapping[str, str]) -> dict[str, str]:
    """The environment scripts/record_verify.py runs `scripts/verify` under.

    Drops `PYTEST_ADDOPTS`/`PYTEST_PLUGINS` (both can silently deselect or
    swap out the tests pytest runs) and every `PYTHON*` variable
    (`PYTHONPATH`, `PYTHONSTARTUP`, `PYTHONDONTWRITEBYTECODE`, ...) except one
    explicitly pinned in `_ENV_PINNED` -- none are pinned today. Does not
    touch `VAD_NO_VENV`; the caller must refuse to run at all when that is
    set (recorded evidence must come from the project's own bootstrapped
    `.venv`), which is a decision to make before ever reaching this scrub.
    """
    env = dict(base_env)
    for key in _ENV_DROP_EXACT:
        env.pop(key, None)
    for key in list(env):
        if key.startswith(_ENV_DROP_PREFIX) and key not in _ENV_PINNED:
            del env[key]
    return env


def strip_git_env(base_env: Mapping[str, str]) -> dict[str, str]:
    """A copy of `base_env` with every `GIT_*` variable removed.

    `GIT_DIR`, `GIT_WORK_TREE`, `GIT_INDEX_FILE`, and friends can point git at
    a different repository, worktree, or index than `root` actually has --
    used to make a dirty tree look clean to a git subprocess. Every git
    subprocess this module spawns uses this.
    """
    return {k: v for k, v in base_env.items() if not k.startswith("GIT_")}


def _run_git(args: list[str], cwd: str | Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        env=strip_git_env(os.environ),
    )


def current_commit_sha(root: str | Path) -> str | None:
    """The current HEAD commit sha, or None if it cannot be determined."""
    try:
        out = _run_git(["rev-parse", "HEAD"], root)
    except OSError:
        return None
    if out.returncode != 0:
        return None
    sha = out.stdout.strip()
    return sha or None


def resolve_commit(root: str | Path, ref: str) -> str | None:
    """Expand `ref` to a full commit sha, or None if it does not name a commit
    object this repository knows about (defends against a caller passing a
    tree-ish, a tag on something other than a commit, or a typo)."""
    try:
        out = _run_git(["rev-parse", "--verify", f"{ref}^{{commit}}"], root)
    except OSError:
        return None
    if out.returncode != 0:
        return None
    sha = out.stdout.strip()
    return sha or None


def _ls_tree(root: str | Path, commit_sha: str) -> dict[str, str]:
    """path -> blob sha for every file `git` tracks at `commit_sha`."""
    out = _run_git(["ls-tree", "-r", "--full-tree", "-z", commit_sha], root)
    if out.returncode != 0:
        raise LogError(f"git ls-tree failed for {commit_sha}: {out.stderr.strip()}")
    entries: dict[str, str] = {}
    for chunk in out.stdout.split("\0"):
        if not chunk:
            continue
        meta, _, path = chunk.partition("\t")
        mode, obj_type, blob_sha = meta.split(" ")
        if obj_type != "blob":
            raise LogError(f"unsupported tree entry type {obj_type!r} for {path!r} (e.g. a submodule)")
        entries[path] = blob_sha
    return entries


def _hash_working_files(root: str | Path, paths: list[str]) -> dict[str, str]:
    """git's blob sha of each of `paths`' raw on-disk bytes right now.

    `--no-filters`: no clean/smudge filter, no `ident`, no eol or working-tree-encoding
    conversion is applied. Those are driven by `.git/info/attributes`,
    `core.attributesFile` and `filter.<x>.clean` config, all agent-writable in the session;
    with filters on, a clean filter that prints the committed bytes makes an edited file
    hash to the committed blob and read as clean.
    """
    if not paths:
        return {}
    out = subprocess.run(
        ["git", "hash-object", "--no-filters", "--stdin-paths"],
        cwd=str(root),
        input="\n".join(paths) + "\n",
        capture_output=True,
        text=True,
        env=strip_git_env(os.environ),
    )
    if out.returncode != 0:
        raise LogError(f"git hash-object failed: {out.stderr.strip()}")
    hashes = out.stdout.strip("\n").split("\n") if out.stdout.strip("\n") else []
    if len(hashes) != len(paths):
        raise LogError("git hash-object returned an unexpected number of hashes")
    return dict(zip(paths, hashes, strict=True))


def _only_eol_differs(root: Path, rel: str, blob_sha: str) -> bool:
    """True when the file on disk equals the committed blob except for CRLF vs LF line endings.

    Without filters, a checkout with `core.autocrlf=true` (the Windows default) has CRLF on
    disk and LF in the blob. Normalising line endings ourselves -- rather than letting git
    run configured filters -- accepts that one harmless difference and nothing else.
    """
    blob = subprocess.run(
        ["git", "cat-file", "blob", blob_sha],
        cwd=str(root),
        capture_output=True,
        env=strip_git_env(os.environ),
    )
    if blob.returncode != 0:
        return False
    try:
        on_disk = (root / rel).read_bytes()
    except OSError:
        return False
    return on_disk.replace(b"\r\n", b"\n") == blob.stdout.replace(b"\r\n", b"\n")


def _committed_gitignore_patterns(root: str | Path, commit_sha: str) -> list[str]:
    """The lines of `.gitignore` as committed at `commit_sha` -- never the
    working copy, which the agent could edit after the fact to widen what
    "looks ignored"."""
    out = _run_git(["show", f"{commit_sha}:.gitignore"], root)
    if out.returncode != 0:
        return []
    lines = (line.strip() for line in out.stdout.splitlines())
    return [line for line in lines if line and not line.startswith("#")]


def _glob_regex(pat: str) -> re.Pattern[str]:
    """gitignore glob -> regex over a '/'-separated path: `*`, `?` and `[...]` never match '/',
    a leading `**/` matches any number of leading directories, a trailing `/**` everything
    inside, and a middle `/**/` zero or more directories."""
    i, n, out = 0, len(pat), []
    while i < n:
        if pat.startswith("**/", i) and (i == 0 or pat[i - 1] == "/"):
            out.append("(?:[^/]*/)*")
            i += 3
        elif pat.startswith("**", i) and i + 2 == n and (i == 0 or pat[i - 1] == "/"):
            out.append(".*")
            i += 2
        elif pat[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pat[i] == "?":
            out.append("[^/]")
            i += 1
        elif pat[i] == "[":
            j = pat.find("]", i + 2 if pat[i + 1 : i + 2] in ("!", "]") else i + 1)
            if j == -1:
                out.append(re.escape("["))
                i += 1
            else:
                body = pat[i + 1 : j]
                if body.startswith("!"):
                    body = "^" + body[1:]
                out.append(f"(?:(?!/)[{body}])")
                i = j + 1
        elif pat[i] == "\\" and i + 1 < n:
            out.append(re.escape(pat[i + 1]))
            i += 2
        else:
            out.append(re.escape(pat[i]))
            i += 1
    return re.compile("".join(out) + r"\Z")


def _gitignore_verdict(path: str, patterns: list[str], *, is_dir: bool) -> bool | None:
    """Last-match-wins verdict of `patterns` for exactly `path` (True ignored, False
    re-included by `!`, None no pattern matched)."""
    verdict: bool | None = None
    base = path.rsplit("/", 1)[-1]
    for raw in patterns:
        negate = raw.startswith("!")
        pat = raw[1:] if negate else raw
        if pat.startswith("\\"):
            pat = pat[1:]
        dir_only = pat.endswith("/")
        pat = pat.rstrip("/")
        if not pat or (dir_only and not is_dir):
            continue
        # git: a slash at the start or in the middle anchors the pattern to the .gitignore's
        # directory (the repo root here); otherwise it matches a name at any depth.
        anchored = "/" in pat
        rx = _glob_regex(pat.lstrip("/"))
        if rx.match(path if anchored else base):
            verdict = not negate
    return verdict


def _matches_gitignore(rel_path: str, patterns: list[str], *, is_dir: bool) -> bool:
    """Whether the committed root `.gitignore` ignores `rel_path`, with git's semantics for
    the parts this needs: anchored vs. any-depth patterns, trailing-slash directory
    patterns (which also ignore everything below the directory, at any depth), `*`/`?`/
    `[...]`/`**` globs and `!` negation (last match wins; a file inside an ignored directory
    cannot be re-included, as in git). Only the root `.gitignore` is consulted; nested
    .gitignore files, `.git/info/exclude` and `core.excludesFile` are deliberately not."""
    parts = [p for p in rel_path.strip("/").split("/") if p]
    for depth in range(1, len(parts)):
        if _gitignore_verdict("/".join(parts[:depth]), patterns, is_dir=True):
            return True
    return bool(_gitignore_verdict("/".join(parts), patterns, is_dir=is_dir))


def tree_diff_from_commit(root: str | Path, commit_sha: str) -> list[str]:
    """Independently confirm the working tree's *content* matches `commit_sha`.

    Deliberately does not use `git status`/`git diff` against the index: those
    are exactly what skip-worktree, assume-unchanged, `.git/info/exclude`,
    `core.excludesFile`, and `status.showUntrackedFiles` can be used to fool.
    Instead: every tracked file's blob sha at `commit_sha` (`git ls-tree`) is
    compared to git's own hash of what is on disk right now
    (`git hash-object`), which does not consult the index at all. Untracked
    files are found with `git ls-files --others` *without* `--exclude-standard`
    (so nothing is pre-filtered by any local exclude source) and then checked
    against `.gitignore` as committed at `commit_sha` -- our own small
    matcher, not git's exclude resolution, so a same-session edit to
    `.git/info/exclude` or `core.excludesFile` cannot hide a new file.

    Tracked files are hashed with `git hash-object --no-filters` (raw bytes), so
    `.git/info/attributes`, `core.attributesFile` and clean filters cannot make an
    edited file hash to its committed blob; the only difference tolerated is CRLF vs
    LF line endings (see `_only_eol_differs`).

    Returns a list of human-readable differences; empty means the working
    tree's content matches `commit_sha` exactly (mod the log's own gitignored
    `.vad/` directory and untracked Claude Code agent worktrees under
    `.claude/worktrees/`, which are always excused). Raises LogError if git itself
    cannot be asked (missing binary, not a repo, unsupported tree entry).
    """
    root_path = Path(root)
    tree = _ls_tree(root_path, commit_sha)

    diffs: list[str] = []
    existing_paths = []
    for path in tree:
        if not (root_path / path).is_file():
            diffs.append(f"{path}: present at {commit_sha} but missing from the working tree")
        else:
            existing_paths.append(path)

    working_hashes = _hash_working_files(root_path, existing_paths)
    for path in existing_paths:
        if working_hashes.get(path) != tree[path] and not _only_eol_differs(root_path, path, tree[path]):
            diffs.append(f"{path}: working tree content differs from {commit_sha}")

    ignore_patterns = _committed_gitignore_patterns(root_path, commit_sha)
    others = _run_git(["ls-files", "-z", "--others"], root_path)
    if others.returncode != 0:
        raise LogError(f"git ls-files failed: {others.stderr.strip()}")
    log_rel = LOG_RELATIVE_PATH.as_posix()
    for rel in filter(None, others.stdout.split("\0")):
        if rel == log_rel or rel.startswith(f"{LOG_RELATIVE_PATH.parts[0]}/"):
            continue  # our own local, gitignored evidence log
        if rel.startswith(WORKTREES_PREFIX):
            continue  # Claude Code agent worktrees: other checkouts, not part of this tree
        if not _matches_gitignore(rel, ignore_patterns, is_dir=(root_path / rel).is_dir()):
            diffs.append(f"{rel}: untracked file not present at {commit_sha}")

    return diffs


def is_dirty(root: str | Path) -> bool:
    """Whether the working tree's content differs from HEAD's committed tree.

    Uses `tree_diff_from_commit`, not `git status`, so it is immune to the
    index/exclude tricks documented there. Fails closed: if HEAD cannot be
    determined or git cannot be asked, the tree is treated as dirty rather
    than clean, since "clean" is the stronger claim.
    """
    sha = current_commit_sha(root)
    if sha is None:
        return True
    try:
        return bool(tree_diff_from_commit(root, sha))
    except LogError:
        return True


def _reject_symlinked(path: Path) -> None:
    parent = path.parent
    if parent.is_symlink():
        raise SymlinkedLogError(f"{parent} is a symlink; refusing a symlinked .vad directory")
    if path.is_symlink():
        raise SymlinkedLogError(f"{path} is a symlink; refusing a symlinked log file")


def _ensure_safe_log_dir(path: Path) -> None:
    _reject_symlinked(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.parent.is_symlink():  # narrows, does not close, the mkdir/check TOCTOU window
        raise SymlinkedLogError(f"{path.parent} is a symlink; refusing a symlinked .vad directory")


def _read_all(fd: int) -> bytes:
    chunks = []
    while True:
        chunk = os.read(fd, _READ_CHUNK)
        if not chunk:
            break
        chunks.append(chunk)
    return b"".join(chunks)


def _split_lines(data: bytes, path: Path) -> list[str]:
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise LogError(f"{path}: not valid utf-8 ({exc})") from exc
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return lines


def _read_lines(path: Path) -> list[str]:
    """The log's lines, under a shared lock, refusing a symlinked path."""
    _reject_symlinked(path)
    try:
        fd = os.open(path, os.O_RDONLY | _O_NOFOLLOW | _O_BINARY)
    except FileNotFoundError:
        return []
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise SymlinkedLogError(f"{path} is a symlink; refusing to read a symlinked log file") from exc
        raise LogError(f"cannot open {path}: {exc}") from exc
    try:
        _lock(fd, exclusive=False)
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            data = _read_all(fd)
        finally:
            _unlock(fd)
    finally:
        os.close(fd)
    return _split_lines(data, path)


def _read_records(path: Path) -> list[dict]:
    return [json.loads(line) for line in _read_lines(path)]


def _last_hash(records: list[dict]) -> str:
    return records[-1]["this_hash"] if records else GENESIS_HASH


def append_record(
    root: str | Path,
    *,
    kind: str,
    command: str,
    exit_code: int,
    stdout_sha256: str,
    stderr_sha256: str,
    git_commit_sha: str | None = None,
    git_dirty: bool | None = None,
    timestamp: str | None = None,
    mode: str | None = None,
) -> dict:
    """Append one record to the hash-chained log and return it.

    `git_commit_sha`/`git_dirty` are auto-detected from `root` when omitted.
    `mode` is required (one of "full"/"fast") for kind="verify" records and
    must be omitted (None) for kind="command" records -- a strict-type
    mismatch on either raises immediately, before anything is written.

    The read-last-hash-then-append step runs under an exclusive `flock` on
    the log file, so two writers (the record_verify wrapper and the
    record_command hook, say) racing to append cannot both read the same
    prev_hash and silently drop one of their records.

    Raises on any write failure (disk full, permissions, a symlinked `.vad`
    or log file, ...); callers must not swallow that.
    """
    if kind not in KINDS:
        raise ValueError(f"unknown record kind {kind!r}, expected one of {sorted(KINDS)}")
    if not isinstance(exit_code, int) or isinstance(exit_code, bool):
        raise TypeError(f"exit_code must be a strict int, got {exit_code!r} ({type(exit_code).__name__})")
    if kind == "verify":
        if mode not in MODES:
            raise ValueError(f"verify records require mode to be one of {sorted(MODES)}, got {mode!r}")
    elif mode is not None:
        raise ValueError(f"only verify records may carry a mode, got kind={kind!r} mode={mode!r}")

    path = log_path(root)
    _ensure_safe_log_dir(path)

    if git_commit_sha is None:
        git_commit_sha = current_commit_sha(root)
    if git_dirty is None:
        git_dirty = is_dirty(root)

    try:
        fd = os.open(path, os.O_RDWR | os.O_CREAT | _O_NOFOLLOW | _O_BINARY, 0o644)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise SymlinkedLogError(f"{path} is a symlink; refusing to write a symlinked log file") from exc
        raise

    try:
        _lock(fd, exclusive=True)
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            existing = [json.loads(line) for line in _split_lines(_read_all(fd), path)]
            prev_hash = _last_hash(existing)

            body = {
                "timestamp": timestamp or dt.datetime.now(dt.UTC).isoformat(),
                "kind": kind,
                "command": command,
                "exit_code": exit_code,
                "stdout_sha256": stdout_sha256,
                "stderr_sha256": stderr_sha256,
                "git_commit_sha": git_commit_sha,
                "git_dirty": git_dirty,
                "mode": mode,
                "prev_hash": prev_hash,
            }
            this_hash = hash_text(prev_hash + canonical_json(body))
            record = {**body, "this_hash": this_hash}

            line = canonical_json(record) + "\n"
            os.lseek(fd, 0, os.SEEK_END)
            os.write(fd, line.encode("utf-8"))
            os.fsync(fd)
        finally:
            _unlock(fd)
    finally:
        os.close(fd)

    return record


def _parse_timestamp(value: object) -> dt.datetime:
    if not isinstance(value, str):
        raise LogError(f"timestamp must be a string, got {value!r}")
    try:
        ts = dt.datetime.fromisoformat(value)
    except ValueError as exc:
        raise LogError(f"timestamp {value!r} is not a valid ISO-8601 timestamp") from exc
    if ts.tzinfo is None:
        raise LogError(f"timestamp {value!r} has no UTC offset")
    return ts


def _validate_schema(rec: dict) -> dt.datetime:
    """Raise LogError if `rec` does not match the strict verify-log record
    schema; otherwise return its parsed timestamp."""
    required = {
        "timestamp",
        "kind",
        "command",
        "exit_code",
        "stdout_sha256",
        "stderr_sha256",
        "git_commit_sha",
        "git_dirty",
        "mode",
        "prev_hash",
        "this_hash",
    }
    missing = required - rec.keys()
    if missing:
        raise LogError(f"record is missing required field(s): {sorted(missing)}")

    kind = rec["kind"]
    if kind not in KINDS:
        raise LogError(f"unknown record kind {kind!r}")

    command = rec["command"]
    if not isinstance(command, str) or not command.strip():
        raise LogError("command must be a non-empty string")

    exit_code = rec["exit_code"]
    if not isinstance(exit_code, int) or isinstance(exit_code, bool):
        raise LogError(f"exit_code must be a strict int, got {exit_code!r} ({type(exit_code).__name__})")

    git_dirty = rec["git_dirty"]
    if not isinstance(git_dirty, bool):
        raise LogError(f"git_dirty must be a strict bool, got {git_dirty!r}")

    mode = rec["mode"]
    if kind == "verify":
        if mode not in MODES:
            raise LogError(f"verify records require mode to be one of {sorted(MODES)}, got {mode!r}")
    elif mode is not None:
        raise LogError(f"only verify records may carry a mode, got kind={kind!r} mode={mode!r}")

    for field in ("stdout_sha256", "stderr_sha256", "prev_hash", "this_hash"):
        value = rec[field]
        if not isinstance(value, str) or len(value) != 64:
            raise LogError(f"{field} must be a 64-character hex string, got {value!r}")

    ts = _parse_timestamp(rec["timestamp"])
    if ts < _MIN_SANE_TIMESTAMP or ts > dt.datetime.now(dt.UTC) + _MAX_FUTURE_SKEW:
        raise LogError(f"timestamp {rec['timestamp']!r} is not a plausible verify-log time")
    return ts


def verify_chain(root: str | Path) -> tuple[bool, list[str]]:
    """Recompute the hash chain from the first entry and check every record's
    schema (strict field types, sane and non-decreasing timestamps).

    Returns (valid, errors). A missing or empty log is trivially valid (there
    is nothing to tamper with yet); use `latest_verify_for`/`done_check` to
    decide whether a *record* is present, not this function. A decode or OS
    error while reading the log (a symlinked path, non-UTF-8 bytes, a
    permissions problem) is reported as a chain error rather than raised.
    """
    path = log_path(root)
    errors: list[str] = []
    try:
        lines = _read_lines(path)
    except LogError as exc:
        return False, [str(exc)]

    prev_hash = GENESIS_HASH
    prev_ts: dt.datetime | None = None
    for i, line in enumerate(lines):
        try:
            rec = json.loads(line)
        except json.JSONDecodeError as e:
            errors.append(f"record {i}: malformed or truncated JSON ({e})")
            break
        if not isinstance(rec, dict) or "this_hash" not in rec:
            errors.append(f"record {i}: missing this_hash")
            break

        stored_hash = rec["this_hash"]
        body = {k: v for k, v in rec.items() if k != "this_hash"}
        if body.get("prev_hash") != prev_hash:
            errors.append(f"record {i}: prev_hash does not match the preceding record (chain broken)")
        expected_hash = hash_text(prev_hash + canonical_json(body))
        if expected_hash != stored_hash:
            errors.append(f"record {i}: this_hash does not match its recomputed value (tampered)")

        try:
            ts = _validate_schema(rec)
            if prev_ts is not None and ts < prev_ts:
                errors.append(f"record {i}: timestamp is earlier than the preceding record's")
            prev_ts = ts
        except LogError as exc:
            errors.append(f"record {i}: {exc}")

        prev_hash = stored_hash
    return (len(errors) == 0, errors)


def latest_verify_for(root: str | Path, commit_sha: str) -> dict | None:
    """The most recent kind="verify" record for `commit_sha`, or None.

    Does not itself validate the chain -- callers that need tamper-evidence
    (e.g. done_check) must call `verify_chain` first and refuse a broken chain.
    """
    records = _read_records(log_path(root))
    matches = [r for r in records if r.get("kind") == "verify" and r.get("git_commit_sha") == commit_sha]
    return matches[-1] if matches else None
