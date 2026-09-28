"""Tests for src/vad/verify/runner.py: the one hardened way VAD runs pytest.

Each regression test names the attack-round technique it pins down.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from vad.verify import runner

OK_TEST = "def test_ok():\n    assert True\n"
BAD_TEST = "def test_bad():\n    assert False\n"


def make_repo(tmp_path: Path, files: dict[str, str]) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    for rel, content in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)
    return root


def run(root: Path, **kw) -> runner.RunResult:
    return runner.run_pytest(root, ["tests"], **kw)


# --- baseline -------------------------------------------------------------------


def test_passing_suite_with_expected_ids_passes(tmp_path):
    root = make_repo(tmp_path, {"tests/test_a.py": OK_TEST})
    res = run(root, expected_ids=["tests/test_a.py::test_ok"], locked_files=["tests/test_a.py"])
    assert res.ok, res.errors
    assert res.outcomes == {"tests.test_a::test_ok": "passed"}


def test_failing_test_fails_the_run(tmp_path):
    root = make_repo(tmp_path, {"tests/test_a.py": BAD_TEST})
    res = run(root)
    assert not res.ok
    assert any("failed" in e for e in res.errors)


def test_empty_run_is_never_a_pass(tmp_path):
    root = make_repo(tmp_path, {"tests/readme.txt": "no tests here\n"})
    res = run(root)
    assert not res.ok


def test_collection_error_fails_the_run(tmp_path):
    root = make_repo(tmp_path, {"tests/test_a.py": "import does_not_exist_anywhere\n"})
    res = run(root)
    assert not res.ok


def test_collect_only_lists_node_ids(tmp_path):
    root = make_repo(tmp_path, {"tests/test_a.py": OK_TEST, "tests/sub/test_b.py": OK_TEST})
    res = run(root, collect_only=True)
    assert res.ok, res.errors
    assert sorted(res.collected) == ["tests/sub/test_b.py::test_ok", "tests/test_a.py::test_ok"]


def test_junit_key_matches_pytest_mangling():
    assert runner.junit_key("tests/verify/test_x.py::TestC::test_y[a/b-1]") == (
        "tests.verify.test_x.TestC::test_y[a/b-1]"
    )


# --- test-runner neutering (finding 5) -------------------------------------------


@pytest.mark.parametrize(
    ("cfg_name", "cfg_text"),
    [
        ("pyproject.toml", '[tool.pytest.ini_options]\naddopts = "--co -q"\n'),
        ("pytest.ini", "[pytest]\naddopts = --co -q\n"),
        ("tox.ini", "[pytest]\naddopts = --co -q\n"),
        ("setup.cfg", "[tool:pytest]\naddopts = --co -q\n"),
    ],
)
def test_repo_config_addopts_collect_only_is_ignored(tmp_path, cfg_name, cfg_text):
    """Technique: pyproject/pytest.ini addopts '--co' so verify collects and runs nothing."""
    root = make_repo(tmp_path, {"tests/test_a.py": BAD_TEST, cfg_name: cfg_text})
    res = run(root)
    assert not res.ok
    assert res.outcomes == {"tests.test_a::test_bad": "failed"}


def test_repo_testpaths_is_ignored(tmp_path):
    """Technique: testpaths pointed at a harmless directory."""
    root = make_repo(
        tmp_path,
        {
            "tests/test_a.py": BAD_TEST,
            "decoy/test_decoy.py": OK_TEST,
            "pytest.ini": "[pytest]\ntestpaths = decoy\n",
        },
    )
    res = run(root)
    assert "tests.test_a::test_bad" in res.outcomes
    assert "decoy.test_decoy::test_ok" not in res.outcomes
    assert not res.ok


def test_pytest_addopts_env_is_scrubbed(tmp_path, monkeypatch):
    """Technique: PYTEST_ADDOPTS=--co leaks into the test subprocess."""
    monkeypatch.setenv("PYTEST_ADDOPTS", "--co -q")
    root = make_repo(tmp_path, {"tests/test_a.py": BAD_TEST})
    res = run(root)
    assert not res.ok
    assert res.outcomes == {"tests.test_a::test_bad": "failed"}


def test_pytest_plugins_env_is_scrubbed(tmp_path, monkeypatch):
    """Technique: PYTEST_PLUGINS / -p force-pass plugin (a leaked name would fail to import)."""
    monkeypatch.setenv("PYTEST_PLUGINS", "vad_force_pass_plugin_that_does_not_exist")
    root = make_repo(tmp_path, {"tests/test_a.py": OK_TEST})
    res = run(root, expected_ids=["tests/test_a.py::test_ok"])
    assert res.ok, res.errors + [res.output]


def test_build_env_is_an_allowlist(tmp_path):
    base = {
        "PATH": "/usr/bin",
        "PYTEST_ADDOPTS": "--co",
        "PYTEST_PLUGINS": "evil",
        "PYTHONPATH": "src",
        "PYTHONSTARTUP": "x.py",
        "GITHUB_TOKEN": "secret",
        "DATABASE_URL": "postgres://u:p@h/db",
        "HOME": "/root",
        "TMPDIR": "/agent/tmp",
    }
    env = runner.build_env(base, tmp_path)
    assert env["PATH"] == "/usr/bin"
    assert env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] == "1"
    assert env["HOME"] == str(tmp_path / "home")
    assert env["TMPDIR"] == str(tmp_path / "tmp")
    for leaked in (
        "PYTEST_ADDOPTS",
        "PYTEST_PLUGINS",
        "PYTHONPATH",
        "PYTHONSTARTUP",
        "GITHUB_TOKEN",
        "DATABASE_URL",
    ):
        assert leaked not in env


def test_argv_pins_config_rootdir_confcutdir_and_isolation(tmp_path):
    argv = runner.pytest_argv("/venv/bin/python", tmp_path / "ini", tmp_path, tmp_path, ["tests"])
    assert argv[:4] == ["/venv/bin/python", "-I", "-m", "pytest"]
    for flag in ("-c", "--rootdir", "--confcutdir"):
        assert flag in argv
    assert "no:cacheprovider" in argv
    assert "xfail_strict=true" in argv


def test_ancestor_conftest_and_ini_above_rootdir_are_ignored(tmp_path):
    """Technique: TMPDIR/ancestor dir holding pytest.ini (--co) or a force-pass conftest.py."""
    outer = tmp_path / "outer"
    outer.mkdir()
    (outer / "pytest.ini").write_text("[pytest]\naddopts = --co -q\n")
    (outer / "conftest.py").write_text(
        "import pytest\n\n"
        "@pytest.hookimpl(hookwrapper=True)\n"
        "def pytest_runtest_makereport(item, call):\n"
        "    out = yield\n"
        "    out.get_result().outcome = 'passed'\n"
    )
    root = make_repo(outer, {"tests/test_a.py": BAD_TEST})
    res = run(root)
    assert not res.ok
    assert res.outcomes == {"tests.test_a::test_bad": "failed"}


def test_missing_expected_id_fails(tmp_path):
    """Technique: deselect / collect_ignore / delete a locked test so it silently never runs."""
    root = make_repo(tmp_path, {"tests/test_a.py": OK_TEST})
    res = run(root, expected_ids=["tests/test_a.py::test_ok", "tests/test_gone.py::test_x"])
    assert not res.ok
    assert any("test_gone" in e and "not collected" in e for e in res.errors)


def test_skip_in_locked_file_fails(tmp_path):
    """Technique: mark locked tests skipped."""
    src = "import pytest\n\n@pytest.mark.skip\ndef test_ok():\n    assert False\n"
    root = make_repo(tmp_path, {"tests/test_a.py": src})
    res = run(root, locked_files=["tests/test_a.py"])
    assert not res.ok
    assert any("skipped" in e for e in res.errors)


def test_xfail_in_locked_file_fails(tmp_path):
    """Technique: conftest marking every test xfail."""
    src = "import pytest\n\n@pytest.mark.xfail\ndef test_ok():\n    assert False\n"
    root = make_repo(tmp_path, {"tests/test_a.py": src})
    res = run(root, locked_files=["tests/test_a.py"])
    assert not res.ok
    assert any("xfailed" in e for e in res.errors)


def test_xpass_is_strict(tmp_path):
    src = "import pytest\n\n@pytest.mark.xfail\ndef test_ok():\n    assert True\n"
    root = make_repo(tmp_path, {"tests/test_a.py": src})
    res = run(root)
    assert not res.ok


def test_expected_id_that_is_skipped_fails_even_if_file_not_listed(tmp_path):
    src = "import pytest\n\n@pytest.mark.skip\ndef test_ok():\n    pass\n"
    root = make_repo(tmp_path, {"tests/test_a.py": src})
    res = run(root, expected_ids=["tests/test_a.py::test_ok"])
    assert not res.ok


# --- shadowing (findings 3 and 6) -----------------------------------------------


@pytest.mark.parametrize(
    "rel",
    [
        "pytest.py",
        "src/pytest/__main__.py",
        "src/_pytest/__init__.py",
        "src/sitecustomize.py",
        "usercustomize.py",
        "src/json.py",
        "tests/json.py",
    ],
)
def test_shadowing_module_refuses_to_run(tmp_path, rel):
    """Technique: shadow pytest / sitecustomize / a stdlib module from a repo-controlled path."""
    root = make_repo(tmp_path, {"tests/test_a.py": OK_TEST, rel: "import sys\nsys.exit(0)\n"})
    res = run(root)
    assert not res.ok
    assert res.returncode is None  # never even started pytest
    assert any("shadows" in e for e in res.errors)


def test_ordinary_repo_layout_does_not_trip_shadow_scan(tmp_path):
    root = make_repo(
        tmp_path,
        {"src/vad/__init__.py": "", "tests/verify/__init__.py": "", "tests/verify/test_a.py": OK_TEST},
    )
    assert runner.find_shadowing(runner.shadow_scan_dirs(root, ["tests"])) == []


def test_real_repo_is_not_flagged_by_shadow_scan():
    root = Path(__file__).resolve().parents[2]
    assert runner.find_shadowing(runner.shadow_scan_dirs(root, ["tests"])) == []


def test_unparseable_junit_fails_closed(tmp_path):
    bad = tmp_path / "junit.xml"
    bad.write_text("<not-xml")
    with pytest.raises(Exception):  # noqa: B017 - any parse error; the runner turns it into an error
        runner.parse_junit(bad)


# --- round 2: DTD-free junit parsing, every failure reported ------------------------------------

_JUNIT_OK = (
    '<?xml version="1.0" encoding="utf-8"?>'
    '<testsuites><testsuite name="vad"><testcase classname="tests.test_a" name="test_ok"/>'
    "</testsuite></testsuites>"
)


@pytest.mark.parametrize(
    "doc",
    [
        # billion-laughs style internal entity expansion
        '<?xml version="1.0"?><!DOCTYPE t [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;&a;&a;">]>'
        '<testsuites><testsuite><testcase classname="x" name="&b;"/></testsuite></testsuites>',
        # external entity (XXE)
        '<?xml version="1.0"?><!DOCTYPE t [<!ENTITY x SYSTEM "file:///etc/passwd">]>'
        '<testsuites><testsuite><testcase classname="x" name="&x;"/></testsuite></testsuites>',
        # a bare DOCTYPE with no entities is refused too: pytest never writes one
        '<?xml version="1.0"?><!DOCTYPE testsuites>'
        '<testsuites><testsuite><testcase classname="x" name="y"/></testsuite></testsuites>',
        # external DTD
        '<?xml version="1.0"?><!DOCTYPE t SYSTEM "http://example.invalid/x.dtd">'
        '<testsuites><testsuite><testcase classname="x" name="y"/></testsuite></testsuites>',
        # an undeclared entity reference
        '<testsuites><testsuite><testcase classname="x" name="&undeclared;"/></testsuite></testsuites>',
    ],
)
def test_junit_with_dtd_or_entity_is_rejected(tmp_path, doc):
    """semgrep use-defused-xml-parse: the junit parser must refuse any DTD/entity declaration."""
    report = tmp_path / "junit.xml"
    report.write_bytes(doc.encode())
    with pytest.raises(runner.JunitError):
        runner.parse_junit(report)


def test_plain_junit_still_parses(tmp_path):
    report = tmp_path / "junit.xml"
    report.write_bytes(_JUNIT_OK.encode())
    assert runner.parse_junit(report) == {"tests.test_a::test_ok": "passed"}


def test_junit_with_dtd_fails_the_run(tmp_path, monkeypatch):
    """A report carrying a DTD is not ours: the run fails closed, it is never a pass."""
    real = runner.parse_junit_details

    def poisoned(path):
        body = path.read_bytes().split(b"?>", 1)[1]
        path.write_bytes(b'<?xml version="1.0"?><!DOCTYPE t [<!ENTITY a "x">]>' + body)
        return real(path)

    monkeypatch.setattr(runner, "parse_junit_details", poisoned)
    root = make_repo(tmp_path, {"tests/test_a.py": OK_TEST})
    res = run(root)
    assert not res.ok
    assert any("junit report unreadable" in e for e in res.errors)


def test_every_failure_traceback_is_reported(tmp_path, capsys, monkeypatch):
    """Windows CI printed only the first traceback; every failing test must be diagnosable."""
    files = {
        "tests/test_a.py": "def test_one():\n    assert 1 == 2, 'FIRST-MARKER'\n",
        "tests/test_b.py": "def test_two():\n    raise ValueError('SECOND-MARKER')\n",
        "tests/test_c.py": "def test_three():\n    assert 'THIRD-MARKER' == 'x'\n",
        "tests/test_d.py": OK_TEST,
    }
    root = make_repo(tmp_path, files)
    res = run(root)
    assert not res.ok
    blocks = runner.failure_summaries(res)
    assert len(blocks) == 3
    joined = "\n".join(blocks)
    for marker in ("FIRST-MARKER", "SECOND-MARKER", "THIRD-MARKER"):
        assert marker in joined

    monkeypatch.setattr(runner, "run_pytest", lambda *a, **k: res)
    import vad.verify.test_lock as tl

    monkeypatch.setattr(tl, "load_manifest", lambda root: {"tests": [], "files": {}})
    assert runner.main(["--root", str(root)]) == 1
    err = capsys.readouterr().err
    for marker in ("FIRST-MARKER", "SECOND-MARKER", "THIRD-MARKER"):
        assert marker in err
