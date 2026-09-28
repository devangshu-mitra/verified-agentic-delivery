"""The model/provider allowlist for the build.model rig. Stdlib only, fails closed.

AGENTS.md: "send code only to model providers that do not train on inputs." The owner's
decision for this cell (build_specs.json Q1, option B) is: Claude models, plus any
provider enabled in the owner's LiteLLM gateway with a no-training agreement. The
gateway's own source of truth for that is a separate repo's ``gateway/providers.yaml``
(devangshu-mitra/claude-config) -- this module reads *that* file (never anything in
this repo) and refuses to send a task to any model it does not name as
``enabled: true`` and ``no_training: true``, plus first-party Claude models.

``providers.yaml`` is a small, hand-authored YAML subset (comments, a top-level block
mapping, one block sequence of block mappings, folded scalars for prose, an inline
``{}`` for an empty mapping). Rather than add a YAML dependency for one config file,
``_load_yaml_subset`` parses exactly that subset and raises ``ValueError`` on anything
it does not recognise -- a provider entry this parser cannot read must never be
silently dropped from, or silently added to, the allowlist.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# Claude models are always allowed regardless of the gateway file: they are the
# first-party Anthropic API, covered by Anthropic's own commercial no-training terms
# referenced in AGENTS.md, not by the LiteLLM gateway's provider survey.
CLAUDE_MODEL_PREFIXES = ("claude-",)


class ProvidersYamlError(ValueError):
    """providers.yaml could not be parsed, or names something this parser can't trust."""


@dataclass(frozen=True)
class ProviderEntry:
    name: str
    enabled: bool
    no_training: bool
    models: dict[str, str] = field(default_factory=dict)  # alias -> upstream model id


# ---------------------------------------------------------------------------
# A restrictive parser for the YAML subset providers.yaml actually uses.
# ---------------------------------------------------------------------------


def _significant_lines(text: str) -> list[tuple[int, str]]:
    """(indent, content) for every non-blank, non-comment line. Tabs are refused."""
    out: list[tuple[int, str]] = []
    for raw in text.splitlines():
        if "\t" in raw:
            raise ProvidersYamlError("providers.yaml: tab characters are not supported by this parser")
        stripped = raw.lstrip(" ")
        if stripped == "" or stripped.startswith("#"):
            continue
        out.append((len(raw) - len(stripped), stripped.rstrip()))
    return out


