"""Owner approval gate for harness changes. Run by CI, with this code taken from the base ref.

    python -m vad.verify.approval --base origin/main

The human anchor is the owner's SSH-signed commit (made with a hardware/Touch ID key
the agents never hold, via scripts/vad-approve). For the change base...HEAD:

1. If any harness path changed (vad.verify.harness_lock.is_harness_path):
   - the working tree must be clean and the harness lock and oracle sign-off must pass
     at HEAD;
   - the last commit in merge-base..HEAD that touched harness-lock.json (and
     verify-signoff.json, if it changed) must carry a good SSH signature from a key in
     .github/allowed_signers READ FROM THE BASE REF, never from HEAD;
   - that commit must descend from the merge-base (no replay of an old approval), and
     no harness path may differ between it and HEAD (nothing sneaks in after approval).
2. docs/decisions/*.md are append-only: modifying, renaming or deleting an existing one
   fails, signed or not.
3. With --test-lock (what CI runs), the test lock is checked too: the head tree must match
   its manifest, and the manifest must not drop or change a locked entry of the base ref
   unless step 1 verified the owner's signature over this change (decision 0013).

An empty or comment-only allowed_signers on the base ref means nothing can be approved:
every harness change fails closed.

Every git subprocess runs with GIT_* variables stripped, global and system git config
ignored, and the signature program pinned to ssh-keygen.

Exit codes: 0 ok, 1 not approved, 2 internal error.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from vad.verify import harness_lock, signoff, test_lock

ALLOWED_SIGNERS_PATH = ".github/allowed_signers"
APPROVAL_FILES = (harness_lock.LOCK_PATH, signoff.SIGNOFF_PATH)
DECISIONS_PREFIX = "docs/decisions/"


class ApprovalError(Exception):
    """Internal problem (git failure, bad ref): exit 2, never a pass."""


def git_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0")
    return env


def _git(root: Path, *args: str, ok_codes: tuple[int, ...] = (0,)) -> subprocess.CompletedProcess:
    cmd = ["git", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=" + os.devnull, *args]
    proc = subprocess.run(cmd, cwd=root, env=git_env(), capture_output=True, text=True, check=False)
    if proc.returncode not in ok_codes:
        raise ApprovalError(f"git {' '.join(args)} failed ({proc.returncode}): {proc.stderr.strip()}")
    return proc


def _z(out: str) -> list[str]:
    return [p for p in out.split("\0") if p]


def merge_base(root: Path, base: str) -> str:
    return _git(root, "merge-base", base, "HEAD").stdout.strip()


def changed_paths(root: Path, a: str, b: str = "HEAD") -> list[str]:
    return _z(_git(root, "diff", "--no-renames", "--name-only", "-z", a, b).stdout)


def decisions_append_only(base_ref: str, root: Path = Path(".")) -> list[str]:
    """Errors for any existing docs/decisions/**.md modified, renamed or deleted in merge-base..HEAD."""
    mb = merge_base(root, base_ref)
    fields = _z(_git(root, "diff", "--no-renames", "--name-status", "-z", mb, "HEAD").stdout)
    errors = []
    for status, path in zip(fields[0::2], fields[1::2], strict=True):
        folded = path.casefold()
        if folded.startswith(DECISIONS_PREFIX) and folded.endswith(".md") and status != "A":
            errors.append(
                f"decisions: {path} was {'deleted or renamed' if status == 'D' else 'modified'}; "
                "decisions are append-only (add a new file instead)"
            )
    return errors


def allowed_signers(root: Path, base: str) -> str:
    """The allowed_signers entries on the base ref (comments and blanks dropped)."""
    proc = _git(root, "show", f"{base}:{ALLOWED_SIGNERS_PATH}", ok_codes=(0, 128))
    if proc.returncode != 0:
        return ""
    lines = [ln.strip() for ln in proc.stdout.splitlines()]
    return "".join(ln + "\n" for ln in lines if ln and not ln.startswith("#"))


def verify_signature(root: Path, commit: str, signers: str) -> tuple[bool, str]:
    """(good, detail) for an SSH signature on `commit` by a principal in `signers`."""
    keygen = shutil.which("ssh-keygen")
    if not keygen:
        raise ApprovalError("ssh-keygen not found; cannot verify signatures")
    with tempfile.TemporaryDirectory() as tmp:
        signers_file = Path(tmp) / "allowed_signers"
        signers_file.write_text(signers, encoding="utf-8")
        proc = _git(
            root,
            "-c", "gpg.format=ssh",
            "-c", f"gpg.ssh.program={keygen}",
            "-c", f"gpg.ssh.allowedSignersFile={signers_file}",
            "-c", "gpg.minTrustLevel=fully",
            "verify-commit", "--raw", commit,
            ok_codes=(0, 1),
        )  # fmt: skip
    detail = (proc.stdout + proc.stderr).strip()
    good = proc.returncode == 0 and 'Good "git" signature for ' in detail
    return good, detail


def _last_touch(root: Path, mb: str, path: str) -> str:
    return _git(root, "log", "-1", "--format=%H", f"{mb}..HEAD", "--", path).stdout.strip()


def approve(root: Path, base: str) -> tuple[list[str], list[str]]:
    """(errors, notes) for base...HEAD. Raises ApprovalError on internal failures."""
    errors, notes, _signed = _approve(root, base)
    return errors, notes


def approve_with_test_lock(root: Path, base: str) -> tuple[list[str], list[str]]:
    """approve() plus the test lock, whose base comparison is owner-approved only when
    approve() found a harness change, verified the owner's signature over it, and
    reported no error at all."""
    errors, notes, signed = _approve(root, base)
    lock_errors, lock_notes = test_lock.check_test_lock(root)
    base_errors, base_notes = test_lock.check_against_base(root, base, owner_approved=signed and not errors)
    return errors + lock_errors + base_errors, notes + lock_notes + base_notes


def _approve(root: Path, base: str) -> tuple[list[str], list[str], bool]:
    """(errors, notes, signed): signed is True only if the owner's signature was verified."""
    mb = merge_base(root, base)
    head = _git(root, "rev-parse", "HEAD").stdout.strip()
    notes = [f"approval: base {base} merge-base {mb[:12]} head {head[:12]}"]
    errors = decisions_append_only(base, root)

    harness_changed = sorted(p for p in changed_paths(root, mb) if harness_lock.is_harness_path(p))
    if not harness_changed:
        notes.append("approval: no harness paths changed; owner signature not required")
        return errors, notes, False
    notes.append(f"approval: {len(harness_changed)} harness path(s) changed: {harness_changed}")

    dirty = _z(_git(root, "status", "--porcelain", "-z", "--untracked-files=no").stdout)
    if dirty:
        errors.append(f"approval: working tree differs from HEAD ({len(dirty)} tracked change(s))")
    errors.extend(harness_lock.check(root))
    errors.extend(signoff.check(root))

    signers = allowed_signers(root, base)
    if not signers:
        errors.append(
            f"approval: {ALLOWED_SIGNERS_PATH} on {base} has no signer keys, so NOTHING CAN BE APPROVED; "
            "every harness change fails closed until the owner merges their public key there "
            "(see scripts/vad-approve --help)"
        )
        return errors, notes, False

    signed = True
    approvals: dict[str, str] = {}
    for path in APPROVAL_FILES:
        commit = _last_touch(root, mb, path)
        if commit:
            approvals[path] = commit
    if harness_lock.LOCK_PATH not in approvals:
        errors.append(
            f"approval: harness changed but {harness_lock.LOCK_PATH} was not re-approved in this change; "
            "the owner must run scripts/vad-approve"
        )
        signed = False
    for path, commit in sorted(approvals.items()):
        good, detail = verify_signature(root, commit, signers)
        if not good:
            errors.append(
                f"approval: last commit touching {path} ({commit[:12]}) lacks a good SSH signature from "
                f"an allowed signer on {base}: {detail or 'no signature'}"
            )
            signed = False
            continue
        notes.append(f"approval: {path} approved in {commit[:12]}: {detail.splitlines()[0]}")
        if _git(root, "merge-base", "--is-ancestor", mb, commit, ok_codes=(0, 1)).returncode != 0:
            errors.append(
                f"approval: approval commit {commit[:12]} does not descend from the merge-base {mb[:12]}"
            )
        after = sorted(p for p in changed_paths(root, commit) if harness_lock.is_harness_path(p))
        if after:
            errors.append(f"approval: harness paths changed after approval commit {commit[:12]}: {after}")
    return errors, notes, signed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="vad-approval", description="Owner-approval gate for harness changes."
    )
    parser.add_argument("--base", required=True, help="base ref, e.g. origin/main")
    parser.add_argument("--root", default=".")
    parser.add_argument(
        "--test-lock", action="store_true", help="also check the test lock (owner-approved only if signed)"
    )
    args = parser.parse_args(argv)
    check = approve_with_test_lock if args.test_lock else approve
    try:
        errors, notes = check(Path(args.root), args.base)
    except Exception as exc:  # internal error: never report pass
        print(f"approval: internal error: {exc}", file=sys.stderr)
        return 2
    for note in notes:
        print(note)
    for error in errors:
        print(f"ERROR {error}", file=sys.stderr)
    print("approval: PASS" if not errors else "approval: FAIL")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
