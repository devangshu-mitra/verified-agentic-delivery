#!/usr/bin/env python3
"""Notification / StopFailure hook: alert the owner, locally, with no external service.

Registered as ``python3 -I "$CLAUDE_PROJECT_DIR/hooks/notify.py" || exit 2`` for the
Notification event (permission prompts, idle, ...) and for StopFailure (the turn ended on an
API error). Each event appends one JSON line to ``<project>/.vad/notifications.log``
(gitignored) and, on macOS, shows a desktop notification through ``osascript``. Nothing is
sent over the network.

The log refuses a symlinked ``.vad`` directory or log file. The notification text is passed
to osascript as an argv item, never interpolated into the AppleScript source. Exit codes do
not gate anything here (Claude Code ignores exit 2 for these events); a failure prints the
reason on stderr and exits 1 so it is visible.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import sys
from pathlib import Path

MAX_TEXT = 500


def summarize(payload: dict) -> tuple[str, str]:
    """(title, message) for one hook payload."""
    event = str(payload.get("hook_event_name") or "Notification")
    if event == "StopFailure":
        title = f"Claude Code failed: {payload.get('error') or 'error'}"
        body = payload.get("last_assistant_message") or payload.get("error_details") or ""
    else:
        title = f"Claude Code: {payload.get('notification_type') or event}"
        body = payload.get("message") or ""
    return title[:MAX_TEXT], str(body)[:MAX_TEXT]


def append_log(root: Path, entry: dict) -> Path:
    log_dir = root / ".vad"
    if log_dir.is_symlink():
        raise OSError(f"{log_dir} is a symlink; refusing")
    log_dir.mkdir(exist_ok=True)
    path = log_dir / "notifications.log"
    if path.is_symlink():
        raise OSError(f"{path} is a symlink; refusing")
    flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, sort_keys=True) + "\n")
    return path


def desktop_notify(title: str, message: str) -> None:
    if sys.platform != "darwin":
        return
    script = [
        "-e",
        "on run argv",
        "-e",
        "display notification (item 2 of argv) with title (item 1 of argv)",
        "-e",
        "end run",
    ]
    subprocess.run(  # noqa: S603 - fixed argv; text passed as data
        ["/usr/bin/osascript", *script, title, message or " "],
        check=False,
        capture_output=True,
        timeout=5,
    )


def main() -> int:
    try:
        payload = json.loads(sys.stdin.read() or "{}")
        if not isinstance(payload, dict):
            payload = {"message": repr(payload)}
        title, message = summarize(payload)
        root = Path(os.environ.get("CLAUDE_PROJECT_DIR") or Path(__file__).resolve().parent.parent)
        append_log(
            root,
            {
                "time": dt.datetime.now(dt.UTC).isoformat(),
                "event": payload.get("hook_event_name"),
                "title": title,
                "message": message,
            },
        )
        desktop_notify(title, message)
        return 0
    except Exception as exc:  # noqa: BLE001
        print(f"notify: {exc!r}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
