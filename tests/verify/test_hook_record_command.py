"""Tests for hooks/record_command.py, the PostToolUse Bash hook.

Runs the hook as a real subprocess (as Claude Code would invoke it), feeding
JSON on stdin and checking only the exit code and the resulting log file --
never trusting anything the hook might print.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

from vad.verify import record

HOOK = Path(__file__).resolve().parents[2] / "hooks" / "record_command.py"


def _run_hook(payload_text: str, *, project_dir=None, cwd=None, timeout: float = 10.0) -> int:
    env = dict(os.environ)
    if project_dir is not None:
        env["CLAUDE_PROJECT_DIR"] = str(project_dir)
    else:
        env.pop("CLAUDE_PROJECT_DIR", None)
    proc = subprocess.run(
        [sys.executable, "-I", str(HOOK)],
        input=payload_text,
        capture_output=True,
        text=True,
        timeout=timeout,
        env=env,
        cwd=str(cwd) if cwd is not None else None,
    )
    return proc.returncode


def _payload(
    command,
    exit_code=0,
    stdout="",
    stderr="",
    interrupted=None,
    tool_name="Bash",
    cwd=None,
    include_exit_code=True,
):
    tool_response = {"stdout": stdout, "stderr": stderr}
    if include_exit_code:
        tool_response["exit_code"] = exit_code
    if interrupted is not None:
        tool_response["interrupted"] = interrupted
    payload = {
        "tool_name": tool_name,
        "tool_input": {"command": command},
        "tool_response": tool_response,
    }
    if cwd is not None:
        payload["cwd"] = str(cwd)
    return json.dumps(payload)


def test_every_bash_command_is_recorded_regardless_of_content(tmp_path):
    # The old TEST_RELEVANT regex silently dropped anything that did not look
    # like a test command; every Bash call must leave a trace now.
    rc = _run_hook(_payload("echo hello world", exit_code=0, stdout="hello world"), project_dir=tmp_path)
    assert rc == 0

    records = json.loads(f"[{','.join(record.log_path(tmp_path).read_text().splitlines())}]")
    assert len(records) == 1
    assert records[0]["kind"] == "command"
    assert records[0]["command"] == "echo hello world"
    assert records[0]["exit_code"] == 0

    valid, errors = record.verify_chain(tmp_path)
    assert valid
    assert errors == []


def test_pytest_command_is_recorded(tmp_path):
    rc = _run_hook(_payload("python -m pytest -q", exit_code=0, stdout="1 passed"), project_dir=tmp_path)
    assert rc == 0
    records = json.loads(f"[{','.join(record.log_path(tmp_path).read_text().splitlines())}]")
    assert records[0]["stdout_sha256"] == record.hash_text("1 passed")


def test_non_bash_tool_is_ignored(tmp_path):
    rc = _run_hook(_payload("pytest", tool_name="Write"), project_dir=tmp_path)
    assert rc == 0
    assert not record.log_path(tmp_path).exists()


def test_failing_test_command_is_still_recorded(tmp_path):
    rc = _run_hook(_payload("scripts/verify", exit_code=1, stderr="boom"), project_dir=tmp_path)
    assert rc == 0
    records = json.loads(f"[{','.join(record.log_path(tmp_path).read_text().splitlines())}]")
    assert records[0]["exit_code"] == 1
    assert records[0]["stderr_sha256"] == record.hash_text("boom")


def test_malformed_json_input_exits_2(tmp_path):
    rc = _run_hook("{not valid json", project_dir=tmp_path)
    assert rc == 2
    assert not record.log_path(tmp_path).exists()


def test_non_dict_json_input_exits_2(tmp_path):
    rc = _run_hook("[1, 2, 3]", project_dir=tmp_path)
    assert rc == 2
    assert not record.log_path(tmp_path).exists()


def test_missing_tool_name_exits_2(tmp_path):
    payload = json.dumps({"tool_input": {"command": "pytest"}, "tool_response": {"exit_code": 0}})
    rc = _run_hook(payload, project_dir=tmp_path)
    assert rc == 2
    assert not record.log_path(tmp_path).exists()


def test_missing_tool_input_exits_2():
    payload = json.dumps({"tool_name": "Bash", "tool_response": {"exit_code": 0}})
    rc = _run_hook(payload)
    assert rc == 2


def test_missing_tool_response_exits_2(tmp_path):
    payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": "pytest -q"}})
    rc = _run_hook(payload, project_dir=tmp_path)
    assert rc == 2


def test_missing_exit_code_without_interrupted_exits_2_and_records_nothing(tmp_path):
    # A missing exit_code must never be read as a pass (0).
    rc = _run_hook(_payload("pytest -q", stdout="ran", include_exit_code=False), project_dir=tmp_path)
    assert rc == 2
    assert not record.log_path(tmp_path).exists()


def test_missing_exit_code_but_interrupted_is_recorded_as_130(tmp_path):
    rc = _run_hook(_payload("pytest -q", include_exit_code=False, interrupted=True), project_dir=tmp_path)
    assert rc == 0
    records = json.loads(f"[{','.join(record.log_path(tmp_path).read_text().splitlines())}]")
    assert records[0]["exit_code"] == 130


def test_write_failure_exits_2(tmp_path):
    blocker = tmp_path / ".vad"
    blocker.write_text("not a directory", encoding="utf-8")
    rc = _run_hook(_payload("pytest -q", exit_code=0), project_dir=tmp_path)
    assert rc == 2


def test_payload_cwd_is_ignored_in_favor_of_claude_project_dir(tmp_path):
    real_root = tmp_path / "real"
    attacker_root = tmp_path / "attacker"
    real_root.mkdir()
    attacker_root.mkdir()

    rc = _run_hook(
        _payload("pytest -q", exit_code=0, cwd=attacker_root),
        project_dir=real_root,
    )
    assert rc == 0
    assert record.log_path(real_root).exists()
    assert not record.log_path(attacker_root).exists()


def test_root_falls_back_to_git_toplevel_when_no_project_dir_is_set(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=str(repo), check=True, capture_output=True)

    rc = _run_hook(_payload("pytest -q", exit_code=0), cwd=repo)
    assert rc == 0
    assert record.log_path(repo).exists()
