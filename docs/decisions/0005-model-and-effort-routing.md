# 0005: Model and effort routing for subagents (2026-09-27)

- Context: VAD runs many subagents (research waves, citation checks, attacks). Running all of them on the most capable model at high effort wastes cost on work that does not need it. The owner asked that every agent-driving session route by task.
- Decision:
  - Every subagent call chooses a model and an effort level for its task instead of inheriting the session's.
  - Default tiers: Haiku, low effort for mechanical work (formatting, merging, counting, schema fixes). Sonnet, medium effort for breadth research, citation checks, and routine edits. Opus, high effort for adversarial attacks, design judgment, and root-causing hard failures.
  - Shipped agents carry their default in frontmatter: `vad-researcher` is Sonnet/medium (callers raise it for depth passes), `vad-attacker` is Opus/high.
  - Escalate one tier only when a lower tier's output fails its check; record why in the PR.
- Consequences: Cost scales with difficulty. Output quality per tier is itself a PARAM claim and gets re-checked when models change.
- Status: accepted
