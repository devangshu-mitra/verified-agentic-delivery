"""A minimal OpenAI-compatible chat client for the build.model rig. Stdlib only.

Talks to the owner's LiteLLM gateway (default http://127.0.0.1:4000), which runs on
the owner's Mac -- this module makes no calls to a real provider directly and never
runs in CI. The API key comes from the ``VAD_GATEWAY_KEY`` environment variable and is
never logged, printed, or included in an exception message: only the endpoint host and
HTTP status make it into errors.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from collections.abc import Mapping

DEFAULT_ENDPOINT = "http://127.0.0.1:4000"
API_KEY_ENV_VAR = "VAD_GATEWAY_KEY"


class GatewayError(RuntimeError):
    """The gateway request could not be made or did not return a usable response."""


def load_api_key(env: Mapping[str, str] | None = None) -> str:
    env = os.environ if env is None else env
    key = env.get(API_KEY_ENV_VAR)
    if not key:
        raise GatewayError(f"{API_KEY_ENV_VAR} is not set; refusing to call a real gateway without a key")
    return key


class ChatClient:
    """Calls ``POST {endpoint}/chat/completions`` on an OpenAI-compatible endpoint."""

    def __init__(self, endpoint: str, api_key: str, timeout: float = 60.0) -> None:
        self._endpoint = endpoint.rstrip("/")
        self._api_key = api_key
        self._timeout = timeout

    def complete(self, model: str, prompt: str) -> str:
        """Return the assistant's message content for one single-turn prompt."""
        body = json.dumps(
            {
                "model": model,
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0,
            }
        ).encode("utf-8")
        request = urllib.request.Request(  # noqa: S310 - fixed http(s) endpoint, not user-controlled scheme
            f"{self._endpoint}/chat/completions",
            data=body,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self._api_key}",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=self._timeout) as response:  # noqa: S310
                payload = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise GatewayError(f"gateway returned HTTP {exc.code} for model {model!r}") from None
        except urllib.error.URLError as exc:
            raise GatewayError(f"could not reach the gateway ({exc.reason})") from None
        except (TimeoutError, OSError) as exc:
            raise GatewayError(f"gateway request failed: {exc.__class__.__name__}") from None
        try:
            return payload["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise GatewayError("gateway response did not have choices[0].message.content") from exc


class FakeChatClient:
    """A --dry-run stand-in: no network, no key, a fixed canned response per call.

    ``responses`` maps a task id to the raw text the model would have returned; a task
    id not in the map falls back to ``default_response``. Used by tests and by
    ``--dry-run`` runs against a fake endpoint.
    """

    def __init__(self, default_response: str = "{}", responses: Mapping[str, str] | None = None) -> None:
        self._default_response = default_response
        self._responses = dict(responses or {})
        self.calls: list[tuple[str, str]] = []

    def complete(self, model: str, prompt: str) -> str:
        self.calls.append((model, prompt))
        for task_id, response in self._responses.items():
            if task_id in prompt:
                return response
        return self._default_response
