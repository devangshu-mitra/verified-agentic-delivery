"""Test lock: the locked test set, its hashes, and its expected test ids.

The manifest (``tests/locked/manifest.json``)::

    {"files": {"<repo-relative path>": "<sha256>", ...},
     "tests": ["<pytest node id>", ...]}

Coverage is a required glob, not a hand list: every ``tests/**/*.py`` and every
``conftest*.py`` anywhere in the repo must be in ``files``. An empty or shrunk
set, a key outside tests/ that is not a conftest, a missing file, a hash drift, or
an unlocked file matching the glob is an error. So is ``pytest_plugins`` in a
conftest (it loads modules the lock never hashed) and ``collect_ignore`` /
``collect_ignore_glob`` (they silently drop locked tests from collection).

Trust: a manifest in the working tree is NOT a trust anchor on its own -- the agent
can rewrite it. In CI, ``--base <git-ref>`` compares the head manifest to the one
at the base ref (read with ``git show``): dropping or changing any locked entry is
an error unless the change is owner-approved (the approval module calls
``check_against_base(..., owner_approved=True)`` once it has verified the owner's
SSH-signed commit). ``--write-manifest`` still exists for the owner, but what it
writes is not trusted until the owner signs it.

    python -m vad.verify.test_lock                 # check the working tree
    python -m vad.verify.test_lock --base origin/main
    python -m vad.verify.test_lock --write-manifest   # owner only, then sign
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import re
import subprocess  # noqa: S404 - git show for the base comparison
import sys
from pathlib import Path, PurePosixPath, PureWindowsPath

from vad.verify.strict_json import GovernanceError, loads

MANIFEST_REL = Path("tests/locked/manifest.json")
MANIFEST_POSIX = MANIFEST_REL.as_posix()
CONFIG_FILES = ("pyproject.toml", "pytest.ini", "setup.cfg", "tox.ini")
FORBIDDEN_NAMES = ("pytest_plugins", "collect_ignore", "collect_ignore_glob")
_FORBIDDEN_RE = re.compile(r"\b(" + "|".join(FORBIDDEN_NAMES) + r")\b")
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_SKIP_DIRS = frozenset({".git", ".venv", "venv", ".tox", ".nox", "node_modules", "__pycache__"})

__all__ = [
    "GovernanceError",
    "check_against_base",
    "check_test_lock",
    "diff_against_base",
    "load_manifest",
    "required_files",
    "write_manifest",
]


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def is_conftest(rel: str) -> bool:
    name = PurePosixPath(rel).name
    return name.startswith("conftest") and name.endswith(".py")


def _is_nested_checkout(d: Path) -> bool:
    # A nested git worktree/clone or a virtualenv is a different tree, not ours.
    return (d / ".git").exists() or (d / "pyvenv.cfg").exists()


def required_files(root: Path) -> set[str]:
    """Every file the lock must cover: tests/**/*.py and conftest*.py anywhere."""
    root = root.resolve()
    found: set[str] = set()
    for dirpath, dirnames, filenames in os.walk(root):
        here = Path(dirpath)
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS and not _is_nested_checkout(here / d))
        for name in filenames:
            rel = (here / name).relative_to(root).as_posix()
            if (rel.startswith("tests/") and name.endswith(".py")) or is_conftest(rel):
                found.add(rel)
    return found


def validate_key(rel: object) -> str | None:
    """Return an error message if ``rel`` is not an acceptable manifest key."""
    if not isinstance(rel, str) or not rel:
        return f"key {rel!r} must be a non-empty string"
    if "\\" in rel or "\x00" in rel or PurePosixPath(rel).is_absolute() or PureWindowsPath(rel).is_absolute():
        return f"key {rel!r} must be a relative POSIX path"
    parts = PurePosixPath(rel).parts
    if any(p in ("..", ".", "") for p in parts) or rel != PurePosixPath(rel).as_posix():
        return f"key {rel!r} must be normalised (no '.', '..' or empty parts)"
    if not (rel.startswith("tests/") or is_conftest(rel)):
        return f"key {rel!r} is outside tests/ and is not a conftest file"
    if rel == MANIFEST_POSIX:
        return f"key {rel!r} is the manifest itself"
    return None


def parse_manifest(text: str, *, legacy_base: bool = False) -> dict:
    """Strictly parse and shape-check a manifest. Raises GovernanceError.

    ``legacy_base`` accepts a base-ref manifest from before test ids were recorded
    (files only); its files are still compared entry by entry. Never used for head.
    """
    data = loads(text)
    files = data.get("files")
    if legacy_base and "tests" not in data:
        data["tests"] = []
    tests = data.get("tests")
    if not isinstance(files, dict) or not files:
        raise GovernanceError("'files' must be a non-empty object (an empty lock locks nothing)")
    if not isinstance(tests, list) or (not tests and not legacy_base):
        raise GovernanceError("'tests' must be a non-empty list of expected pytest node ids")
    for rel, digest in files.items():
        problem = validate_key(rel)
        if problem:
            raise GovernanceError(problem)
        if not isinstance(digest, str) or not _HEX64.match(digest):
            raise GovernanceError(f"hash for {rel!r} must be a 64-char lowercase sha256 hex string")
    for nodeid in tests:
        if not isinstance(nodeid, str) or "::" not in nodeid:
            raise GovernanceError(f"test id {nodeid!r} must be a pytest node id (path::name)")
        if nodeid.split("::", 1)[0] not in files:
            raise GovernanceError(f"test id {nodeid!r} is in a file the manifest does not lock")
    if len(set(tests)) != len(tests):
        raise GovernanceError("'tests' has duplicate ids")
    return data


def load_manifest(root: Path) -> dict:
    manifest_file = root / MANIFEST_REL
    if manifest_file.is_symlink():
        raise GovernanceError(f"{MANIFEST_REL} must not be a symlink")
    try:
        text = manifest_file.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise GovernanceError(f"manifest unreadable at {MANIFEST_REL}: {exc}") from exc
    try:
        return parse_manifest(text)
    except GovernanceError as exc:
        raise GovernanceError(f"manifest at {MANIFEST_REL} is malformed: {exc}") from exc


def forbidden_constructs(path: Path, rel: str) -> list[str]:
    """pytest_plugins / collect_ignore(_glob) in a locked file. Conftests: any mention at all."""
    errors: list[str] = []
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return [f"test_lock: {rel} unreadable: {exc}"]
    if is_conftest(rel):
        for name in sorted(set(_FORBIDDEN_RE.findall(text))):
            errors.append(f"test_lock: {rel} uses {name!r}, which is forbidden in conftest files")
        return errors
    try:
        tree = ast.parse(text, filename=rel)
    except SyntaxError as exc:
        return [f"test_lock: {rel} does not parse: {exc}"]
    for node in tree.body:
        targets: list[ast.expr] = []
        if isinstance(node, ast.Assign):
            targets = list(node.targets)
        elif isinstance(node, ast.AnnAssign | ast.AugAssign):
            targets = [node.target]
        for t in targets:
            if isinstance(t, ast.Name) and t.id in FORBIDDEN_NAMES:
                errors.append(f"test_lock: {rel} assigns {t.id!r} at module level, which is forbidden")
    return errors


def check_test_lock(root: Path) -> tuple[list[str], list[str]]:
    """Check the working tree against the manifest. Returns (errors, notes); fails closed."""
    root = root.resolve()
    errors: list[str] = []
    notes: list[str] = []
    try:
        manifest = load_manifest(root)
    except GovernanceError as exc:
        return [f"test_lock: {exc}"], notes

    files: dict[str, str] = manifest["files"]
    checked = 0
    for rel, expected_hash in sorted(files.items()):
        target = root / rel
        if target.is_symlink() or not target.is_file():
            errors.append(f"test_lock: locked file {rel} is missing or not a regular file (tampering)")
            continue
        if _sha256(target) != expected_hash:
            errors.append(f"test_lock: {rel} hash does not match manifest (tampering suspected)")
        else:
            checked += 1

    for rel in sorted(required_files(root) - set(files)):
        errors.append(f"test_lock: {rel} matches the required coverage glob but is not locked")

    for rel in sorted(required_files(root) | set(files)):
        target = root / rel
        if target.is_file() and not target.is_symlink():
            errors.extend(forbidden_constructs(target, rel))

    notes.append(
        f"test_lock: {checked}/{len(files)} locked files match the manifest; "
        f"{len(manifest['tests'])} expected test id(s)"
    )
    return errors, notes


def _git_show(root: Path, ref: str, rel: str) -> str:
    if not ref or ref.startswith("-") or any(c.isspace() for c in ref):
        raise GovernanceError(f"invalid git ref {ref!r}")
    proc = subprocess.run(  # noqa: S603 - fixed argv, no shell
        ["git", "-C", str(root), "show", f"{ref}:{rel}"],
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        msg = proc.stderr.decode("utf-8", "replace").strip()
        raise GovernanceError(f"git show {ref}:{rel} failed: {msg}")
    try:
        return proc.stdout.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise GovernanceError(f"{ref}:{rel} is not UTF-8") from exc


def diff_against_base(root: Path, base_ref: str) -> dict[str, list[str]]:
    """Compare the head manifest to the one at ``base_ref``. Raises GovernanceError.

    Returns {"dropped_files", "changed_files", "added_files", "dropped_tests", "added_tests"}.
    """
    root = root.resolve()
    try:
        base = parse_manifest(_git_show(root, base_ref, MANIFEST_POSIX), legacy_base=True)
    except GovernanceError as exc:
        raise GovernanceError(f"base manifest at {base_ref} is unusable: {exc}") from exc
    head = load_manifest(root)
    bf, hf = base["files"], head["files"]
    bt, ht = set(base["tests"]), set(head["tests"])
    return {
        "dropped_files": sorted(set(bf) - set(hf)),
        "changed_files": sorted(k for k in set(bf) & set(hf) if bf[k] != hf[k]),
        "added_files": sorted(set(hf) - set(bf)),
        "dropped_tests": sorted(bt - ht),
        "added_tests": sorted(ht - bt),
    }


def check_against_base(
    root: Path, base_ref: str, *, owner_approved: bool = False
) -> tuple[list[str], list[str]]:
    """CI gate: head must not drop or change any locked entry of ``base_ref``.

    ``owner_approved`` is set only by the approval module after it verifies the
    owner's SSH-signed commit; it turns drops/changes into notes. A shrunk set of
    locked files or test ids is an error even then unless approved, and the head
    manifest must still be well-formed and non-empty in every case.
    """
    errors: list[str] = []
    notes: list[str] = []
    try:
        diff = diff_against_base(root, base_ref)
    except GovernanceError as exc:
        return [f"test_lock: {exc}"], notes
    problems: list[str] = []
    for rel in diff["dropped_files"]:
        problems.append(f"test_lock: locked file {rel} was dropped from the manifest since {base_ref}")
    for rel in diff["changed_files"]:
        problems.append(f"test_lock: locked file {rel} changed its hash since {base_ref}")
    for nodeid in diff["dropped_tests"]:
        problems.append(f"test_lock: expected test {nodeid} was dropped since {base_ref}")
    if owner_approved:
        notes.extend(p.replace("test_lock: ", "test_lock: (owner-approved) ", 1) for p in problems)
    else:
        errors.extend(problems)
    notes.append(
        f"test_lock: vs {base_ref}: {len(diff['added_files'])} file(s) and "
        f"{len(diff['added_tests'])} test id(s) added"
    )
    return errors, notes


def collect_test_ids(root: Path) -> list[str]:
    """Collect node ids with the hardened runner (owner-run, at write-manifest time)."""
    from vad.verify import runner

    res = runner.run_pytest(root, ["tests"], collect_only=True)
    if not res.ok:
        raise GovernanceError("could not collect test ids: " + "; ".join(res.errors) + "\n" + res.output)
    return sorted(set(res.collected))


def write_manifest(root: Path) -> Path:
    """Hash every required file and record the collected test ids. Owner-run only."""
    root = root.resolve()
    rels = sorted(required_files(root))
    if not rels:
        raise GovernanceError("no files match the required coverage glob; refusing to write an empty lock")
    files = {rel: _sha256(root / rel) for rel in rels}
    tests = collect_test_ids(root)
    parse_manifest(json.dumps({"files": files, "tests": tests}))  # same rules as the checker
    manifest_file = root / MANIFEST_REL
    manifest_file.parent.mkdir(parents=True, exist_ok=True)
    manifest_file.write_text(
        json.dumps({"files": files, "tests": tests}, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return manifest_file


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m vad.verify.test_lock")
    parser.add_argument("--write-manifest", action="store_true", help="(re)generate the manifest (owner)")
    parser.add_argument("--base", metavar="GIT_REF", help="also compare against the manifest at this ref")
    parser.add_argument("--root", default=".", help="repo root (default: cwd)")
    parser.add_argument("paths", nargs="*", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    root = Path(args.root).resolve()

    if args.paths:
        print(
            "coverage is the required glob (tests/**/*.py, conftest*.py); a hand list of paths "
            "is not accepted",
            file=sys.stderr,
        )
        return 2

    if args.write_manifest:
        try:
            manifest_file = write_manifest(root)
        except GovernanceError as exc:
            print(f"ERROR test_lock: {exc}", file=sys.stderr)
            return 1
        print(f"wrote {manifest_file}")
        print(
            "NOTE: this manifest is NOT trusted until the owner commits it with an SSH-signed commit; "
            "CI compares it to the base ref."
        )
        return 0

    errors, notes = check_test_lock(root)
    if args.base:
        base_errors, base_notes = check_against_base(root, args.base)
        errors += base_errors
        notes += base_notes
    for n in notes:
        print(n)
    for e in errors:
        print(f"ERROR {e}", file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
