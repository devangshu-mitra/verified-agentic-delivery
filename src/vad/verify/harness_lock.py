"""Guard for `verify.context`: deny-by-default harness hash-lock plus a context-rule lint. Stdlib only.

Checks, all run by `check(root)`:

1. Hash-lock (docs/governance/harness-lock.json). The harness is discovered, not
   listed: every file under .claude/, .github/, hooks/, scripts/, src/vad/verify/,
   tests/, docs/governance/, docs/decisions/, plus src/vad/checks.py,
   src/vad/__init__.py, every repo-root *.py module, and any file at any depth whose
   casefolded basename is an agent-instruction or tool-config name (HARNESS_BASENAMES,
   conftest*.py). Matching is case-insensitive. Every discovered file must be in the
   lock with a matching sha256, and every lock entry must exist. Symlinks, paths
   resolving outside the repo, case-colliding paths, and nested git repositories in
   the harness are errors. The lock file itself is the only harness file it does not
   hash; it is authenticated by the owner's signed commit (see vad.verify.approval).

2. Local overrides. `local_overrides(root)` reports gitignored per-machine files that
   change agent behaviour but never reach review (.claude/settings.local.json,
   CLAUDE.local.md). The lock treats their presence as an error too; the function is
   separate so a SessionStart hook can call it on its own.

3. Context-rule lint (docs/governance/context-rules.json). Every rule sentence in
   every agent-instruction file (AGENTS.md, CLAUDE.md and their nested/local
   variants, .claude/agents/**, .claude/commands/**, .claude/skills/**) is
   normalised (NFKC, Unicode Cf characters removed, whitespace collapsed, casefolded)
   and hashed. Each (file, sha256) must have an entry naming what enforces it. An
   unmapped sentence, or an entry whose sentence no longer exists (a changed or
   removed rule), is an error.

`--write` regenerates the lock from the working tree. The result is UNTRUSTED until
the owner commits it with an SSH signature (scripts/vad-approve); CI rejects any
harness change whose lock was not last changed by such a commit.

Exit codes: 0 ok, 1 check failed, 2 internal error.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import stat
import sys
import unicodedata
from pathlib import Path

from vad.verify import strict_json

LOCK_PATH = "docs/governance/harness-lock.json"
RULES_PATH = "docs/governance/context-rules.json"

# Directory prefixes (casefolded, posix) whose whole subtree is harness.
HARNESS_PREFIXES = (
    ".claude/",
    ".github/",
    "hooks/",
    "scripts/",
    "src/vad/verify/",
    "tests/",
    "docs/governance/",
    "docs/decisions/",
)
# Exact paths (casefolded) that are harness.
HARNESS_EXACT = frozenset({"src/vad/checks.py", "src/vad/__init__.py"})
# Basenames (casefolded) that are harness at any depth.
HARNESS_BASENAMES = frozenset(
    {
        "agents.md",
        "claude.md",
        "claude.local.md",
        ".cursorrules",
        "copilot-instructions.md",
        ".mcp.json",
        "conftest.py",
        "pyproject.toml",
        "pytest.ini",
        "setup.cfg",
        "tox.ini",
        ".pre-commit-config.yaml",
        "codeowners",
    }
)
# Gitignored per-machine overrides (casefolded paths / basenames).
LOCAL_OVERRIDE_PATHS = frozenset({".claude/settings.local.json"})
LOCAL_OVERRIDE_BASENAMES = frozenset({"claude.local.md"})

# Directories never descended into: VCS metadata, virtualenvs and tool caches. A
# committed file inside one of these still counts as a harness change in
# vad.verify.approval, which classifies paths with is_harness_path() alone.
PRUNE_DIRS = frozenset(
    {".git", ".venv", "venv", "__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache", "node_modules"}
)
PRUNE_SUFFIXES = (".egg-info",)
# Claude Code keeps agent worktrees (full nested checkouts) here.
WORKTREES_PREFIX = ".claude/worktrees/"

# Instruction files linted for rule sentences.
INSTRUCTION_BASENAMES = frozenset(
    {"agents.md", "claude.md", "claude.local.md", ".cursorrules", "copilot-instructions.md"}
)
INSTRUCTION_PREFIXES = (".claude/agents/", ".claude/commands/", ".claude/skills/")

RULE_PATTERN = re.compile(
    r"\b(?:must|never|always|shall|should|required?|requires|mandatory|only|cannot|forbidden|"
    r"prohibited|ensure|may)\b|\bdo not\b|\bdon['’]t\b|\bcan['’]t\b|\bnot allowed\b"
)
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+")
_WHITESPACE = re.compile(r"\s+")
_BLOCK_START = re.compile(r"^(?:[-*+]\s|\d+[.)]\s|#|>|\||```|---)")
_MARKER = re.compile(r"^(?:[-*+]\s+|\d+[.)]\s+|#+\s*|>\s*)+")


TIMESTAMP_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")


def generated_at() -> str:
    """UTC time of a --write. It makes every regeneration a real change to the file, so the
    owner's signed commit always touches it even when an agent already wrote identical hashes."""
    return dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class LockError(Exception):
    """Internal problem the checker cannot judge past (exit code 2)."""


