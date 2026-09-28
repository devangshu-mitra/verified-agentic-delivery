#!/usr/bin/env python3
"""Run `scripts/verify` (full mode only) and record exactly what happened.

This is the only thing that may write a kind="verify" record, and it never
accepts an exit code, captured output, a command string, or `--fast` from its
caller -- there is no argument that lets a caller assert a result it did not
produce. It resolves `scripts/verify` and `bash` to absolute paths itself,
runs `scripts/verify` in a scrubbed environment (see
`vad.verify.record.scrub_verify_env`), and records the real exit code and the
real stdout/stderr hashes.

**This local record is advisory, for fast in-session feedback. CI running
`scripts/verify` on the exact delivered commit, in a fresh checkout, is the
authoritative evidence of "verify passed"** (see docs/decisions/). This
script closes the sloppy local forgeries (a bare `--exit-code 0`, a captured
log from a different run, a `--fast` run recorded as if it were full) -- it
does not, and cannot, make a locally-run recording adversary-proof against
the same agent whose work it is grading; see `vad.verify.record`'s module
docstring.

Not yet wired into `scripts/verify` itself or CI (the build constraints for
this change leave those files untouched); an integration change should call
this instead of trusting the agent's own report of running `scripts/verify`.

Usage:
    scripts/record_verify.py [--root PATH]

No other flags are accepted. `--fast`, `--exit-code`, `--stdout-file`,
`--stderr-file`, and `--command` are all refused (as unrecognized arguments)
on purpose: a `--fast` run has no tests and must never be recorded as if the
full `scripts/verify` had passed, and none of the others may ever again be a
way to claim a result without producing it.

Refuses to run at all when `VAD_NO_VENV` is set: a recorded verify run must
use the project's own bootstrapped `.venv`, never whatever `python`/`pytest`
happen to be first on `PATH` outside it.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from vad.verify import record  # noqa: E402


def _resolve_tool(name: str) -> str:
    """The absolute path of `name`, resolved from the *caller's* PATH before
    the environment is scrubbed -- never trust a relative name handed to a
    subprocess after that."""
    found = shutil.which(name)
    if found is None:
        raise SystemExit(f"record_verify: required tool {name!r} was not found on PATH")
    return str(Path(found).resolve())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    parser.add_argument("--root", default=".", help="repo root (where scripts/verify and .vad/ live)")
    args = parser.parse_args(argv)

    if os.environ.get("VAD_NO_VENV"):
        print(
            "record_verify: refusing to run with VAD_NO_VENV set; a recorded verify "
            "must use the project's own bootstrapped .venv",
            file=sys.stderr,
        )
        return 2

    root = Path(args.root).resolve()
    verify_script = (root / "scripts" / "verify").resolve()
    if not verify_script.is_file():
        print(f"record_verify: {verify_script} not found", file=sys.stderr)
        return 2

    bash = _resolve_tool("bash")
    env = record.scrub_verify_env(os.environ)

    proc = subprocess.run(
        [bash, str(verify_script)],
        cwd=str(root),
        env=env,
        capture_output=True,
        text=True,
    )
    sys.stdout.write(proc.stdout)
    sys.stderr.write(proc.stderr)

    rec = record.append_record(
        root,
        kind="verify",
        command=record.CANONICAL_VERIFY_COMMAND,
        exit_code=proc.returncode,
        stdout_sha256=record.hash_text(proc.stdout),
        stderr_sha256=record.hash_text(proc.stderr),
        mode="full",
    )
    print(
        f"record_verify: commit={rec['git_commit_sha']} exit_code={rec['exit_code']} "
        f"dirty={rec['git_dirty']} this_hash={rec['this_hash'][:12]}"
    )
    return proc.returncode


if __name__ == "__main__":
    sys.exit(main())
