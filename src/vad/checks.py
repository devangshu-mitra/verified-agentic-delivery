"""Self-verification for the repo's own structure. Stdlib only.

- matrix:     every lifecycle x component cell exists once, with a valid status; once
              enforcement is on, every cell also needs an owner and a working component.
- ledger:     every evidence claim is graded and stratified; parameter claims expire.
- saturation: every discovered build type, overlay, etc. slots into a known family or
              dimension. An unslotted entry is the signal to extend the frame.
- verify-row guards (src/vad/verify/): harness_lock (harness hash-lock, local overrides,
              context rules), signoff (oracle sign-off), test_lock (locked tests),
              supply_chain (dependencies, pytest plugins, conftest), safe_env (env allowlist),
              oracle_signal (build.data, advisory only -- notes, never errors; see
              check_oracle_signal and docs/decisions/0012-build-row.md).
- guard_wired: every guard module in src/vad/verify/ is run by CHECKS, an executed command in
              scripts/verify or a CI workflow, or a hook that .claude/settings.json really
              registers (parsed: disableAllHooks, events, matchers, commands).
"""

import ast
import datetime as dt
import json
import re
import shlex
import sys
from pathlib import Path

from vad.verify import harness_lock, oracle_signal, safe_env, signoff, supply_chain, test_lock

STATUSES = {"pending", "proven", "contested", "neutralized", "scheduled", "not_applicable"}
OWNERS = {"component", "design", "research", "attack", "experiment"}
GRADES = {"CE", "BM", "OBS", "PR", "OP"}
# A cell is proven only if at least one claim measured the mechanism (decision 0007).
PROVEN_GRADES = {"CE", "BM", "OBS"}
STRATA = {"INV", "MECH", "PARAM"}
VERIFICATION = {"verified", "partial", "corrected", "unverified"}
SLOTS = {
    "build_type": "oracle_families",
    "overlay": "overlay_dimensions",
    "attack_technique": "attack_families",
}


def _load(root: Path, rel: str):
    return json.loads((root / rel).read_text(encoding="utf-8"))


def _grades(root: Path) -> dict[str, str]:
    return {c.get("id"): c.get("grade") for c in _load(root, "ledger/claims.json")["claims"]}


def _unproven(cell: dict, status_key: str, grades: dict[str, str]) -> bool:
    if cell.get(status_key) != "proven":
        return False
    return not any(grades.get(e) in PROVEN_GRADES for e in cell.get("evidence", []))


def check_matrix(root: Path) -> tuple[list[str], list[str]]:
    errors, notes = [], []
    axes = _load(root, "matrix/axes.json")
    data = _load(root, "matrix/cells.json")
    grades = _grades(root)
    lifecycle = [a["id"] for a in axes["lifecycle"]]
    components = [a["id"] for a in axes["components"]]
    expected = {f"{lc}.{c}" for lc in lifecycle for c in components}
    cells = data["cells"]
    ids = [c.get("id") for c in cells]
    if len(ids) != len(set(ids)):
        errors.append("matrix: duplicate cell ids")
    missing, extra = expected - set(ids), set(ids) - expected
    if missing:
        errors.append(f"matrix: {len(missing)} cells missing, e.g. {sorted(missing)[:3]}")
    if extra:
        errors.append(f"matrix: {len(extra)} unknown cells, e.g. {sorted(extra)[:3]}")
    enforce = data.get("enforce_complete", False)
    incomplete = 0
    for c in cells:
        if c.get("status") not in STATUSES:
            errors.append(f"matrix: {c.get('id')} has invalid status {c.get('status')!r}")
        if c.get("owner") is not None and c.get("owner") not in OWNERS:
            errors.append(f"matrix: {c.get('id')} has invalid owner {c.get('owner')!r}")
        if _unproven(c, "status", grades):
            errors.append(f"matrix: {c.get('id')} is proven without CE, BM, or OBS evidence")
        done = c.get("status") != "pending" and c.get("owner") and c.get("component")
        if not done:
            incomplete += 1
            if enforce:
                errors.append(f"matrix: {c['id']} lacks status, owner, or component")
        elif c["status"] != "not_applicable" and not (root / c["component"]).exists():
            errors.append(f"matrix: {c['id']} points to missing component {c['component']}")
    total = len(expected)
    state = "on" if enforce else "off"
    notes.append(f"matrix: {total - incomplete}/{total} cells complete (enforcement {state})")
    return errors, notes


