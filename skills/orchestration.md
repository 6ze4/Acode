---
name: orchestration
description: How to split work so tiers and parallel builders do not collide.
triggers: parallel, split, sub-task, subtask, orchestrate, large refactor
---
# Splitting work

- One owner per file. If two changes touch the same file, make them one sub-task.
- Order with dependencies: shared interfaces first, callers second, tests and docs last.
- Each sub-task states: files, the exact signature or behaviour expected, and how to check it.
- Do not split a small fix. One sub-task costs fewer tokens than three.
