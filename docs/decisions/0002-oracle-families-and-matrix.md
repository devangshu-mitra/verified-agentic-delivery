# 0002: Matrix, oracle families, and hybrid verify kits (2026-09-25)

- Context: Build types are unbounded; ways of verifying them are not. A stress test of ~110 candidate build types added two oracle families (concurrent and distributed; perceptual) and then saturated.
- Decision:
  - Coverage grid: 15 lifecycle stages x 13 components (195 cells). Every cell gets a status, an owner (component, design, research, attack, experiment), and a working component.
  - Verify kits keyed to 11 oracle families. Each build type gets a short type profile inheriting from its family; frequently built types are promoted to full kits.
  - Overlays sit across types, grouped by 7 cost-of-error dimensions.
  - The saturation log is the completeness mechanism: an entry that fits no family or dimension fails CI.
  - Attack and research agents are the method for filling cells now, and ship inside VAD for reuse after model or tool updates.
- Rejected: a dedicated kit per build type (unbounded, stale within months, duplicated logic).
- Status: accepted