def check_ledger(root: Path, today: dt.date | None = None) -> tuple[list[str], list[str]]:
    errors, notes = [], []
    today = today or dt.date.today()
    claims = _load(root, "ledger/claims.json")["claims"]
    ids = [c.get("id") for c in claims]
    if len(ids) != len(set(ids)):
        errors.append("ledger: duplicate claim ids")
    expiring = 0
    for c in claims:
        cid = c.get("id", "?")
        for field in ("claim", "source", "source_date"):
            if not c.get(field):
                errors.append(f"ledger: {cid} missing {field}")
        if c.get("grade") not in GRADES:
            errors.append(f"ledger: {cid} invalid grade {c.get('grade')!r}")
        if c.get("stratum") not in STRATA:
            errors.append(f"ledger: {cid} invalid stratum {c.get('stratum')!r}")
        if c.get("verification") not in VERIFICATION:
            errors.append(f"ledger: {cid} invalid verification {c.get('verification')!r}")
        if c.get("stratum") == "PARAM":
            if not c.get("expires"):
                errors.append(f"ledger: {cid} is a parameter claim without an expiry date")
                continue
            exp = dt.date.fromisoformat(c["expires"])
            if exp < today:
                errors.append(f"ledger: {cid} expired on {exp}; re-verify or retire it")
            elif (exp - today).days <= 30:
                expiring += 1
    notes.append(f"ledger: {len(claims)} claims, {expiring} expiring within 30 days")
    return errors, notes


def check_saturation(root: Path) -> tuple[list[str], list[str]]:
    errors, notes = [], []
    axes = _load(root, "matrix/axes.json")
    entries = _load(root, "saturation/log.json")["entries"]
    known = {key: {a["id"] for a in axes[key]} for key in set(SLOTS.values())}
    unslotted = 0
    for e in entries:
        kind, maps = e.get("kind"), e.get("maps_to")
        if kind not in SLOTS:
            errors.append(f"saturation: {e.get('id')} has unknown kind {kind!r}")
            continue
        if not maps:
            unslotted += 1
            errors.append(f"saturation: {e.get('id')} fits no {SLOTS[kind]} entry: extend the frame")
            continue
        bad = [m for m in maps if m not in known[SLOTS[kind]]]
        if bad:
            errors.append(f"saturation: {e.get('id')} maps to unknown {bad}")
    notes.append(f"saturation: {len(entries)} entries, {unslotted} unslotted")
    return errors, notes


def check_proposals(root: Path) -> tuple[list[str], list[str]]:
    errors, notes = [], []
    grades = _grades(root)
    for path in sorted((root / "matrix/proposals").glob("*.json")):
        cells = json.loads(path.read_text(encoding="utf-8"))["cells"]
        for c in cells:
            if _unproven(c, "proposed_status", grades):
                errors.append(f"proposals: {path.name} {c.get('id')} proven without CE, BM, or OBS evidence")
            bad = [e for e in c.get("evidence", []) if e not in grades]
            if bad:
                errors.append(f"proposals: {path.name} {c.get('id')} cites unknown claims {bad}")
        notes.append(f"proposals: {path.name} has {len(cells)} cells")
    return errors, notes


def check_harness_lock(root: Path) -> tuple[list[str], list[str]]:
    return harness_lock.check_report(root)


def check_signoff(root: Path) -> tuple[list[str], list[str]]:
    return signoff.check_report(root)


def check_test_lock(root: Path) -> tuple[list[str], list[str]]:
    return test_lock.check_test_lock(root)


def check_supply_chain(root: Path) -> tuple[list[str], list[str]]:
    return supply_chain.check_supply_chain(root)


def check_safe_env(root: Path) -> tuple[list[str], list[str]]:
    del root  # the allowlist ships with the guard code (src/vad/verify/env_allowlist.txt)
    return safe_env.check()


def check_oracle_signal(root: Path) -> tuple[list[str], list[str]]:
    """Advisory only (build.data, decision 0012): run oracle_signal's AST heuristic over the
    test files changed relative to HEAD and surface any findings as notes.

    This never returns errors, by design, regardless of what it finds or whether it can
    run at all. oracle_signal's precision/recall (1.00/1.00 in tests/test_oracle_signal.py)
    is measured on 17 small, hand-authored synthetic fixtures, not real PR history -- weak
    evidence for a heuristic AST lint, not grounds to fail a build on. Wiring it in here
    (imported by CHECKS, in the module graph `_guard_imports` walks) is what lets
    guard_wired count it "wired": the guard is reachable and actually executed, just never
    load-bearing. Re-evaluate promoting findings to errors once real-PR measurement
    (decision 0012, build.data / Q3) exists.
    """
    try:
        files = oracle_signal._changed_test_files("HEAD", root)
        findings: list[oracle_signal.Finding] = []
        for f in files:
            findings.extend(oracle_signal.analyze_file(f))
    except Exception as exc:  # advisory: even an internal error is a note, never an error
        return [], [f"oracle_signal: internal error, skipped (advisory): {exc!r}"]
    notes = [f"oracle_signal: {len(files)} test file(s) checked, {len(findings)} finding(s) (advisory)"]
    notes.extend(f"oracle_signal: {finding.render()} (advisory)" for finding in findings)
    return [], notes


