import json
import shutil
from pathlib import Path

import pytest

from vad import checks

ROOT = Path(__file__).resolve().parents[1]


def hook_group(rel: str, matcher: str | None = None) -> dict:
    command = f"sh -c 'python3 -I \"$CLAUDE_PROJECT_DIR/{rel}\" || exit 2'"
    group: dict = {"hooks": [{"type": "command", "command": command}]}
    if matcher is not None:
        group["matcher"] = matcher
    return group


def write_settings(root: Path, settings: dict) -> None:
    (root / ".claude/settings.json").write_text(json.dumps(settings))


def read_settings(root: Path) -> dict:
    return json.loads((root / ".claude/settings.json").read_text())


def make_repo(tmp_path: Path) -> Path:
    guard = tmp_path / "src/vad/verify"
    guard.mkdir(parents=True)
    (guard / "__init__.py").write_text("")
    (guard / "helper.py").write_text("X = 1\n")
    (guard / "alpha.py").write_text("from vad.verify import helper\n")
    (guard / "beta.py").write_text("")
    (guard / "gamma.py").write_text("")
    (tmp_path / "src/vad/checks.py").write_text("from vad.verify import alpha\n")
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts/verify").write_text("python -m vad.verify.beta\n")
    (tmp_path / "hooks").mkdir()
    (tmp_path / "hooks/h.py").write_text("from vad.verify import gamma\n")
    (tmp_path / ".claude").mkdir()
    # Settings are parsed structurally now (round 2): a real Claude Code hooks object.
    write_settings(tmp_path, {"hooks": {"Stop": [hook_group("hooks/h.py")]}})
    (tmp_path / ".github/workflows").mkdir(parents=True)
    (tmp_path / ".github/workflows/ci.yml").write_text("run: scripts/verify\n")
    return tmp_path


def test_real_repo_is_fully_wired():
    errors, notes = checks.check_guard_wired(ROOT)
    assert errors == []
    assert any("guard modules wired" in n for n in notes)


def test_every_route_wires_a_guard(tmp_path):
    root = make_repo(tmp_path)
    assert checks.check_guard_wired(root)[0] == []


def test_unwired_guard_fails(tmp_path):
    root = make_repo(tmp_path)
    (root / "src/vad/verify/delta.py").write_text("")
    errors, _ = checks.check_guard_wired(root)
    assert any("delta.py is not referenced" in e for e in errors)


def test_mention_in_a_comment_does_not_wire(tmp_path):
    root = make_repo(tmp_path)
    (root / "src/vad/verify/delta.py").write_text("")
    (root / "scripts/verify").write_text("python -m vad.verify.beta\n# vad.verify.delta\n")
    errors, _ = checks.check_guard_wired(root)
    assert any("delta.py is not referenced" in e for e in errors)


def test_unregistered_hook_and_missing_registered_hook_fail(tmp_path):
    root = make_repo(tmp_path)
    (root / "hooks/orphan.py").write_text("")
    settings = read_settings(root)
    settings["hooks"]["Stop"].append(hook_group("hooks/gone.py"))
    write_settings(root, settings)
    errors, _ = checks.check_guard_wired(root)
    assert any("hooks/orphan.py is not registered" in e for e in errors)
    assert any("hooks/gone.py, which does not exist" in e for e in errors)


def test_missing_settings_and_ci_fail(tmp_path):
    root = make_repo(tmp_path)
    (root / ".claude/settings.json").unlink()
    shutil.rmtree(root / ".github")
    errors, _ = checks.check_guard_wired(root)
    assert any(".claude/settings.json is missing" in e for e in errors)
    assert any("no CI workflow" in e for e in errors)


def test_guards_are_registered_checks():
    for name in ("harness_lock", "signoff", "test_lock", "supply_chain", "safe_env", "guard_wired"):
        assert name in checks.CHECKS


def test_crashing_check_fails_closed(monkeypatch, tmp_path):
    def boom(root):
        raise RuntimeError("boom")

    monkeypatch.setitem(checks.CHECKS, "matrix", boom)
    assert checks.run("matrix", str(tmp_path)) == 1


# --- round 2: structural settings parsing and executed-command wiring ---------------------------


def test_disable_all_hooks_fails(tmp_path):
    """Technique: set disableAllHooks, which switches every registered hook off."""
    root = make_repo(tmp_path)
    settings = read_settings(root)
    settings["disableAllHooks"] = True
    write_settings(root, settings)
    errors, _ = checks.check_guard_wired(root)
    assert any("disableAllHooks" in e for e in errors)


def test_disable_all_hooks_in_local_settings_fails(tmp_path):
    root = make_repo(tmp_path)
    (root / ".claude/settings.local.json").write_text(json.dumps({"disableAllHooks": True}))
    errors, _ = checks.check_guard_wired(root)
    assert any("settings.local.json sets disableAllHooks" in e for e in errors)


