"""What the *local* log can say about "done": not proof, corroboration.

**Owner decision (see docs/decisions/): CI running `scripts/verify` on the
exact delivered commit, in a fresh checkout, is the authority for "verify
passed". This module is the advisory, local counterpart** -- fast in-session
feedback when there is no CI result yet, never a replacement for one. It
reads only the hash-chained log written by `src/vad/verify/record.py` (via
the `scripts/record_verify.py` wrapper and the `hooks/record_command.py`
hook), never the agent's own summary of what it did, but that log is written
by the same agent whose work is being checked and can be forged by anyone
with shell access to this repository (see record.py's module docstring).
Treat a pass here as "the local evidence is internally consistent", not as
"verify definitely passed".

`check` takes the delivered commit sha as an explicit argument rather than
reading the ambient HEAD, specifically so that detaching to an older,
already-verified commit cannot make a broken branch tip look done: the
caller (CI, a human, an orchestrating script) must name the commit it
actually cares about.
"""

from __future__ import annotations

from pathlib import Path

from vad.verify import record


def check(root: str | Path, commit_sha: str) -> tuple[list[str], list[str]]:
    """Return (errors, notes) for whether `commit_sha` looks done.

    Error unless: the log's hash chain and every record's schema are valid;
    `commit_sha` names a real commit; there is a "verify" record for it with
    exit_code 0, mode "full", and the canonical verify command; and the
    working tree's *content*, re-checked right now by `record.tree_diff_from_commit`
    (not by trusting the record's stored git_dirty flag), still matches that
    commit's tree. Any of those failing is reported, not just the first.
    """
    errors: list[str] = []
    notes: list[str] = []

    if not isinstance(commit_sha, str) or not commit_sha.strip():
        errors.append("done_check requires an explicit delivered commit sha, not the ambient HEAD")
        return errors, notes

    valid, chain_errors = record.verify_chain(root)
    if not valid:
        errors.append("verify log chain is broken, tampered, or malformed: " + "; ".join(chain_errors))
        return errors, notes

    resolved = record.resolve_commit(root, commit_sha)
    if resolved is None:
        errors.append(f"{commit_sha!r} does not name a commit this repository knows about")
        return errors, notes

    latest = record.latest_verify_for(root, resolved)
    if latest is None:
        errors.append(f"no verify record found for commit {resolved}")
        return errors, notes

    if latest.get("exit_code") != 0:
        errors.append(f"latest verify record for {resolved} has exit_code {latest.get('exit_code')!r}, not 0")
    if latest.get("mode") != "full":
        errors.append(
            f"latest verify record for {resolved} was recorded in mode {latest.get('mode')!r}, not 'full'"
        )
    if latest.get("command") != record.CANONICAL_VERIFY_COMMAND:
        errors.append(
            f"latest verify record for {resolved} has command {latest.get('command')!r}, "
            f"not {record.CANONICAL_VERIFY_COMMAND!r}"
        )
    if latest.get("git_dirty") is not False:
        errors.append(f"latest verify record for {resolved} was recorded with a dirty working tree")

    try:
        tree_diffs = record.tree_diff_from_commit(root, resolved)
    except record.LogError as exc:
        errors.append(f"could not re-check the working tree against {resolved}: {exc}")
    else:
        for diff in tree_diffs:
            errors.append(f"working tree no longer matches {resolved} at claim time: {diff}")

    if not errors:
        notes.append(f"verify record for {resolved} is chain-valid, exit_code 0, full, tree clean")

    return errors, notes
