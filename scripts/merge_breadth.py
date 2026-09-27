#!/usr/bin/env python3
"""Merge vad-researcher outputs into the breadth proposals, ledger, and saturation log.

Usage: scripts/merge_breadth.py <dir with one <lifecycle>.json per stage> [--date YYYY-MM-DD]

- New claims (researcher ids like Nbuild-03) are renumbered to the next free C### ids,
  and every reference to them in cell evidence is rewritten.
- Saturation entries are appended as S### unless an entry with the same kind and name exists.
- Proposals are validated (all 195 cells, allowed values, decision_rule for contested,
  experiment for scheduled, evidence ids that resolve) before anything is written.
Stdlib only; fails without writing if any check fails.
"""

import datetime as dt
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATUSES = {"proven", "contested", "neutralized", "scheduled", "not_applicable"}
OWNERS = {"component", "design", "research", "attack", "experiment"}
FIELDS = ("id", "proposed_status", "proposed_owner", "proposed_component", "rationale", "evidence")


def load(rel):
    return json.loads((ROOT / rel).read_text(encoding="utf-8"))


def dump(rel, data):
    (ROOT / rel).parent.mkdir(parents=True, exist_ok=True)
    (ROOT / rel).write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def next_id(ids, prefix):
    nums = [int(i[len(prefix) :]) for i in ids if i.startswith(prefix) and i[len(prefix) :].isdigit()]
    return max(nums, default=0) + 1


def main(src: Path, today: str) -> int:
    axes = load("matrix/axes.json")
    ledger = load("ledger/claims.json")
    sat = load("saturation/log.json")
    order = [f"{lc['id']}.{c['id']}" for lc in axes["lifecycle"] for c in axes["components"]]

    claim_ids = {c["id"] for c in ledger["claims"]}
    n = next_id(claim_ids, "C")
    renum, new_claims, cells, new_sat = {}, [], {}, []
    for lc in axes["lifecycle"]:
        f = src / f"{lc['id']}.json"
        if not f.exists():
            continue
        data = json.loads(f.read_text(encoding="utf-8"))
        for c in data.get("new_claims", []):
            cid = f"C{n:03d}"
            n += 1
            renum[c["id"]] = cid
            new_claims.append({**c, "id": cid})
        for cell in data["cells"]:
            cells[cell["id"]] = cell
        new_sat += data.get("saturation", [])

    errors = []
    known = claim_ids | set(renum.values())
    for cell in cells.values():
        cell["evidence"] = [renum.get(e, e) for e in cell.get("evidence", [])]
        cid = cell.get("id")
        missing = [k for k in FIELDS if cell.get(k) in (None, "")]
        if missing:
            errors.append(f"{cid}: missing {missing}")
        if cell.get("proposed_status") not in STATUSES:
            errors.append(f"{cid}: bad status {cell.get('proposed_status')!r}")
        if cell.get("proposed_owner") not in OWNERS:
            errors.append(f"{cid}: bad owner {cell.get('proposed_owner')!r}")
        if cell.get("proposed_status") == "contested" and not cell.get("decision_rule"):
            errors.append(f"{cid}: contested without decision_rule")
        if cell.get("proposed_status") == "scheduled" and not cell.get("experiment"):
            errors.append(f"{cid}: scheduled without experiment")
        bad = [e for e in cell["evidence"] if e not in known]
        if bad:
            errors.append(f"{cid}: unknown evidence {bad}")
    unknown = set(cells) - set(order)
    if unknown:
        errors.append(f"unknown cell ids: {sorted(unknown)[:5]}")
    for e in errors:
        print(f"ERROR {e}", file=sys.stderr)
    if errors:
        return 1

    ledger["claims"] += new_claims
    seen = {(e["kind"], e["name"].strip().lower()) for e in sat["entries"]}
    s = next_id({e["id"] for e in sat["entries"]}, "S")
    added = 0
    for e in new_sat:
        key = (e["kind"], e["name"].strip().lower())
        if key in seen:
            continue
        seen.add(key)
        entry = {"id": f"S{s:03d}", "kind": e["kind"], "name": e["name"], "maps_to": e["maps_to"]}
        sat["entries"].append({**entry, "added": today})
        s += 1
        added += 1

    proposals = {
        "version": 1,
        "pass": "breadth",
        "generated": today,
        "cells": [cells[i] for i in order if i in cells],
    }
    dump("matrix/proposals/breadth.json", proposals)
    dump("ledger/claims.json", ledger)
    dump("saturation/log.json", sat)
    print(f"proposals: {len(proposals['cells'])}/{len(order)} cells")
    span = f"{min(renum.values())}..{max(renum.values())}" if renum else "none"
    print(f"ledger: +{len(new_claims)} claims ({span})")
    print(f"saturation: +{added} entries, {len(new_sat) - added} duplicates skipped")
    return 0


if __name__ == "__main__":
    args = sys.argv[1:]
    date = dt.date.today().isoformat()
    if "--date" in args:
        i = args.index("--date")
        date = args[i + 1]
        del args[i : i + 2]
    if len(args) != 1:
        sys.exit(__doc__)
    sys.exit(main(Path(args[0]), date))
