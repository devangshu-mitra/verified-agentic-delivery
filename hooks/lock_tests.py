#!/usr/bin/env python3
"""PreToolUse hook: deny, by default, any tool call that targets a locked file.

MUST be registered as ``python3 -I <repo>/hooks/lock_tests.py`` (isolated mode), with
an all-tools matcher. ``-I`` keeps the script's own directory, the cwd, PYTHONPATH
and the user site dir off sys.path, so a planted ``hooks/json.py`` cannot shadow a
stdlib import. The script also strips those entries itself as a second layer.

Reads one JSON object on stdin, shaped like Claude Code's PreToolUse payload:
``{"tool_name": "...", "tool_input": {...}, "cwd": "..."}``.

Protected ("locked") files, per repo root:
- everything under tests/ (all tests, including tests/verify and tests/locked),
- everything under hooks/,
- conftest*.py anywhere, and pyproject.toml / pytest.ini / setup.cfg / tox.ini,
- every key of tests/locked/manifest.json.

Decision:
- Only the exact built-in read-only tools (Read, Grep, Glob, LS, NotebookRead)
  are allowed through. Every other tool -- any case, MCP tools included -- is
  denied (exit 2) if any path-like field of its tool_input points at a locked
  file. Path-like means a key containing "path", "file" or "dir", or one of a
  few common names (source, destination, target, uri, ...), searched recursively.
- The repo root is derived from the target path (nearest ancestor holding .git,
  so nested worktrees are covered), in addition to this hook's own repo.
- Paths are compared by identity, not by string: ~ is expanded, symlinks are
  resolved, (st_dev, st_ino) catches hard links, and relative parts are
  compared case-folded (case-insensitive filesystems).
- Any exception or unexpected input exits 2 with a reason on stderr. Exit 1 is
  non-blocking in Claude Code, so it is never used.

NOT covered here: Bash. A shell command can write any file (sed -i, cp, python -c
...) and cannot be parsed reliably. CI re-checks the test lock against the base
ref on the delivered commit; that is the backstop, not this hook.

Stdlib only. All imports happen inside the fail-closed wrapper.
"""

from __future__ import annotations

READ_ONLY_TOOLS = frozenset({"Read", "Grep", "Glob", "LS", "NotebookRead"})
PATH_KEY_WORDS = ("path", "file", "dir")
PATH_KEY_NAMES = frozenset(
    {"source", "src", "destination", "dest", "dst", "target", "uri", "url", "location", "notebook"}
    | {"to", "from"}
)
STRICT_PATH_KEYS = frozenset({"file_path", "path", "notebook_path", "filepath", "filename"})
CONFIG_NAMES = frozenset({"pyproject.toml", "pytest.ini", "setup.cfg", "tox.ini"})
LOCKED_DIRS = frozenset({"tests", "hooks"})
SKIP_DIRS = frozenset({".git", ".venv", "venv", ".tox", ".nox", "node_modules", "__pycache__"})
MANIFEST_PARTS = ("tests", "locked", "manifest.json")
MAX_DEPTH = 32
MAX_CANDIDATES = 256


