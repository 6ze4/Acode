# Acode 2

A local, open-source (MIT) desktop AI coding agent that splits work across several models.
Python 3.11+, pywebview (WebView2 on Windows), hand-written HTML/CSS/JS.

## Quick start (Windows)

```bat
py -3.11 setup.py
!dowonload  webview2 from https://developer.microsoft.com/microsoft-edge/webview2/
```

Any newer Python works too. Windows 10/11 normally has the Edge WebView2 Runtime already; if it is missing, setup and
startup offer to install it (without it the window stays white). Then open Acode and go to **Settings**:

1. Pick a provider, enter its key, tick **Provider enabled**.
2. **Fetch models**. They are grouped by maker.
3. Tick several models, across providers if you like, and check each tier. Save.

Optional: [7-Zip](https://www.7-zip.org) for `.rar` extraction. Creating `.rar` needs WinRAR.

**Upgrading from version 1:** unzip into a new folder and copy your old `data` folder into it
before running setup. Providers and their models are migrated. An unfinished version 1 task is
not carried over (its checkpoint is renamed to `checkpoint.old.json`).

## Architecture

```
 assets/ui  (index.html · styles.css · app.js)        NEW UI LAYER
        │  window.pywebview.api  (no web server, no open port)
 code/ui/bridge.py ── code/ui/window.py
        │
 code/orchestrator.py                                  NEW ORCHESTRATOR
   1 Scout ⚡ ──digest──▶ 2 Architect 🧠 ──JSON plan──▶ 3 Builders 🛠️ (parallel) ──▶ 4 Merge
        │                                                                    local checks first
 code/agent.py  (one "lane" = one role's history)
        ├── code/failover.py     tier-aware reassignment
        ├── code/compressor.py   State Digest, skeleton, diffs
        ├── code/checkpoint.py   data/checkpoints/<project>/checkpoint.json
        ├── code/tools.py ── lib/ (terminal, archive, scanner, fsutil)
        └── code/providers.py    OpenAI-compatible and Anthropic APIs
```

## File blueprint

| Path | Purpose |
|---|---|
| `setup.py` | Venv, dependencies, WebView2 check, config, Desktop shortcut |
| `main.py` | Entry point and crash reporting |
| `assets/ui/` | The interface |
| `assets/fonts/` | Inter and JetBrains Mono (SIL OFL, licences included) |
| `code/model_catalog.py` | **New.** Vendor grouping and tier detection |
| `code/orchestrator.py` | **New.** The four stages, scheduling, plan validation |
| `code/verifier.py` | **New.** Syntax and conflict-marker checks |
| `code/ui/bridge.py`, `window.py` | **New.** Page-to-Python API and the native window |
| `code/agent.py`, `failover.py`, `compressor.py`, `checkpoint.py`, `config.py`, `tools.py` | Reworked for lanes and tiers |
| `code/providers.py`, `archive_processor.py`, `skills.py`, `session_log.py` | Carried over |
| `lib/` | Terminal runner, archives (now with single-entry reading), scanner, files, tokens |
| `skills/` | Markdown skills, including the new `orchestration.md` |
| `tests/test_core.py` | Offline tests with a fake API |

## How orchestration behaves

- **Pipeline** runs when two or more models are active. With one model, or **Solo** selected,
  a single agent does the whole task. For small fixes, Solo usually costs fewer tokens.
- **Scout** has read-only tools. **Architect** receives only the goal and the digest.
- **Builders** run in parallel (default 2) only when their declared files do not overlap and
  dependencies are done. A write that would overwrite another builder's change is refused.
- **Merge** is skipped as a model call when there is one sub-task and local checks pass. It uses
  the Architect when checks fail. Checks cover Python, JSON, TOML, JavaScript (if Node is
  installed) and conflict markers. They are not tests: review the diffs.
- **Failover:** on 402, 429, 5xx, timeout or any other request failure, the sub-task moves to the
  next model of the same tier, then to another tier as a stand-in. It keeps a checkpoint and
  receives a compact brief. Quota, key and connection errors skip the whole provider.
- With Auto-failover off, or if everything fails, **Resume** reruns only unfinished parts.
- Vendor and tier detection read the model name. Check the tiers and override where wrong.

## Safety

- File tools stay inside the project folder. **Shell commands are not sandboxed.** Keep
  "Ask before every command"; the automatic mode's risky-command detection is a heuristic.
- Files in unknown projects can contain text that tries to steer a model.
- Keys are stored as plain text in `data/config.json` (or use environment variables). The
  interface never receives saved keys.
- Project content is sent to every provider you activate.
- There is no one-click undo. Commit or back up first.

## Limits

Replies are not streamed. **Stop** takes effect after the current request returns. The activity
stream is not restored after restarting the app (the task itself is).

## Tests

```bat
.venv\Scripts\python.exe -m unittest discover -s tests -v
```
