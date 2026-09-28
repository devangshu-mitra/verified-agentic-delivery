"""Holdout tests: private tests the agent never sees, run by the verifier.

The holdout suite lives in a SEPARATE PRIVATE REPO. CI checks it out with a
read-only deploy key into a verifier-owned directory and passes that directory
on the command line; the agent never has it, and no environment variable can
point the verifier somewhere else or make the holdout optional.

    python -m vad.verify.holdout --holdout-dir /verifier/holdout [--root .]

Exit codes: 0 passed, 1 failed, 3 NOT VERIFIED (no holdout supplied -- the normal
state for a local run; it is never a pass), 2 usage error.

Trust chain:

- ``docs/governance/holdout.ref.json`` (owner-signed, in this repo) pins the
  sha256 of the holdout repo's ``holdout.manifest.json`` and its fixture count.
  A manifest in the holdout dir is only believed if its bytes hash to that pin.
- The manifest lists every fixture (``files``: path -> sha256) and every test id
  that must be collected and pass (``tests``).
- Keys that are absolute or contain '..' are rejected; symlinks are never
  followed (each path component is lstat'ed and files are opened O_NOFOLLOW);
  every destination is checked to be inside the fresh temp dir; the bytes that
  were hashed are the bytes that get copied.
- The suite runs through ``vad.verify.runner`` (isolated interpreter, pinned
  config/rootdir/confcutdir, scrubbed env, junit-based verdict), importing the
  package under test from the verifier venv -- never ``PYTHONPATH=src``.

Stdlib only.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import stat
import sys
import tempfile
from pathlib import Path, PurePosixPath, PureWindowsPath

from vad.verify import runner
from vad.verify.strict_json import GovernanceError, load, loads

MANIFEST_NAME = "holdout.manifest.json"
REF_REL = Path("docs/governance/holdout.ref.json")

PASSED = "passed"
FAILED = "failed"
NOT_VERIFIED = "not verified"
EXIT_CODES = {PASSED: 0, FAILED: 1, NOT_VERIFIED: 3}

_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_O_BINARY = getattr(os, "O_BINARY", 0)


def load_ref(ref_path: Path) -> tuple[str, int]:
    """Return (pinned manifest sha256, pinned fixture count). Raises GovernanceError."""
    ref = load(ref_path)
    digest = ref.get("holdout_manifest_sha256")
    count = ref.get("fixture_count")
    if digest is None or count is None:
        raise GovernanceError(f"{ref_path}: holdout is not pinned yet (manifest sha256 / fixture_count)")
    if not isinstance(digest, str) or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
        raise GovernanceError(f"{ref_path}: holdout_manifest_sha256 must be a 64-char lowercase hex string")
    if not isinstance(count, int) or isinstance(count, bool) or count < 1:
        raise GovernanceError(f"{ref_path}: fixture_count must be a positive integer")
    return digest, count


def validate_key(rel: object) -> str:
    """Return ``rel`` if it is a safe relative POSIX path, else raise GovernanceError."""
    if not isinstance(rel, str) or not rel or "\x00" in rel or "\\" in rel:
        raise GovernanceError(f"holdout: manifest key {rel!r} is not a plain relative path")
    if PurePosixPath(rel).is_absolute() or PureWindowsPath(rel).is_absolute() or PureWindowsPath(rel).drive:
        raise GovernanceError(f"holdout: manifest key {rel!r} is absolute")
    parts = PurePosixPath(rel).parts
    if ".." in parts or "." in rel.split("/") or "" in rel.split("/"):
        raise GovernanceError(f"holdout: manifest key {rel!r} contains '..', '.' or an empty part")
    return rel


def _read_no_follow(base: Path, rel: str) -> bytes:
    """Read base/rel without following a symlink at any component below ``base``."""
    current = base
    for part in PurePosixPath(rel).parts:
        current = current / part
        st = os.lstat(current)
        if stat.S_ISLNK(st.st_mode):
            raise GovernanceError(f"holdout: {rel!r} goes through a symlink ({current}); refusing")
    if not stat.S_ISREG(os.lstat(current).st_mode):
        raise GovernanceError(f"holdout: {rel!r} is not a regular file")
    fd = os.open(current, os.O_RDONLY | _O_NOFOLLOW | _O_BINARY)
    with os.fdopen(fd, "rb") as fh:
        return fh.read()


def _write_inside(tmp_dir: Path, rel: str, data: bytes) -> None:
    dst = tmp_dir / rel
    dst.parent.mkdir(parents=True, exist_ok=True)
    real_tmp = os.path.realpath(tmp_dir)
    real_parent = os.path.realpath(dst.parent)
    if os.path.commonpath([real_tmp, real_parent]) != real_tmp:
        raise GovernanceError(f"holdout: destination for {rel!r} escapes the temp dir")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | _O_NOFOLLOW | _O_BINARY
    fd = os.open(dst, flags, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)


def load_holdout(holdout_dir: Path, digest: str, count: int) -> tuple[dict[str, bytes], list[str]]:
    """Verify the holdout dir against the pins. Returns (rel -> bytes, expected test ids)."""
    if holdout_dir.is_symlink() or not holdout_dir.is_dir():
        raise GovernanceError(f"holdout: {holdout_dir} is not a directory (symlinks are not followed)")
    raw = _read_no_follow(holdout_dir, MANIFEST_NAME)
    actual = hashlib.sha256(raw).hexdigest()
    if actual != digest:
        raise GovernanceError(
            f"holdout: {MANIFEST_NAME} sha256 {actual} != pinned {digest} (tampering suspected)"
        )
    try:
        manifest = loads(raw.decode("utf-8"))
    except UnicodeDecodeError as exc:
        raise GovernanceError(f"holdout: {MANIFEST_NAME} is not UTF-8") from exc
    files = manifest.get("files")
    tests = manifest.get("tests")
    if not isinstance(files, dict) or not files:
        raise GovernanceError("holdout: manifest 'files' must be a non-empty object")
    if len(files) != count:
        raise GovernanceError(f"holdout: manifest lists {len(files)} fixture(s), the pin says {count}")
    if not isinstance(tests, list) or not tests or not all(isinstance(t, str) and "::" in t for t in tests):
        raise GovernanceError("holdout: manifest 'tests' must be a non-empty list of pytest node ids")
    contents: dict[str, bytes] = {}
    for rel, expected in files.items():
        validate_key(rel)
        if rel == MANIFEST_NAME:
            raise GovernanceError("holdout: the manifest may not list itself")
        data = _read_no_follow(holdout_dir, rel)
        if hashlib.sha256(data).hexdigest() != expected:
            raise GovernanceError(f"holdout: fixture {rel} hash does not match manifest (tampering)")
        contents[rel] = data
    return contents, list(tests)


def run_holdout(
    root: Path,
    holdout_dir: Path | None,
    *,
    ref_path: Path | None = None,
    python: str | None = None,
) -> tuple[str, list[str], list[str]]:
    """Verify, copy and run the holdout suite. Returns (status, errors, notes).

    ``holdout_dir`` None means no holdout was supplied: status NOT_VERIFIED, never
    a pass. Every other problem is FAILED; nothing falls back to the visible suite.
    """
    root = root.resolve()
    if holdout_dir is None:
        return (
            NOT_VERIFIED,
            [],
            ["holdout: no holdout directory supplied -- NOT VERIFIED (CI supplies it; local runs cannot)"],
        )
    errors: list[str] = []
    notes: list[str] = []
    tmp_dir: Path | None = None
    try:
        digest, count = load_ref(ref_path or (root / REF_REL))
        contents, tests = load_holdout(Path(holdout_dir).expanduser().absolute(), digest, count)
        notes.append(f"holdout: manifest matches the pin; {count} fixture(s), {len(tests)} test id(s)")

        # Refuse to run if the package under test ships a tool/stdlib shadow.
        shadows = runner.find_shadowing([root, root / "src"])
        if shadows:
            return FAILED, shadows, notes

        tmp_dir = Path(tempfile.mkdtemp(prefix="vad-holdout-"))
        for rel, data in contents.items():
            _write_inside(tmp_dir, rel, data)

        res = runner.run_pytest(
            tmp_dir, ["."], expected_ids=tests, locked_files=list(contents), python=python
        )
        notes.extend(res.notes)
        if not res.ok:
            # Every failing test's traceback, not only the last lines of pytest's output.
            detail = "\n\n".join(runner.failure_summaries(res)) or "\n".join(res.output.splitlines()[-20:])
            errors.extend(res.errors)
            errors.append(f"holdout: suite failed (exit {res.returncode}):\n{detail}")
    except GovernanceError as exc:
        errors.append(str(exc))
    except Exception as exc:  # noqa: BLE001 - any failure here is a hard failure
        errors.append(f"holdout: could not run the holdout suite: {exc!r}")
    finally:
        if tmp_dir is not None:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    if errors:
        return FAILED, errors, notes
    notes.append(f"holdout: {count} fixture(s) passed")
    return PASSED, errors, notes


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m vad.verify.holdout")
    parser.add_argument("--holdout-dir", help="verifier-owned checkout of the private holdout repo")
    parser.add_argument("--root", default=".", help="repo root (default: cwd)")
    args = parser.parse_args(argv)
    root = Path(args.root).resolve()
    # The ref is always the owner-signed file in the repo; deliberately no flag overrides it.
    status, errors, notes = run_holdout(root, Path(args.holdout_dir) if args.holdout_dir else None)
    for n in notes:
        print(n)
    for e in errors:
        print(f"ERROR {e}", file=sys.stderr)
    print(f"holdout: {status.upper()}")
    return EXIT_CODES[status]


if __name__ == "__main__":
    sys.exit(main())
