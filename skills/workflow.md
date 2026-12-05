---
name: workflow
description: Default way to carry out a coding task from request to verified result.
triggers: add, implement, create, feature, refactor, change, update
---
# Coding workflow

1. Call `update_plan` with 3-7 concrete steps and the immediate next step.
2. Explore cheaply: `list_tree`, then `summarize_file` and `search_text`, then read only the line ranges you need.
3. Make the smallest change that satisfies the goal. Follow the project's existing style.
4. After each meaningful change, update the plan's next step. A provider switch resumes from it, so
   make it specific: "add the --json flag to cli.py main()" rather than "continue".
5. Verify by running the tests or the program. Report what you ran and what it printed.
6. Finish with a short summary: files changed, how it was verified, anything left open.

Never delete or rewrite files the task does not require.
