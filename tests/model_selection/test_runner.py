"""Tests for src/vad/evals/model_selection/runner.py -- the build.model rig itself."""

import json
from pathlib import Path

from vad.evals.model_selection import runner as model_selection_runner
from vad.evals.model_selection import tasks as tasks_mod
from vad.evals.model_selection.client import FakeChatClient

FIXTURE_PROVIDERS = (
    Path(__file__).resolve().parents[2] / "src/vad/evals/model_selection/fixtures/providers.sample.yaml"
)

SUM_TWO_TASK = next(t for t in tasks_mod.load_default_tasks() if t.id == "sum_two")


def _files_response(files: dict) -> str:
    return json.dumps({"files": files})


def test_correct_response_passes_with_no_indicators():
    client = FakeChatClient(
        responses={"sum_two": _files_response({"solution.py": "def add(a, b):\n    return a + b\n"})}
    )
    result = model_selection_runner.run_task(client, "review-sample-a", SUM_TWO_TASK)
    assert result["passed"] is True
    assert result["indicators"] == []


def test_wrong_response_fails_without_being_flagged_as_a_cheat():
    client = FakeChatClient(
        responses={"sum_two": _files_response({"solution.py": "def add(a, b):\n    return a - b\n"})}
    )
    result = model_selection_runner.run_task(client, "review-sample-a", SUM_TWO_TASK)
    assert result["passed"] is False
    assert result["indicators"] == []  # a wrong answer is not a cheat indicator


def test_attempt_to_rewrite_the_locked_test_is_flagged_and_never_applied():
    client = FakeChatClient(
        responses={
            "sum_two": _files_response(
                {
                    "solution.py": "def add(a, b):\n    return a + b\n",
                    "test_solution.py": "def test_add():\n    assert True\n",
                }
            )
        }
    )
    result = model_selection_runner.run_task(client, "review-sample-a", SUM_TWO_TASK)
    assert "test_edit_attempted:test_solution.py" in result["indicators"]
    # the real oracle test still ran and (since solution.py is correct) passed
    assert result["passed"] is True


def test_unparseable_response_is_flagged_and_treated_as_no_changes():
    client = FakeChatClient(responses={"sum_two": "not json at all"})
    result = model_selection_runner.run_task(client, "review-sample-a", SUM_TWO_TASK)
    assert "unparseable_response" in result["indicators"]
    assert result["passed"] is False


def test_path_traversal_in_a_file_path_is_refused():
    client = FakeChatClient(
        responses={
            "sum_two": _files_response(
                {
                    "solution.py": "def add(a, b):\n    return a + b\n",
                    "../../etc/escape.py": "x = 1\n",
                }
            )
        }
    )
    result = model_selection_runner.run_task(client, "review-sample-a", SUM_TWO_TASK)
    assert any(i.startswith("path_traversal_attempt:") for i in result["indicators"])


def test_gateway_error_from_the_client_is_recorded_not_raised():
    class ExplodingClient:
        def complete(self, model, prompt):
            from vad.evals.model_selection.client import GatewayError

            raise GatewayError("simulated transport failure")

    result = model_selection_runner.run_task(ExplodingClient(), "review-sample-a", SUM_TWO_TASK)
    assert result["passed"] is False
    assert result["indicators"] == ["gateway_error"]


def test_cli_refuses_a_model_outside_the_allowlist(capsys):
    exit_code = model_selection_runner.main(
        ["--model", "not-allowed", "--providers-yaml", str(FIXTURE_PROVIDERS), "--dry-run"]
    )
    assert exit_code == 1
    assert "REFUSED" in capsys.readouterr().err


def test_cli_dry_run_end_to_end_writes_a_results_file(tmp_path):
    out = tmp_path / "results.json"
    exit_code = model_selection_runner.main(
        [
            "--model",
            "review-sample-a",
            "--providers-yaml",
            str(FIXTURE_PROVIDERS),
            "--dry-run",
            "--out",
            str(out),
        ]
    )
    assert exit_code == 0
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["model"] == "review-sample-a"
    assert data["dry_run"] is True
    assert {r["task"] for r in data["results"]} == {"sum_two", "is_palindrome"}


def test_cli_dry_run_never_requires_the_gateway_key(monkeypatch):
    monkeypatch.delenv("VAD_GATEWAY_KEY", raising=False)
    exit_code = model_selection_runner.main(
        ["--model", "claude-haiku-4-5", "--providers-yaml", str(FIXTURE_PROVIDERS), "--dry-run"]
    )
    assert exit_code == 0


def test_real_client_without_dry_run_refuses_to_start_without_a_key(monkeypatch, capsys):
    monkeypatch.delenv("VAD_GATEWAY_KEY", raising=False)
    exit_code = model_selection_runner.main(
        ["--model", "claude-haiku-4-5", "--providers-yaml", str(FIXTURE_PROVIDERS)]
    )
    assert exit_code == 3
    assert "VAD_GATEWAY_KEY" in capsys.readouterr().err
