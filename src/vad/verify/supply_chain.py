"""verify.supply_chain: gate the code pytest loads at collection time.

Checks, all fail-closed against a checked-in lock file (deps.lock.json):

(a) new/changed-dependency gate -- every dependency declared anywhere in the repo
    (see `_SURFACE_EXTRACTORS` below for the enumerated surfaces) must already be in
    the lock, and its declared version specifier must match the lock's recorded
    specifier *exactly*. An unreviewed addition (including a hallucinated package
    name) or a silent version bump of an already-reviewed name is denied.
(b) unknown-surface gate -- a dependency-bearing file type we do not know how to
    parse (setup.py, Pipfile[.lock], poetry.lock, environment.yml, tox.ini, ...) is
    denied outright rather than silently skipped, so a new packaging surface cannot
    smuggle in an unreviewed dependency just because nobody taught this module to
    read it yet.
(c) pytest plugin control -- pytest is run with autoload of the cacheprovider disabled
    plus an explicit allow-list of plugins; any installed pytest11 entry point outside
    that allow-list is denied.
(d) conftest lock -- every conftest.py in the repo must match a sha256 recorded in the
    lock's `conftest` map; a new or changed one is denied.

Out of scope here (owned alongside the pytest runner): a `pytest_plugins` assignment
inside a locked conftest, and other pytest-plugin/env bypasses -- see
src/vad/verify/runner.py.

A missing or corrupt lock file denies everything rather than defaulting permissive.
"""

from __future__ import annotations

import configparser
import hashlib
import json
import re
import sys
import tomllib
from importlib import metadata
from pathlib import Path

from vad.verify.strict_json import GovernanceError
from vad.verify.strict_json import load as load_governance_json

DEFAULT_LOCK_PATH = Path(__file__).with_name("deps.lock.json")

_IGNORED_DIR_NAMES = {".git", ".venv", "node_modules", "__pycache__", ".mypy_cache", ".ruff_cache"}

# Filenames/patterns that can declare dependencies but that this module does not (yet)
# parse. Their mere presence is denied by check_unknown_surfaces() rather than being
# silently ignored -- see module docstring, gate (b).
_UNKNOWN_SURFACE_NAMES = {
    "setup.py",
    "Pipfile",
    "Pipfile.lock",
    "poetry.lock",
    "environment.yml",
    "environment.yaml",
    "tox.ini",
    "Brewfile",
    "uv.lock",
}

_NAME_RE = re.compile(r"^[A-Za-z0-9_.\-]+")


def normalize_name(name: str) -> str:
    """PEP 503 style normalization so 'Pre-Commit', 'pre_commit', 'pre.commit' match."""
    return re.sub(r"[-_.]+", "-", name).lower()


def _requirement_name(requirement: str) -> str:
    match = _NAME_RE.match(requirement.strip())
    return normalize_name(match.group(0)) if match else normalize_name(requirement.strip())


def _requirement_spec(requirement: str) -> str:
    """The part of a PEP 508-ish requirement string after the bare package name."""
    stripped = requirement.strip()
    match = _NAME_RE.match(stripped)
    return stripped[match.end() :].strip() if match else ""


def _relpath_ignored(rel_parts: tuple[str, ...]) -> bool:
    if any(part in _IGNORED_DIR_NAMES for part in rel_parts):
        return True
    return len(rel_parts) >= 2 and rel_parts[0] == ".claude" and rel_parts[1] == "worktrees"


def _walk(root: Path):
    for path in root.rglob("*"):
        if path.is_dir():
            continue
        try:
            rel_parts = path.relative_to(root).parts
        except ValueError:
            continue
        if _relpath_ignored(rel_parts):
            continue
        yield path


# -- dependency surface extraction: each returns {normalized name: (spec, source)} ----