GUARD_DIR = "src/vad/verify"
HOOK_DIR = "hooks"
SETTINGS = ".claude/settings.json"
LOCAL_SETTINGS = ".claude/settings.local.json"
# Shell files whose executed `python ... -m vad.verify.<x>` lines wire a guard, and whose
# executed hooks/<x>.py or scripts/<x>.py pulls that script's imports into the scan.
_WIRING_SHELL = ("scripts/verify",)
_WIRING_GLOBS = (".github/workflows/*.yml", ".github/workflows/*.yaml")
_SCRIPT_REF = re.compile(r"^(?:hooks|scripts)/[\w.-]+\.py$")
_PY_EXE = re.compile(r"^(?:.*[/\\])?python(?:[\d.]*)?(?:\.exe)?$")
_ENV_ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_SHELL_SEPARATORS = frozenset({";", "&&", "||", "|", "&", "(", ")", ";;"})
_SHELL_PREFIX_WORDS = frozenset(
    {"-", "run:", "then", "do", "else", "if", "elif", "while", "until", "!", "time"}
)
_PY_FLAGS_WITH_ARG = frozenset({"-W", "-X"})

# Hook scripts that must run on these events, with a matcher that reaches this tool name
# (None: the event takes no matcher). A hook file that exists in hooks/ is checked against
# its entry; any other hook file only has to be registered somewhere.
REQUIRED_HOOK_EVENTS: dict[str, tuple[tuple[str, str | None], ...]] = {
    "session_start.py": (("SessionStart", None),),
    "lock_tests.py": (("PreToolUse", "*"),),
    "record_command.py": (("PostToolUse", "Bash"), ("PostToolUseFailure", "Bash")),
    "stop_gate.py": (("Stop", None),),
    "notify.py": (("Notification", None),),
}
# A registered hook command must be exactly this shape: python3 -I <hooks/x.py>, optionally
# wrapped in sh -c '... || exit 2'. Anything else (echo, `:`, `true`, a comment, a different
# file) does not invoke the hook.
_HOOK_PATH = (
    r"""(?:"(?:\$CLAUDE_PROJECT_DIR/|\$\{CLAUDE_PROJECT_DIR\}/)?(hooks/[\w.-]+\.py)"|(hooks/[\w.-]+\.py))"""
)
_HOOK_COMMAND = re.compile(
    rf"^(?:sh -c 'python3? -I {_HOOK_PATH}(?: \|\| exit 2)?'|python3? -I {_HOOK_PATH})$"
)


def _code_lines(text: str) -> list[str]:
    """Non-comment lines, so a guard named only in a comment does not count as wired."""
    return [ln for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]


def _shell_commands(line: str) -> list[list[str]]:
    """Split one shell line into simple commands (token lists), dropping leading YAML/shell
    keywords and VAR=value assignments. Unparseable lines yield nothing (not wired)."""
    try:
        lex = shlex.shlex(line, posix=True, punctuation_chars=";&|()")
        lex.whitespace_split = True
        tokens = list(lex)
    except ValueError:
        return []
    commands: list[list[str]] = [[]]
    for tok in tokens:
        if tok in _SHELL_SEPARATORS:
            commands.append([])
        else:
            commands[-1].append(tok)
    out = []
    for cmd in commands:
        while cmd and (cmd[0] in _SHELL_PREFIX_WORDS or _ENV_ASSIGN.match(cmd[0])):
            cmd = cmd[1:]
        if cmd:
            out.append(cmd)
    return out


def _executed_python_module(cmd: list[str]) -> str | None:
    """The module a `python [flags] -m <module>` command runs, or None if it is not one."""
    if not cmd or not _PY_EXE.match(cmd[0]):
        return None
    i = 1
    while i < len(cmd):
        tok = cmd[i]
        if tok == "-m":
            return cmd[i + 1] if i + 1 < len(cmd) else None
        if tok in _PY_FLAGS_WITH_ARG:
            i += 2
            continue
        if tok.startswith("-") and tok != "-" and not tok.startswith("-c"):
            i += 1
            continue
        return None  # a script path, -c code, or stdin: not a module run
    return None


