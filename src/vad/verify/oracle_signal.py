"""Advisory static check: does a test change actually exercise the code under test?

Flags test functions whose only assertions touch a mock/stub (call count, call args,
``.called``, a trivial ``assert True``) rather than the real return value or state of
the code under test, plus a few adjacent smells: no assertion at all, or patching out
the very function the test's name claims to cover and then asserting only on that
patch's mock.

This is a heuristic, AST-based lint, not a proof. It is intentionally conservative
about what counts as "the code under test": anything that is not obviously a mock is
treated as real signal. It is meant to surface tests worth a human's second look, not
to be a ground truth of test quality.

Fail-closed: a test file this module cannot parse, or a git diff it cannot compute
when it was asked to, is flagged/errored rather than silently skipped or passed.

CLI: ``python -m vad.verify.oracle_signal [--base <ref>] [paths...]``

- With ``paths``: analyze exactly those files (or, for a directory, every
  ``test_*.py``/``*_test.py`` file under it), regardless of git history. This is the
  mode used to check a fixed set of files, e.g. in a test suite or a pre-staged patch.
- Without ``paths``: discover test files changed relative to ``--base`` (default
  ``HEAD``) via ``git diff`` against the current working tree, and analyze the
  current (working-tree) content of each one.

Exit codes: 0 no test change flagged, 1 at least one flagged, 2 internal error
(bad arguments, git failure, or anything else this module did not anticipate --
fail closed rather than reporting a false "clean").

Wired, but advisory-only (build.data / decision 0012): ``vad.checks.check_oracle_signal``
runs this module's analysis over the build's own changed test files and reports the
findings as ``notes``, never as ``errors`` -- so ``guard_wired`` counts it wired (it is
reachable from ``CHECKS`` and actually executed) without this still-`scheduled`,
weakly-evidenced heuristic ever failing ``scripts/verify`` or CI. See
``vad.checks.check_oracle_signal`` for the wiring and the reason it stays advisory.
"""

from __future__ import annotations

import argparse
import ast
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

# -- constants -----------------------------------------------------------------------

MOCK_CONSTRUCTORS = frozenset(
    {"Mock", "MagicMock", "AsyncMock", "PropertyMock", "NonCallableMock", "create_autospec"}
)
MOCK_ASSERT_METHODS = frozenset(
    {
        "assert_called",
        "assert_called_once",
        "assert_called_with",
        "assert_called_once_with",
        "assert_any_call",
        "assert_has_calls",
        "assert_not_called",
        "assert_awaited",
        "assert_awaited_once",
        "assert_awaited_with",
        "assert_awaited_once_with",
        "assert_not_awaited",
    }
)
UNITTEST_ASSERT_METHODS = frozenset(
    {
        "assertEqual",
        "assertNotEqual",
        "assertTrue",
        "assertFalse",
        "assertIs",
        "assertIsNot",
        "assertIsNone",
        "assertIsNotNone",
        "assertIn",
        "assertNotIn",
        "assertIsInstance",
        "assertNotIsInstance",
        "assertAlmostEqual",
        "assertGreater",
        "assertGreaterEqual",
        "assertLess",
        "assertLessEqual",
        "assertCountEqual",
        "assertListEqual",
        "assertDictEqual",
    }
)
RAISES_NAMES = frozenset({"raises", "assertRaises", "assertRaisesRegex", "pytest.raises"})
TEST_FILE_PREFIXES = ("test_",)
TEST_FILE_SUFFIXES = ("_test.py",)
_MOCK_NAME_HINT = "mock"


@dataclass
class Finding:
    file: str
    function: str
    lineno: int
    reasons: tuple[str, ...] = field(default_factory=tuple)

    def render(self) -> str:
        reasons = ", ".join(self.reasons)
        return f"{self.file}:{self.lineno}: {self.function}: {reasons}"


# -- AST helpers -----------------------------------------------------------------------


def _attr_chain(expr: ast.AST) -> list[str]:
    """Dotted-name components of a Name/Attribute chain, root first. [] if neither."""
    parts: list[str] = []
    node = expr
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        parts.reverse()
        return parts
    return []


def _referenced_names(expr: ast.AST) -> set[str]:
    return {node.id for node in ast.walk(expr) if isinstance(node, ast.Name)}


def _is_trivial(expr: ast.AST) -> bool:
    """``assert True`` / ``assert 1`` / ``assert "x"`` / ``assert 1 == 1``: no real check."""
    if isinstance(expr, ast.Constant) and expr.value not in (False, None, 0, "", b""):
        return True
    if isinstance(expr, ast.Compare) and isinstance(expr.left, ast.Constant):
        try:
            left_dump = ast.dump(expr.left)
            if all(ast.dump(c) == left_dump for c in expr.comparators):
                return True
        except (TypeError, RecursionError):
            pass
    return False


def _is_mock_producer_call(call: ast.Call) -> bool:
    chain = _attr_chain(call.func)
    if not chain:
        return False
    if chain[-1] in MOCK_CONSTRUCTORS:
        return True
    return "patch" in chain


