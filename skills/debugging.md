---
name: debugging
description: Reproduce, isolate and fix a bug, then prove the fix.
triggers: bug, fix, error, crash, exception, traceback, fail, broken, debug
---
# Debugging

1. Reproduce first. Run the failing command or test and keep the exact error text.
2. Read the traceback from the bottom up; open only the frames that belong to this project.
3. State one hypothesis, then check it with a search, a read or a tiny experiment.
4. Fix the root cause. Do not silence errors with bare `except` or by weakening a test.
5. Re-run the reproduction, then the wider test suite.
6. If you cannot reproduce the bug, say so and explain what information is missing.
