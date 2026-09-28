"""Tests for evals/telemetry/: OTel export is documented, scoped to eval windows, and
never turned on by the always-on harness config (.claude/settings.json)."""

import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
ENV_EXAMPLE = REPO_ROOT / "evals" / "telemetry" / "otel.env.example"
RUN_SCRIPT = REPO_ROOT / "evals" / "telemetry" / "run_eval_with_otel.sh"

REQUIRED_VARS = {
    "CLAUDE_CODE_ENABLE_TELEMETRY",
    "OTEL_METRICS_EXPORTER",
    "OTEL_LOGS_EXPORTER",
    "OTEL_EXPORTER_OTLP_PROTOCOL",
    "OTEL_EXPORTER_OTLP_ENDPOINT",
}


def _parsed_env_lines(path: Path) -> dict:
    out = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, _, value = stripped.partition("=")
        out[key] = value
    return out


def test_env_example_defines_every_required_otel_variable():
    values = _parsed_env_lines(ENV_EXAMPLE)
    missing = REQUIRED_VARS - values.keys()
    assert not missing, f"otel.env.example is missing: {missing}"
    assert values["CLAUDE_CODE_ENABLE_TELEMETRY"] == "1"


def test_env_example_does_not_widen_content_capture_by_default():
    text = ENV_EXAMPLE.read_text(encoding="utf-8")
    values = _parsed_env_lines(ENV_EXAMPLE)
    for risky in ("OTEL_LOG_USER_PROMPTS", "OTEL_LOG_ASSISTANT_RESPONSES", "OTEL_LOG_TOOL_CONTENT"):
        assert risky not in values, f"{risky} must not be set by default in otel.env.example"
    assert "OTEL_LOG_USER_PROMPTS" in text  # documented as deliberately unset, not just absent


def test_settings_json_never_enables_telemetry_by_default():
    settings = json.loads((REPO_ROOT / ".claude" / "settings.json").read_text(encoding="utf-8"))
    blob = json.dumps(settings)
    assert "CLAUDE_CODE_ENABLE_TELEMETRY" not in blob
    assert "OTEL_" not in blob
    assert "env" not in settings  # no top-level always-on env block turning this on


def _bash() -> str:
    """The bash to run the script with. On Windows, the bash.exe first on PATH is usually the
    WSL launcher in System32, not a shell; use Git for Windows' bash, which ships beside git."""
    if sys.platform != "win32":
        return "bash"
    git = shutil.which("git")
    assert git, "git is required to locate Git Bash"
    for parent in Path(git).resolve().parents:
        candidate = parent / "bin" / "bash.exe"
        if candidate.exists():
            return str(candidate)
    raise AssertionError(f"Git Bash not found beside {git}")


def test_run_script_exists_and_is_executable():
    assert RUN_SCRIPT.exists()
    # The git index mode is what every checkout gets; Windows filesystems carry no exec bit.
    rel = RUN_SCRIPT.relative_to(REPO_ROOT).as_posix()
    staged = subprocess.run(  # noqa: S603
        ["git", "ls-files", "-s", "--", rel],  # noqa: S607
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    assert staged.stdout.startswith("100755"), "run_eval_with_otel.sh must be committed as executable"
    if sys.platform != "win32":
        assert RUN_SCRIPT.stat().st_mode & stat.S_IXUSR, "run_eval_with_otel.sh must be executable"


def test_run_script_refuses_with_no_command():
    result = subprocess.run(  # noqa: S603
        [_bash(), RUN_SCRIPT.as_posix()],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 2
    assert "usage" in result.stderr


def test_run_script_refuses_a_missing_env_file():
    result = subprocess.run(  # noqa: S603
        [_bash(), RUN_SCRIPT.as_posix(), "--env-file", "/nonexistent/otel.env", "--", "true"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 2
    assert "not found" in result.stderr


def test_run_script_sets_vars_only_for_the_wrapped_command_not_the_caller():
    result = subprocess.run(  # noqa: S603
        [
            _bash(),
            RUN_SCRIPT.as_posix(),
            "--",
            sys.executable,
            "-c",
            "import os; print(os.environ.get('CLAUDE_CODE_ENABLE_TELEMETRY', 'UNSET'))",
        ],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "CLAUDE_CODE_ENABLE_TELEMETRY": ""},
    )
    assert result.returncode == 0
    assert result.stdout.strip() == "1"
    # the variable was never exported into this test's own process
    assert os.environ.get("CLAUDE_CODE_ENABLE_TELEMETRY", "") != "1"
