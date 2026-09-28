"""Tests for src/vad/evals/model_selection/allowlist.py -- the build.model allowlist parser."""

from pathlib import Path

import pytest

from vad.evals.model_selection import allowlist

_FIXTURES_DIR = Path(__file__).resolve().parents[2] / "src/vad/evals/model_selection/fixtures"
FIXTURE = _FIXTURES_DIR / "providers.sample.yaml"


def test_parses_the_sample_fixture():
    providers = allowlist.parse_providers(FIXTURE.read_text(encoding="utf-8"))
    names = {p.name for p in providers}
    assert names == {"sample-allowed", "sample-disabled", "sample-trains"}


def test_allowlist_includes_only_enabled_and_no_training():
    al = allowlist.load_allowlist(FIXTURE)
    assert al.is_allowed("review-sample-a")
    assert al.is_allowed("review-sample-b")
    assert not al.is_allowed("review-sample-disabled")  # enabled: false
    assert not al.is_allowed("review-sample-trains")  # not even a model, no_training: false anyway
    assert not al.is_allowed("something-unknown")


def test_claude_models_are_always_allowed_regardless_of_the_gateway_file():
    al = allowlist.load_allowlist(FIXTURE)
    assert al.is_allowed("claude-opus-4-5")
    assert al.is_allowed("claude-sonnet-4-5")
    assert not al.is_allowed("not-claude-anything")


def test_describe_names_the_provider_for_an_allowed_alias():
    al = allowlist.load_allowlist(FIXTURE)
    assert al.describe("review-sample-a") == "review-sample-a -> sample-allowed/sample-model-a"


def test_missing_required_boolean_field_fails_closed():
    text = """
providers:
  - name: broken-provider
    no_training: true
    models: {}
"""
    with pytest.raises(allowlist.ProvidersYamlError):
        allowlist.parse_providers(text)


def test_malformed_models_map_fails_closed():
    text = """
providers:
  - name: broken-provider
    enabled: true
    no_training: true
    models:
      alias-one:
        nested: mapping-instead-of-a-string
"""
    with pytest.raises(allowlist.ProvidersYamlError):
        allowlist.parse_providers(text)


def test_no_providers_key_fails_closed():
    with pytest.raises(allowlist.ProvidersYamlError):
        allowlist.parse_providers("version: 1\n")


def test_nested_mappings_and_folded_scalars_parse(tmp_path):
    """Exercises the same shapes as the real providers.yaml: a nested mapping value
    (extra_body -> provider -> data_collection) and a folded '>' scalar (notes)."""
    text = """
providers:
  - name: nested-example
    enabled: true
    no_training: true
    extra_body:
      provider:
        data_collection: deny
    notes: >
      Line one of the notes.
      Line two of the notes.
    models:
      alias-x: upstream-x
"""
    providers = allowlist.parse_providers(text)
    assert len(providers) == 1
    assert providers[0].models == {"alias-x": "upstream-x"}


def test_tabs_are_refused():
    with pytest.raises(allowlist.ProvidersYamlError):
        allowlist.parse_providers("providers:\n\t- name: x\n")


def test_real_gateway_config_derives_a_nonempty_allowlist_and_excludes_disabled_providers():
    """Runs against a committed snapshot of the owner's gateway providers.yaml, so it never
    depends on a machine-specific path and never skips (a skipped locked test is a failure)."""
    al = allowlist.load_allowlist(_FIXTURES_DIR / "providers.gateway-snapshot.yaml")
    assert al.entries  # at least one alias comes from an enabled+no_training provider
    assert not al.is_allowed("review-grok")  # xai: enabled false, excluded by owner decision
    assert not al.is_allowed("review-nvidia-anything")  # nvidia-nim-free: no_training false
