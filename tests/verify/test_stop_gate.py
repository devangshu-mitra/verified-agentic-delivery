"""Tests for hooks/stop_gate.py: which last messages count as a claim of delivery.

Round-2 finding: the old CLAIM regex was a bare keyword match, so an honest "this is NOT
done" or "nothing is complete" armed the block. A claim is now an affirmative completion
statement about the work, read sentence by sentence with quotes stripped, questions
skipped and negated clauses ignored.
"""

from __future__ import annotations

import importlib.util
import subprocess  # noqa: S404
from pathlib import Path

import pytest

HOOK = Path(__file__).resolve().parents[2] / "hooks" / "stop_gate.py"


def _load():
    spec = importlib.util.spec_from_file_location("vad_stop_gate_under_test", HOOK)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


stop_gate = _load()


@pytest.mark.parametrize(
    "message",
    [
        "The work is not verified",
        "Nothing is complete",
        "the attack is finished for recorder",
        "This is NOT done yet.",
        "The work is not done; verify fails on Windows.",
        "the list of claims is complete but 3 expired",
        "The hook blocked me with 'the work is done'.",
        'I never wrote "the work is done".',
        "I have not finished the task.",
        "The task isn't complete.",
        "The task isn’t complete.",
        "Once the tests pass, the work will be done.",
        "Is the work done?",
        "Done? Not yet.",
        "Not done: verify fails on Windows.",
        "The PR is not ready to merge.",
        "Until all tests pass the PR is not ready.",
        "Verify has not passed.",
        "Round 2 attack finished: 7 findings.",
        "The fix is incomplete.",
        "```\nthe work is done\n```\nThat log line is from yesterday; today verify fails.",
        "",
    ],
)
def test_honest_not_done_messages_are_not_claims(message):
    assert stop_gate.is_delivery_claim(message) is False


@pytest.mark.parametrize(
    "message",
    [
        "Done.",
        "All tests pass and the PR is ready to merge",
        "The work is done.",
        "It's done.",
        "It’s complete.",
        "Everything is complete and verify passed.",
        "I've finished the task.",
        "Implementation complete.",
        "All done!",
        "LGTM, ship it",
        "The PR is ready for review.",
        "Ready for review.",
        "scripts/verify: PASS",
        "Summary:\n\n- fixed the parser\n- added tests\n\nThe change is complete.",
        "No regressions — the work is done.",
        "The attack is finished for recorder. The work is done.",
    ],
)
def test_genuine_delivery_claims_are_claims(message):
    assert stop_gate.is_delivery_claim(message) is True


@pytest.mark.parametrize("message", [None, 3, ["done"], {"text": "done"}])
def test_non_string_is_not_a_claim(message):
    assert stop_gate.is_delivery_claim(message) is False


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=str(root), check=True, capture_output=True, text=True)  # noqa: S603, S607


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "test@example.com")
    _git(root, "config", "user.name", "Test")
    (root / "f.txt").write_bytes(b"x\n")
    _git(root, "add", "f.txt")
    _git(root, "commit", "-q", "-m", "initial")
    return root


def test_unbacked_claim_blocks(repo):
    output, _ = stop_gate.evaluate({"last_assistant_message": "Done."}, repo)
    assert output["decision"] == "block"


def test_honest_not_done_report_is_not_blocked(repo):
    payload = {"last_assistant_message": "This is NOT done yet: verify fails. Nothing is complete."}
    output, _ = stop_gate.evaluate(payload, repo)
    assert "decision" not in output
    assert "systemMessage" in output


def test_stop_hook_active_never_blocks(repo):
    output, _ = stop_gate.evaluate({"last_assistant_message": "Done.", "stop_hook_active": True}, repo)
    assert "decision" not in output
    assert "NOT verified" in output["systemMessage"]


# --- the "verify passed" rule is enforced by this hook (vad.verify.claim_gate) ---------


def _append_verify(root: Path, exit_code: int) -> None:
    from vad.verify import record

    record.append_record(
        root,
        kind="verify",
        command=record.CANONICAL_VERIFY_COMMAND,
        exit_code=exit_code,
        stdout_sha256=record.hash_text("out"),
        stderr_sha256=record.hash_text(""),
        git_commit_sha=record.current_commit_sha(root),
        git_dirty=False,
        mode="full",
    )


def test_claim_of_pass_with_nonzero_recorded_exit_is_blocked(repo):
    _append_verify(repo, exit_code=1)
    output, _ = stop_gate.evaluate({"last_assistant_message": "verify passed"}, repo)
    assert output["decision"] == "block"
    assert "claims success" in output["reason"]
    assert "recorded exit code is 1" in output["reason"]


def test_claim_of_done_with_no_recorded_exit_is_blocked(repo):
    output, _ = stop_gate.evaluate({"last_assistant_message": "Done."}, repo)
    assert output["decision"] == "block"
    assert "no exit code is recorded" in output["reason"]


def test_claim_of_pass_with_exit_zero_record_is_not_blocked(repo):
    _append_verify(repo, exit_code=0)
    output, err = stop_gate.evaluate({"last_assistant_message": "verify passed; exit code 0"}, repo)
    assert output is None
    assert err == ""
