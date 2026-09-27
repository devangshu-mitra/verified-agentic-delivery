# 0007: A proven cell needs measured evidence (2026-09-27)

- Context: The breadth pass proposed 16 cells as `proven` on practitioner reports or vendor documentation alone. Documentation shows a mechanism exists, not that it holds under an agent. Under the oracle principle, "proven" must be worth the check behind it.
- Decision: A cell (in `matrix/cells.json`) or a proposal (in `matrix/proposals/`) may be `proven` only if at least one of its evidence claims is graded CE, BM, or OBS. `vad check` enforces this (`PROVEN_GRADES` in `src/vad/checks.py`), and a new `proposals` check also rejects proposals that cite unknown claims. The 16 cells become `scheduled`, each with the smallest experiment that would prove the mechanism in VAD's own setting.
- Rejected: accepting documented mechanisms as proof (fails silently when a feature is misconfigured or bypassed); deciding per cell (no rule, so no check).
- Consequences: Cells that rest on a vendor's feature are proven by VAD's own experiments or attack runs, which then enter the ledger as CE or OBS evidence.
- Status: accepted