# --- path classification -------------------------------------------------------


def _fold(rel: str) -> str:
    return rel.casefold()


def is_harness_path(rel: str) -> bool:
    """True if repo-relative posix path `rel` is part of the harness (case-insensitive)."""
    folded = _fold(rel)
    base = folded.rsplit("/", 1)[-1]
    if folded.startswith(HARNESS_PREFIXES) or folded in HARNESS_EXACT:
        return True
    if base in HARNESS_BASENAMES or (base.startswith("conftest") and base.endswith(".py")):
        return True
    return "/" not in folded and folded.endswith(".py")  # repo-root modules shadow imports


def is_local_override(rel: str) -> bool:
    folded = _fold(rel)
    return folded in LOCAL_OVERRIDE_PATHS or folded.rsplit("/", 1)[-1] in LOCAL_OVERRIDE_BASENAMES


def is_instruction_file(rel: str) -> bool:
    folded = _fold(rel)
    return folded.rsplit("/", 1)[-1] in INSTRUCTION_BASENAMES or folded.startswith(INSTRUCTION_PREFIXES)


def _pruned(name: str) -> bool:
    folded = name.casefold()
    return folded in PRUNE_DIRS or folded.endswith(PRUNE_SUFFIXES)


# --- discovery -------------------------------------------------------------------


