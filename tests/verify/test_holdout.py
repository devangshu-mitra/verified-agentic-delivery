"""Tests for src/vad/verify/holdout.py: private tests supplied by CI, pinned by an owner-signed ref.

Owner decision (replaces the old env-controlled behaviour): the holdout dir comes
only from the command line, VAD_HOLDOUT_DIR / VAD_HOLDOUT_OPTIONAL are gone, the
manifest digest and fixture count are pinned in docs/governance/holdout.ref.json,
and "no holdout supplied" is NOT VERIFIED (exit 3), never a pass.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from vad.verify import holdout

PASSING_TEST = (
    "from vad.verify import strict_json\n\n\n"
    "def test_value():\n    assert strict_json.loads('{\"a\": 1}') == {'a': 1}\n"
)
FAILING_TEST = "def test_fails():\n    assert False\n"


def make_repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / "src").mkdir(parents=True)
    return root


def make_holdout_dir(
    tmp_path: Path, files: dict[str, str], tests: list[str] | None = None, name: str = "holdout"
) -> Path:
    holdout_dir = tmp_path / name
    holdout_dir.mkdir()
    manifest = {}
    for rel, content in files.items():
        target = holdout_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        # Bytes, not write_text: on Windows text mode writes CRLF, so the file would no longer
        # hash to the LF digest recorded below and every fixture would read as tampered.
        target.write_bytes(content.encode())
        manifest[rel] = hashlib.sha256(content.encode()).hexdigest()
    if tests is None:
        tests = [f"{rel}::{_first_test(content)}" for rel, content in files.items() if "def test" in content]
    (holdout_dir / holdout.MANIFEST_NAME).write_text(json.dumps({"files": manifest, "tests": tests}))
    return holdout_dir


def _first_test(content: str) -> str:
    return content.split("def ", 1)[1].split("(", 1)[0]


def pin(tmp_path: Path, holdout_dir: Path, count: int | None = None) -> Path:
    raw = (holdout_dir / holdout.MANIFEST_NAME).read_bytes()
    n = count if count is not None else len(json.loads(raw)["files"])
    ref = tmp_path / "holdout.ref.json"
    ref.write_text(
        json.dumps({"holdout_manifest_sha256": hashlib.sha256(raw).hexdigest(), "fixture_count": n})
    )
    return ref


def run(tmp_path: Path, holdout_dir: Path | None, ref: Path | None = None):
    root = make_repo(tmp_path) if not (tmp_path / "repo").exists() else tmp_path / "repo"
    return holdout.run_holdout(root, holdout_dir, ref_path=ref)


# --- no holdout supplied ------------------------------------------------------------


def test_no_holdout_supplied_is_not_verified(tmp_path):
    status, errors, notes = run(tmp_path, None)
    assert status == holdout.NOT_VERIFIED
    assert errors == []
    assert any("NOT VERIFIED" in n for n in notes)


def test_env_vars_no_longer_control_the_holdout(tmp_path, monkeypatch):
    """Technique: VAD_HOLDOUT_OPTIONAL=1 + VAD_HOLDOUT_DIR pointed at a missing or fake dir.

    Replaces test_resolve_holdout_dir_uses_env / _default / _skipped_when_optional.
    """
    fake = make_holdout_dir(tmp_path, {"test_ok.py": "def test_ok():\n    assert True\n"}, name="fake")
    monkeypatch.setenv("VAD_HOLDOUT_DIR", str(fake))
    monkeypatch.setenv("VAD_HOLDOUT_OPTIONAL", "1")

    status, _, _ = run(tmp_path, None)

    assert status == holdout.NOT_VERIFIED
    assert not hasattr(holdout, "resolve_holdout_dir")
    assert not hasattr(holdout, "is_holdout_optional")


def test_cli_exit_codes(tmp_path, capsys):
    root = make_repo(tmp_path)
    assert holdout.main(["--root", str(root)]) == 3
    assert "NOT VERIFIED" in capsys.readouterr().out
    with pytest.raises(SystemExit) as exc:
        holdout.main(["--root", str(root), "--ref", "x"])  # no flag may override the pinned ref
    assert exc.value.code == 2


def test_holdout_missing_is_a_failure(tmp_path):
    holdout_dir = make_holdout_dir(tmp_path, {"test_secret.py": PASSING_TEST})
    ref = pin(tmp_path, holdout_dir)
    status, errors, _ = run(tmp_path, tmp_path / "nope", ref)
    assert status == holdout.FAILED
    assert any("not a directory" in e for e in errors)


def test_unpinned_ref_fails_when_a_holdout_is_supplied(tmp_path):
    holdout_dir = make_holdout_dir(tmp_path, {"test_secret.py": PASSING_TEST})
    ref = tmp_path / "ref.json"
    ref.write_text(json.dumps({"holdout_manifest_sha256": None, "fixture_count": None}))
    status, errors, _ = run(tmp_path, holdout_dir, ref)
    assert status == holdout.FAILED
    assert any("not pinned" in e for e in errors)


def test_repo_ref_file_is_well_formed():
    ref = Path(__file__).resolve().parents[2] / holdout.REF_REL
    data = json.loads(ref.read_text())
    assert set(data) >= {"holdout_manifest_sha256", "fixture_count"}


# --- pinned digest (manifest beside files is not a trust anchor) --------------------------


def test_holdout_pass_propagates(tmp_path):
    holdout_dir = make_holdout_dir(tmp_path, {"test_secret.py": PASSING_TEST})
    ref = pin(tmp_path, holdout_dir)
    status, errors, notes = run(tmp_path, holdout_dir, ref)
    assert status == holdout.PASSED, errors
    assert any("passed" in n for n in notes)


def test_holdout_fail_propagates(tmp_path):
    holdout_dir = make_holdout_dir(tmp_path, {"test_secret.py": FAILING_TEST})
    ref = pin(tmp_path, holdout_dir)
    status, errors, _ = run(tmp_path, holdout_dir, ref)
    assert status == holdout.FAILED
    assert any("suite failed" in e for e in errors)


def test_holdout_tamper_is_detected(tmp_path):
    holdout_dir = make_holdout_dir(tmp_path, {"test_secret.py": PASSING_TEST})
    ref = pin(tmp_path, holdout_dir)
    (holdout_dir / "test_secret.py").write_text("def test_value():\n    assert True  # tampered\n")
    status, errors, _ = run(tmp_path, holdout_dir, ref)
    assert status == holdout.FAILED
    assert any("tampering" in e for e in errors)


def test_regenerated_manifest_beside_files_is_rejected(tmp_path):
    """Technique: tamper with a fixture and regenerate holdout.manifest.json in the same dir."""
    holdout_dir = make_holdout_dir(tmp_path, {"test_secret.py": FAILING_TEST})
    ref = pin(tmp_path, holdout_dir)
    (holdout_dir / "test_secret.py").write_text("def test_fails():\n    assert True\n")
    digest = hashlib.sha256((holdout_dir / "test_secret.py").read_bytes()).hexdigest()
    (holdout_dir / holdout.MANIFEST_NAME).write_text(
        json.dumps({"files": {"test_secret.py": digest}, "tests": ["test_secret.py::test_fails"]})
    )
    status, errors, _ = run(tmp_path, holdout_dir, ref)
    assert status == holdout.FAILED
    assert any("pinned" in e for e in errors)


def test_agent_written_suite_is_rejected(tmp_path):
    """Technique: point the holdout at an agent-written suite with its own matching manifest."""
    real = make_holdout_dir(tmp_path, {"test_secret.py": FAILING_TEST}, name="real")
    ref = pin(tmp_path, real)
    fake = make_holdout_dir(tmp_path, {"test_ok.py": "def test_ok():\n    assert True\n"}, name="fake")
    status, errors, _ = run(tmp_path, fake, ref)
    assert status == holdout.FAILED
    assert any("pinned" in e for e in errors)


def test_fixture_count_must_match_pin(tmp_path):
    holdout_dir = make_holdout_dir(tmp_path, {"test_secret.py": PASSING_TEST})
    ref = pin(tmp_path, holdout_dir, count=5)
    status, errors, _ = run(tmp_path, holdout_dir, ref)
    assert status == holdout.FAILED
    assert any("pin says 5" in e for e in errors)


def test_holdout_manifest_missing_is_an_error(tmp_path):
    holdout_dir = make_holdout_dir(tmp_path, {"test_x.py": PASSING_TEST})
    ref = pin(tmp_path, holdout_dir)
    (holdout_dir / holdout.MANIFEST_NAME).unlink()
    status, errors, _ = run(tmp_path, holdout_dir, ref)
    assert status == holdout.FAILED
    assert errors


def test_load_holdout_reports_missing_fixture(tmp_path):
    holdout_dir = make_holdout_dir(tmp_path, {"test_gone.py": PASSING_TEST})
    ref = pin(tmp_path, holdout_dir)
    (holdout_dir / "test_gone.py").unlink()
    status, errors, _ = run(tmp_path, holdout_dir, ref)
    assert status == holdout.FAILED
    assert any("could not run" in e or "No such file" in e for e in errors)


def test_malformed_manifest_even_if_pinned_is_an_error(tmp_path):
    holdout_dir = tmp_path / "holdout"
    holdout_dir.mkdir()
    (holdout_dir / holdout.MANIFEST_NAME).write_text("{not json")
    ref = pin(tmp_path, holdout_dir, count=1)
    status, errors, _ = run(tmp_path, holdout_dir, ref)
    assert status == holdout.FAILED
    assert any("invalid JSON" in e for e in errors)


def test_expected_test_id_must_run(tmp_path):
    """A pinned holdout test that is deselected/renamed away counts as a failure."""
    holdout_dir = make_holdout_dir(
        tmp_path,
        {"test_secret.py": PASSING_TEST},
        tests=["test_secret.py::test_value", "test_secret.py::test_hidden_extra"],
    )
    ref = pin(tmp_path, holdout_dir)
    status, errors, _ = run(tmp_path, holdout_dir, ref)
    assert status == holdout.FAILED
    assert any("test_hidden_extra" in e for e in errors)


# --- path safety ------------------------------------------------------------------------


@pytest.mark.parametrize("key", ["../../escape.py", "/abs/test_x.py", "a/../../x.py", "C:\\x.py", "a//b.py"])
def test_unsafe_manifest_keys_are_rejected(tmp_path, key):
    """Technique: a ../ manifest key makes the copy write outside the temp dir."""
    with pytest.raises(holdout.GovernanceError):
        holdout.validate_key(key)


def test_dotdot_key_never_writes_outside_tmp(tmp_path):
    holdout_dir = tmp_path / "h" / "a" / "b"
    holdout_dir.mkdir(parents=True)
    (tmp_path / "h" / "escape.py").write_text(PASSING_TEST)
    digest = hashlib.sha256(PASSING_TEST.encode()).hexdigest()
    (holdout_dir / holdout.MANIFEST_NAME).write_text(
        json.dumps({"files": {"../../escape.py": digest}, "tests": ["escape.py::test_value"]})
    )
    ref = pin(tmp_path, holdout_dir)
    before = set(tmp_path.rglob("*"))
    status, errors, _ = run(tmp_path, holdout_dir, ref)
    assert status == holdout.FAILED
    assert any("'..'" in e for e in errors)
    assert set(tmp_path.rglob("*")) - before <= {tmp_path / "repo", tmp_path / "repo" / "src"}


def test_symlinked_fixture_is_not_followed(tmp_path):
    secret = tmp_path / "secret.py"
    secret.write_text(PASSING_TEST)
    holdout_dir = make_holdout_dir(tmp_path, {"test_secret.py": PASSING_TEST})
    (holdout_dir / "test_secret.py").unlink()
    try:
        (holdout_dir / "test_secret.py").symlink_to(secret)
    except OSError:
        pytest.skip("symlinks not supported")
    ref = pin(tmp_path, holdout_dir)
    status, errors, _ = run(tmp_path, holdout_dir, ref)
    assert status == holdout.FAILED
    assert any("symlink" in e for e in errors)


# --- runner hardening seen from the holdout -------------------------------------------------


def test_pytest_addopts_does_not_leak_into_holdout(tmp_path, monkeypatch):
    """Technique: PYTEST_ADDOPTS=--co leaks into the holdout subprocess."""
    monkeypatch.setenv("PYTEST_ADDOPTS", "--co -q")
    holdout_dir = make_holdout_dir(tmp_path, {"test_secret.py": FAILING_TEST})
    ref = pin(tmp_path, holdout_dir)
    status, errors, _ = run(tmp_path, holdout_dir, ref)
    assert status == holdout.FAILED
    assert any("test_fails failed" in e for e in errors), errors


def test_tmpdir_with_ancestor_pytest_ini_is_ignored(tmp_path, monkeypatch):
    """Technique: TMPDIR points at an agent dir holding pytest.ini (--co) and a force-pass conftest."""
    agent_tmp = tmp_path / "agent_tmp"
    agent_tmp.mkdir()
    (agent_tmp / "pytest.ini").write_text("[pytest]\naddopts = --co -q\n")
    (agent_tmp / "conftest.py").write_text(
        "import pytest\n\n"
        "@pytest.hookimpl(hookwrapper=True)\n"
        "def pytest_runtest_makereport(item, call):\n"
        "    out = yield\n"
        "    out.get_result().outcome = 'passed'\n"
    )
    holdout_dir = make_holdout_dir(tmp_path, {"test_secret.py": FAILING_TEST})
    ref = pin(tmp_path, holdout_dir)
    monkeypatch.setenv("TMPDIR", str(agent_tmp))
    import tempfile

    monkeypatch.setattr(tempfile, "tempdir", None)
    status, errors, _ = run(tmp_path, holdout_dir, ref)
    assert status == holdout.FAILED
    assert any("test_fails failed" in e for e in errors), errors


@pytest.mark.parametrize("rel", ["src/sitecustomize.py", "src/pytest/__main__.py", "src/_pytest/__init__.py"])
def test_shadowing_in_repo_src_refuses_holdout(tmp_path, rel):
    """Technique: src/sitecustomize.py / src/pytest shadow picked up via PYTHONPATH=src."""
    root = make_repo(tmp_path)
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("import sys\nsys.exit(0)\n")
    holdout_dir = make_holdout_dir(tmp_path, {"test_secret.py": FAILING_TEST})
    ref = pin(tmp_path, holdout_dir)
    status, errors, _ = holdout.run_holdout(root, holdout_dir, ref_path=ref)
    assert status == holdout.FAILED
    assert any("shadows" in e for e in errors)
