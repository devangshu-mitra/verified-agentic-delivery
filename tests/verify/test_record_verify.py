"""Tests for scripts/record_verify.py: it runs scripts/verify itself, in full
mode only, and never accepts a claimed result as an argument.

Runs the script as a real subprocess against a tiny fake `scripts/verify` (a
shell script we control), so these stay fast and do not depend on this
repo's own real verify passing.
"""

import subprocess
import sys
from pathlib import Path

from vad.verify import record

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "record_verify.py"


def _make_fake_repo(tmp_path, *, verify_body: str, git=True):
    root = tmp_path / "repo"
    root.mkdir()
    if git:
        subprocess.run(["git", "init", "-q"], cwd=str(root), check=True, capture_output=True)
        subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=str(root), check=True)
        subprocess.run(["git", "config", "user.name", "T"], cwd=str(root), check=True)
        (root / "README.md").write_text("x\n", encoding="utf-8")
        subprocess.run(["git", "add", "README.md"], cwd=str(root), check=True)
        subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=str(root), check=True)
    scripts_dir = root / "scripts"
    scripts_dir.mkdir()
    verify = scripts_dir / "verify"
    verify.write_text(verify_body, encoding="utf-8")
    verify.chmod(0o755)
    return root


def _run(root, *extra_args, env=None):
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--root", str(root), *extra_args],
        capture_output=True,
        text=True,
        env=env,
    )


def test_records_a_real_pass_from_running_the_fake_verify(tmp_path):
    root = _make_fake_repo(tmp_path, verify_body="#!/usr/bin/env bash\necho ok\nexit 0\n")
    proc = _run(root)
    assert proc.returncode == 0
    assert "ok" in proc.stdout

    rec = record.latest_verify_for(root, record.current_commit_sha(root))
    assert rec is not None
    assert rec["exit_code"] == 0
    assert rec["mode"] == "full"
    assert rec["command"] == record.CANONICAL_VERIFY_COMMAND
    assert rec["stdout_sha256"] == record.hash_text("ok\n")


def test_records_a_real_failure_honestly(tmp_path):
    root = _make_fake_repo(tmp_path, verify_body="#!/usr/bin/env bash\necho boom 1>&2\nexit 1\n")
    proc = _run(root)
    assert proc.returncode == 1

    rec = record.latest_verify_for(root, record.current_commit_sha(root))
    assert rec["exit_code"] == 1
    assert rec["stderr_sha256"] == record.hash_text("boom\n")


def test_exit_code_argument_is_refused(tmp_path):
    root = _make_fake_repo(tmp_path, verify_body="#!/usr/bin/env bash\nexit 0\n")
    proc = _run(root, "--exit-code", "0")
    assert proc.returncode != 0
    assert not record.log_path(root).exists()


def test_fast_flag_is_refused(tmp_path):
    root = _make_fake_repo(tmp_path, verify_body="#!/usr/bin/env bash\nexit 0\n")
    proc = _run(root, "--fast")
    assert proc.returncode != 0
    assert not record.log_path(root).exists()


def test_command_argument_is_refused(tmp_path):
    root = _make_fake_repo(tmp_path, verify_body="#!/usr/bin/env bash\nexit 0\n")
    proc = _run(root, "--command", "echo not-verify")
    assert proc.returncode != 0
    assert not record.log_path(root).exists()


def test_stdout_file_argument_is_refused(tmp_path):
    root = _make_fake_repo(tmp_path, verify_body="#!/usr/bin/env bash\nexit 0\n")
    fake_out = tmp_path / "fake.txt"
    fake_out.write_text("totally passed", encoding="utf-8")
    proc = _run(root, "--stdout-file", str(fake_out))
    assert proc.returncode != 0
    assert not record.log_path(root).exists()


def test_vad_no_venv_is_refused(tmp_path):
    root = _make_fake_repo(tmp_path, verify_body="#!/usr/bin/env bash\nexit 0\n")
    import os

    env = dict(os.environ)
    env["VAD_NO_VENV"] = "1"
    proc = _run(root, env=env)
    assert proc.returncode == 2
    assert not record.log_path(root).exists()
    assert "VAD_NO_VENV" in proc.stderr


def test_pytest_addopts_cannot_poison_a_real_run(tmp_path):
    # The fake verify script fails unless PYTEST_ADDOPTS has been scrubbed out
    # before it runs -- simulating an addopts flag that would deselect a
    # failing test in the real scripts/verify.
    root = _make_fake_repo(
        tmp_path,
        verify_body=(
            "#!/usr/bin/env bash\n"
            'if [[ -n "${PYTEST_ADDOPTS:-}" ]]; then echo poisoned; exit 1; fi\n'
            "echo clean\n"
            "exit 0\n"
        ),
    )
    import os

    env = dict(os.environ)
    env["PYTEST_ADDOPTS"] = "-k not_the_failing_test"
    proc = _run(root, env=env)
    assert proc.returncode == 0
    assert "clean" in proc.stdout

    rec = record.latest_verify_for(root, record.current_commit_sha(root))
    assert rec["exit_code"] == 0


def test_pythonpath_cannot_substitute_a_fake_tool(tmp_path):
    root = _make_fake_repo(
        tmp_path,
        verify_body=(
            "#!/usr/bin/env bash\n"
            'if [[ -n "${PYTHONPATH:-}" ]]; then echo poisoned; exit 1; fi\n'
            "echo clean\n"
            "exit 0\n"
        ),
    )
    import os

    env = dict(os.environ)
    env["PYTHONPATH"] = "/tmp/evil-site-packages"  # noqa: S108 - a fake value, never used as a path
    proc = _run(root, env=env)
    assert proc.returncode == 0
    assert "clean" in proc.stdout