def _main(stdin_text: str) -> tuple[bool, str]:
    """Return (deny, reason). Raises on anything unexpected; the caller fails closed."""
    import json
    import os
    from pathlib import Path

    def no_dupes(pairs):
        out = {}
        for k, v in pairs:
            if k in out:
                raise ValueError(f"duplicate key {k!r}")
            out[k] = v
        return out

    def strict_load(text: str):
        return json.loads(text, object_pairs_hook=no_dupes)

    payload = strict_load(stdin_text)
    if not isinstance(payload, dict):
        raise ValueError("hook input must be a JSON object")
    tool_name = payload.get("tool_name")
    if not isinstance(tool_name, str) or not tool_name:
        raise ValueError("tool_name must be a non-empty string")
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        raise ValueError("tool_input must be a JSON object")
    if tool_name in READ_ONLY_TOOLS:
        return False, ""

    cwd_raw = payload.get("cwd")
    cwd = Path(cwd_raw) if isinstance(cwd_raw, str) and os.path.isabs(cwd_raw) else Path(os.getcwd())

    # --- collect path-like strings from tool_input -------------------------------
    candidates: list[tuple[str, str, bool]] = []  # (key, value, strict)

    def is_path_key(key: str) -> bool:
        k = key.casefold()
        return any(w in k for w in PATH_KEY_WORDS) or k in PATH_KEY_NAMES

    def walk(obj, key: str | None, depth: int) -> None:
        if depth > MAX_DEPTH:
            raise ValueError("tool_input nested too deeply")
        if isinstance(obj, dict):
            for k, v in obj.items():
                walk(v, str(k), depth + 1)
        elif isinstance(obj, list):
            for v in obj:
                walk(v, key, depth + 1)
        elif key is not None and is_path_key(key):
            strict = key.casefold() in STRICT_PATH_KEYS
            if not isinstance(obj, str):
                if strict:
                    raise ValueError(f"tool_input.{key} must be a string, got {type(obj).__name__}")
                return
            candidates.append((key, obj, strict))
            if len(candidates) > MAX_CANDIDATES:
                raise ValueError("too many path-like fields in tool_input")

    walk(tool_input, None, 0)

    # --- locked-set machinery ------------------------------------------------------
    hook_root = Path(__file__).resolve().parent.parent

    def find_root(p: Path) -> Path | None:
        for anc in [p, *p.parents]:
            if os.path.lexists(anc / ".git"):
                return anc
        return None

    manifest_cache: dict[Path, set[str]] = {}

    def manifest_keys(root: Path, required: bool) -> set[str]:
        if root in manifest_cache:
            return manifest_cache[root]
        mf = root.joinpath(*MANIFEST_PARTS)
        if not os.path.lexists(mf):
            if required:
                raise FileNotFoundError(f"test-lock manifest missing at {mf}")
            keys: set[str] = set()
        else:
            data = strict_load(mf.read_text(encoding="utf-8"))
            files = data["files"]
            if not isinstance(files, dict):
                raise ValueError("manifest 'files' must be an object")
            keys = {k.casefold() for k in files if isinstance(k, str)}
            if len(keys) != len(files):
                raise ValueError("manifest keys must be strings")
        manifest_cache[root] = keys
        return keys

    def rel_is_locked(parts: tuple[str, ...], keys: set[str]) -> bool:
        if not parts:
            return False
        folded = tuple(p.casefold() for p in parts)
        name = folded[-1]
        if folded[0] in LOCKED_DIRS:
            return True
        if name.startswith("conftest") and name.endswith(".py"):
            return True
        if name in CONFIG_NAMES:
            return True
        return "/".join(folded) in keys

    inode_cache: dict[Path, set[tuple[int, int]]] = {}

    def locked_inodes(root: Path, keys: set[str]) -> set[tuple[int, int]]:
        if root in inode_cache:
            return inode_cache[root]
        found: set[tuple[int, int]] = set()
        for dirpath, dirnames, filenames in os.walk(root):
            here = Path(dirpath)
            rel_dir = here.relative_to(root).parts
            dirnames[:] = [
                d for d in dirnames if d not in SKIP_DIRS and not os.path.lexists(here / d / ".git")
            ]
            for name in filenames:
                if rel_is_locked((*rel_dir, name), keys):
                    try:
                        st = os.stat(here / name)
                    except OSError:
                        continue
                    found.add((st.st_dev, st.st_ino))
        inode_cache[root] = found
        return found

    def relative_parts(target: Path, root: Path) -> tuple[str, ...] | None:
        t = [p.casefold() for p in target.parts]
        r = [p.casefold() for p in root.parts]
        if t[: len(r)] != r:
            return None
        return tuple(target.parts[len(r) :])

    # --- decide ----------------------------------------------------------------
    for key, raw, strict in candidates:
        value = raw.strip()
        if value.startswith("file://"):
            value = value[len("file://") :]
        if not value:
            if strict:
                raise ValueError(f"tool_input.{key} is empty")
            continue
        if "\x00" in value or "\n" in value or len(value) > 4096:
            if strict:
                raise ValueError(f"tool_input.{key} is not a usable path")
            continue  # content-like value under a loosely path-like key (e.g. file_text)
        p = Path(os.path.expanduser(value))
        if not p.is_absolute():
            p = cwd / p
        target = p.resolve(strict=False)

        roots = {hook_root}
        for anchor in (target, cwd.resolve(strict=False)):
            r = find_root(anchor)
            if r is not None:
                roots.add(r.resolve())

        try:
            st = os.stat(target)
            ident = (st.st_dev, st.st_ino)
        except OSError:
            ident = None

        for root in sorted(roots):
            keys = manifest_keys(root, required=(root == hook_root))
            parts = relative_parts(target, root)
            locked = parts is not None and rel_is_locked(parts, keys)
            if not locked and ident is not None:
                locked = ident in locked_inodes(root, keys)
            if locked:
                return True, (
                    f"DENIED: {tool_name} targets {raw!r} ({key}), a locked file under {root} "
                    "(tests/**, hooks/**, conftest*.py, pytest config, or a tests/locked/manifest.json "
                    "entry). Locked files change only through an owner-signed commit."
                )
    return False, ""


if __name__ == "__main__":
    _rc = 2
    try:
        import os as _os  # already loaded at interpreter start-up; never found on sys.path
        import sys as _sys

        # Second layer behind `python3 -I`: never import from the script dir or the cwd.
        _banned = {_os.path.realpath(_os.path.dirname(_os.path.abspath(__file__))), _os.path.realpath(".")}
        _sys.path[:] = [p for p in _sys.path if p and _os.path.realpath(p) not in _banned]
        _deny, _reason = _main(_sys.stdin.read())
        if _deny:
            print(_reason, file=_sys.stderr)
            _rc = 2
        else:
            _rc = 0
    except BaseException as _exc:  # noqa: BLE001 - fail closed on anything at all
        try:
            import sys as _sys

            print(f"DENIED: lock_tests hook failed closed: {_exc!r}", file=_sys.stderr)
        except BaseException:  # noqa: BLE001, S110
            pass
        _rc = 2
    raise SystemExit(_rc)
