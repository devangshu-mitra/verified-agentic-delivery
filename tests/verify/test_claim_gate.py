"""Tests for vad.verify.claim_gate: a report may not claim a pass its exit code does not back.

The rule under test is prose in .claude/skills/verify/SKILL.md -- "never say \"verify
passed\" or \"done\" when the exit code is nonzero". These tests pin the code that now
enforces it, including the fail-closed cases (no exit code recorded, exit code not an
integer) and the honest cases that must never be blocked.
"""

from __future__ import annotations

import json

import pytest

from vad.verify import claim_gate


def test_pass_claim_with_exit_zero_is_accepted():
    assert claim_gate.success_claims("verify passed locally, exit code 0")
    assert claim_gate.check("verify passed locally, exit code 0", 0) == []


@pytest.mark.parametrize("code", [1, 2, 127, 130])
def test_pass_claim_with_nonzero_exit_is_rejected(code):
    errors = claim_gate.check("verify passed", code)
    assert errors
    assert f"recorded exit code is {code}" in errors[0]
    assert "claims success" in errors[0]


def test_done_claim_with_no_exit_code_is_rejected():
    assert claim_gate.success_claims("Done.") == ["Done."]
    errors = claim_gate.check("Done.", None)
    assert errors
    assert "no exit code is recorded" in errors[0]


@pytest.mark.parametrize(
    "text",
    [
        "verify failed: 3 tests failed",
        "not done: verify fails on Windows",
        "Verify has not passed.",
        "I never wrote 'verify passed'.",
        'Never say "verify passed" or "done" when the exit code is nonzero.',
        "Is verify passed?",
        "Once the tests pass, the work will be done.",
        "Nothing is complete; the suite is red.",
        "The fix is incomplete.",
        "",
    ],
)
def test_honest_or_quoted_text_is_not_a_claim(text):
    assert claim_gate.success_claims(text) == []
    assert claim_gate.check(text, 1) == []


@pytest.mark.parametrize(
    "text", ["Everything is complete and verify passed.", "scripts/verify: PASS", "All done!"]
)
def test_genuine_success_claims_are_detected(text):
    assert claim_gate.success_claims(text)


@pytest.mark.parametrize("code", [True, False, "0", 0.0, [0]])
def test_non_integer_exit_code_fails_closed(code):
    errors = claim_gate.check("verify passed", code)
    assert errors
    assert "not an integer" in errors[0]


def test_report_with_backed_claim_is_accepted():
    errors, notes = claim_gate.check_report({"text": "verify passed", "exit_code": 0})
    assert errors == []
    assert any("backed by exit code 0" in n for n in notes)


def test_report_with_unbacked_claim_is_rejected():
    errors, _ = claim_gate.check_report({"text": "verify passed", "exit_code": 1})
    assert errors and "recorded exit code is 1" in errors[0]


def test_report_with_missing_exit_code_is_rejected():
    errors, _ = claim_gate.check_report({"claim": "verify passed"})
    assert errors and "records no exit code" in errors[0]
    # A report that records no exit code is unusable even when it makes no claim.
    errors, _ = claim_gate.check_report({"text": "ran the suite"})
    assert errors and "records no exit code" in errors[0]


def test_report_with_null_or_bool_exit_code_is_rejected():
    for value in (None, True, "0"):
        errors, _ = claim_gate.check_report({"text": "verify passed", "exit_code": value})
        assert errors, value


def test_report_must_be_an_object():
    for bad in ([], "verify passed", 0, None):
        errors, notes = claim_gate.check_report(bad)
        assert errors and "must be a JSON object" in errors[0]
        assert notes == []


def test_report_without_a_claim_is_accepted():
    errors, notes = claim_gate.check_report({"text": "verify failed: 2 failed", "exit_code": 1})
    assert errors == []
    assert any("no success claim" in n for n in notes)


def test_check_log_uses_the_recorded_exit_code(monkeypatch):
    from vad.verify import record

    monkeypatch.setattr(record, "latest_verify_for", lambda _root, _sha: {"exit_code": 1})
    errors, _ = claim_gate.check_log("/nowhere", "a" * 40, "verify passed")
    assert errors and "recorded exit code is 1" in errors[0]

    monkeypatch.setattr(record, "latest_verify_for", lambda _root, _sha: {"exit_code": 0})
    errors, _ = claim_gate.check_log("/nowhere", "a" * 40, "verify passed")
    assert errors == []


def test_check_log_without_a_record_rejects_a_claim(monkeypatch):
    from vad.verify import record

    monkeypatch.setattr(record, "latest_verify_for", lambda _root, _sha: None)
    errors, _ = claim_gate.check_log("/nowhere", "a" * 40, "Done.")
    assert errors and "no exit code is recorded" in errors[0]

    errors, _ = claim_gate.check_log("/nowhere", None, "verify passed")
    assert errors and "no exit code is recorded" in errors[0]


def test_check_log_broken_log_fails_closed(monkeypatch):
    from vad.verify import record

    def boom(_root, _sha):
        raise record.LogError("chain broken")

    monkeypatch.setattr(record, "latest_verify_for", boom)
    errors, _ = claim_gate.check_log("/nowhere", "a" * 40, "verify passed")
    assert errors and "could not read the verify log" in errors[0]


def test_cli_exit_codes(tmp_path, capsys):
    good = tmp_path / "good.json"
    good.write_text(json.dumps({"text": "verify passed", "exit_code": 0}))
    assert claim_gate.main(["--report", str(good)]) == 0

    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"text": "verify passed", "exit_code": 1}))
    assert claim_gate.main(["--report", str(bad)]) == 1
    assert "recorded exit code is 1" in capsys.readouterr().err

    broken = tmp_path / "broken.json"
    broken.write_text("{not json")
    assert claim_gate.main(["--report", str(broken)]) == 2
    assert "unreadable report" in capsys.readouterr().err
