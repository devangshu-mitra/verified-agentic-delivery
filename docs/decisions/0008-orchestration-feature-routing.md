# 0008: Route work to the orchestration feature that fits it (2026-09-27)

- Context: The breadth pass ran as hand-launched background agents with manual barriers between waves. The owner asked that agent-driving sessions use the Claude orchestration feature best suited to each task, keeping the model and effort routing from 0005 inside each.
- Decision:
  - One scoped job (a draft, a single check): one subagent.
  - Independent parallel jobs with a human checkpoint after them: background agents.
  - Multi-agent passes with deterministic control flow (research waves with verification, per-component build-then-attack pipelines, loop-until-dry attack sweeps, judge panels): a workflow script, with pipelines by default so items do not wait on each other.
  - Agents that edit files in parallel: worktree isolation.
  - Every agent call inside these still picks its model and effort per 0005 (for example Sonnet builders, Opus attackers, Haiku merges).
  - Every multi-agent run states how many agents it uses and why.
- Consequences: Checkpoints stay human; the work between them is scripted, resumable, and cheaper per result.
- Status: accepted