def _pep508_list(reqs: object, source: str) -> dict[str, tuple[str, str]]:
    out: dict[str, tuple[str, str]] = {}
    if not isinstance(reqs, list):
        return out
    for req in reqs:
        if not isinstance(req, str) or not req.strip():
            continue
        name = _requirement_name(req)
        out[name] = (_requirement_spec(req), source)
    return out


def _project_table(data: dict, source: str) -> dict[str, tuple[str, str]]:
    project = data.get("project", {})
    out = dict(_pep508_list(project.get("dependencies", []), f"{source}:[project.dependencies]"))
    for group, reqs in project.get("optional-dependencies", {}).items():
        out.update(_pep508_list(reqs, f"{source}:[project.optional-dependencies.{group}]"))
    return out


def _build_system_table(data: dict, source: str) -> dict[str, tuple[str, str]]:
    build_system = data.get("build-system", {})
    return _pep508_list(build_system.get("requires", []), f"{source}:[build-system].requires")


def _dependency_groups_table(data: dict, source: str) -> dict[str, tuple[str, str]]:
    out: dict[str, tuple[str, str]] = {}
    for group, reqs in data.get("dependency-groups", {}).items():
        # PEP 735 groups may also contain {"include-group": "..."} references, which
        # are not themselves package dependencies -- only plain strings are.
        strings = [r for r in reqs if isinstance(r, str)] if isinstance(reqs, list) else []
        out.update(_pep508_list(strings, f"{source}:[dependency-groups.{group}]"))
    return out


def _table_style_deps(table: object, source: str) -> dict[str, tuple[str, str]]:
    """[tool.poetry.dependencies]-shaped table: {name: spec-string-or-table}."""
    out: dict[str, tuple[str, str]] = {}
    if not isinstance(table, dict):
        return out
    for name, spec in table.items():
        if normalize_name(name) == "python":
            continue
        spec_str = spec if isinstance(spec, str) else json.dumps(spec, sort_keys=True)
        out[normalize_name(name)] = (spec_str, source)
    return out


def _poetry_table(data: dict, source: str) -> dict[str, tuple[str, str]]:
    poetry = data.get("tool", {}).get("poetry", {})
    out = dict(_table_style_deps(poetry.get("dependencies", {}), f"{source}:[tool.poetry.dependencies]"))
    out.update(
        _table_style_deps(poetry.get("dev-dependencies", {}), f"{source}:[tool.poetry.dev-dependencies]")
    )
    for group_name, group in poetry.get("group", {}).items():
        if isinstance(group, dict):
            out.update(
                _table_style_deps(
                    group.get("dependencies", {}),
                    f"{source}:[tool.poetry.group.{group_name}.dependencies]",
                )
            )
    return out


def _pdm_table(data: dict, source: str) -> dict[str, tuple[str, str]]:
    pdm = data.get("tool", {}).get("pdm", {})
    out: dict[str, tuple[str, str]] = {}
    for group, reqs in pdm.get("dev-dependencies", {}).items():
        out.update(_pep508_list(reqs, f"{source}:[tool.pdm.dev-dependencies.{group}]"))
    return out


def _uv_table(data: dict, source: str) -> dict[str, tuple[str, str]]:
    uv = data.get("tool", {}).get("uv", {})
    out = dict(_pep508_list(uv.get("dev-dependencies", []), f"{source}:[tool.uv.dev-dependencies]"))
    for group, reqs in uv.get("dependency-groups", {}).items():
        out.update(_pep508_list(reqs, f"{source}:[tool.uv.dependency-groups.{group}]"))
    return out


_PYPROJECT_EXTRACTORS = (
    _project_table,
    _build_system_table,
    _dependency_groups_table,
    _poetry_table,
    _pdm_table,
    _uv_table,
)


def _pyproject_dependencies(path: Path, root: Path) -> dict[str, tuple[str, str]]:
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    source = str(path.relative_to(root))
    out: dict[str, tuple[str, str]] = {}
    for extractor in _PYPROJECT_EXTRACTORS:
        out.update(extractor(data, source))
    return out


