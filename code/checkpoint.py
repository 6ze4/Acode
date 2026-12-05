"""Task state and its on-disk checkpoint (data/checkpoints/<project>/checkpoint.json).

A task has several *lanes* (scout, plan, t1..tn, merge, or solo). Each lane is a plain
dict with its own history, so any lane can be resumed or handed to another model alone.
"""
from __future__ import annotations

import hashlib
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from lib.fsutil import read_json, write_json

VERSION = 2


def new_lane(lane_id: str, title: str, tier: str, context: str, workspace: bool = True) -> dict:
    return {"id": lane_id, "title": title, "tier": tier, "context": context, "workspace": workspace,
            "status": "pending", "messages": [{"role": "user", "content": context}], "plan": [],
            "next_step": "Start the work.", "completed_steps": [], "recent_results": [], "files": [],
            "pending_call": None, "endpoint": "", "result": "", "error": "", "steps": 0}


def record_step(lane: dict, description: str, result: str) -> None:
    lane["completed_steps"].append(description)
    lane["recent_results"] = (lane["recent_results"] + [f"{description}\n{result}"])[-3:]


@dataclass
class TaskState:
    project: str
    goal: str
    version: int = VERSION
    task_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    status: str = "running"          # running | paused | failed | completed
    mode: str = "solo"               # solo | pipeline
    stage: str = ""                  # scout | plan | build | merge
    previous: str = ""               # summary of the task before this one
    digest: str = ""
    plan_summary: str = ""
    subtasks: list[dict] = field(default_factory=list)
    lanes: dict[str, dict] = field(default_factory=dict)
    # path -> {"action": str, "original": str | None}; original None = file did not exist
    modified_files: dict[str, dict] = field(default_factory=dict)
    usage: dict[str, dict] = field(default_factory=dict)  # tier -> {"input": n, "output": n}
    tokens_avoided: int = 0          # history removed by compression (estimate)
    kept_from_architect: int = 0     # raw reading the planner never received (estimate)
    result: str = ""
    last_error: str = ""
    updated: str = ""

    def add_usage(self, tier: str, input_tokens: int, output_tokens: int) -> None:
        bucket = self.usage.setdefault(tier, {"input": 0, "output": 0})
        bucket["input"] += input_tokens
        bucket["output"] += output_tokens


class CheckpointManager:
    def __init__(self, data_dir: Path):
        self.root = Path(data_dir) / "checkpoints"
        self.lock = threading.RLock()  # shared with everyone who mutates a TaskState

    def path(self, project: Path | str) -> Path:
        resolved = Path(project).resolve()
        digest = hashlib.sha1(str(resolved).lower().encode("utf-8")).hexdigest()[:8]
        return self.root / f"{resolved.name or 'root'}-{digest}" / "checkpoint.json"

    def save(self, state: TaskState) -> Path:
        with self.lock:
            state.updated = time.strftime("%Y-%m-%d %H:%M:%S")
            path = self.path(state.project)
            write_json(path, asdict(state))
        return path

    def load(self, project: Path | str) -> TaskState | None:
        """Return the saved task, or None. Old or damaged checkpoints are renamed, not deleted."""
        path = self.path(project)
        try:
            raw = read_json(path)
            if raw is None:
                return None
            if raw.get("version") != VERSION:
                path.replace(path.with_suffix(".old.json"))
                return None
            names = {f.name for f in fields(TaskState)}
            return TaskState(**{k: v for k, v in raw.items() if k in names})
        except (ValueError, TypeError, AttributeError):
            path.replace(path.with_suffix(".corrupt.json"))
            return None

    def resumable(self, project: Path | str) -> TaskState | None:
        state = self.load(project)
        return state if state and state.status != "completed" else None
