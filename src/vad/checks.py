"""Self-verification for the repo's own structure. Stdlib only.

- matrix:     every lifecycle x component cell exists once, with a valid status; once
              enforcement is on, every cell also needs an owner and a working component.
- ledger:     every evidence claim is graded and stratified; parameter claims expire.
- saturation: every discovered build type, overlay, etc. slots into a known family or
              dimension. An unslotted entry is the signal to extend the frame.
"""

import datetime as dt
import json
import sys
from pathlib import Path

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


CHECKS = {
    "matrix": check_matrix,
    "ledger": check_ledger,
    "saturation": check_saturation,
    "proposals": check_proposals,
}


def run(target: str = "all", root: str = ".") -> int:
    base = Path(root)
    names = list(CHECKS) if target == "all" else [target]
    failed = False
    for name in names:
        errors, notes = CHECKS[name](base)
        for n in notes:
            print(n)
        for e in errors:
            print(f"ERROR {e}", file=sys.stderr)
        failed = failed or bool(errors)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(run(*(sys.argv[1:2] or ["all"])))
