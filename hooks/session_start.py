#!/usr/bin/env python3
"""SessionStart hook: warn loudly about gitignored local overrides.

Registered as ``python3 -I "$CLAUDE_PROJECT_DIR/hooks/session_start.py" || exit 2``.

Files such as .claude/settings.local.json and CLAUDE.local.md change agent permissions
or instructions but are gitignored, so no review ever sees them
(``vad.verify.harness_lock.local_overrides``).

Warn, not fail: Claude Code ignores exit 2 on SessionStart (a session cannot be blocked
from starting), so "failing" here would only look stricter. The enforcement lives in
the harness_lock check, which treats a local override as an ERROR: ``scripts/verify``
fails while one is present. This hook makes that visible at the start of the session
(``systemMessage`` for the human, ``additionalContext`` for the agent) instead of at the
end. Exit 0 with JSON when overrides exist or all is clean; any internal failure exits
nonzero (mapped to 2 by the wrapper) with the reason on stderr, which the user sees.

Stdlib only; the repo's ``src`` is appended to sys.path (after the stdlib) to import the
checker.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path


def main() -> int:
    repo = Path(__file__).resolve().parent.parent
    root = Path(os.environ.get("CLAUDE_PROJECT_DIR") or repo)
    sys.path.append(str(repo / "src"))
    from vad.verify import harness_lock

    found = harness_lock.local_overrides(root)
    if not found:
        return 0
    listing = "\n".join(f"- {e}" for e in found)
    message = (
        "VAD WARNING: gitignored local override files are present. They change agent behaviour "
        "but no review sees them, and scripts/verify (harness_lock check) FAILS while they exist:\n" + listing
    )
    context = (
        message + "\nDo not rely on these files and do not create or edit them. Tell the owner; "
        "only the owner removes or approves them."
    )
    print(message, file=sys.stderr)
    print(
        json.dumps(
            {
                "systemMessage": message,
                "hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": context},
            }
        )
    )
    return 0


if __name__ == "__main__":
    try:
        sys.stdin.read()  # payload unused; drain it
        code = main()
    except Exception as exc:  # noqa: BLE001 - report, never pass silently
        print(f"session_start hook failed: {exc!r}", file=sys.stderr)
        code = 1
    sys.exit(code)