def _is_test_function(node: ast.AST) -> bool:
    return isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name.startswith("test")


def _is_test_class(node: ast.AST) -> bool:
    return isinstance(node, ast.ClassDef) and node.name.startswith("Test")


def _has_patch_decorator(node: ast.FunctionDef | ast.AsyncFunctionDef) -> int:
    """Count of @patch / @mock.patch / @patch.object decorators on a function."""
    count = 0
    for dec in node.decorator_list:
        call = dec if isinstance(dec, ast.Call) else None
        chain = _attr_chain(call.func if call else dec)
        if "patch" in chain:
            count += 1
    return count


def _walk_own_body(node: ast.AST):
    """Yield every descendant statement/expression in a function's own body, not
    descending into a nested function/class definition (that is its own unit)."""
    for child in ast.iter_child_nodes(node):
        if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef | ast.Lambda):
            continue
        yield child
        yield from _walk_own_body(child)


def _is_mock_derived(value: ast.AST, mock_names: set[str]) -> bool:
    """True for a Name/Attribute/Call rooted at a known mock (e.g. ``client.fetch()``,
    ``mock_obj.return_value``, an alias ``m = mock_obj``) -- itself mock-ish, since it
    carries only what the test told the mock to return, not real product output."""
    if isinstance(value, ast.Call):
        value = value.func
    chain = _attr_chain(value)
    return bool(chain) and chain[0] in mock_names