def _requirements_txt_dependencies(path: Path, root: Path) -> dict[str, tuple[str, str]]:
    source = str(path.relative_to(root))
    out: dict[str, tuple[str, str]] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or line.startswith(("-r ", "-e ", "--")):
            continue
        name = _requirement_name(line)
        out[name] = (_requirement_spec(line), source)
    return out


def _setup_cfg_dependencies(path: Path, root: Path) -> dict[str, tuple[str, str]]:
    source = str(path.relative_to(root))
    parser = configparser.ConfigParser()
    parser.read_string(path.read_text(encoding="utf-8"))
    out: dict[str, tuple[str, str]] = {}

    def _reqs_from(raw: str) -> list[str]:
        return [line.strip() for line in raw.splitlines() if line.strip()]

    if parser.has_option("options", "install_requires"):
        for req in _reqs_from(parser.get("options", "install_requires")):
            out[_requirement_name(req)] = (_requirement_spec(req), f"{source}:[options].install_requires")
    if parser.has_section("options.extras_require"):
        for extra in parser.options("options.extras_require"):
            for req in _reqs_from(parser.get("options.extras_require", extra)):
                out[_requirement_name(req)] = (
                    _requirement_spec(req),
                    f"{source}:[options.extras_require].{extra}",
                )
    return out


def declared_dependencies(root: Path) -> dict[str, tuple[str, str]]:
    """Return {normalized name: (raw specifier, source)} for every known surface."""
    declared: dict[str, tuple[str, str]] = {}
    pyproject = root / "pyproject.toml"
    if pyproject.exists():
        declared.update(_pyproject_dependencies(pyproject, root))
    for path in _walk(root):
        if path.name.startswith("requirements") and path.name.endswith(".txt"):
            declared.update(_requirements_txt_dependencies(path, root))
        elif path.name == "setup.cfg":
            declared.update(_setup_cfg_dependencies(path, root))
        elif path.name == "pyproject.toml" and path != pyproject:
            # a pyproject.toml other than the repo root's (e.g. a vendored sub-project)
            declared.update(_pyproject_dependencies(path, root))
    return declared


def find_unknown_dependency_surfaces(root: Path) -> list[str]:
    """Dependency-bearing files present that this module does not know how to parse."""
    found = []
    for path in _walk(root):
        if path.name in _UNKNOWN_SURFACE_NAMES:
            found.append(str(path.relative_to(root)))
    return sorted(found)


def load_lock(path: Path = DEFAULT_LOCK_PATH) -> dict | None:
    """Return the parsed lock file, or None if it is missing, corrupt, or ambiguous.

    Uses strict_json so a lock with duplicate JSON keys (which `json.loads` would
    silently resolve to "last one wins") is treated the same as corrupt: fail closed
    rather than trusting whichever duplicate happened to parse last.
    """
    try:
        return load_governance_json(path, expect=dict)
    except GovernanceError:
        return None


def check_new_dependencies(root: Path, lock_path: Path = DEFAULT_LOCK_PATH) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    notes: list[str] = []
    lock = load_lock(lock_path)
    if lock is None:
        errors.append(
            f"supply_chain: dependency lock {lock_path} missing or corrupt; denying all dependencies"
        )
        return errors, notes
    allowed = lock.get("dependencies", {})
    declared = declared_dependencies(root)
    unlisted = 0
    mismatched = 0
    for name in sorted(declared):
        spec, source = declared[name]
        if name not in allowed:
            errors.append(f"supply_chain: dependency {name!r} ({source}, {spec!r}) is not in the lock")
            unlisted += 1
            continue
        locked_spec = allowed[name].get("spec") if isinstance(allowed[name], dict) else allowed[name]
        if locked_spec != spec:
            errors.append(
                f"supply_chain: dependency {name!r} ({source}) specifier {spec!r} does not match "
                f"the lock's {locked_spec!r}; bumping a version needs a reviewed lock update"
            )
            mismatched += 1
    notes.append(
        f"supply_chain: {len(declared)} declared dependencies, {unlisted} unlisted, {mismatched} mismatched"
    )
    return errors, notes


