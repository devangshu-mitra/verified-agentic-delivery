#!/usr/bin/env python3
"""Stop hook: do not let the agent stop on a claim of "done" that the local log does not back.

Registered as ``python3 -I "$CLAUDE_PROJECT_DIR/hooks/stop_gate.py" || exit 2``.

On Stop, it runs ``vad.verify.done_check`` for the current HEAD commit (resolved to a sha
here and passed explicitly). Then:

- ``stop_hook_active`` is true (the agent is already continuing because of a stop hook):
  never block again, so the agent cannot be trapped in a loop. If done_check still fails,
  the stop is allowed with a ``systemMessage`` saying the work is NOT verified locally.
- The last assistant message claims delivery and done_check fails. A claim is an affirmative
  sentence about the work ("the work is done", "Done.", "all tests pass", "the PR is ready to
  merge", "verify passed"); quoted text, questions and negated clauses ("this is NOT done",
  "nothing is complete") are not claims, and neither is a completion word about something
  else ("the attack is finished for recorder"). Then: block once with
  ``{"decision": "block", "reason": ...}`` telling the agent to run
  ``scripts/record_verify.py`` on a committed, clean tree or to say plainly that the work
  is not verified.
- Independently, ``vad.verify.claim_gate`` checks the message against the exit code recorded
  for this commit: a "verify passed" / "done" claim over a nonzero or missing exit code is
  always a reason to block. That module is what makes .claude/skills/verify/SKILL.md's
  "never say \"verify passed\" or \"done\" when the exit code is nonzero" enforced by code
  rather than prose; this hook is the only place that can see an agent's words.
- No delivery claim: never block; if done_check fails, add an advisory ``systemMessage``.

Claude Code also caps consecutive stop-hook continuations (8 by default), a second backstop
against loops. The local log is advisory evidence (vad.verify.record); CI on the delivered
commit is the authority for "verify passed".

Failure: anything unexpected exits 2 with the reason on stderr (Claude Code shows it to the
agent as the reason to continue) unless ``stop_hook_active`` was already true, in which case
it exits 0 with the reason on stderr, again to avoid a loop.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

# What counts as claiming delivery. A bare keyword ("done", "complete") is not enough: an
# honest "this is NOT done" or "nothing is complete" must never be blocked. The message is
# read sentence by sentence, with quoted text removed and questions skipped, and a sentence
# claims delivery only when it makes an affirmative completion statement about the work
# that no negation earlier in the same clause undoes.
_FENCED = re.compile(r"```.*?```", re.DOTALL)
_QUOTED = re.compile(
    r"\"[^\"\n]*\"|\u201c[^\u201d\n]*\u201d|\u2018[^\u2019\n]*\u2019|(?<![\w'])'[^'\n]*'(?![\w'])"
)
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+|\n+")
_CLAUSE_END = re.compile(
    r";|\s[\u2014\u2013-]\s|,?\s+\b(?:but|however|although|though|whereas)\b", re.IGNORECASE
)
_SUBJECT = (
    r"(?:the\s+|this\s+|my\s+|our\s+|all\s+(?:the\s+)?)?"
    r"(?:work|task|tasks|change|changes|fix|fixes|feature|implementation|pr|pull\s+request|"
    r"it|everything|this|that|refactor|patch|migration|delivery|job)"
)
_COPULA = r"(?:\s+(?:is|are|was|were|has\s+been|have\s+been)|['\u2019]s)"
_COMPLETE = (
    r"(?:done|complete|completed|finished|delivered|merged|shipped|"
    r"ready\s+(?:for|to)\s+(?:review|merge|ship))"
)
_AFFIRMATIVE = [
    # "<the work> is done / complete / ready for review"
    re.compile(
        rf"\b{_SUBJECT}{_COPULA}\s+(?:now\s+|all\s+|fully\s+|finally\s+|officially\s+)?{_COMPLETE}\b", re.I
    ),
    # "I have finished the task", "we've completed the work"
    re.compile(
        rf"\b(?:i|we)(?:'ve|\u2019ve|\s+have)?\s+(?:now\s+|just\s+|fully\s+)?"
        rf"(?:finished|completed|delivered|shipped)\s+{_SUBJECT}\b",
        re.I,
    ),
    # "all tests pass", "all checks passed"
    re.compile(
        r"\ball\s+(?:the\s+)?(?:tests|checks)\s+(?:now\s+)?(?:pass|passed|passing|are\s+passing|are\s+green)\b",
        re.I,
    ),
    # "verify passed", "scripts/verify: PASS"
    re.compile(r"\bverify\s*:?\s+(?:pass|passed|passes|passing)\b", re.I),
    # "ready for review" / "ready to merge" as the statement itself
    re.compile(r"^(?:and\s+)?(?:now\s+)?ready\s+(?:for|to)\s+(?:review|merge|ship)\b", re.I),
    # A sentence that is only the claim: "Done.", "All done!", "Implementation complete."
    re.compile(
        r"^(?:all\s+)?(?:done|finished|complete|completed|lgtm|ship\s+it|shipped)\s*[.!]*$|"
        r"^(?:(?:the\s+)?(?:work|task|implementation|change|changes|fix|feature|pr|delivery)\s+)"
        r"(?:done|complete|completed|finished|delivered)\s*[.!]*$|"
        r"^lgtm\b|\bship\s+it\b",
        re.I,
    ),
]
_NEGATION = re.compile(
    r"\b(?:not|never|no|nothing|none|without|once|until|unless|yet\s+to|so\s+far|cannot|if|when|before)\b"
    r"|n't\b|n\u2019t\b",
    re.I,
)


def _sentences(message: str) -> list[str]:
    text = _FENCED.sub(" ", message)
    text = _QUOTED.sub(" ", text)
    return [s.strip() for s in _SENTENCE_END.split(text) if s and s.strip()]


def _clause_claims(clause: str) -> bool:
    clause = clause.strip().strip("-*>#").strip()
    for rx in _AFFIRMATIVE:
        for m in rx.finditer(clause):
            if not _NEGATION.search(clause[: m.start()]) and not _NEGATION.search(m.group(0)):
                return True
    return False


def is_delivery_claim(message: object) -> bool:
    """Whether ``message`` affirmatively claims the work is delivered (see _AFFIRMATIVE)."""
    if not isinstance(message, str):
        return False
    for sentence in _sentences(message):
        if sentence.endswith("?"):
            continue
        if any(_clause_claims(c) for c in _CLAUSE_END.split(sentence) if c):
            return True
    return False


def evaluate(payload: dict, root: Path) -> tuple[dict | None, str]:
    """(JSON output or None, stderr text) for one Stop payload."""
    sys.path.append(str(Path(__file__).resolve().parent.parent / "src"))
    from vad.verify import claim_gate, done_check, record

    sha = record.current_commit_sha(root)
    if sha is None:
        errors = ["HEAD does not name a commit (nothing committed yet?)"]
    else:
        errors, _notes = done_check.check(root, sha)
    # The specific rule this hook also enforces: a message may not claim "verify passed"
    # or "done" while the exit code recorded for this commit is nonzero, or when no exit
    # code was recorded at all (vad.verify.claim_gate, mapped in context-rules.json).
    claim_errors, _claim_notes = claim_gate.check_log(root, sha, payload.get("last_assistant_message"))
    if not errors and not claim_errors:
        return None, ""
    summary = "; ".join([*claim_errors, *errors][:5])
    where = sha[:12] if sha else "HEAD"
    if payload.get("stop_hook_active") is True:
        return {"systemMessage": f"VAD: work at {where} is NOT verified locally: {summary}"}, ""
    if is_delivery_claim(payload.get("last_assistant_message")):
        reason = (
            f"You are claiming the work is done, but done_check fails for {where}: {summary}. "
            "Commit your work, run `scripts/record_verify.py` (runs the full scripts/verify and records "
            "the real result), and stop again; or state plainly that the work is NOT verified. "
            "The local log is advisory; CI on the delivered commit is the authority."
        )
        return {"decision": "block", "reason": reason}, ""
    return {"systemMessage": f"VAD advisory: no passing full verify recorded for {where} ({summary})."}, ""


def main() -> int:
    active = False
    try:
        payload = json.loads(sys.stdin.read())
        if not isinstance(payload, dict):
            raise ValueError("hook input is not a JSON object")
        active = payload.get("stop_hook_active") is True
        root = Path(os.environ.get("CLAUDE_PROJECT_DIR") or Path(__file__).resolve().parent.parent)
        output, err = evaluate(payload, root)
        if err:
            print(err, file=sys.stderr)
        if output is not None:
            print(json.dumps(output))
        return 0
    except Exception as exc:  # noqa: BLE001
        print(f"stop_gate: could not check done-ness: {exc!r}", file=sys.stderr)
        return 0 if active else 2


if __name__ == "__main__":
    sys.exit(main())
