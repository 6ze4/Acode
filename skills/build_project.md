---
name: build-project
description: Scaffold, install, build and package a project.
triggers: build, scaffold, new project, package, compile, install, dependencies
---
# Building projects

1. Detect the stack from manifest files (`requirements.txt`, `pyproject.toml`, `package.json`,
   `*.csproj`, `Cargo.toml`, `go.mod`). Reuse its tools.
2. Python on Windows: create `.venv` with `py -m venv .venv` and call `.venv\Scripts\python.exe`
   directly. Each command runs in a new shell, so activation does not persist.
3. Commands must be non-interactive (`npm init -y`, `--yes`, `--no-input`).
4. Do not start servers or watchers that never exit; run a one-shot build or test instead.
5. Add a short README with run instructions for any new project.
6. To deliver an archive, use `create_archive` and exclude dependency folders by packing a clean source folder.
