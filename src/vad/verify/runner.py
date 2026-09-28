"""The one hardened way VAD runs pytest (used by verify and by the holdout runner).

Everything the repo under test could use to neuter a test run is pinned or ignored:

- Interpreter: the verifier venv's absolute interpreter, run with ``python -I``
  (isolated mode: PYTHON* env vars, the user site dir, the cwd and the script dir
  are all ignored), so ``PYTHONPATH=src`` tricks and a ``pytest.py`` in the cwd
  cannot shadow the real tool.
- Config: ``-c <verifier-owned ini>`` plus ``--rootdir`` and ``--confcutdir``
  pinned, so the repo's pyproject.toml / pytest.ini / tox.ini / setup.cfg
  (``addopts = --co``, ``testpaths``, ...) and any ancestor conftest.py or ini
  (e.g. one planted above a temp dir) are never read. ``xfail_strict`` is forced
  on and the cache provider is disabled.
- Environment: rebuilt from a small allowlist. Every PYTEST_* and PYTHON* name
  from the parent is dropped (PYTEST_ADDOPTS, PYTEST_PLUGINS, PYTHONPATH, ...);
  PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 is set; HOME and TMPDIR point at a fresh
  verifier-owned temp dir (so ~/.netrc, ~/.pypirc, ... are not the real ones).
- Imports: ``--import-mode=importlib`` so test directories are not prepended to
  sys.path, and a pre-flight scan refuses to run at all when the repo root, src/
  or the test tree holds a module that shadows a tool or stdlib name
  (pytest.py, pytest/, _pytest, sitecustomize.py, usercustomize.py, json.py, ...).
- Verdict: taken from the junit XML report, not from the exit code alone. Any
  failure or error fails the run, zero tests fails the run, every expected test
  id (from the locked manifest or the pinned holdout manifest) must be collected
  AND passed, and a skip or xfail inside a locked file fails the run.

What this cannot stop (documented, not silently accepted): code under test runs in
the same process as pytest, so a package that monkeypatches ``_pytest`` on import,
or a conftest.py hookwrapper that rewrites reports, can still forge outcomes. The
defence against those is the test lock (conftest*.py and tests/** are hash-locked
and compared to the base ref in CI) and the owner-signed harness review; CI on the
delivered commit is the authority, local runs are advisory.

Stdlib only.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess  # noqa: S404 - running pytest is the whole point
import sys
import tempfile
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from xml.parsers import expat

# Parent-environment names that may pass through to the test process. Everything
# else is dropped. Deliberately tiny: verification needs no credentials.
ENV_ALLOWLIST = ("PATH", "LANG", "LC_ALL", "LC_CTYPE", "TZ", "SYSTEMROOT", "COMSPEC", "PATHEXT")

# Module names that must never be importable from a repo-controlled directory.
TOOL_SHADOW_NAMES = frozenset(
    {"pytest", "_pytest", "pluggy", "py", "sitecustomize", "usercustomize", "iniconfig", "packaging"}
)
SHADOW_NAMES = TOOL_SHADOW_NAMES | frozenset(sys.stdlib_module_names)

# Directories never scanned for shadowing modules or conftest files.
SKIP_DIRS = frozenset({".git", ".venv", "venv", ".tox", ".nox", "node_modules", "__pycache__", ".mypy_cache"})

VERIFIER_INI = """\
[pytest]
addopts =
xfail_strict = true
python_files = test_*.py *_test.py
python_classes = Test
python_functions = test
junit_family = xunit2
junit_suite_name = vad
"""

DEFAULT_TIMEOUT_S = 1800


@dataclass
class RunResult:
    """Outcome of one hardened pytest run. ``ok`` is the only verdict callers use."""

    ok: bool
    errors: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    outcomes: dict[str, str] = field(default_factory=dict)  # junit key -> passed/failed/error/skipped/xfailed
    collected: list[str] = field(default_factory=list)  # node ids (collect-only runs)
    details: dict[str, str] = field(default_factory=dict)  # junit key -> failure/error text (longrepr)
    returncode: int | None = None
    output: str = ""


def verifier_python() -> str:
    """Absolute path of the verifier venv's interpreter.

    Not symlink-resolved on purpose: resolving a venv's python/bin symlink would
    step out of the venv and lose its site-packages.
    """
    return os.path.abspath(sys.executable)


def junit_key(nodeid: str) -> str:
    """Map a pytest node id to the (classname, name) key junitxml records.

    Mirrors ``_pytest.junitxml.mangle_test_address`` with no junit_prefix.
    """
    path, bracket, params = nodeid.partition("[")
    names = path.split("::")
    names[0] = re.sub(r"\.py$", "", names[0].replace("/", "."))
    names[-1] += bracket + params
    return ".".join(names[:-1]) + "::" + names[-1]


def _file_classname_prefix(rel_file: str) -> str:
    return re.sub(r"\.py$", "", rel_file.replace("/", "."))


def _is_module_entry(entry: Path) -> str | None:
    """Return the importable module name ``entry`` would provide, or None."""
    name = entry.name
    if entry.is_dir():
        if name in TOOL_SHADOW_NAMES:
            return name  # even a namespace package dir named pytest/ is refused
        if (entry / "__init__.py").exists():
            return name
        return None
    for suffix in (".py", ".pyc", ".pyw", ".so", ".pyd", ".pth"):
        if name.endswith(suffix):
            stem = name[: -len(suffix)].split(".", 1)[0]
            return stem if suffix != ".pth" else name
    return None


def find_shadowing(dirs: Iterable[Path]) -> list[str]:
    """Modules in ``dirs`` (top level of each) that shadow a tool or stdlib name."""
    problems: list[str] = []
    for d in dirs:
        if not d.is_dir():
            continue
        for entry in sorted(d.iterdir()):
            mod = _is_module_entry(entry)
            if mod is None:
                continue
            if mod.endswith(".pth"):
                problems.append(f"runner: {entry} is a .pth file in a repo-controlled path; refusing to run")
            elif mod in SHADOW_NAMES:
                problems.append(f"runner: {entry} shadows the tool/stdlib module {mod!r}; refusing to run")
    return problems


def _test_dirs(root: Path, targets: Iterable[str]) -> list[Path]:
    """Every directory under the test targets (each may land on sys.path in some import modes)."""
    out: list[Path] = []
    for t in targets:
        base = (root / t).resolve()
        if base.is_file():
            base = base.parent
        if not base.is_dir():
            continue
        out.append(base)
        for dirpath, dirnames, _ in os.walk(base):
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
            out.extend(Path(dirpath) / d for d in dirnames)
    return out


def shadow_scan_dirs(root: Path, targets: Iterable[str]) -> list[Path]:
    return [root, root / "src", *_test_dirs(root, targets)]


def build_env(base_env: Mapping[str, str], workdir: Path) -> dict[str, str]:
    """The test process environment: allowlisted names only, plus pinned values."""
    env = {k: base_env[k] for k in ENV_ALLOWLIST if k in base_env}
    home = workdir / "home"
    tmp = workdir / "tmp"
    home.mkdir(exist_ok=True)
    tmp.mkdir(exist_ok=True)
    env.update(
        {
            "HOME": str(home),
            "USERPROFILE": str(home),
            "TMPDIR": str(tmp),
            "TMP": str(tmp),
            "TEMP": str(tmp),
            "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONNOUSERSITE": "1",
        }
    )
    return env


def pytest_argv(python: str, ini: Path, rootdir: Path, confcutdir: Path, targets: list[str]) -> list[str]:
    return [
        python,
        "-I",
        "-m",
        "pytest",
        "-c",
        str(ini),
        "--rootdir",
        str(rootdir),
        "--confcutdir",
        str(confcutdir),
        "-p",
        "no:cacheprovider",
        "-o",
        "xfail_strict=true",
        "-o",
        "addopts=",
        "--import-mode=importlib",
        *targets,
    ]


class JunitError(ValueError):
    """The junit report is missing, malformed, or carries a DTD/entity declaration."""


def _reject_dtd(*_args: object) -> None:
    raise JunitError("junit report declares a DOCTYPE/ENTITY/external entity; refusing to parse it")


def parse_junit(path: Path) -> dict[str, str]:
    """junit key -> outcome. Raises on a missing/unparseable report (callers fail closed)."""
    return parse_junit_details(path)[0]


def parse_junit_details(path: Path) -> tuple[dict[str, str], dict[str, str]]:
    """(junit key -> outcome, junit key -> failure/error text). Raises JunitError/OSError.

    Parsed with the stdlib expat parser directly (no ElementTree, no new dependency), with
    every DTD hook turned into a hard error: any DOCTYPE, ENTITY (internal or external),
    external entity reference or unparsed entity makes the whole report unreadable, so
    entity-expansion bombs and external-entity reads cannot happen. pytest never writes a
    DTD into its junit report, so a report that has one is not ours.
    """
    data = path.read_bytes()
    parser = expat.ParserCreate()
    parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
    parser.StartDoctypeDeclHandler = _reject_dtd
    parser.EntityDeclHandler = _reject_dtd
    parser.UnparsedEntityDeclHandler = _reject_dtd
    parser.ExternalEntityRefHandler = _reject_dtd
    parser.SkippedEntityHandler = _reject_dtd

    outcomes: dict[str, str] = {}
    details: dict[str, str] = {}
    stack: list[str] = []
    current: dict[str, str] = {}
    text: list[str] = []

    def start(tag: str, attrs: dict[str, str]) -> None:
        parent = stack[-1] if stack else None
        stack.append(tag)
        if tag == "testcase":
            current.clear()
            current["key"] = f"{attrs.get('classname', '')}::{attrs.get('name', '')}"
            current["outcome"] = "passed"
        elif parent == "testcase" and current:
            if tag in ("failure", "error"):
                current["outcome"] = "failed" if tag == "failure" else "error"
                text.clear()
                if attrs.get("message"):
                    text.append(attrs["message"] + "\n")
            elif tag == "skipped":
                current["outcome"] = "xfailed" if attrs.get("type") == "pytest.xfail" else "skipped"

    def chars(data: str) -> None:
        if len(stack) >= 2 and stack[-2] == "testcase" and stack[-1] in ("failure", "error"):
            text.append(data)

    def end(tag: str) -> None:
        stack.pop()
        if tag in ("failure", "error") and stack and stack[-1] == "testcase" and current:
            key = current["key"]
            details[key] = (details.get(key, "") + "".join(text)).strip("\n") + "\n"
            text.clear()
        if tag == "testcase" and current:
            key, outcome = current["key"], current["outcome"]
            # A key seen twice (e.g. a teardown error on a passed test) keeps the worst outcome.
            if outcomes.get(key, "passed") == "passed":
                outcomes[key] = outcome
            current.clear()

    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.CharacterDataHandler = chars
    try:
        parser.Parse(data, True)
    except expat.ExpatError as exc:
        raise JunitError(f"junit report is not well-formed XML: {exc}") from exc
    return outcomes, details


def failure_summaries(result: RunResult, max_lines: int = 40) -> list[str]:
    """One block per failed/errored test: its id and the tail of its traceback (longrepr).

    Every failure is reported, not only the first, so a CI log is diagnosable on its own.
    """
    blocks: list[str] = []
    for key in sorted(result.details):
        if result.outcomes.get(key) not in ("failed", "error"):
            continue
        lines = result.details[key].rstrip("\n").splitlines()
        if len(lines) > max_lines:
            lines = [f"... ({len(lines) - max_lines} earlier line(s) omitted)", *lines[-max_lines:]]
        blocks.append(f"---- {key} ({result.outcomes[key]})\n" + "\n".join(lines))
    return blocks


def evaluate(
    outcomes: Mapping[str, str], expected_ids: Iterable[str], locked_files: Iterable[str]
) -> list[str]:
    """Apply the verdict rules to parsed junit outcomes. Returns errors (empty = pass)."""
    errors: list[str] = []
    if not outcomes:
        errors.append("runner: no tests were collected and run (an empty run is never a pass)")
    for key, outcome in sorted(outcomes.items()):
        if outcome in ("failed", "error"):
            errors.append(f"runner: {key} {outcome}")
    for nodeid in sorted(set(expected_ids)):
        outcome = outcomes.get(junit_key(nodeid))
        if outcome is None:
            errors.append(f"runner: expected test {nodeid} was not collected (deselected/ignored/removed)")
        elif outcome != "passed":
            errors.append(f"runner: expected test {nodeid} did not pass ({outcome})")
    prefixes = {_file_classname_prefix(f) for f in locked_files if f.endswith(".py")}
    for key, outcome in sorted(outcomes.items()):
        if outcome not in ("skipped", "xfailed"):
            continue
        classname = key.split("::", 1)[0]
        if any(classname == p or classname.startswith(p + ".") for p in prefixes):
            errors.append(f"runner: {key} in a locked file was {outcome}; locked tests must run and pass")
    return errors


def run_pytest(
    rootdir: Path,
    targets: list[str],
    *,
    expected_ids: Iterable[str] = (),
    locked_files: Iterable[str] = (),
    python: str | None = None,
    collect_only: bool = False,
    base_env: Mapping[str, str] | None = None,
    timeout: int = DEFAULT_TIMEOUT_S,
) -> RunResult:
    """Run pytest the hardened way. Fails closed on anything unexpected."""
    rootdir = rootdir.resolve()
    expected_ids = list(expected_ids)
    locked_files = list(locked_files)
    result = RunResult(ok=False)

    shadows = find_shadowing(shadow_scan_dirs(rootdir, targets))
    if shadows:
        result.errors.extend(shadows)
        return result

    workdir = Path(tempfile.mkdtemp(prefix="vad-runner-"))
    try:
        ini = workdir / "verifier-pytest.ini"
        ini.write_text(VERIFIER_INI, encoding="utf-8")
        junit = workdir / "junit.xml"
        argv = pytest_argv(python or verifier_python(), ini, rootdir, rootdir, targets)
        if collect_only:
            argv += ["--collect-only", "-q"]
        else:
            argv += ["-q", f"--junitxml={junit}"]
        env = build_env(os.environ if base_env is None else base_env, workdir)
        try:
            proc = subprocess.run(  # noqa: S603 - fixed argv, no shell
                argv,
                cwd=str(rootdir),
                env=env,
                capture_output=True,
                text=True,
                check=False,
                timeout=timeout,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            result.errors.append(f"runner: could not run pytest: {exc}")
            return result
        result.returncode = proc.returncode
        result.output = proc.stdout + proc.stderr

        if collect_only:
            if proc.returncode != 0:
                result.errors.append(f"runner: collection failed (exit {proc.returncode})")
            result.collected = [
                line.strip() for line in proc.stdout.splitlines() if "::" in line and not line.startswith(" ")
            ]
            if not result.collected:
                result.errors.append("runner: collected no tests")
            result.ok = not result.errors
            return result

        try:
            result.outcomes, result.details = parse_junit_details(junit)
        except (OSError, JunitError) as exc:
            result.errors.append(f"runner: junit report unreadable ({exc}); exit {proc.returncode}")
            return result
        result.errors.extend(evaluate(result.outcomes, expected_ids, locked_files))
        if proc.returncode != 0 and not result.errors:
            result.errors.append(f"runner: pytest exited {proc.returncode} although every test passed")
        passed = sum(1 for o in result.outcomes.values() if o == "passed")
        result.notes.append(
            f"runner: {passed}/{len(result.outcomes)} passed; {len(expected_ids)} expected id(s) checked"
        )
        result.ok = not result.errors
        return result
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    """Run the repo's locked test suite: ``python -m vad.verify.runner [--root R]``."""
    from vad.verify import test_lock

    parser = argparse.ArgumentParser(prog="python -m vad.verify.runner")
    parser.add_argument("--root", default=".", help="repo root (default: cwd)")
    parser.add_argument("targets", nargs="*", default=["tests"], help="test paths (default: tests)")
    args = parser.parse_args(argv)
    root = Path(args.root).resolve()

    try:
        manifest = test_lock.load_manifest(root)
    except test_lock.GovernanceError as exc:
        print(f"ERROR runner: cannot load the test-lock manifest: {exc}", file=sys.stderr)
        return 1
    res = run_pytest(
        root, args.targets or ["tests"], expected_ids=manifest["tests"], locked_files=list(manifest["files"])
    )
    for n in res.notes:
        print(n)
    if not res.ok:
        blocks = failure_summaries(res)
        if blocks:
            print("\n\n".join(blocks), file=sys.stderr)
        else:
            tail = "\n".join(res.output.splitlines()[-30:])
            if tail:
                print(tail, file=sys.stderr)
        for e in res.errors:
            print(f"ERROR {e}", file=sys.stderr)
        return 1
    print("runner: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