def check_unknown_surfaces(root: Path, lock_path: Path = DEFAULT_LOCK_PATH) -> tuple[list[str], list[str]]:
    del lock_path  # unused; kept so this fits check_supply_chain's uniform (root, lock_path) call shape
    errors: list[str] = []
    notes: list[str] = []
    found = find_unknown_dependency_surfaces(root)
    for rel in found:
        errors.append(
            f"supply_chain: {rel!r} is a dependency-bearing surface this checker does not parse "
            "(add support for it, or move its dependencies to a known surface)"
        )
    notes.append(f"supply_chain: {len(found)} unknown dependency-bearing surfaces")
    return errors, notes


def pytest_args(lock_path: Path = DEFAULT_LOCK_PATH) -> list[str]:
    """pytest CLI args: disable cacheprovider autoload, explicitly allow only locked plugins."""
    lock = load_lock(lock_path)
    allowed = lock.get("allowed_pytest_plugins", []) if lock else []
    args = ["-p", "no:cacheprovider"]
    for plugin in allowed:
        args += ["-p", plugin]
    return args


def installed_pytest_plugins() -> list[str]:
    """Names of installed pytest11 entry points (pytest plugins that would autoload)."""
    return sorted({ep.name for ep in metadata.entry_points(group="pytest11")})


def check_pytest_plugins(lock_path: Path = DEFAULT_LOCK_PATH) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    notes: list[str] = []
    lock = load_lock(lock_path)
    if lock is None:
        errors.append(f"supply_chain: dependency lock {lock_path} missing or corrupt; denying all plugins")
        return errors, notes
    allowed = set(lock.get("allowed_pytest_plugins", []))
    discovered = installed_pytest_plugins()
    unlisted = [name for name in discovered if name not in allowed]
    for name in unlisted:
        errors.append(f"supply_chain: pytest plugin {name!r} is installed but not in the allow-list")
    notes.append(f"supply_chain: {len(discovered)} pytest11 plugins discovered, {len(unlisted)} unlisted")
    return errors, notes


def find_conftests(root: Path) -> list[Path]:
    return sorted(p for p in _walk(root) if p.name == "conftest.py")


def hash_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check_conftest(root: Path, lock_path: Path = DEFAULT_LOCK_PATH) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    notes: list[str] = []
    lock = load_lock(lock_path)
    if lock is None:
        errors.append(
            f"supply_chain: dependency lock {lock_path} missing or corrupt; denying all conftest.py"
        )
        return errors, notes
    locked = lock.get("conftest", {})
    found = find_conftests(root)
    flagged = 0
    for path in found:
        rel = str(path.relative_to(root))
        digest = hash_file(path)
        if rel not in locked:
            errors.append(f"supply_chain: conftest.py {rel!r} is new and not in the lock")
            flagged += 1
            continue
        elif locked[rel] != digest:
            errors.append(
                f"supply_chain: conftest.py {rel!r} hash changed; update the lock in the same commit"
            )
            flagged += 1
    notes.append(f"supply_chain: {len(found)} conftest.py files, {flagged} flagged")
    return errors, notes


def check_supply_chain(root: Path, lock_path: Path = DEFAULT_LOCK_PATH) -> tuple[list[str], list[str]]:
    """Run all supply-chain guards and combine their results."""
    errors: list[str] = []
    notes: list[str] = []
    for check_fn in (check_new_dependencies, check_unknown_surfaces, check_conftest):
        e, n = check_fn(root, lock_path)
        errors += e
        notes += n
    e, n = check_pytest_plugins(lock_path)
    errors += e
    notes += n
    return errors, notes


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    root = Path(argv[0]) if argv else Path(".")
    errors, notes = check_supply_chain(root)
    for note in notes:
        print(note)
    for error in errors:
        print(f"ERROR {error}", file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