def executed_references(text: str) -> tuple[set[str], set[str]]:
    """(guards run as `python ... -m vad.verify.<x>`, hooks/scripts run as `python <file>` or
    directly) on the non-comment lines of a shell script or workflow."""
    guards: set[str] = set()
    scripts: set[str] = set()
    for line in _code_lines(text):
        for cmd in _shell_commands(line):
            module = _executed_python_module(cmd)
            if module and module.startswith("vad.verify.") and module.count(".") == 2:
                guards.add(module.split(".")[2])
                continue
            if _PY_EXE.match(cmd[0]):
                rest = [t for t in cmd[1:] if not t.startswith("-")]
                target = rest[0] if rest else ""
            else:
                target = cmd[0]
            target = target.removeprefix("./")
            if _SCRIPT_REF.match(target):
                scripts.add(target)
    return guards, scripts


def _guard_imports(path: Path) -> set[str]:
    """vad.verify module names imported anywhere in a Python file (lazy imports included)."""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except (OSError, UnicodeDecodeError, SyntaxError):
        return set()
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            if node.module == "vad.verify":
                found.update(a.name for a in node.names)
            elif node.module.startswith("vad.verify."):
                found.add(node.module.split(".")[2])
        elif isinstance(node, ast.Import):
            for a in node.names:
                if a.name.startswith("vad.verify."):
                    found.add(a.name.split(".")[2])
    return found


def _matcher_reaches(matcher: object, tool: str) -> bool:
    """Whether a Claude Code hook matcher fires for ``tool`` ("", "*" or absent: every tool)."""
    if matcher is None or matcher in ("", "*"):
        return True
    if not isinstance(matcher, str):
        return False
    try:
        return re.fullmatch(matcher, tool) is not None
    except re.error:
        return False


def settings_hooks(settings: object) -> tuple[list[str], list[tuple[str, object, str]]]:
    """Parse a settings object. Returns (errors, [(event, matcher, hook file)]) for every hook
    command that really invokes a hooks/ file."""
    errors: list[str] = []
    found: list[tuple[str, object, str]] = []
    if not isinstance(settings, dict):
        return [f"guard_wired: {SETTINGS} is not a JSON object"], found
    if settings.get("disableAllHooks") not in (None, False):
        errors.append(f"guard_wired: {SETTINGS} sets disableAllHooks; every hook guard is off")
    hooks = settings.get("hooks")
    if not isinstance(hooks, dict):
        return [*errors, f"guard_wired: {SETTINGS} has no hooks object"], found
    for event, groups in hooks.items():
        if not isinstance(groups, list):
            errors.append(f"guard_wired: {SETTINGS} hooks.{event} is not a list")
            continue
        for group in groups:
            if not isinstance(group, dict) or not isinstance(group.get("hooks"), list):
                errors.append(f"guard_wired: {SETTINGS} hooks.{event} has a malformed entry")
                continue
            for hook in group["hooks"]:
                command = hook.get("command") if isinstance(hook, dict) else None
                if (
                    not isinstance(hook, dict)
                    or hook.get("type") != "command"
                    or not isinstance(command, str)
                ):
                    errors.append(f"guard_wired: {SETTINGS} hooks.{event} has a non-command hook")
                    continue
                m = _HOOK_COMMAND.match(command.strip())
                if m is None:
                    errors.append(
                        f"guard_wired: {SETTINGS} hooks.{event} command {command!r} does not invoke a "
                        f"hooks/ script as `python3 -I <hooks/x.py>`"
                    )
                    continue
                found.append((event, group.get("matcher"), next(g for g in m.groups() if g)))
    return errors, found


def _load_settings(path: Path) -> tuple[object, str | None]:
    try:
        return json.loads(path.read_text(encoding="utf-8")), None
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return None, f"guard_wired: {path.name} is unreadable ({exc})"


