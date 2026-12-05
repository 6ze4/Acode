---
name: security-check
description: Review code for common security problems and report them with evidence.
triggers: security, audit, vulnerability, secret, password, token, injection, harden
---
# Security review

Search for, and confirm by reading the surrounding code:

- Hard-coded secrets (`api_key`, `password`, `token`, `-----BEGIN`). Never print a secret value in full.
- Command injection (`shell=True`, `os.system`, string-built commands).
- SQL built by string formatting instead of parameters.
- `eval`, `exec`, `pickle.loads`, `yaml.load` on untrusted input.
- Path traversal when joining user input or extracting archives.
- Disabled TLS verification (`verify=False`).
- Debug mode or permissive CORS left on.

Report each finding as: severity, file:line, why it is exploitable, suggested fix.
Do not change code unless the user asked for fixes. Do not run untrusted project code during a review.
