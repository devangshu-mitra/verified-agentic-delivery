#!/usr/bin/env python3
"""Claude Code PostToolUse hook (Bash): record every Bash call.

Reads the hook's JSON payload from stdin (as Claude Code sends it for a
PostToolUse event) and, for every Bash tool call, appends one "command"
record to the same hash-chained log used by src/vad/verify/record.py, using
the exit code and stdout/stderr from `tool_response`. It no longer tries to
guess which commands are "test-relevant" by matching the command text against
a pattern: that regex was itself bypassable (any command not matching it left
no trace at all), so every Bash call is recorded now.

This never gates the command (it already ran); it only makes sure a monkey-
patched evaluator or a suppressed error inside one test file still leaves a
command-level trace (C057, C012). Like the rest of `vad.verify.record`, this
is local, forgeable evidence for fast feedback, not authoritative proof --
see that module's docstring.

Must be registered to run as `python3 -I hooks/record_command.py` (isolated
mode: ignores PYTHONPATH and user site-packages), so a poisoned import path
cannot substitute a fake `vad.verify.record` for the real one. Everything
beyond the standard library -- including finding and importing that module --
happens inside `main`'s fail-closed wrapper, so a broken or shadowed import
crashes into exit 2 like any other internal error, never an unhandled
traceback with Python's default exit code 1.

The log's root is resolved from `CLAUDE_PROJECT_DIR` (or, failing that, `git
rev-parse --show-toplevel` run from this process's own working directory),
never from the JSON payload's `cwd` field: that field is Claude Code's report
of what the Bash tool's working directory was, which is just more data in the
same untrusted payload -- trusting it would let a crafted payload redirect
where records get written.

Registered for both PostToolUse and PostToolUseFailure (matcher Bash). Claude
Code's Bash `tool_response` has no exit code: a PostToolUse payload
(`hook_event_name` "PostToolUse") means the call succeeded, and a failed call
arrives as PostToolUseFailure with "Exit code N" in `error`. A payload that
names neither event still needs an explicit exit_code (or interrupted).

Exit codes:
  0 - either a non-Bash tool call (nothing to record), or the Bash call's
      record was written successfully.
  2 - malformed/unexpected input, an indeterminate result, or the record
      could not be written. Never 1 (Claude Code treats exit 1 as
      non-blocking, which would defeat fail-closed).
"""

from __future__ import annotations

import json
import re
import sys


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def _resolve_root() -> str:
    """`CLAUDE_PROJECT_DIR`, or this process's own git toplevel -- never the
    payload's `cwd`, which is untrusted input."""
    import os
    import subprocess

    env_root = os.environ.get("CLAUDE_PROJECT_DIR")
    if env_root:
        return env_root

    try:
        out = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
            env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
        )
    except OSError as exc:
        raise RuntimeError(f"cannot resolve project root: git is unavailable ({exc})") from exc
    toplevel = out.stdout.strip()
    if out.returncode != 0 or not toplevel:
        raise RuntimeError(
            "cannot resolve project root: CLAUDE_PROJECT_DIR is unset and "
            f"git rev-parse --show-toplevel failed ({out.stderr.strip()})"
        )
    return toplevel


def _handle(payload: dict) -> None:
    from vad.verify import record

    tool_input = payload.get("tool_input")
    _require(isinstance(tool_input, dict), "missing or malformed tool_input")
    command = tool_input.get("command")
    _require(isinstance(command, str) and command.strip() != "", "missing tool_input.command")

    event = payload.get("hook_event_name")
    if event == "PostToolUseFailure":
        # Failed Bash calls never reach PostToolUse; Claude Code reports them here with
        # a top-level `error` whose first line is "Exit code N". An unparseable error is
        # recorded as -1: a failure of unknown code, never a pass.
        error = payload.get("error")
        _require(isinstance(error, str), "PostToolUseFailure payload has no error string")
        match = re.match(r"\s*Exit code (\d+)", error)
        exit_code = int(match.group(1)) if match else -1
        if exit_code == 0:
            exit_code = -1  # a reported failure is never recorded as success
        stdout, stderr = "", error
    else:
        tool_response = payload.get("tool_response")
        _require(isinstance(tool_response, dict), "missing or malformed tool_response")

        interrupted = tool_response.get("interrupted")
        exit_code = tool_response.get("exit_code", tool_response.get("exitCode"))
        if exit_code is None:
            if interrupted:
                exit_code = 130
            elif event == "PostToolUse":
                # Claude Code's Bash tool_response carries stdout/stderr/interrupted but no
                # exit code, and PostToolUse fires only after the tool SUCCEEDED (failures
                # go to PostToolUseFailure, handled above). The event itself is the evidence.
                exit_code = 0
            else:
                # Missing exit_code is not evidence of success: an absent field
                # must never be read as "0". Fail closed instead of guessing.
                raise ValueError("tool_response has no exit_code and was not interrupted (unknown = fail)")
        stdout = tool_response.get("stdout", "")
        stderr = tool_response.get("stderr", "")
    _require(isinstance(exit_code, int) and not isinstance(exit_code, bool), "exit_code is not a strict int")

    _require(isinstance(stdout, str), "stdout is not a string")
    _require(isinstance(stderr, str), "stderr is not a string")

    root = _resolve_root()

    record.append_record(
        root,
        kind="command",
        command=command,
        exit_code=exit_code,
        stdout_sha256=record.hash_text(stdout),
        stderr_sha256=record.hash_text(stderr),
    )


def main() -> int:
    try:
        raw = sys.stdin.read()
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as exc:
            print(f"record_command: hook input is not valid JSON: {exc}", file=sys.stderr)
            return 2

        if not isinstance(payload, dict):
            print("record_command: hook input is not a JSON object", file=sys.stderr)
            return 2

        tool_name = payload.get("tool_name")
        if "tool_name" not in payload or not isinstance(tool_name, str) or not tool_name:
            print("record_command: missing or malformed tool_name", file=sys.stderr)
            return 2

        if tool_name != "Bash":
            return 0

        import sys as _sys
        from pathlib import Path

        _sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

        _handle(payload)
        return 0
    except Exception as exc:
        # Fail closed: malformed input, an indeterminate exit_code, or a
        # write failure inside _handle all land here. Exit 2, never 1 (see
        # module docstring).
        print(f"record_command: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