def check_guard_wired(root: Path) -> tuple[list[str], list[str]]:
    """A guard that nothing runs protects nothing: every src/vad/verify module must be
    reachable from CHECKS (imports in this file), an executed `python -m vad.verify.<x>` in
    scripts/verify or a CI workflow, or a hook registered in .claude/settings.json, directly
    or through a hook/script/guard that one of those runs. The settings file is parsed: it
    fails on disableAllHooks, on a required hook missing from its event or behind a matcher
    that never fires, and on a hook command that does not actually invoke its file."""
    errors: list[str] = []
    guard_dir = root / GUARD_DIR
    guards = {p.stem for p in guard_dir.glob("*.py") if p.stem != "__init__"}
    if not guards:
        return [f"guard_wired: no guard modules found under {GUARD_DIR}"], []

    texts: list[str] = []
    for rel in _WIRING_SHELL:
        path = root / rel
        if path.is_file():
            texts.append(path.read_text(encoding="utf-8"))
        else:
            errors.append(f"guard_wired: {rel} is missing")
    workflows = [p for g in _WIRING_GLOBS for p in sorted(root.glob(g))]
    if not workflows:
        errors.append("guard_wired: no CI workflow found under .github/workflows/")
    texts.extend(p.read_text(encoding="utf-8") for p in workflows)

    wired: set[str] = set(_guard_imports(root / "src/vad/checks.py"))
    scripts: set[str] = set()
    for text in texts:
        g, sc = executed_references(text)
        wired |= g
        scripts |= sc

    registered: list[tuple[str, object, str]] = []
    settings_path = root / SETTINGS
    if settings_path.is_file():
        settings, err = _load_settings(settings_path)
        if err:
            errors.append(err)
        else:
            errs, registered = settings_hooks(settings)
            errors.extend(errs)
    else:
        errors.append(f"guard_wired: {SETTINGS} is missing")
    local_path = root / LOCAL_SETTINGS
    if local_path.is_file():
        local, err = _load_settings(local_path)
        if err is None and isinstance(local, dict) and local.get("disableAllHooks") not in (None, False):
            errors.append(f"guard_wired: {LOCAL_SETTINGS} sets disableAllHooks; every hook guard is off")

    for rel in sorted({h for _, _, h in registered}):
        if not (root / rel).is_file():
            errors.append(f"guard_wired: {SETTINGS} registers {rel}, which does not exist")
    scripts |= {h for _, _, h in registered}
    for rel in sorted(scripts):
        wired.update(_guard_imports(root / rel))
    # Close over guard-to-guard imports (helpers such as strict_json, record).
    frontier = set(wired)
    while frontier:
        name = frontier.pop()
        new = _guard_imports(guard_dir / f"{name}.py") - wired
        wired |= new
        frontier |= new
    for name in sorted(guards - wired):
        errors.append(
            f"guard_wired: {GUARD_DIR}/{name}.py is not referenced by CHECKS, scripts/verify, "
            f"{SETTINGS} or CI as something that runs; an unwired guard enforces nothing"
        )

    hooks = sorted(p.name for p in (root / HOOK_DIR).glob("*.py"))
    for name in hooks:
        rel = f"{HOOK_DIR}/{name}"
        mine = [(event, matcher) for event, matcher, h in registered if h == rel]
        if not mine:
            errors.append(f"guard_wired: {rel} is not registered in {SETTINGS}")
            continue
        for event, tool in REQUIRED_HOOK_EVENTS.get(name, ()):
            if not any(e == event and (tool is None or _matcher_reaches(m, tool)) for e, m in mine):
                where = f"{event} (matcher reaching {tool!r})" if tool else event
                errors.append(f"guard_wired: {rel} is not registered on {where} in {SETTINGS}")
    notes = [f"guard_wired: {len(guards & wired)}/{len(guards)} guard modules wired, {len(hooks)} hooks"]
    return errors, notes


CHECKS = {
    "matrix": check_matrix,
    "ledger": check_ledger,
    "saturation": check_saturation,
    "proposals": check_proposals,
    "harness_lock": check_harness_lock,
    "signoff": check_signoff,
    "test_lock": check_test_lock,
    "supply_chain": check_supply_chain,
    "safe_env": check_safe_env,
    "oracle_signal": check_oracle_signal,
    "guard_wired": check_guard_wired,
}


def run(target: str = "all", root: str = ".") -> int:
    base = Path(root)
    names = list(CHECKS) if target == "all" else [target]
    failed = False
    for name in names:
        try:
            errors, notes = CHECKS[name](base)
        except Exception as exc:  # a crashing check never passes
            errors, notes = [f"{name}: internal error: {exc!r}"], []
        for n in notes:
            print(n)
        for e in errors:
            print(f"ERROR {e}", file=sys.stderr)
        failed = failed or bool(errors)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(run(*(sys.argv[1:2] or ["all"])))
