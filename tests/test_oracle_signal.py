"""Tests for vad.verify.oracle_signal (advisory: CHECKS runs it, notes-only).

Includes a run over tests/fixtures/oracle_signal/fixtures.json: a small, synthetic,
hand-labelled set of example test patches (owner decision, build.data / Q4-A --
synthetic now, re-measured against VAD's own PR history once one large enough
exists). Precision/recall are reported here as informational notes on that
synthetic set, not a general accuracy claim.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from vad.verify import oracle_signal

FIXTURES_PATH = Path(__file__).parent / "fixtures" / "oracle_signal" / "fixtures.json"

_WEAK_MOCK_SNIPPET = (
    "from unittest.mock import Mock\n\n\n"
    "def test_{name}():\n    m = Mock()\n    m.do()\n    assert m.called\n"
)


def _load_fixtures() -> list[dict]:
    return json.loads(FIXTURES_PATH.read_text(encoding="utf-8"))["fixtures"]


FIXTURES = _load_fixtures()


@pytest.mark.parametrize("fixture", FIXTURES, ids=[f["id"] for f in FIXTURES])
def test_fixture_labelled_correctly(fixture: dict) -> None:
    findings = oracle_signal.analyze_source(fixture["code"], filename=fixture["id"])
    flagged = bool(findings)
    expected = fixture["label"] == "weak"
    assert flagged == expected, (
        f"{fixture['id']}: expected flagged={expected} ({fixture['reason']}), got {flagged} "
        f"(findings={[f.reasons for f in findings]})"
    )


def test_synthetic_precision_recall_floor(capsys) -> None:
    """Precision/recall over the synthetic fixture set meets the floor the owner
    asked for (build.data / Q4-A: >=80% precision on 'weak oracle' flags to start).
    This is a SYNTHETIC measurement -- 17 small hand-built examples, not real PR
    history -- and is reported as such, not as a general accuracy claim."""
    tp = fp = fn = tn = 0
    for fixture in FIXTURES:
        findings = oracle_signal.analyze_source(fixture["code"], filename=fixture["id"])
        flagged = bool(findings)
        expected = fixture["label"] == "weak"
        if expected and flagged:
            tp += 1
        elif expected and not flagged:
            fn += 1
        elif not expected and flagged:
            fp += 1
        else:
            tn += 1
    precision = tp / (tp + fp) if (tp + fp) else float("nan")
    recall = tp / (tp + fn) if (tp + fn) else float("nan")
    print(
        f"oracle_signal synthetic set: TP={tp} FP={fp} TN={tn} FN={fn} "
        f"precision={precision:.2f} recall={recall:.2f}"
    )
    assert precision >= 0.80, f"synthetic precision {precision:.2f} below the 0.80 floor"
    assert recall >= 0.70, f"synthetic recall {recall:.2f} below the 0.70 floor"


def test_no_assertions_is_flagged() -> None:
    findings = oracle_signal.analyze_source("def test_thing():\n    do_something()\n", filename="t.py")
    assert len(findings) == 1
    assert findings[0].reasons == ("no_assertion_on_product_output",)


def test_unparseable_file_fails_closed(tmp_path: Path) -> None:
    bad = tmp_path / "test_broken.py"
    bad.write_text("def test_broken(:\n    pass\n", encoding="utf-8")
    findings = oracle_signal.analyze_file(bad)
    assert len(findings) == 1
    assert findings[0].reasons == ("unparseable",)


def test_non_test_function_is_ignored() -> None:
    findings = oracle_signal.analyze_source(
        "def helper():\n    pass\n\ndef test_ok():\n    assert helper() is None\n",
        filename="t.py",
    )
    assert findings == []


def test_cli_paths_mode_exit_codes(tmp_path: Path) -> None:
    weak = tmp_path / "test_weak.py"
    weak.write_text(_WEAK_MOCK_SNIPPET.format(name="x"), encoding="utf-8")
    strong = tmp_path / "test_strong.py"
    strong.write_text(
        "def test_y():\n    from mymod import add\n    assert add(1, 1) == 2\n",
        encoding="utf-8",
    )

    src_root = str(Path(oracle_signal.__file__).parent.parent)
    env_python = [sys.executable, "-m", "vad.verify.oracle_signal"]

    result = subprocess.run(
        [*env_python, str(strong)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        env={"PYTHONPATH": src_root, "PATH": "/usr/bin:/bin"},
    )
    assert result.returncode == 0, result.stderr

    result = subprocess.run(
        [*env_python, str(weak)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        env={"PYTHONPATH": src_root, "PATH": "/usr/bin:/bin"},
    )
    assert result.returncode == 1

    result = subprocess.run(
        [*env_python, "does-not-exist.py"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        env={"PYTHONPATH": src_root, "PATH": "/usr/bin:/bin"},
    )
    assert result.returncode == 2


def test_cli_base_mode_only_flags_changed_test_files(tmp_path: Path) -> None:
    _run_git(["init", "-q", "."], tmp_path)
    _run_git(["config", "user.email", "a@b.c"], tmp_path)
    _run_git(["config", "user.name", "t"], tmp_path)

    weak_untouched = tmp_path / "test_untouched.py"
    weak_untouched.write_text(_WEAK_MOCK_SNIPPET.format(name="a"), encoding="utf-8")
    _run_git(["add", "-A"], tmp_path)
    _run_git(["commit", "-q", "-m", "base"], tmp_path)

    changed = tmp_path / "test_changed.py"
    changed.write_text(_WEAK_MOCK_SNIPPET.format(name="b"), encoding="utf-8")

    src_root = str(Path(oracle_signal.__file__).parent.parent)
    # --base runs git, so keep the caller's PATH: git is not in /usr/bin on Windows.
    result = subprocess.run(
        [sys.executable, "-m", "vad.verify.oracle_signal", "--base", "HEAD"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        env={"PYTHONPATH": src_root, "PATH": os.environ["PATH"]},
    )
    assert result.returncode == 1
    assert "test_changed.py" in result.stderr
    assert "test_untouched.py" not in result.stderr


def _run_git(args: list[str], cwd: Path) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)
