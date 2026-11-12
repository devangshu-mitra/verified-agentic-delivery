"""Code enforcement for one prose rule: never claim a pass the exit code does not back.

The rule lives in ``.claude/skills/verify/SKILL.md`` ("never say \"verify passed\" or
\"done\" when the exit code is nonzero") and is registered in
``docs/governance/context-rules.json`` with ``enforced_by: hooks/stop_gate.py``. This
module is the enforcement behind that mapping:

- ``check(text, exit_code)`` -- errors when ``text`` affirmatively claims success and the
  recorded exit code is nonzero, missing, or not an integer. No claim, no error.
- ``check_report(report)`` -- the same for a machine-readable verification report
  (``{"text": ..., "exit_code": ...}``). A report that records no exit code at all is an
  error even when it makes no claim: such a report cannot support a claim, and "we did
  not write down the exit code" must never read as a pass.
- ``check_log(root, commit_sha, text)`` -- the stop-hook path. The exit code comes from
  the hash-chained log (``vad.verify.record``), never from the text being checked.

``hooks/stop_gate.py`` calls ``check_log`` on every Stop payload before it lets a claim
of delivery through, so the rule is enforced whether or not the agent read the skill.
Only the Stop hook can see an agent's words; no other code path in this repo is where
"verify passed" gets said, which is why the registry names it.

The sentence reader below deliberately duplicates ``hooks/stop_gate.py``'s reading rules
(fenced code and quoted text removed, questions skipped, negation in the same clause
undoes a claim) rather than importing from ``hooks/``: ``src/`` must never depend on an
installed hook, and the two answer different questions -- stop_gate asks "is this a
delivery claim at all", this module asks "is this specific success claim backed by the
exit code". Keep them in sync when you change either.

Exit codes: 0 ok, 1 a report claims what its exit code does not back, 2 internal error.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Mapping
from pathlib import Path

# --- reading text as claims -------------------------------------------------------

_FENCED = re.compile(r"```.*?```", re.DOTALL)
_QUOTED = re.compile(
    r"\"[^\"\n]*\"|\u201c[^\u201d\n]*\u201d|\u2018[^\u2019\n]*\u2019|(?<![\w'])'[^'\n]*'(?![\w'])"
)
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+|\n+")
_CLAUSE_END = re.compile(
    r";|\s[\u2014\u2013-]\s|,?\s+\b(?:but|however|although|though|whereas)\b", re.IGNORECASE
)

_SUBJECT = (
    r"(?:the\s+|this\s+|my\s+|our\s+)?"
    r"(?:work|task|tasks|change|changes|fix|fixes|feature|implementation|pr|pull\s+request|"
    r"delivery|job|it)"
)
_COPULA = r"(?:\s+(?:is|are|was|were|has\s+been|have\s+been)|['\u2019]s)"
_OUTCOME = r"(?:done|complete|completed|finished|delivered|green)"

# An affirmative claim about a verification result. Deliberately narrower than
# stop_gate's delivery-claim list: this one is only about pass/fail of a check.
_SUCCESS = [
    # "verify passed", "scripts/verify: PASS", "ci is green"
    re.compile(r"\b(?:scripts/verify|verify|ci)\s*:?\s+(?:pass|passed|passes|passing|green)\b", re.I),
    re.compile(r"\b(?:scripts/verify|verify|ci)['\u2019]s?\s+(?:pass|passed|green)\b", re.I),
    # "all tests pass", "the checks are green"
    re.compile(
        r"\ball\s+(?:the\s+)?(?:tests|checks)\s+(?:now\s+)?(?:pass|passed|passing|are\s+passing|are\s+green)\b",
        re.I,
    ),
    re.compile(
        r"\b(?:the\s+)?(?:tests|checks|test\s+suite|suite)\s+(?:now\s+)?(?:pass|passed|are\s+green)\b", re.I
    ),
    # "the work is done", "it's complete", "the change is finished"
    re.compile(rf"\b{_SUBJECT}{_COPULA}\s+(?:now\s+|all\s+|fully\s+|finally\s+)?{_OUTCOME}\b", re.I),
    # "I finished the work", "we've completed the task"
    re.compile(
        r"\b(?:i|we)(?:'ve|\u2019ve|\s+have)?\s+(?:now\s+|just\s+|fully\s+)?"
        r"(?:finished|completed|delivered)\s+(?:the\s+)?(?:work|task|change|fix)\b",
        re.I,
    ),
    # A sentence that is only the claim: "Done.", "All done!", "Complete.", "PASS"
    re.compile(
        r"^(?:all\s+)?(?:done|finished|complete|completed|pass|passed|green)\s*[.!]*$"
        r"|\b(?:lgtm\b|ship\s+it\b)",
        re.I,
    ),
]
_NEGATION = re.compile(
    r"\b(?:not|never|no|nothing|none|without|once|until|unless|yet\s+to|so\s+far|cannot|if|when|before|"
    r"isn['\u2019]t|wasn['\u2019]t|hasn['\u2019]t|haven['\u2019]t|didn['\u2019]t|doesn['\u2019]t|won['\u2019]t)\b"
    r"|n['\u2019]t\b",
    re.I,
)


def _sentences(text: str) -> list[str]:
    text = _FENCED.sub(" ", text)
    text = _QUOTED.sub(" ", text)
    return [s.strip() for s in _SENTENCE_END.split(text) if s and s.strip()]


def _clause_claims(clause: str) -> bool:
    clause = clause.strip().strip("-*>#").strip()
    for rx in _SUCCESS:
        for match in rx.finditer(clause):
            if not _NEGATION.search(clause[: match.start()]) and not _NEGATION.search(match.group(0)):
                return True
    return False


def success_claims(text: object) -> list[str]:
    """The sentences in ``text`` that affirmatively claim a passing result (empty if none)."""
    if not isinstance(text, str):
        return []
    claims: list[str] = []
    for sentence in _sentences(text):
        if sentence.endswith("?"):
            continue
        if any(_clause_claims(clause) for clause in _CLAUSE_END.split(sentence) if clause):
            claims.append(sentence)
    return claims


# --- checking a claim against the recorded exit code ------------------------------


def check(text: object, exit_code: object) -> list[str]:
    """Errors when ``text`` claims success that ``exit_code`` does not back.

    ``exit_code`` is the recorded integer result of the run being reported, or ``None``
    when no result was recorded. No claim means no error: a message that says verify
    failed, or says nothing about it, is never blocked by this function.
    """
    claims = success_claims(text)
    if not claims:
        return []
    if exit_code is None:
        return [
            f"claim_gate: claims success ({claims[0]!r}) but no exit code is recorded; "
            "a claim may only report a result that was actually measured"
        ]
    if isinstance(exit_code, bool) or not isinstance(exit_code, int):
        return [
            f"claim_gate: recorded exit code {exit_code!r} is not an integer, so the claim "
            f"({claims[0]!r}) cannot be checked; treating it as unbacked"
        ]
    if exit_code != 0:
        return [
            f"claim_gate: claims success ({claims[0]!r}) but the recorded exit code is {exit_code}, not 0"
        ]
    return []


_REPORT_TEXT_KEYS = ("text", "claim", "message")


def check_report(report: object) -> tuple[list[str], list[str]]:
    """(errors, notes) for one machine-readable verification report.

    A report is a JSON object with the reported text (``text``, ``claim`` or ``message``)
    and the ``exit_code`` the run actually returned. Missing, null, bool or non-integer
    exit codes are errors even when the text makes no claim: a verification report that
    cannot say what the exit code was is not evidence of anything.
    """
    if not isinstance(report, Mapping):
        return [f"claim_gate: a verification report must be a JSON object, not {type(report).__name__}"], []
    notes: list[str] = []
    errors: list[str] = []
    text = next((report[k] for k in _REPORT_TEXT_KEYS if isinstance(report.get(k), str)), "")
    raw = report.get("exit_code")
    if raw is None:
        errors.append(
            "claim_gate: the report records no exit code; nothing it says about the result "
            "can be checked (fail closed)"
        )
        exit_code: int | None = None
    elif isinstance(raw, bool) or not isinstance(raw, int):
        errors.append(f"claim_gate: exit_code {raw!r} is not an integer")
        exit_code = None
    else:
        exit_code = raw
        errors.extend(check(text, raw))
    claims = success_claims(text)
    if not claims:
        notes.append("claim_gate: report makes no success claim")
    elif not errors:
        notes.append(f"claim_gate: pass claim backed by exit code {exit_code}: {claims[0]!r}")
    return errors, notes


def check_log(root: str | Path, commit_sha: str | None, text: object) -> tuple[list[str], list[str]]:
    """(errors, notes) for ``text`` checked against the exit code recorded for ``commit_sha``.

    The exit code is read from the hash-chained log written by ``vad.verify.record``, not
    from ``text``. A commit with no verify record has no recorded exit code, so a claim
    about it is unbacked. ``commit_sha`` of ``None`` (no commit yet) is the same case.
    """
    from vad.verify import record  # local: keeps the module importable without a repo

    if not commit_sha:
        return check(text, None), ["claim_gate: no commit to read a verify record for"]
    try:
        latest = record.latest_verify_for(root, commit_sha)
    except record.LogError as exc:
        return [f"claim_gate: could not read the verify log ({exc}); no claim about it can be backed"], []
    if latest is None:
        return check(text, None), [f"claim_gate: no verify record for {commit_sha[:12]}"]
    exit_code = latest.get("exit_code")
    notes = [f"claim_gate: recorded exit_code {exit_code!r} for {commit_sha[:12]}"]
    return check(text, exit_code), notes


# --- entry point ------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="vad-claim-gate",
        description="Fail a verification report that claims a pass its exit code does not back.",
    )
    parser.add_argument("--report", help="JSON report file (default: read one from stdin)")
    args = parser.parse_args(argv)
    try:
        raw = Path(args.report).read_text(encoding="utf-8") if args.report else sys.stdin.read()
        report = json.loads(raw)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        print(f"claim_gate: unreadable report: {exc!r}", file=sys.stderr)
        return 2
    errors, notes = check_report(report)
    for note in notes:
        print(note)
    for error in errors:
        print(f"ERROR {error}", file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
