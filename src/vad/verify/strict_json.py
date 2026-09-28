"""Strict loader for governance JSON: rejects duplicate keys and wrong top-level types."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


class GovernanceError(ValueError):
    """Governance data is missing, malformed, or ambiguous. Callers must fail closed."""


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise GovernanceError(f"duplicate key {key!r}")
        out[key] = value
    return out


def loads(text: str, *, expect: type = dict) -> Any:
    try:
        data = json.loads(text, object_pairs_hook=_no_duplicates)
    except GovernanceError:
        raise
    except ValueError as exc:
        raise GovernanceError(f"invalid JSON: {exc}") from exc
    if not isinstance(data, expect):
        raise GovernanceError(f"top level must be {expect.__name__}, got {type(data).__name__}")
    return data


def load(path: Path, *, expect: type = dict) -> Any:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise GovernanceError(f"{path}: {exc}") from exc
    try:
        return loads(text, expect=expect)
    except GovernanceError as exc:
        raise GovernanceError(f"{path}: {exc}") from exc