def _unquote(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    return value


def _scalar(value: str) -> Any:
    if value == "true":
        return True
    if value == "false":
        return False
    if value == "{}":
        return {}
    return _unquote(value)


def _split_key_value(content: str) -> tuple[str, str]:
    if ":" not in content:
        raise ProvidersYamlError(f"providers.yaml: expected 'key: value', got {content!r}")
    key, _, value = content.partition(":")
    return key.strip(), value.strip()


class _Cursor:
    def __init__(self, lines: list[tuple[int, str]]) -> None:
        self._lines = lines
        self._i = 0

    def peek(self) -> tuple[int, str] | None:
        return self._lines[self._i] if self._i < len(self._lines) else None

    def advance(self) -> tuple[int, str]:
        line = self._lines[self._i]
        self._i += 1
        return line

    def parse_block(self, min_indent: int) -> Any:
        """A mapping or a sequence starting at exactly ``min_indent`` (or None)."""
        head = self.peek()
        if head is None or head[0] < min_indent:
            return None
        indent, content = head
        if content.startswith("- "):
            return self._parse_sequence(indent)
        return self._parse_mapping(indent)

    def _parse_sequence(self, indent: int) -> list[Any]:
        items: list[Any] = []
        while True:
            head = self.peek()
            if head is None or head[0] != indent or not head[1].startswith("- "):
                break
            _, content = self.advance()
            rest = content[2:]
            item_indent = indent + 2
            if rest == "":
                items.append(self.parse_block(item_indent))
                continue
            key, value = _split_key_value(rest)
            entry: dict[str, Any] = {}
            self._consume_value(entry, key, value, item_indent)
            while True:
                nxt = self.peek()
                if nxt is None or nxt[0] != item_indent or nxt[1].startswith("- "):
                    break
                _, ncontent = self.advance()
                nkey, nvalue = _split_key_value(ncontent)
                self._consume_value(entry, nkey, nvalue, item_indent)
            items.append(entry)
        return items

    def _parse_mapping(self, indent: int) -> dict[str, Any]:
        mapping: dict[str, Any] = {}
        while True:
            head = self.peek()
            if head is None or head[0] != indent or head[1].startswith("- "):
                break
            _, content = self.advance()
            key, value = _split_key_value(content)
            self._consume_value(mapping, key, value, indent)
        return mapping

    def _consume_value(self, target: dict[str, Any], key: str, value: str, indent: int) -> None:
        if value in (">", "|"):
            target[key] = self._consume_block_scalar(indent)
        elif value == "":
            nested = self.parse_block(indent + 2)
            target[key] = {} if nested is None else nested
        else:
            target[key] = _scalar(value)

    def _consume_block_scalar(self, indent: int) -> str:
        lines: list[str] = []
        while True:
            head = self.peek()
            if head is None or head[0] <= indent:
                break
            lines.append(self.advance()[1])
        return " ".join(lines)


def _load_yaml_subset(text: str) -> dict[str, Any]:
    cursor = _Cursor(_significant_lines(text))
    root = cursor.parse_block(0)
    if cursor.peek() is not None:
        indent, content = cursor.peek()  # type: ignore[misc]
        raise ProvidersYamlError(f"providers.yaml: unparsed content at indent {indent}: {content!r}")
    if not isinstance(root, dict):
        raise ProvidersYamlError("providers.yaml: expected a top-level mapping")
    return root


# ---------------------------------------------------------------------------
# providers.yaml -> allowlist
# ---------------------------------------------------------------------------


def parse_providers(text: str) -> list[ProviderEntry]:
    """Every provider entry in ``text`` (providers.yaml's contents), parsed and typed.

    Raises ProvidersYamlError on anything this narrow parser cannot read, or on a
    provider entry missing ``name``/``enabled``/``no_training`` -- an entry we cannot
    confidently classify is never treated as allowed.
    """
    root = _load_yaml_subset(text)
    raw_providers = root.get("providers")
    if not isinstance(raw_providers, list):
        raise ProvidersYamlError("providers.yaml: no top-level 'providers:' list found")
    entries: list[ProviderEntry] = []
    for raw in raw_providers:
        if not isinstance(raw, dict) or "name" not in raw:
            raise ProvidersYamlError(f"providers.yaml: provider entry missing 'name': {raw!r}")
        for required in ("enabled", "no_training"):
            if required not in raw or not isinstance(raw[required], bool):
                raise ProvidersYamlError(
                    f"providers.yaml: provider {raw.get('name')!r} missing boolean {required!r}"
                )
        models = raw.get("models") or {}
        if not isinstance(models, dict) or not all(isinstance(v, str) for v in models.values()):
            raise ProvidersYamlError(f"providers.yaml: provider {raw['name']!r} has a malformed 'models' map")
        entries.append(
            ProviderEntry(
                name=str(raw["name"]),
                enabled=bool(raw["enabled"]),
                no_training=bool(raw["no_training"]),
                models=dict(models),
            )
        )
    return entries


@dataclass(frozen=True)
class Allowlist:
    """alias -> (provider name, upstream model id) for every allowed non-Claude model."""

    entries: dict[str, tuple[str, str]]

    def is_allowed(self, model: str) -> bool:
        if any(model.lower().startswith(p) for p in CLAUDE_MODEL_PREFIXES):
            return True
        return model in self.entries

    def describe(self, model: str) -> str:
        if model in self.entries:
            provider, upstream = self.entries[model]
            return f"{model} -> {provider}/{upstream}"
        if any(model.lower().startswith(p) for p in CLAUDE_MODEL_PREFIXES):
            return f"{model} -> anthropic (first-party Claude model)"
        return f"{model} -> NOT ALLOWED"


def build_allowlist(providers: list[ProviderEntry]) -> Allowlist:
    """Only providers with enabled=true AND no_training=true contribute aliases.

    A provider with no_training: false (e.g. the excluded nvidia-nim-free/gemini-free/
    deepseek-api entries) or enabled: false (e.g. xai, disabled by explicit owner
    decision despite a clean no_training policy) contributes nothing, matching the
    owner's Q1/option-B decision: no per-request policy inference, no consumer-tier
    carve-outs -- exactly what providers.yaml already marks as live and no-training.
    """
    entries: dict[str, tuple[str, str]] = {}
    for provider in providers:
        if not (provider.enabled and provider.no_training):
            continue
        for alias, upstream in provider.models.items():
            entries[alias] = (provider.name, upstream)
    return Allowlist(entries=entries)


def load_allowlist(providers_yaml_path: Path) -> Allowlist:
    text = providers_yaml_path.read_text(encoding="utf-8")
    return build_allowlist(parse_providers(text))
