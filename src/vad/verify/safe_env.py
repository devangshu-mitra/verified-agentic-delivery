"""verify.identity: run tests with a scrubbed environment, built from an allowlist only.

Verification needs no credentials. The test-execution subprocess never inherits the
parent process's full environment (which may hold *_TOKEN, *_KEY, cloud credentials,
etc.); it only sees the small set of names checked into env_allowlist.txt. A missing,
unreadable, undecodable, or credential-shaped allowlist fails closed rather than
falling back to "pass everything through".

The allowlist is the real control (see the comment at the top of env_allowlist.txt);
it is meant to be short and human-reviewed. CREDENTIAL_PATTERN below is only a
backstop that catches an obviously secret-shaped name slipping into the allowlist --
it does not make an entry safe by itself, and it must never be treated as a substitute
for keeping the list minimal.

Filesystem isolation caveat: this module only scrubs the *environment* passed to the
subprocess and points HOME/TMPDIR at a fresh, empty temp directory for the run. It does
not sandbox the filesystem. A file-borne secret outside that fresh HOME -- a repo
`.env`, credentials elsewhere on disk readable by the test user, etc. -- is still
readable by test code; only a real sandbox (namespaces/containers/chroot) can close
that, and the harness owner has declined to add one. Treat this as environment-variable
isolation only.
"""

from __future__ import annotations

import re
import subprocess
import sys
import tempfile
from collections.abc import Mapping
from pathlib import Path

DEFAULT_ALLOWLIST_PATH = Path(__file__).with_name("env_allowlist.txt")

# Names that look like they could hold a secret. Substring match, case-insensitive.
# Backstop only -- see the module docstring and the comment atop env_allowlist.txt.
CREDENTIAL_PATTERN = re.compile(
    r"(TOKEN|KEY|SECRET|PASSWORD|CREDENTIAL|AUTH|SESSION|COOKIE|DSN|URL|INDEX_URL|"
    r"AWS_|GH_|GITHUB_|ANTHROPIC_|OPENAI_|XAI_|NVIDIA_)",
    re.IGNORECASE,
)

# pytest env vars that can load arbitrary code outside the entry-point allow-list
# (verify.supply_chain's pytest11 check). Always stripped/forced in the env we build
# for a test run, whether or not they happen to be allowlisted or set in the parent.
_PYTEST_ENV_STRIP = ("PYTEST_PLUGINS", "PYTEST_ADDOPTS")
_PYTEST_DISABLE_AUTOLOAD_VAR = "PYTEST_DISABLE_PLUGIN_AUTOLOAD"


def load_allowlist(path: Path = DEFAULT_ALLOWLIST_PATH) -> list[str]:
    """Return the allowlisted variable names in `path`.

    Raises OSError if the file is missing or unreadable, or UnicodeDecodeError if it
    is not valid UTF-8. Blank lines and lines starting with '#' are ignored.
    """
    lines = path.read_text(encoding="utf-8").splitlines()
    return [line.strip() for line in lines if line.strip() and not line.strip().startswith("#")]


def check(path: Path = DEFAULT_ALLOWLIST_PATH) -> tuple[list[str], list[str]]:
    """`vad check identity`: validate the allowlist file itself.

    Error if the allowlist contains a credential-shaped name, or if it is missing,
    unreadable, or undecodable (fails closed: no trustworthy allowlist means no
    trusted list of safe names).
    """
    errors: list[str] = []
    notes: list[str] = []
    try:
        names = load_allowlist(path)
    except (OSError, UnicodeDecodeError) as exc:
        errors.append(
            f"identity: env allowlist {path} missing, unreadable, or undecodable ({exc}); "
            "denying all but PATH"
        )
        return errors, notes
    flagged = [n for n in names if CREDENTIAL_PATTERN.search(n)]
    for name in flagged:
        errors.append(f"identity: env allowlist entry {name!r} looks credential-shaped")
    notes.append(f"identity: env allowlist has {len(names)} entries, {len(flagged)} flagged")
    return errors, notes


def build_env(base_env: Mapping[str, str], allowlist_path: Path = DEFAULT_ALLOWLIST_PATH) -> dict[str, str]:
    """Build the environment for the test-execution subprocess.

    Only names present in both `base_env` and the allowlist are kept. A missing,
    unreadable, or undecodable allowlist falls back to an empty environment except
    PATH (if present in `base_env`), never to inheriting the full parent environment.
    """
    try:
        names = load_allowlist(allowlist_path)
    except (OSError, UnicodeDecodeError):
        return {"PATH": base_env["PATH"]} if "PATH" in base_env else {}
    return {name: base_env[name] for name in names if name in base_env}


def harden_for_test_run(env: Mapping[str, str], home_dir: str) -> dict[str, str]:
    """Finalize an already-allowlisted env for an actual test-execution run.

    Points HOME and TMPDIR at `home_dir` (expected to be a fresh, empty temp
    directory owned by the caller) rather than whatever the allowlist happened to
    pass through, so a real ~/.netrc, ~/.pypirc, shell rc file, etc. on the host is
    not visible to the test process. Also strips PYTEST_PLUGINS/PYTEST_ADDOPTS and
    forces PYTEST_DISABLE_PLUGIN_AUTOLOAD=1, so pytest cannot be told -- via env --
    to load a plugin outside verify.supply_chain's entry-point allow-list.
    """
    hardened = dict(env)
    for name in _PYTEST_ENV_STRIP:
        hardened.pop(name, None)
    hardened[_PYTEST_DISABLE_AUTOLOAD_VAR] = "1"
    hardened["HOME"] = home_dir
    hardened["TMPDIR"] = home_dir
    return hardened


def run(cmd: list[str], base_env: Mapping[str, str], allowlist_path: Path = DEFAULT_ALLOWLIST_PATH) -> int:
    """Run `cmd` with the filtered, hardened environment and return its exit code."""
    env = build_env(base_env, allowlist_path)
    with tempfile.TemporaryDirectory(prefix="vad-safe-env-home-") as home_dir:
        env = harden_for_test_run(env, home_dir)
        result = subprocess.run(cmd, env=env, check=False)
        return result.returncode


def main(argv: list[str] | None = None) -> int:
    import os

    argv = sys.argv[1:] if argv is None else argv
    if "--" in argv:
        argv = argv[argv.index("--") + 1 :]
    if not argv:
        print("usage: python -m vad.verify.safe_env -- <cmd...>", file=sys.stderr)
        return 2
    return run(argv, os.environ)


if __name__ == "__main__":
    sys.exit(main())
