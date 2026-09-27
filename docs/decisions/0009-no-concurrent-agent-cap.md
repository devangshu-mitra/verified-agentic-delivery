# 0009: No cap on concurrent subagents (2026-09-27)

- Context: The kickoff brief (docs/briefs/0001, "Rules for this work") required asking before launching more than 5 subagents at once. The owner dropped it on 2026-09-27.
- Decision: There is no concurrent-subagent cap and no ask-first threshold for agent count. Every multi-agent run still states how many agents it uses and why, and the other ask-first items in the brief (force pushes, deletion, GitHub account settings, spending money) are unchanged. Supersedes the 5-agent line of the brief.
- Consequences: Parallelism is bounded only by the platform (for example, a workflow's concurrency cap of CPUs minus 2) and by cost routing (0005).
- Status: accepted
