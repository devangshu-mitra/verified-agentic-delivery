import datetime as dt
import json
import shutil
from pathlib import Path

from vad import checks

ROOT = Path(__file__).resolve().parents[1]


def copy_repo(tmp_path: Path) -> Path:
    for d in ("matrix", "ledger", "saturation"):
        shutil.copytree(ROOT / d, tmp_path / d)
    return tmp_path


def edit(path: Path, fn) -> None:
    data = json.loads(path.read_text())
    fn(data)
    path.write_text(json.dumps(data))


def test_repo_passes_all_checks():
    assert checks.run("all", str(ROOT)) == 0


def test_matrix_has_195_cells():
    axes = json.loads((ROOT / "matrix/axes.json").read_text())
    cells = json.loads((ROOT / "matrix/cells.json").read_text())["cells"]
    assert len(axes["lifecycle"]) * len(axes["components"]) == len(cells) == 195


def test_missing_cell_fails(tmp_path):
    root = copy_repo(tmp_path)
    edit(root / "matrix/cells.json", lambda d: d["cells"].pop())
    errors, _ = checks.check_matrix(root)
    assert any("missing" in e for e in errors)


def test_enforcement_requires_owner_and_component(tmp_path):
    root = copy_repo(tmp_path)
    edit(root / "matrix/cells.json", lambda d: d.update(enforce_complete=True))
    errors, _ = checks.check_matrix(root)
    assert len(errors) == 195


def test_expired_parameter_claim_fails(tmp_path):
    root = copy_repo(tmp_path)
    errors, _ = checks.check_ledger(root, today=dt.date(2030, 1, 1))
    assert any("expired" in e for e in errors)


def test_unslotted_entry_fails(tmp_path):
    root = copy_repo(tmp_path)
    new = {"id": "X1", "kind": "build_type", "name": "new", "maps_to": []}
    edit(root / "saturation/log.json", lambda d: d["entries"].append(new))
    errors, _ = checks.check_saturation(root)
    assert any("extend the frame" in e for e in errors)


def test_proven_cell_without_measured_evidence_fails(tmp_path):
    root = copy_repo(tmp_path)

    def prove_on_opinion(d):
        d["cells"][0].update(status="proven", evidence=["C003"])

    edit(root / "ledger/claims.json", lambda d: d["claims"][2].update(id="C003", grade="OP"))
    edit(root / "matrix/cells.json", prove_on_opinion)
    errors, _ = checks.check_matrix(root)
    assert any("without CE, BM, or OBS" in e for e in errors)


def test_proven_proposal_without_measured_evidence_fails(tmp_path):
    root = copy_repo(tmp_path)
    edit(root / "ledger/claims.json", lambda d: d["claims"][2].update(id="C003", grade="PR"))
    cell = {"id": "verify.tools", "proposed_status": "proven", "evidence": ["C003"]}
    (root / "matrix/proposals").mkdir(exist_ok=True)
    (root / "matrix/proposals/x.json").write_text(json.dumps({"cells": [cell]}))
    errors, _ = checks.check_proposals(root)
    assert any("without CE, BM, or OBS" in e for e in errors)
