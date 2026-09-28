"""Tests for src/vad/evals/model_selection/client.py."""

import pytest

from vad.evals.model_selection.client import FakeChatClient, GatewayError, load_api_key


def test_load_api_key_reads_the_env_var():
    assert load_api_key({"VAD_GATEWAY_KEY": "shh"}) == "shh"


def test_load_api_key_fails_closed_when_missing():
    with pytest.raises(GatewayError):
        load_api_key({})


def test_load_api_key_fails_closed_when_blank():
    with pytest.raises(GatewayError):
        load_api_key({"VAD_GATEWAY_KEY": ""})


def test_fake_client_matches_response_by_task_id_substring():
    client = FakeChatClient(default_response="default", responses={"sum_two": "sum-two-response"})
    assert client.complete("m", "please do sum_two now") == "sum-two-response"
    assert client.complete("m", "please do something_else now") == "default"


def test_fake_client_records_calls_without_any_network():
    client = FakeChatClient()
    client.complete("model-a", "prompt-a")
    client.complete("model-b", "prompt-b")
    assert client.calls == [("model-a", "prompt-a"), ("model-b", "prompt-b")]
