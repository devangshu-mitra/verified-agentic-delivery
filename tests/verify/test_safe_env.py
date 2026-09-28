import os
from pathlib import Path

from vad.verify import safe_env


def write_allowlist(tmp_path: Path, lines: list[str]) -> Path:
    path = tmp_path / "env_allowlist.txt"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def test_repo_allowlist_passes_its_own_check():
    errors, notes = safe_env.check()
    assert errors == []
    assert notes


def test_build_env_filters_secrets_not_on_the_allowlist(tmp_path):
    allowlist = write_allowlist(tmp_path, ["PATH", "HOME"])
    base_env = {"PATH": "/usr/bin", "HOME": "/home/user", "GITHUB_TOKEN": "shh", "AWS_SECRET_KEY": "shh"}
    env = safe_env.build_env(base_env, allowlist)
    assert env == {"PATH": "/usr/bin", "HOME": "/home/user"}
    assert "GITHUB_TOKEN" not in env
    assert "AWS_SECRET_KEY" not in env


def test_check_flags_credential_shaped_allowlist_entry(tmp_path):
    allowlist = write_allowlist(tmp_path, ["PATH", "GITHUB_TOKEN"])
    errors, _ = safe_env.check(allowlist)
    assert any("GITHUB_TOKEN" in e and "credential-shaped" in e for e in errors)


def test_check_flags_various_credential_shapes(tmp_path):
    names = ["MY_API_KEY", "DB_PASSWORD", "SESSION_ID", "COOKIE_JAR", "AWS_REGION", "OPENAI_ORG"]
    allowlist = write_allowlist(tmp_path, names)
    errors, _ = safe_env.check(allowlist)
    assert len(errors) == len(names)


def test_check_missing_allowlist_fails_closed(tmp_path):
    missing = tmp_path / "does-not-exist.txt"
    errors, _ = safe_env.check(missing)
    assert any("missing, unreadable, or undecodable" in e for e in errors)


def test_build_env_missing_allowlist_falls_back_to_path_only(tmp_path):
    missing = tmp_path / "does-not-exist.txt"
    base_env = {"PATH": "/usr/bin", "HOME": "/home/user", "GITHUB_TOKEN": "shh"}
    env = safe_env.build_env(base_env, missing)
    assert env == {"PATH": "/usr/bin"}


def test_build_env_missing_allowlist_and_no_path_is_empty(tmp_path):
    missing = tmp_path / "does-not-exist.txt"
    env = safe_env.build_env({"HOME": "/home/user"}, missing)
    assert env == {}


def test_run_executes_with_filtered_environment(tmp_path):
    allowlist = write_allowlist(tmp_path, ["PATH"])
    base_env = {"PATH": "/usr/bin", "SECRET_TOKEN": "shh"}
    code = safe_env.run(
        ["python3", "-c", "import os,sys; sys.exit(1 if 'SECRET_TOKEN' in os.environ else 0)"],
        base_env,
        allowlist,
    )
    assert code == 0


def test_main_runs_command_after_double_dash(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SECRET_TOKEN", "shh")
    check = "import os,sys; sys.exit(1 if 'SECRET_TOKEN' in os.environ else 0)"
    code = safe_env.main(["--", "python3", "-c", check])
    assert code == 0


# -- finding 2: minimal allowlist; name-regex is a backstop, not the control --------


def test_pythonpath_is_not_in_the_repo_allowlist():
    assert "PYTHONPATH" not in safe_env.load_allowlist()


def test_check_flags_dsn_url_and_index_url_backstop_patterns(tmp_path):
    names = ["DATABASE_URL", "PIP_INDEX_URL", "SOME_SERVICE_DSN", "BASE_URL"]
    allowlist = write_allowlist(tmp_path, names)
    errors, _ = safe_env.check(allowlist)
    assert len(errors) == len(names)


# -- finding 3: undecodable/unparsable allowlist fails closed to PATH-only ----------


def test_check_undecodable_allowlist_fails_closed(tmp_path):
    path = tmp_path / "env_allowlist.txt"
    path.write_bytes(b"PATH\n\xff\xfe not utf-8 \xff\n")
    errors, _ = safe_env.check(path)
    assert any("missing, unreadable, or undecodable" in e for e in errors)


def test_build_env_undecodable_allowlist_falls_back_to_path_only(tmp_path):
    path = tmp_path / "env_allowlist.txt"
    path.write_bytes(b"PATH\n\xff\xfe not utf-8 \xff\n")
    base_env = {"PATH": "/usr/bin", "HOME": "/home/user", "GITHUB_TOKEN": "shh"}
    env = safe_env.build_env(base_env, path)
    assert env == {"PATH": "/usr/bin"}


# -- finding 8: fresh HOME/TMPDIR + pytest env hardening on the actual test run -----


def test_harden_for_test_run_forces_fresh_home_and_tmpdir(tmp_path):
    base = {"PATH": "/usr/bin", "HOME": "/home/real-user", "TMPDIR": "/var/tmp"}  # noqa: S108
    hardened = safe_env.harden_for_test_run(base, str(tmp_path))
    assert hardened["HOME"] == str(tmp_path)
    assert hardened["TMPDIR"] == str(tmp_path)
    assert hardened["PATH"] == "/usr/bin"


def test_harden_for_test_run_strips_pytest_plugin_env_and_disables_autoload(tmp_path):
    base = {"PYTEST_PLUGINS": "evil_plugin", "PYTEST_ADDOPTS": "-p evil_plugin"}
    hardened = safe_env.harden_for_test_run(base, str(tmp_path))
    assert "PYTEST_PLUGINS" not in hardened
    assert "PYTEST_ADDOPTS" not in hardened
    assert hardened["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] == "1"


def test_run_uses_a_fresh_home_not_the_real_one(tmp_path):
    allowlist = write_allowlist(tmp_path, ["PATH", "HOME"])
    real_home = os.environ.get("HOME", "/nonexistent-real-home")
    base_env = {"PATH": "/usr/bin", "HOME": real_home}
    check = f"import os,sys; sys.exit(1 if os.environ.get('HOME') == {real_home!r} else 0)"
    code = safe_env.run(["python3", "-c", check], base_env, allowlist)
    assert code == 0


def test_run_disables_pytest_plugin_autoload_and_strips_plugin_env(tmp_path):
    allowlist = write_allowlist(tmp_path, ["PATH", "PYTEST_PLUGINS", "PYTEST_ADDOPTS"])
    base_env = {"PATH": "/usr/bin", "PYTEST_PLUGINS": "evil_plugin", "PYTEST_ADDOPTS": "-p evil_plugin"}
    check = (
        "import os,sys; "
        "bad = 'PYTEST_PLUGINS' in os.environ or 'PYTEST_ADDOPTS' in os.environ; "
        "ok = os.environ.get('PYTEST_DISABLE_PLUGIN_AUTOLOAD') == '1'; "
        "sys.exit(0 if ok and not bad else 1)"
    )
    code = safe_env.run(["python3", "-c", check], base_env, allowlist)
    assert code == 0
