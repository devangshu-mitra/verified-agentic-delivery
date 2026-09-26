#!/usr/bin/env python3
"""Pin every `uses: owner/repo@ref` in .github/workflows to a full commit SHA.

`@latest` resolves to the newest release (or newest tag). Needs an authenticated `gh`.
Re-run any time; already-pinned refs are left alone. Dependabot keeps pins current afterwards.
"""

import json
import re
import subprocess
import sys
from pathlib import Path

USES = re.compile(r"(uses:\s*)([\w.-]+/[\w.-]+)((?:/[\w./-]+)?)@([\w.-]+)(\s*#.*)?$")
SHA = re.compile(r"^[0-9a-f]{40}$")


def gh(path: str):
    out = subprocess.run(["gh", "api", path], capture_output=True, text=True)
    return json.loads(out.stdout) if out.returncode == 0 and out.stdout.strip() else None


def resolve(repo: str, ref: str) -> tuple[str, str]:
    if ref == "latest":
        release = gh(f"repos/{repo}/releases/latest")
        tags = None if release else gh(f"repos/{repo}/tags")
        ref = release["tag_name"] if release else (tags[0]["name"] if tags else "")
        if not ref:
            sys.exit(f"cannot resolve latest for {repo}")
    commit = gh(f"repos/{repo}/commits/{ref}")
    if not commit:
        sys.exit(f"cannot resolve {repo}@{ref}")
    return commit["sha"], ref


def main() -> None:
    cache: dict[tuple[str, str], tuple[str, str]] = {}
    for wf in sorted(Path(".github/workflows").glob("*.y*ml")):
        lines, changed = wf.read_text().splitlines(), False
        for i, line in enumerate(lines):
            m = USES.search(line)
            if not m or SHA.match(m.group(4)):
                continue
            key = (m.group(2), m.group(4))
            cache.setdefault(key, resolve(*key))
            sha, tag = cache[key]
            lines[i] = line[: m.start()] + f"{m.group(1)}{m.group(2)}{m.group(3)}@{sha} # {tag}"
            changed = True
            print(f"{wf.name}: {m.group(2)}{m.group(3)} -> {tag} ({sha[:7]})")
        if changed:
            wf.write_text("\n".join(lines) + "\n")


if __name__ == "__main__":
    main()
