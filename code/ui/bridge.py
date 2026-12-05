"""The only surface the web page can call. Has no pywebview import, so it is testable.

pywebview exposes every public attribute of this object to JavaScript, therefore all
state is underscore-prefixed. API keys are never sent to the page.
"""
from __future__ import annotations

import copy
import itertools
import threading
from collections import deque
from pathlib import Path

from code.agent import LaneRunner
from code.archive_processor import ArchiveWorkspace
from code.checkpoint import CheckpointManager, TaskState
from code.config import APPROVAL_MODES, RUN_MODES, ConfigStore, ModelSlot, ProviderConfig
from code.failover import FailoverManager
from code.model_catalog import TIERS, categorize
from code.orchestrator import Orchestrator
from code.providers import ProviderClient, ProviderError
from code.session_log import SessionLog
from code.skills import SkillLibrary
from lib.archive import SUPPORTED
from lib.fsutil import read_text, safe_join
from lib.scanner import IGNORED_DIRS
from lib.tokens import clip

_PROVIDER_TEXT = ("name", "kind", "base_url", "api_key_env", "max_tokens_param")
_PROVIDER_NUMBERS = {"priority": int, "context_window": int, "max_output_tokens": int, "timeout": float}


class Bridge:
    def __init__(self, root_dir: Path, data_dir: Path, dialogs, client: ProviderClient | None = None):
        self._store = ConfigStore(data_dir)
        self._dialogs = dialogs  # .folder() / .open_archive() / .save_archive(name)
        self._client = client or ProviderClient()
        self._failover = FailoverManager(self._store.endpoints, self._client)
        self._checkpoints = CheckpointManager(data_dir)
        self._archives = ArchiveWorkspace(data_dir)
        self._runner = LaneRunner(self._store, self._failover, self._checkpoints,
                                  SkillLibrary(Path(root_dir) / "skills"),
                                  SessionLog(Path(data_dir) / "logs", self._store.secrets),
                                  self._emit, self._approve)
        self._orchestrator = Orchestrator(self._runner)
        self._events: deque = deque(maxlen=5000)
        self._sequence = itertools.count(1)
        self._events_lock = threading.Lock()
        self._control = threading.Lock()
        self._approvals: dict[int, tuple[threading.Event, list]] = {}
        self._approval_ids = itertools.count(1)
        self._busy = False
        self._closing = False
        self._project: Path | None = None
        self._task: TaskState | None = None
        self._last_result = ""
        last = self._store.config.last_project
        if last and Path(last).is_dir():
            self._set_project(Path(last))

    # ---- events --------------------------------------------------------------
    def _emit(self, kind: str, payload: dict) -> None:
        if kind == "done":
            self._last_result = clip(payload.get("result", ""), 1500)
            self._busy = False
        with self._events_lock:
            self._events.append({"seq": next(self._sequence), "kind": kind, **payload})

    def poll(self, cursor: int = 0) -> dict:
        with self._events_lock:
            events = [e for e in self._events if e["seq"] > cursor][:300]
        return {"events": events, "cursor": events[-1]["seq"] if events else cursor, "busy": self._busy}

    def _approve(self, question: str) -> bool:
        """Called from a worker thread; blocks until the page answers or the task stops."""
        number = next(self._approval_ids)
        answered, result = threading.Event(), [False]
        self._approvals[number] = (answered, result)
        self._emit("approve", {"id": number, "question": question})
        try:
            while not answered.wait(0.2):
                if self._closing or self._runner.cancel.is_set():
                    return False
            return result[0]
        finally:
            self._approvals.pop(number, None)
            self._emit("approve_closed", {"id": number})

    def answer(self, number: int, allowed: bool) -> bool:
        pending = self._approvals.get(number)
        if pending:
            pending[1][0] = allowed is True
            pending[0].set()
        return bool(pending)

    # ---- state ---------------------------------------------------------------
    def state(self) -> dict:
        config = self._store.config
        project = None
        if self._project:
            source = self._archives.source_of(self._project)
            project = {"path": str(self._project), "name": source.name if source else self._project.name,
                       "archive": source.suffix.lower() if source else "",
                       "failover": self._store.project(self._project).failover_enabled}
        task = self._task
        resumable = None
        if task and task.status != "completed" and not self._busy:
            resumable = {"goal": task.goal, "status": task.status, "updated": task.updated,
                         "error": clip(task.last_error, 600)}
        return {
            "theme": config.theme, "runMode": config.run_mode, "mode": self._orchestrator.choose_mode(),
            "busy": self._busy, "project": project, "resumable": resumable,
            "recent": [{"path": p, "name": Path(p).parent.name if Path(p).name == "project" else Path(p).name}
                       for p in config.recent_projects if Path(p).is_dir()],
            "models": [{"provider": p.name, "model": p.model, "tier": tier}
                       for p, tier in self._store.endpoints()],
        }

    def set_theme(self, theme: str) -> None:
        if theme in ("light", "dark"):
            self._store.config.theme = theme
            self._store.save()

    def set_run_mode(self, mode: str) -> dict:
        if mode in RUN_MODES and not self._busy:
            self._store.config.run_mode = mode
            self._store.save()
        return self.state()

    def set_failover(self, enabled: bool) -> dict:
        if self._project and not self._busy:
            self._store.project(self._project).failover_enabled = bool(enabled)
            self._store.save()
        return self.state()

    # ---- projects --------------------------------------------------------------
    def _set_project(self, folder: Path) -> None:
        self._project = Path(folder).resolve()
        self._store.remember_project(self._project)
        self._task = self._checkpoints.resumable(self._project)
        self._last_result = ""

    def choose_folder(self) -> dict:
        if not self._busy and (folder := self._dialogs.folder()):
            self._set_project(Path(folder))
        return self.state()

    def open_recent(self, path: str) -> dict:
        if not self._busy and path in self._store.config.recent_projects and Path(path).is_dir():
            self._set_project(Path(path))
        return self.state()

    def choose_archive(self) -> dict:
        if self._busy or not (path := self._dialogs.open_archive()):
            return self.state()
        try:
            self._set_project(self._archives.open(Path(path))[0])
        except Exception as exc:
            return {**self.state(), "error": str(exc)}
        return self.state()

    def export_archive(self) -> dict:
        if self._busy or not self._project:
            return {"ok": False, "message": "Nothing to export right now."}
        source = self._archives.source_of(self._project)
        suffix = source.suffix.lower() if source and source.suffix.lower() != ".rar" else ".zip"
        name = f"{source.stem}_edited{suffix}" if source else f"{self._project.name}.zip"
        path = self._dialogs.save_archive(name)
        if not path:
            return {"ok": False, "message": ""}
        try:
            self._archives.repack(self._project, Path(path))
        except Exception as exc:
            return {"ok": False, "message": str(exc)}
        return {"ok": True, "message": f"Exported {path}"}

    def list_dir(self, relative: str = "") -> list[dict]:
        if not self._project:
            return []
        try:
            entries = sorted(safe_join(self._project, relative).iterdir(),
                             key=lambda p: (not p.is_dir(), p.name.lower()))
        except (OSError, ValueError):
            return []
        changed = self._task.modified_files if self._task else {}
        result = []
        for path in entries[:800]:
            if path.is_symlink() or (path.is_dir() and path.name in IGNORED_DIRS):
                continue
            rel = path.relative_to(self._project).as_posix()
            result.append({"name": path.name, "path": rel, "dir": path.is_dir(), "changed": rel in changed,
                           "archive": path.suffix.lower() if path.suffix.lower() in SUPPORTED else ""})
        return result

    def read_file(self, relative: str) -> dict:
        try:
            target = safe_join(self._project, relative)
            if target.stat().st_size > 600_000:
                raise ValueError("File is too large to preview.")
            return {"ok": True, "text": read_text(target)[0]}
        except (OSError, ValueError, TypeError) as exc:
            return {"ok": False, "text": str(exc)}

    # ---- tasks -----------------------------------------------------------------
    def send(self, goal: str, discard: bool = False) -> dict:
        goal = (goal or "").strip()
        with self._control:
            if self._busy or not self._project or not goal:
                return {"ok": False, "message": "Open a project and type a request."}
            if not self._store.endpoints():
                return {"ok": False, "message": "No active model. Open Settings, add a key and tick models."}
            if self._task and self._task.status != "completed" and not discard:
                return {"ok": False, "confirm": True}
            previous = ""
            if self._task and self._last_result:
                previous = f"Request: {clip(self._task.goal, 400)}\nOutcome: {self._last_result}"
            self._start(self._orchestrator.new_task(self._project, goal, previous))
        return {"ok": True}

    def resume(self) -> dict:
        with self._control:
            if self._busy or not self._task or self._task.status == "completed":
                return {"ok": False}
            self._failover.reset()
            self._start(self._task)
        return {"ok": True}

    def _start(self, task: TaskState) -> None:
        self._task, self._busy = task, True
        self._runner.cancel.clear()
        threading.Thread(target=self._work, args=(task,), daemon=True).start()

    def _work(self, task: TaskState) -> None:
        try:
            self._orchestrator.run(task)
        except Exception as exc:  # e.g. the disk filled up while saving the checkpoint
            self._emit("error", {"message": f"{type(exc).__name__}: {exc}"})
            self._emit("done", {"status": "failed", "result": "", "files": []})
        finally:
            self._busy = False

    def stop(self) -> None:
        self._runner.cancel.set()

    def _shutdown(self) -> None:
        self._closing = True
        self._runner.cancel.set()

    # ---- settings -----------------------------------------------------------------
    def get_settings(self) -> dict:
        config = self._store.config
        providers = []
        for p in config.providers:
            item = {key: getattr(p, key) for key in (*_PROVIDER_TEXT, *_PROVIDER_NUMBERS, "enabled")}
            item.update(original=p.name, has_key=bool(p.api_key), api_key="", clear_key=False,
                        groups=categorize(p.models_cache))
            providers.append(item)
        return {"providers": providers, "slots": [vars(s).copy() for s in config.slots],
                "command_approval": config.command_approval, "max_parallel": config.max_parallel,
                "compress_threshold_tokens": config.compress_threshold_tokens, "max_steps": config.max_steps}

    def _provider_from(self, item: dict) -> ProviderConfig:
        """Build a provider from page data, keeping the stored key only for the same server."""
        old = next((p for p in self._store.config.providers if p.name == item.get("original")), None)
        provider = copy.deepcopy(old) if old else ProviderConfig("new")
        for key in _PROVIDER_TEXT:
            setattr(provider, key, str(item.get(key, getattr(provider, key))).strip())
        for key, cast in _PROVIDER_NUMBERS.items():
            value = cast(item.get(key, getattr(provider, key)))
            if value <= 0:
                raise ValueError(f"{provider.name}: {key} must be a positive number")
            setattr(provider, key, value)
        provider.enabled = bool(item.get("enabled"))
        if provider.kind not in ("openai", "anthropic"):
            raise ValueError("Unknown API format")
        if old and old.base_url.rstrip("/") != provider.base_url.rstrip("/"):
            provider.api_key, provider.models_cache = "", []
            if provider.api_key_env == old.api_key_env:
                provider.api_key_env = ""  # never send a stored secret to a different server
        if item.get("clear_key"):
            provider.api_key = ""
        if item.get("api_key"):
            provider.api_key = str(item["api_key"]).strip()
        return provider

    def fetch_models(self, item: dict) -> dict:
        try:
            provider = self._provider_from(item)
            ids = self._client.list_models(provider)
        except (ProviderError, ValueError, TypeError, KeyError, AttributeError) as exc:
            return {"ok": False, "message": clip(str(exc), 300)}
        stored = next((p for p in self._store.config.providers if p.name == item.get("original")), None)
        if stored and stored.base_url.rstrip("/") == provider.base_url.rstrip("/"):
            stored.models_cache = ids
            self._store.save()
        return {"ok": bool(ids), "groups": categorize(ids), "ids": ids,
                "message": "" if ids else "The server returned no models."}

    def save_settings(self, data: dict) -> dict:
        if self._busy:
            return {"ok": False, "message": "Stop the running task before changing settings."}
        try:
            providers = []
            for item in data["providers"]:
                provider = self._provider_from(item)
                if item.get("fetched"):
                    provider.models_cache = [str(i) for i in item["fetched"]]
                providers.append(provider)
            names = [p.name for p in providers]
            if not all(names) or len(set(names)) != len(names) or any("::" in n for n in names):
                raise ValueError("Each provider needs a unique name without '::'.")
            slots, seen = [], set()
            for s in data["slots"]:
                key = (s["provider"], str(s["model"]).strip())
                if key[0] in names and key[1] and key not in seen and s["tier"] in TIERS:
                    seen.add(key)
                    slots.append(ModelSlot(key[0], key[1], s["tier"]))
            threshold = int(data["compress_threshold_tokens"])
            parallel, steps = int(data["max_parallel"]), int(data["max_steps"])
            if threshold < 4000 or not 1 <= parallel <= 4 or not 5 <= steps <= 300:
                raise ValueError("Compression threshold ≥ 4000, parallel builders 1-4, steps 5-300.")
            if data["command_approval"] not in APPROVAL_MODES:
                raise ValueError("Unknown approval mode")
        except (KeyError, ValueError, TypeError) as exc:
            return {"ok": False, "message": str(exc)}
        with self._store.lock:
            config = self._store.config
            config.providers, config.slots = providers, slots
            config.compress_threshold_tokens, config.max_parallel, config.max_steps = threshold, parallel, steps
            config.command_approval = data["command_approval"]
            self._store.save()
        self._failover.reset()
        return {"ok": True, "state": self.state()}
