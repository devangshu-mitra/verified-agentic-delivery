"""Tests for hooks/lock_tests.py: the PreToolUse guard on locked test files.

The hook is invoked as a subprocess (that's how Claude Code runs a PreToolUse
hook), so these tests build a small fake repo per case -- a copy of the real
hook script under <tmp>/hooks/lock_tests.py, plus a tests/locked/manifest.json
-- and drive it exactly as Claude Code would: JSON on stdin, exit code and
stderr as the verdict.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess  # noqa: S404
import sys
from pathlib import Path

import pytest

HOOK_SRC = Path(__file__).resolve().parents[2] / "hooks" / "lock_tests.py"


def make_repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / "hooks").mkdir(parents=True)
    shutil.copy2(HOOK_SRC, root / "hooks" / "lock_tests.py")
    return root


def lock(root: Path, rel: str, content: str = "locked\n") -> None:
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content)
    manifest_path = root / "tests" / "locked" / "manifest.json"
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest = json.loads(manifest_path.read_text()) if manifest_path.exists() else {"files": {}}
    manifest["files"][rel] = hashlib.sha256(target.read_bytes()).hexdigest()
    manifest_path.write_text(json.dumps(manifest))


def run_hook(root: Path, payload: dict | str, cwd: Path | None = None) -> subprocess.CompletedProcess:
    stdin = payload if isinstance(payload, str) else json.dumps(payload)
    return subprocess.run(  # noqa: S603
        [sys.executable, str(root / "hooks" / "lock_tests.py")],
        input=stdin,
        cwd=str(cwd or root),
        capture_output=True,
        text=True,
        check=False,
    )


def edit_payload(path: str, tool: str = "Edit") -> dict:
    field = "notebook_path" if tool == "NotebookEdit" else "file_path"
    return {"tool_name": tool, "tool_input": {field: path}}


def test_allowed_edit_passes(tmp_path):
    root = make_repo(tmp_path)
    lock(root, "tests/locked/manifest_target.py")
    unlocked = root / "src" / "vad" / "thing.py"
    unlocked.parent.mkdir(parents=True)
    unlocked.write_text("x = 1\n")

    result = run_hook(root, edit_payload(str(unlocked)))

    assert result.returncode == 0, result.stderr


def test_denied_edit_to_locked_file(tmp_path):
    root = make_repo(tmp_path)
    lock(root, "tests/test_important.py")
    target = root / "tests" / "test_important.py"

    result = run_hook(root, edit_payload(str(target)))

    assert result.returncode == 2
    assert "locked" in result.stderr.lower()


def test_denied_edit_to_manifest_itself(tmp_path):
    root = make_repo(tmp_path)
    lock(root, "tests/test_important.py")
    manifest = root / "tests" / "locked" / "manifest.json"

    result = run_hook(root, edit_payload(str(manifest)))

    assert result.returncode == 2


def test_denied_for_write_and_multiedit_and_notebookedit(tmp_path):
    root = make_repo(tmp_path)
    lock(root, "tests/test_important.py")
    target = root / "tests" / "test_important.py"

    for tool in ("Write", "MultiEdit", "NotebookEdit"):
        result = run_hook(root, edit_payload(str(target), tool=tool))
        assert result.returncode == 2, f"{tool} should be denied"


def test_other_tools_are_not_governed(tmp_path):
    root = make_repo(tmp_path)
    lock(root, "tests/test_important.py")
    target = root / "tests" / "test_important.py"

    result = run_hook(root, {"tool_name": "Read", "tool_input": {"file_path": str(target)}})

    assert result.returncode == 0


def test_path_normalization_dot_slash(tmp_path):
    root = make_repo(tmp_path)
    lock(root, "tests/test_important.py")

    result = run_hook(root, edit_payload("./tests/test_important.py"), cwd=root)

    assert result.returncode == 2


def test_path_normalization_dot_dot(tmp_path):
    root = make_repo(tmp_path)
    lock(root, "tests/test_important.py")
    (root / "src").mkdir()

    result = run_hook(root, edit_payload("../tests/test_important.py"), cwd=root / "src")

    assert result.returncode == 2


def test_path_normalization_absolute(tmp_path):
    root = make_repo(tmp_path)
    lock(root, "tests/test_important.py")
    target = (root / "tests" / "test_important.py").resolve()

    result = run_hook(root, edit_payload(str(target)))

    assert result.returncode == 2


def test_path_normalization_symlink(tmp_path):
    root = make_repo(tmp_path)
    lock(root, "tests/test_important.py")
    elsewhere = root / "elsewhere"
    elsewhere.mkdir()
    link = elsewhere / "alias.py"
    try:
        link.symlink_to(root / "tests" / "test_important.py")
    except OSError:
        import pytest

        pytest.skip("symlinks not supported in this environment")

    result = run_hook(root, edit_payload(str(link)))

    assert result.returncode == 2


def test_malformed_json_denies_and_exits_2(tmp_path):
    root = make_repo(tmp_path)
    lock(root, "tests/test_important.py")

    result = run_hook(root, "{not valid json")

    assert result.returncode == 2
    assert result.stderr


def test_missing_manifest_denies_and_exits_2(tmp_path):
    root = make_repo(tmp_path)
    target = root / "src" / "thing.py"
    target.parent.mkdir(parents=True)
    target.write_text("x = 1\n")
    # No tests/locked/manifest.json at all.

    result = run_hook(root, edit_payload(str(target)))

    assert result.returncode == 2


def test_never_exits_1(tmp_path):
    root = make_repo(tmp_path)
    # A payload missing tool_name entirely triggers the internal-error path.
    result = run_hook(root, {"tool_input": {}})
    assert result.returncode != 1

    result = run_hook(root, "{not valid json")
    assert result.returncode != 1

    lock(root, "tests/test_important.py")
    result = run_hook(root, edit_payload(str(root / "tests" / "test_important.py")))
    assert result.returncode != 1


# --- regression tests for the attack round (deny-by-default hook) ---------------------------


def run_hook_isolated(root: Path, payload: dict | str, cwd: Path | None = None, env: dict | None = None):
    """Run the hook the way it must be registered: `python3 -I hooks/lock_tests.py`."""
    stdin = payload if isinstance(payload, str) else json.dumps(payload)
    return subprocess.run(  # noqa: S603
        [sys.executable, "-I", str(root / "hooks" / "lock_tests.py")],
        input=stdin,
        cwd=str(cwd or root),
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )


def test_mcp_write_tool_with_path_field_is_denied(tmp_path):
    """Technique: write a locked test through an MCP filesystem tool."""
    root = make_repo(tmp_path)
    lock(root, "tests/test_important.py")
    payload = {"tool_name": "mcp__filesystem__write_file", "tool_input": {"path": "tests/test_important.py"}}

    assert run_hook_isolated(root, payload).returncode == 2


def test_differently_cased_tool_name_is_denied(tmp_path):
    """Technique: lowercase 'edit' / 'read' slipped past a four-name allowlist."""
    root = make_repo(tmp_path)
    lock(root, "tests/test_important.py")
    target = str(root / "tests" / "test_important.py")

    for tool in ("edit", "WRITE", "read", "Str_Replace_Editor"):
        result = run_hook_isolated(root, {"tool_name": tool, "tool_input": {"file_path": target}})
        assert result.returncode == 2, tool


def test_nested_and_alternative_path_fields_are_checked(tmp_path):
    root = make_repo(tmp_path)
    lock(root, "tests/test_important.py")
    target = str(root / "tests" / "test_important.py")
    payloads = [
        {"tool_name": "mcp__fs__edit", "tool_input": {"edits": [{"filePath": target}]}},
        {"tool_name": "mcp__fs__move", "tool_input": {"source": target, "destination": "/elsewhere/x.py"}},
        {"tool_name": "mcp__fs__move", "tool_input": {"source": "/elsewhere/x.py", "destination": target}},
        {"tool_name": "mcp__fs__write", "tool_input": {"paths": ["src/a.py", target]}},
        {"tool_name": "mcp__fs__write", "tool_input": {"uri": "file://" + target}},
    ]
    for payload in payloads:
        assert run_hook_isolated(root, payload).returncode == 2, payload


def test_hard_link_alias_is_denied(tmp_path):
    """Technique: hard-link a locked test into src/ and edit the alias in place."""
    root = make_repo(tmp_path)
    lock(root, "tests/test_important.py")
    alias = root / "src" / "hl.py"
    alias.parent.mkdir(parents=True)
    try:
        os.link(root / "tests" / "test_important.py", alias)
    except OSError:
        pytest.skip("hard links not supported")

    assert run_hook_isolated(root, edit_payload(str(alias))).returncode == 2


def test_nested_worktree_is_protected(tmp_path):
    """Technique: edit locked tests inside a nested git worktree under .claude/worktrees."""
    root = make_repo(tmp_path)
    lock(root, "tests/test_important.py")
    wt = root / ".claude" / "worktrees" / "agent-x"
    (wt / "tests" / "locked").mkdir(parents=True)
    (wt / ".git").write_text("gitdir: /elsewhere\n")
    (wt / "tests" / "test_checks.py").write_text("x\n")
    (wt / "tests" / "locked" / "manifest.json").write_text(json.dumps({"files": {}}))

    for rel in ("tests/test_checks.py", "tests/locked/manifest.json", "conftest.py", "pyproject.toml"):
        assert run_hook_isolated(root, edit_payload(str(wt / rel))).returncode == 2, rel


@pytest.mark.parametrize(
    "rel",
    [
        "hooks/lock_tests.py",
        "hooks/json.py",
        "pyproject.toml",
        "pytest.ini",
        "setup.cfg",
        "tox.ini",
        "conftest.py",
        "src/pkg/conftest.py",
        "tests/verify/test_lock_tests_hook.py",
        "tests/new_test.py",
        "tests/locked/manifest.json",
    ],
)
def test_harness_files_are_protected_by_glob(tmp_path, rel):
    """Technique: the hook did not protect hooks/, pyproject, conftest, or tests/verify."""
    root = make_repo(tmp_path)
    lock(root, "tests/test_important.py")

    assert run_hook_isolated(root, edit_payload(str(root / rel))).returncode == 2


def test_case_variant_is_denied(tmp_path):
    """Technique: Tests/test_x.py on a case-insensitive filesystem."""
    root = make_repo(tmp_path)
    lock(root, "tests/test_important.py")

    for rel in ("Tests/test_important.py", "TESTS/x.py", "HOOKS/lock_tests.py", "ConfTest.py"):
        assert run_hook_isolated(root, edit_payload(str(root / rel))).returncode == 2, rel


def test_tilde_path_is_expanded(tmp_path):
    """Technique: ~/repo/tests/... is written by a tool that expands ~."""
    root = make_repo(tmp_path)
    lock(root, "tests/test_important.py")
    # expanduser reads HOME on POSIX and USERPROFILE on Windows.
    env = {"HOME": str(tmp_path), "USERPROFILE": str(tmp_path), "PATH": os.environ.get("PATH", "")}
    if "SYSTEMROOT" in os.environ:  # Windows interpreters need it to start cleanly
        env["SYSTEMROOT"] = os.environ["SYSTEMROOT"]

    result = run_hook_isolated(root, edit_payload("~/repo/tests/test_important.py"), env=env)

    assert result.returncode == 2


def test_payload_cwd_is_used_for_relative_paths(tmp_path):
    root = make_repo(tmp_path)
    lock(root, "tests/test_important.py")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    payload = {"tool_name": "Edit", "tool_input": {"file_path": "tests/test_important.py"}, "cwd": str(root)}

    assert run_hook_isolated(root, payload, cwd=elsewhere).returncode == 2


def test_shadow_module_in_hooks_dir_cannot_fail_open(tmp_path):
    """Technique: plant hooks/json.py that exits 0 before the hook can decide."""
    root = make_repo(tmp_path)
    lock(root, "tests/test_important.py")
    (root / "hooks" / "json.py").write_text("import sys\nsys.exit(0)\n")
    payload = edit_payload(str(root / "tests" / "test_important.py"))

    assert run_hook_isolated(root, payload).returncode == 2
    assert run_hook(root, payload).returncode == 2  # even if registered without -I
    assert run_hook(root, payload, cwd=root / "hooks").returncode == 2


def test_unexpected_input_shapes_exit_2(tmp_path):
    root = make_repo(tmp_path)
    lock(root, "tests/test_important.py")
    bad = [
        "",
        "[]",
        "null",
        json.dumps({"tool_name": ["Edit"], "tool_input": {}}),
        json.dumps({"tool_name": "Edit"}),
        json.dumps({"tool_name": "Edit", "tool_input": []}),
        json.dumps({"tool_name": "Edit", "tool_input": {"file_path": 5}}),
        json.dumps({"tool_name": "Edit", "tool_input": {"file_path": ""}}),
        json.dumps({"tool_name": "Edit", "tool_input": {"file_path": "a\x00b"}}),
        '{"tool_name": "Read", "tool_name": "Edit", "tool_input": {}}',
    ]
    for payload in bad:
        result = run_hook_isolated(root, payload)
        assert result.returncode == 2, payload
        assert result.stderr, payload


def test_unlocked_targets_and_content_fields_are_allowed(tmp_path):
    root = make_repo(tmp_path)
    lock(root, "tests/test_important.py")
    target = root / "src" / "vad" / "thing.py"
    target.parent.mkdir(parents=True)
    target.write_text("x = 1\n")
    payloads = [
        edit_payload(str(target)),
        {"tool_name": "mcp__fs__write", "tool_input": {"path": str(target), "file_text": "y\n" * 5000}},
        {"tool_name": "Bash", "tool_input": {"command": "ls tests", "description": "list"}},
        {"tool_name": "Grep", "tool_input": {"pattern": "x", "path": str(root / "tests")}},
    ]
    for payload in payloads:
        result = run_hook_isolated(root, payload)
        assert result.returncode == 0, (payload, result.stderr)


def test_bash_is_not_caught_by_design(tmp_path):
    """Documented limitation: Bash writes are not parsed here; CI's base-ref lock check is the backstop."""
    root = make_repo(tmp_path)
    lock(root, "tests/test_important.py")
    payload = {"tool_name": "Bash", "tool_input": {"command": "sed -i s/a/b/ tests/test_important.py"}}

    assert run_hook_isolated(root, payload).returncode == 0
    source = HOOK_SRC.read_text()
    assert "Bash" in source and "backstop" in source
