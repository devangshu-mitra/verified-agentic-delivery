import pytest

from vad.verify.strict_json import GovernanceError, load, loads


def test_duplicate_key_rejected():
    with pytest.raises(GovernanceError, match="duplicate"):
        loads('{"a": 1, "a": 2}')


def test_nested_duplicate_key_rejected():
    with pytest.raises(GovernanceError, match="duplicate"):
        loads('{"p": {"x": true, "x": false}}')


def test_wrong_top_level_type_rejected():
    with pytest.raises(GovernanceError, match="top level"):
        loads("[]")


def test_invalid_json_rejected():
    with pytest.raises(GovernanceError, match="invalid JSON"):
        loads("{")


def test_undecodable_file_rejected(tmp_path):
    p = tmp_path / "x.json"
    p.write_bytes(b"\xff\xfe{")
    with pytest.raises(GovernanceError):
        load(p)


def test_valid_object_loads():
    assert loads('{"a": [1, 2]}') == {"a": [1, 2]}