def test_hook_command_that_does_not_invoke_the_file_fails(tmp_path):
    """Technique: keep the file name in the command but never run it (echo / true / comment)."""
    for command in (
        "echo hooks/h.py",
        "true hooks/h.py",
        ": python3 -I hooks/h.py",
        "sh -c 'true' # python3 -I hooks/h.py",
        "sh -c 'python3 -I \"$CLAUDE_PROJECT_DIR/hooks/h.py\"; exit 0'",
    ):
        root = make_repo(tmp_path / str(abs(hash(command))))
        write_settings(root, {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": command}]}]}})
        errors, _ = checks.check_guard_wired(root)
        assert any("does not invoke" in e for e in errors), command
        assert any("hooks/h.py is not registered" in e for e in errors), command


def _real_like_repo(tmp_path: Path) -> Path:
    """A repo with the real hook names and the real settings.json."""
    root = make_repo(tmp_path)
    (root / "hooks/h.py").unlink()
    for name in checks.REQUIRED_HOOK_EVENTS:
        (root / "hooks" / name).write_text("from vad.verify import gamma\n")
    shutil.copy2(ROOT / ".claude/settings.json", root / ".claude/settings.json")
    return root


def test_real_settings_satisfy_required_events(tmp_path):
    root = _real_like_repo(tmp_path)
    assert checks.check_guard_wired(root)[0] == []


def test_dead_matcher_fails(tmp_path):
    """Technique: move the PreToolUse lock hook behind a matcher no tool has."""
    root = _real_like_repo(tmp_path)
    settings = read_settings(root)
    settings["hooks"]["PreToolUse"][0]["matcher"] = "NoSuchTool"
    write_settings(root, settings)
    errors, _ = checks.check_guard_wired(root)
    assert any("hooks/lock_tests.py is not registered on PreToolUse" in e for e in errors)


def test_narrowed_record_matcher_fails(tmp_path):
    root = _real_like_repo(tmp_path)
    settings = read_settings(root)
    settings["hooks"]["PostToolUse"][0]["matcher"] = "Edit"
    write_settings(root, settings)
    errors, _ = checks.check_guard_wired(root)
    assert any("hooks/record_command.py is not registered on PostToolUse" in e for e in errors)


def test_hook_moved_to_the_wrong_event_fails(tmp_path):
    root = _real_like_repo(tmp_path)
    settings = read_settings(root)
    settings["hooks"]["Notification"] = settings["hooks"].pop("Stop")
    write_settings(root, settings)
    errors, _ = checks.check_guard_wired(root)
    assert any("hooks/stop_gate.py is not registered on Stop" in e for e in errors)


def test_malformed_settings_fail(tmp_path):
    root = make_repo(tmp_path)
    (root / ".claude/settings.json").write_text("{not json")
    errors, _ = checks.check_guard_wired(root)
    assert any("unreadable" in e for e in errors)
    write_settings(root, {"hooks": {"Stop": "python3 -I hooks/h.py"}})
    errors, _ = checks.check_guard_wired(root)
    assert any("hooks.Stop is not a list" in e for e in errors)


@pytest.mark.parametrize(
    "line",
    [
        "true ; : vad.verify.beta",
        "echo vad.verify.beta",
        "echo python -m vad.verify.beta",
        ": python -m vad.verify.beta",
        "true python -m vad.verify.beta",
        "print vad.verify.beta",
        'python -c "print(0)" # vad.verify.beta',
        "python -m vad.checks  # python -m vad.verify.beta",
        "  # python -m vad.verify.beta",
        "cat src/vad/verify/beta.py",
    ],
)
def test_inert_mentions_do_not_wire_a_guard(tmp_path, line):
    """Technique: replace the real command with an inert mention of the module name."""
    root = make_repo(tmp_path)
    (root / "scripts/verify").write_text(line + "\n")
    errors, _ = checks.check_guard_wired(root)
    assert any("beta.py is not referenced" in e for e in errors), line


@pytest.mark.parametrize(
    "line",
    [
        "python -m vad.verify.beta",
        "python3 -I -m vad.verify.beta --root .",
        'PYTHONPATH="$PWD/base/src" python -P -m vad.verify.beta --base "$BASE_SHA"',
        '"$RUNNER_TEMP/verifier/bin/python" -P -m vad.verify.beta "${args[@]}"',
        "if [[ $FAST -eq 0 ]]; then python -m vad.verify.beta; fi",
        "set -e; python -W error -m vad.verify.beta",
    ],
)
def test_executed_module_runs_wire_a_guard(tmp_path, line):
    root = make_repo(tmp_path)
    (root / "scripts/verify").write_text(line + "\n")
    assert checks.check_guard_wired(root)[0] == []


def test_workflow_run_lines_are_parsed_the_same_way(tmp_path):
    root = make_repo(tmp_path)
    (root / "src/vad/verify/delta.py").write_text("")
    wf = root / ".github/workflows/ci.yml"
    wf.write_text("run: scripts/verify\n# run: python -m vad.verify.delta\nrun: echo vad.verify.delta\n")
    errors, _ = checks.check_guard_wired(root)
    assert any("delta.py is not referenced" in e for e in errors)
    wf.write_text("run: scripts/verify\n      run: |\n        python -P -m vad.verify.delta --root head\n")
    assert checks.check_guard_wired(root)[0] == []