def _collect_mock_names(func: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    mock_names: set[str] = set()

    args = func.args
    params = [a.arg for a in (*args.posonlyargs, *args.args, *args.kwonlyargs)]
    non_self = [p for p in params if p not in ("self", "cls")]
    patch_count = _has_patch_decorator(func)
    if patch_count:
        # patch decorators inject trailing positional args, closest decorator first.
        mock_names.update(non_self[-patch_count:] if patch_count <= len(non_self) else non_self)
    for p in non_self:
        if _MOCK_NAME_HINT in p.lower():
            mock_names.add(p)
    if "mocker" in non_self:
        mock_names.add("mocker")

    for node in _walk_own_body(func):
        if isinstance(node, ast.Assign):
            target_names = [t.id for t in node.targets if isinstance(t, ast.Name)]
            if isinstance(node.value, ast.Call) and _is_mock_producer_call(node.value):
                mock_names.update(target_names)
            elif _is_mock_derived(node.value, mock_names):
                # a value read off an already-known mock (e.g. `data = client.fetch()`,
                # `rv = mock_obj.return_value`) is itself mock-ish, not real product output.
                mock_names.update(target_names)
        elif isinstance(node, ast.With | ast.AsyncWith):
            for item in node.items:
                if (
                    isinstance(item.context_expr, ast.Call)
                    and _is_mock_producer_call(item.context_expr)
                    and isinstance(item.optional_vars, ast.Name)
                ):
                    mock_names.add(item.optional_vars.id)
    return mock_names


def _classify(expr: ast.AST, mock_names: set[str]) -> str:
    if _is_trivial(expr):
        return "trivial"
    refs = _referenced_names(expr)
    if not refs:
        return "trivial"
    if refs <= mock_names:
        return "mock_only"
    return "strong"


def _is_raises_context(call: ast.Call) -> bool:
    chain = _attr_chain(call.func)
    return bool(chain) and chain[-1] in {"raises", "assertRaises", "assertRaisesRegex"}


def _block_has_nonmock_call(stmts: list[ast.stmt], mock_names: set[str]) -> bool:
    for stmt in stmts:
        for node in ast.walk(stmt):
            if isinstance(node, ast.Call):
                chain = _attr_chain(node.func)
                root = chain[0] if chain else None
                if root is not None and root not in mock_names:
                    return True
    return False


def _classify_function(func: ast.FunctionDef | ast.AsyncFunctionDef) -> tuple[list[str], list[str]]:
    """Return (classifications, extra_reason_tags) for one test function."""
    mock_names = _collect_mock_names(func)
    classifications: list[str] = []
    patch_targets: list[str] = []

    for dec in func.decorator_list:
        call = dec if isinstance(dec, ast.Call) else None
        chain = _attr_chain(call.func) if call else []
        first_arg = call.args[0] if call and call.args else None
        if (
            chain
            and "patch" in chain
            and isinstance(first_arg, ast.Constant)
            and isinstance(first_arg.value, str)
        ):
            patch_targets.append(first_arg.value)

    for node in _walk_own_body(func):
        if isinstance(node, ast.Assert):
            classifications.append(_classify(node.test, mock_names))
        elif isinstance(node, ast.With | ast.AsyncWith):
            for item in node.items:
                call = item.context_expr
                if isinstance(call, ast.Call) and _is_mock_producer_call(call):
                    continue  # handled as a mock-name binding, not an assertion
                if isinstance(call, ast.Call) and _is_raises_context(call):
                    body = getattr(node, "body", [])
                    classifications.append(
                        "strong" if _block_has_nonmock_call(body, mock_names) else "mock_only"
                    )
                if isinstance(call, ast.Call) and _is_mock_producer_call(call):
                    first_arg = call.args[0] if call.args else None
                    if isinstance(first_arg, ast.Constant) and isinstance(first_arg.value, str):
                        patch_targets.append(first_arg.value)
        elif isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
            call = node.value
            chain = _attr_chain(call.func)
            if not chain:
                continue
            attr = chain[-1]
            if attr in MOCK_ASSERT_METHODS:
                classifications.append("mock_only")
            elif attr in UNITTEST_ASSERT_METHODS:
                refs: set[str] = set()
                for a in call.args:
                    refs |= _referenced_names(a)
                if not refs:
                    classifications.append("trivial")
                elif refs <= mock_names:
                    classifications.append("mock_only")
                else:
                    classifications.append("strong")

    return classifications, patch_targets


def _guessed_target_tokens(name: str) -> set[str]:
    stripped = name[5:] if name.startswith("test_") else name[4:]
    return {t for t in stripped.split("_") if t and len(t) > 2}


def analyze_function(func: ast.FunctionDef | ast.AsyncFunctionDef, file: str) -> Finding | None:
    classifications, patch_targets = _classify_function(func)
    reasons: list[str] = []
    if not classifications:
        reasons.append("no_assertion_on_product_output")
    elif all(c != "strong" for c in classifications):
        reasons.append("assertions_only_exercise_mocks_or_stubs")
    else:
        return None

    tokens = _guessed_target_tokens(func.name)
    for target in patch_targets:
        last = target.rsplit(".", 1)[-1].lower()
        if any(tok in last or last in tok for tok in tokens):
            reasons.append("patches_out_the_function_under_test")
            break

    return Finding(file=file, function=func.name, lineno=func.lineno, reasons=tuple(reasons))


def analyze_source(source: str, filename: str = "<string>") -> list[Finding]:
    try:
        tree = ast.parse(source, filename=filename)
    except (SyntaxError, ValueError):
        return [Finding(file=filename, function="<module>", lineno=1, reasons=("unparseable",))]

    findings: list[Finding] = []

    def visit(node: ast.AST) -> None:
        for child in ast.iter_child_nodes(node):
            if _is_test_class(child):
                for member in child.body:
                    if _is_test_function(member):
                        found = analyze_function(member, filename)
                        if found:
                            findings.append(found)
                visit(child)
            elif _is_test_function(child):
                found = analyze_function(child, filename)
                if found:
                    findings.append(found)
            elif isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                visit(child)

    visit(tree)
    return findings


def analyze_file(path: Path) -> list[Finding]:
    try:
        source = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return [Finding(file=str(path), function="<file>", lineno=1, reasons=(f"unreadable: {exc}",))]
    return analyze_source(source, str(path))


def _is_test_filename(name: str) -> bool:
    return (name.startswith(TEST_FILE_PREFIXES) and name.endswith(".py")) or name.endswith(TEST_FILE_SUFFIXES)


def _expand_paths(paths: list[str]) -> list[Path]:
    out: list[Path] = []
    for raw in paths:
        p = Path(raw)
        if p.is_dir():
            out.extend(sorted(f for f in p.rglob("*.py") if _is_test_filename(f.name)))
        elif p.is_file():
            out.append(p)
        else:
            raise FileNotFoundError(raw)
    return out


def _git_lines(args: list[str], root: Path) -> list[str]:
    result = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {result.stderr.strip()}")
    return [line.strip() for line in result.stdout.splitlines() if line.strip()]


def _changed_test_files(base: str, root: Path) -> list[Path]:
    """Test files changed relative to `base` (committed diff) plus any new, untracked
    test files -- a test added but not yet committed is still a test change."""
    rel_paths = set(_git_lines(["diff", "--name-only", "--diff-filter=ACMR", base, "--"], root))
    rel_paths.update(_git_lines(["ls-files", "--others", "--exclude-standard"], root))
    files = []
    for rel in sorted(rel_paths):
        if _is_test_filename(Path(rel).name):
            full = root / rel
            if full.is_file():
                files.append(full)
    return files


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m vad.verify.oracle_signal")
    parser.add_argument("--base", default="HEAD", help="git ref to diff against when no paths are given")
    parser.add_argument("paths", nargs="*", help="specific files/directories to analyze directly")
    args = parser.parse_args(argv)

    try:
        files = _expand_paths(args.paths) if args.paths else _changed_test_files(args.base, Path("."))
    except Exception as exc:  # fail closed: an internal error is never a silent pass
        print(f"ERROR oracle_signal: {exc!r}", file=sys.stderr)
        return 2

    try:
        all_findings: list[Finding] = []
        for f in files:
            all_findings.extend(analyze_file(f))
    except Exception as exc:  # fail closed
        print(f"ERROR oracle_signal: internal error: {exc!r}", file=sys.stderr)
        return 2

    print(f"oracle_signal: {len(files)} test file(s) checked, {len(all_findings)} finding(s)")
    for finding in all_findings:
        print(f"ERROR oracle_signal: {finding.render()}", file=sys.stderr)
    return 1 if all_findings else 0


if __name__ == "__main__":
    sys.exit(main())