def _read_regular(path: Path) -> bytes:
    """Read a file without following a symlink at the final component."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    fd = os.open(path, flags)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(f"{path} is not a regular file")
        chunks = []
        while chunk := os.read(fd, 1 << 20):
            chunks.append(chunk)
        return b"".join(chunks)
    finally:
        os.close(fd)


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(_read_regular(path)).hexdigest()


def walk_files(root: Path) -> tuple[list[str], list[str]]:
    """Every regular file under `root` (pruned dirs skipped), plus errors.

    Never follows symlinks. A symlink at a harness path, any symlinked directory, a
    file resolving outside the repo, a nested git repository inside the harness, and
    case-colliding paths are errors.
    """
    root_real = Path(os.path.realpath(root))
    files: list[str] = []
    errors: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        rel_dir = Path(dirpath).relative_to(root).as_posix()
        rel_dir = "" if rel_dir == "." else rel_dir + "/"
        keep = []
        for d in sorted(dirnames):
            rel = rel_dir + d
            full = Path(dirpath) / d
            if _pruned(d):
                continue
            if full.is_symlink():
                errors.append(f"harness_lock: {rel} is a symlinked directory; symlinks are not allowed")
                continue
            if (full / ".git").exists() or (full / ".git").is_symlink():
                if is_harness_path(rel + "/") and not _fold(rel + "/").startswith(WORKTREES_PREFIX):
                    errors.append(f"harness_lock: {rel} is a nested git repository inside the harness")
                continue
            keep.append(d)
        dirnames[:] = keep
        for f in sorted(filenames):
            rel = rel_dir + f
            full = Path(dirpath) / f
            st = full.lstat()
            if stat.S_ISLNK(st.st_mode):
                if is_harness_path(rel):
                    errors.append(
                        f"harness_lock: {rel} is a symlink; symlinks are not allowed in the harness"
                    )
                continue
            if not stat.S_ISREG(st.st_mode):
                continue
            real = Path(os.path.realpath(full))
            if root_real != real and root_real not in real.parents:
                errors.append(f"harness_lock: {rel} resolves outside the repo")
                continue
            files.append(rel)
    seen: dict[str, str] = {}
    for rel in files:
        other = seen.setdefault(_fold(rel), rel)
        if other != rel:
            errors.append(f"harness_lock: case-colliding paths {other} and {rel}")
    return files, errors


def discover(root: Path) -> tuple[dict[str, str], list[str]]:
    """Harness files currently on disk (path -> sha256), and discovery errors.

    Excludes the lock file itself and local override files (reported separately).
    """
    files, errors = walk_files(root)
    found: dict[str, str] = {}
    for rel in files:
        if not is_harness_path(rel) or is_local_override(rel) or _fold(rel) == _fold(LOCK_PATH):
            continue
        found[rel] = _sha256_file(root / rel)
    return found, errors


def local_overrides(root: Path) -> list[str]:
    """Errors for gitignored local override files present in the working tree.

    Meant for a SessionStart hook as well as for the lock check: these files change
    agent permissions or instructions but are never committed, so no review sees them.
    """
    files, _ = walk_files(root)
    return [
        f"local_override: {rel} is present; it is gitignored, so no review ever sees it. Remove it."
        for rel in files
        if is_local_override(rel)
    ]


# --- lock ------------------------------------------------------------------------


def _valid_rel(rel: str) -> bool:
    parts = rel.split("/")
    return (
        bool(rel)
        and not rel.startswith("/")
        and "\\" not in rel
        and all(p not in ("", ".", "..") for p in parts)
    )


def load_lock(root: Path) -> dict[str, str]:
    """Parse the lock strictly. Raises strict_json.GovernanceError on any problem."""
    data = strict_json.load(root / LOCK_PATH)
    if set(data) != {"files", "generated_at"}:
        raise strict_json.GovernanceError(f"{LOCK_PATH}: keys must be exactly ['files', 'generated_at']")
    if not isinstance(data["generated_at"], str) or not TIMESTAMP_RE.fullmatch(data["generated_at"]):
        raise strict_json.GovernanceError(
            f"{LOCK_PATH}: generated_at must be a UTC timestamp like 2026-01-31T12:00:00Z"
        )
    files = data["files"]
    if not isinstance(files, dict) or not files:
        raise strict_json.GovernanceError(f"{LOCK_PATH}: 'files' must be a non-empty object")
    folded: set[str] = set()
    for rel, digest in files.items():
        if not _valid_rel(rel):
            raise strict_json.GovernanceError(f"{LOCK_PATH}: invalid path {rel!r}")
        if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise strict_json.GovernanceError(f"{LOCK_PATH}: malformed digest for {rel!r}")
        if _fold(rel) in folded:
            raise strict_json.GovernanceError(f"{LOCK_PATH}: case-colliding entry {rel!r}")
        folded.add(_fold(rel))
    return files


def check_harness_lock(root: Path) -> tuple[list[str], list[str]]:
    """Every discovered harness file locked and matching; every lock entry present."""
    if not (root / LOCK_PATH).is_file() or (root / LOCK_PATH).is_symlink():
        return [f"harness_lock: {LOCK_PATH} is missing"], []
    try:
        locked = load_lock(root)
    except strict_json.GovernanceError as exc:
        return [f"harness_lock: {LOCK_PATH} is malformed: {exc}"], []

    current, errors = discover(root)
    for rel, expected in sorted(locked.items()):
        if not is_harness_path(rel):
            errors.append(f"harness_lock: lock entry {rel} is not a harness path")
        if rel not in current:
            errors.append(f"harness_lock: locked file {rel} is missing")
        elif current[rel] != expected:
            errors.append(f"harness_lock: {rel} hash differs from {LOCK_PATH}")
    unlisted = sorted(set(current) - set(locked))
    for rel in unlisted:
        errors.append(f"harness_lock: {rel} exists but is not in {LOCK_PATH}")
    errors.extend(local_overrides(root))
    notes = [f"harness_lock: {len(locked)} files locked, {len(unlisted)} unlisted"]
    return errors, notes


def write_lock(root: Path) -> dict:
    """Regenerate the lock from the working tree. Refuses when discovery has errors."""
    current, errors = discover(root)
    errors.extend(local_overrides(root))
    if errors:
        raise LockError("refusing to write the lock:\n  " + "\n  ".join(errors))
    lock = {"generated_at": generated_at(), "files": dict(sorted(current.items()))}
    (root / LOCK_PATH).write_text(json.dumps(lock, indent=2) + "\n", encoding="utf-8")
    return lock


# --- context-rule lint -----------------------------------------------------------


def normalize(text: str) -> str:
    """NFKC, drop Unicode format (Cf) characters, collapse whitespace, casefold."""
    text = unicodedata.normalize("NFKC", text)
    text = "".join(ch for ch in text if unicodedata.category(ch) != "Cf")
    return _WHITESPACE.sub(" ", text).strip().casefold()


def _units(text: str) -> list[str]:
    """Logical markdown units: a list item, heading or paragraph, with wrapped lines joined."""
    units: list[str] = []
    current: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            if current:
                units.append(" ".join(current))
            current = []
            continue
        if _BLOCK_START.match(line) and current:
            units.append(" ".join(current))
            current = []
        current.append(line)
    if current:
        units.append(" ".join(current))
    return units


def rule_sentences(text: str) -> list[str]:
    """Normalised sentences in `text` that state a rule (see RULE_PATTERN)."""
    out: list[str] = []
    for unit in _units(text):
        unit = _MARKER.sub("", normalize(unit))
        for sentence in _SENTENCE_SPLIT.split(unit):
            sentence = sentence.strip()
            if sentence and RULE_PATTERN.search(sentence):
                out.append(sentence)
    return out


def rule_hash(sentence: str) -> str:
    return hashlib.sha256(normalize(sentence).encode("utf-8")).hexdigest()


def instruction_rules(root: Path) -> tuple[dict[tuple[str, str], str], list[str]]:
    """(file, sha256) -> normalised sentence for every rule in every instruction file."""
    files, errors = walk_files(root)
    found: dict[tuple[str, str], str] = {}
    for rel in files:
        if not is_instruction_file(rel):
            continue
        try:
            text = _read_regular(root / rel).decode("utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            errors.append(f"context_rules: cannot read {rel}: {exc}")
            continue
        for sentence in rule_sentences(text):
            found[(rel, rule_hash(sentence))] = sentence
    return found, errors


def load_rules(root: Path) -> list[dict]:
    data = strict_json.load(root / RULES_PATH)
    if set(data) != {"rules"} or not isinstance(data["rules"], list) or not data["rules"]:
        raise strict_json.GovernanceError(f"{RULES_PATH}: must be {{'rules': [non-empty list]}}")
    keys = {"file", "sha256", "text", "enforced_by"}
    for entry in data["rules"]:
        if not isinstance(entry, dict) or not keys <= set(entry) <= keys | {"note"}:
            raise strict_json.GovernanceError(f"{RULES_PATH}: each rule needs exactly {sorted(keys)} (+note)")
        for k in keys:
            if not isinstance(entry[k], str) or not entry[k].strip():
                raise strict_json.GovernanceError(f"{RULES_PATH}: {k} must be a non-empty string")
        if rule_hash(entry["text"]) != entry["sha256"]:
            raise strict_json.GovernanceError(
                f"{RULES_PATH}: sha256 does not match text for {entry['file']}: {entry['text']!r}"
            )
    return data["rules"]


def check_context_rules(root: Path) -> tuple[list[str], list[str]]:
    """Every rule sentence mapped by exact hash; every mapping still present."""
    if not (root / "AGENTS.md").is_file():
        return ["context_rules: AGENTS.md is missing"], []
    if not (root / RULES_PATH).is_file():
        return [f"context_rules: {RULES_PATH} is missing"], []
    try:
        rules = load_rules(root)
    except strict_json.GovernanceError as exc:
        return [f"context_rules: {RULES_PATH} is malformed: {exc}"], []

    found, errors = instruction_rules(root)
    mapped = {(r["file"], r["sha256"]): r for r in rules}
    for key, sentence in sorted(found.items()):
        if key not in mapped:
            errors.append(f"context_rules: unmapped rule in {key[0]} (sha256 {key[1][:12]}): {sentence!r}")
    for key, r in sorted(mapped.items()):
        if key not in found:
            errors.append(f"context_rules: mapped rule gone (changed or removed) in {key[0]}: {r['text']!r}")

    notes: list[str] = []
    not_enforced = 0
    for r in rules:
        by = r["enforced_by"]
        if by == "prose-only" or not (root / by).exists():
            not_enforced += 1
            notes.append(f"context_rules: {r['file']}: {r['text'][:60]!r} not enforced by code ({by})")
    notes.append(
        f"context_rules: {len(found)} rule sentences, {len(rules)} mapped, {not_enforced} prose-only"
    )
    return errors, notes


def print_rules(root: Path) -> list[dict]:
    """Current rule sentences as context-rules.json entries, keeping known enforced_by values."""
    found, _ = instruction_rules(root)
    try:
        known = {(r["file"], r["sha256"]): r for r in load_rules(root)}
    except strict_json.GovernanceError:
        known = {}
    out = []
    for (rel, digest), sentence in sorted(found.items()):
        prev = known.get((rel, digest), {})
        entry = {
            "file": rel,
            "sha256": digest,
            "text": sentence,
            "enforced_by": prev.get("enforced_by", "TODO"),
        }
        if prev.get("note"):
            entry["note"] = prev["note"]
        out.append(entry)
    return out


# --- entry points ----------------------------------------------------------------


def check_report(root: Path) -> tuple[list[str], list[str]]:
    """(errors, notes) for vad.checks-style callers."""
    errors: list[str] = []
    notes: list[str] = []
    for fn in (check_harness_lock, check_context_rules):
        e, n = fn(root)
        errors.extend(e)
        notes.extend(n)
    return errors, notes


def check(root: Path) -> list[str]:
    """All verify.context errors (hash-lock, local overrides, context rules). Empty means pass."""
    return check_report(root)[0]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="vad-harness-lock", description="Check or regenerate the harness lock."
    )
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--write", action="store_true", help="regenerate the lock (UNTRUSTED until owner-signed)"
    )
    group.add_argument("--print-rules", action="store_true", help="print rule entries for context-rules.json")
    group.add_argument("--local-overrides", action="store_true", help="only report local override files")
    parser.add_argument("--root", default=".")
    args = parser.parse_args(argv)
    root = Path(args.root)
    try:
        if args.write:
            lock = write_lock(root)
            print(f"wrote {LOCK_PATH} with {len(lock['files'])} files")
            print(
                "UNTRUSTED until signed: CI accepts this lock only when it is committed by the owner "
                "with an SSH-signed commit (scripts/vad-approve)."
            )
            return 0
        if args.print_rules:
            print(json.dumps({"rules": print_rules(root)}, indent=2, ensure_ascii=False))
            return 0
        if args.local_overrides:
            errors, notes = local_overrides(root), []
        else:
            errors, notes = check_report(root)
    except Exception as exc:  # internal error: never report pass
        print(f"harness_lock: internal error: {exc!r}", file=sys.stderr)
        return 2
    for note in notes:
        print(note)
    for error in errors:
        print(f"ERROR {error}", file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
