"""Four-stage multi-model pipeline.

  1. Scout   (fast model)   reads the workspace and writes a Context Digest
  2. Plan    (strong model) sees only goal + digest, returns a JSON plan
  3. Build   (mid models)   runs sub-tasks, in parallel when their files do not overlap
  4. Merge   (aggregator)   local syntax checks, then a model pass if needed

With one active model (or run mode "solo") a single lane does the whole task.
Every stage is skipped on resume if it already completed.
"""
from __future__ import annotations

import json
import re
import threading
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path

from code.agent import LaneRunner
from code.checkpoint import TaskState, new_lane
from code.failover import AllProvidersFailed
from code.tools import READ_ONLY, Workspace
from code.verifier import check_changes
from lib.fsutil import safe_join
from lib.scanner import build_tree, iter_files, project_skeleton
from lib.tokens import clip, estimate_tokens

MAX_SUBTASKS = 8

SCOUT_PROMPT = """Your role is SCOUT. Find what matters for the goal; do not solve it and do not edit.
Use search_text and summarize_file before reading files. Then reply with a Context Digest of at most
600 words: relevant files with line numbers, key signatures, short essential snippets, how to run
or test the project, and risks. The planner will see only your digest, so be precise."""

PLAN_PROMPT = """Your role is ARCHITECT. You see only the goal and a scout's digest.
Call submit_plan once. Use as few sub-tasks as the work needs (often 1). Give each sub-task complete
instructions a mid-level coder can follow without seeing your reasoning, and list every file it will
create or change. Sub-tasks with separate files may run in parallel, so use depends_on for ordering."""

BUILD_PROMPT = """Your role is BUILDER. Do exactly your sub-task, nothing else.
Prefer summarize_file/search_text over reading whole files. Edit with edit_file; use write_file for new
files or full rewrites. Call update_plan when your next step changes. Verify what you can.
Finish with a short summary of what changed and anything left open, with no tool calls."""

MERGE_PROMPT = """Your role is AGGREGATOR. Several builders worked on one goal. Check that their changes
fit together, fix conflicts and every reported check failure, run tests if the project has them,
and finish with one concise summary for the user. Do not redo work that is already correct."""

SOLO_PROMPT = """Rules:
- Start non-trivial work with update_plan, and call it again whenever the next step changes.
- Prefer summarize_file and search_text over reading whole files.
- Edit with edit_file; use write_file for new files or full rewrites.
- Verify changes by running tests or the program when possible.
- When the goal is done, reply with a short summary and no tool calls."""

_STR_LIST = {"type": "array", "items": {"type": "string"}}
SUBMIT_PLAN = {
    "name": "submit_plan",
    "description": "Submit the execution plan.",
    "parameters": {"type": "object", "required": ["summary", "subtasks"], "properties": {
        "summary": {"type": "string"},
        "subtasks": {"type": "array", "items": {
            "type": "object", "required": ["id", "title", "instructions", "files"],
            "properties": {"id": {"type": "string"}, "title": {"type": "string"},
                           "instructions": {"type": "string"}, "files": _STR_LIST,
                           "depends_on": _STR_LIST}}}}},
}


def parse_plan(args: dict, project: Path) -> tuple[str, list[dict]]:
    """Validate a plan (tool arguments, or JSON inside plain text). Raises ValueError."""
    if "__text__" in args:
        match = re.search(r"\{.*\}", args["__text__"], re.DOTALL)
        if not match:
            raise ValueError("No JSON plan found.")
        args = json.loads(match.group(0))
    raw = args.get("subtasks")
    if isinstance(raw, str):
        raw = json.loads(raw)
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_SUBTASKS:
        raise ValueError(f"Provide between 1 and {MAX_SUBTASKS} sub-tasks.")
    ids: dict[str, str] = {}
    subtasks: list[dict] = []
    for number, item in enumerate(raw, 1):
        if not isinstance(item, dict) or not str(item.get("instructions", "")).strip():
            raise ValueError(f"Sub-task {number} needs instructions.")
        files = []
        for name in item.get("files") or []:
            target = safe_join(project, str(name))  # raises for paths outside the project
            files.append(target.relative_to(Path(project).resolve()).as_posix())
        new_id = f"t{number}"
        # Only earlier sub-tasks may be dependencies, which rules out cycles.
        depends = [ids[str(d)] for d in item.get("depends_on") or [] if str(d) in ids]
        ids[str(item.get("id", new_id))] = new_id
        subtasks.append({"id": new_id, "title": str(item.get("title") or f"Sub-task {number}")[:120],
                         "instructions": str(item["instructions"]), "files": files, "depends_on": depends})
    return str(args.get("summary", "")), subtasks


class Orchestrator:
    def __init__(self, runner: LaneRunner):
        self.runner = runner
        self.store = runner.store
        self.checkpoints = runner.checkpoints
        self.lock = runner.lock
        self.cancel = runner.cancel

    def emit(self, kind: str, **payload) -> None:
        self.runner.emit(kind, **payload)

    def choose_mode(self) -> str:
        distinct = {p.endpoint_id for p, _ in self.store.endpoints()}
        return "pipeline" if self.store.config.run_mode == "auto" and len(distinct) > 1 else "solo"

    def new_task(self, project: Path, goal: str, previous: str = "") -> TaskState:
        state = TaskState(project=str(Path(project).resolve()), goal=goal, previous=previous,
                          mode=self.choose_mode())
        self.checkpoints.save(state)
        return state

    def run(self, state: TaskState) -> TaskState:
        """Run or resume a task. Never raises; the outcome is in state.status."""
        shared = Workspace(self.checkpoints)
        with self.lock:
            state.status, state.last_error = "running", ""
        self.emit("started", mode=state.mode, goal=state.goal)
        try:
            if state.mode == "solo":
                self._solo(state, shared)
            else:
                self._pipeline(state, shared)
        except AllProvidersFailed as exc:
            self._fail(state, str(exc))
        except Exception as exc:  # the checkpoint must stay usable whatever happens
            self._fail(state, f"{type(exc).__name__}: {exc}")
        finally:
            if self.cancel.is_set() and state.status != "completed":
                state.status = "paused"
            elif state.status == "running":
                state.status = "paused"
            self.checkpoints.save(state)
            self.runner.emit_usage(state)
            self.emit("done", status=state.status, result=state.result,
                      files=[{"path": p, "action": i["action"]} for p, i in state.modified_files.items()])
        return state

    def _fail(self, state: TaskState, message: str) -> None:
        with self.lock:
            state.status, state.last_error = "failed", message
        self.emit("error", message=message)

    def _lane(self, state: TaskState, lane_id: str, title: str, tier: str, context: str,
              workspace: bool = True) -> dict:
        with self.lock:
            if lane_id not in state.lanes:
                state.lanes[lane_id] = new_lane(lane_id, title, tier, context, workspace)
            return state.lanes[lane_id]

    def _stage(self, state: TaskState, stage: str, status: str) -> None:
        with self.lock:
            state.stage = stage
        self.checkpoints.save(state)
        self.emit("stage", stage=stage, status=status)

    def _context(self, state: TaskState) -> str:
        earlier = f"\n\n## Earlier in this session\n{state.previous}" if state.previous else ""
        return f"## Goal\n{state.goal}{earlier}"

    # ---- solo ----------------------------------------------------------------
    def _solo(self, state: TaskState, shared: Workspace) -> None:
        extra = "".join(f"\n\n## Skill: {s.name}\n{s.body}" for s in self.runner.skills.matching(state.goal))
        context = f"{self._context(state)}\n\n## Project tree\n{build_tree(Path(state.project), 150)}{extra}"
        lane = self._lane(state, "solo", state.goal, "builder", context)
        if lane["status"] == "completed" and (broken := check_changes(Path(state.project),
                                                                      list(state.modified_files))):
            with self.lock:  # resuming after failed checks: tell the model what to repair
                lane["next_step"] = "Fix these check failures:\n" + "\n".join(broken)
        self._stage(state, "build", "running")
        self.runner.run(state, lane, shared, SOLO_PROMPT, max_steps=self.store.config.max_steps)
        self._stage(state, "build", lane["status"])
        if lane["status"] == "completed":
            problems = check_changes(Path(state.project), list(state.modified_files))
            self._finish(state, lane["result"], problems)
        elif lane["error"]:
            self.emit("error", message=lane["error"] + " Press Resume to continue.")

    # ---- pipeline ------------------------------------------------------------
    def _pipeline(self, state: TaskState, shared: Workspace) -> None:
        for step in (self._scout, self._plan, self._build, self._merge):
            if self.cancel.is_set() or not step(state, shared):
                return

    def _scout(self, state: TaskState, shared: Workspace) -> bool:
        if state.digest:
            return True
        project = Path(state.project)
        if next(iter_files(project, 1), None) is None:
            state.digest = "The project folder is empty."
            self._stage(state, "scout", "skipped")
            return True
        self._stage(state, "scout", "running")
        lane = self._lane(state, "scout", "Scout the workspace", "scout",
                          f"{self._context(state)}\n\n## Project tree\n{build_tree(project, 150)}")
        self.runner.run(state, lane, shared, SCOUT_PROMPT, READ_ONLY, max_steps=14)
        if self.cancel.is_set():
            return False
        if lane["status"] == "completed" and lane["result"].strip():
            digest = clip(lane["result"], 9000)
        else:  # fall back to a locally built digest rather than stopping
            digest = f"{build_tree(project, 120)}\n\n{project_skeleton(project, budget_chars=5000)}"
        # Estimate: reading the scout did that the planner never has to receive.
        read_tokens = lane.get("read_chars", 0) // 4
        with self.lock:
            state.digest = digest
            state.kept_from_architect += max(0, read_tokens - estimate_tokens(digest))
        self.emit("note", title="Context Digest", text=digest, lane="scout")
        self._stage(state, "scout", "completed")
        return True

    def _plan(self, state: TaskState, shared: Workspace) -> bool:
        if state.subtasks:
            return True
        self._stage(state, "plan", "running")
        context = f"{self._context(state)}\n\n## Context Digest (from the scout)\n{state.digest}"
        state.lanes.pop("plan", None)  # planning is cheap to redo and has no side effects
        lane = self._lane(state, "plan", "Plan and decompose", "architect", context, workspace=False)
        captured: dict = {}

        def accept(args: dict) -> str | None:
            try:
                captured["summary"], captured["subtasks"] = parse_plan(args, Path(state.project))
            except (ValueError, TypeError, AttributeError) as exc:
                return f"Invalid plan: {exc}"
            return None

        self.runner.run(state, lane, shared, PLAN_PROMPT, (), max_steps=4,
                        finish_tool=SUBMIT_PLAN, on_finish=accept)
        if lane["status"] != "completed":
            if not self.cancel.is_set():
                self._fail(state, "The planner did not return a plan. Press Resume to try again.")
            return False
        with self.lock:
            state.plan_summary = captured["summary"]
            state.subtasks = captured["subtasks"]
        self.emit("plan", summary=state.plan_summary, subtasks=state.subtasks)
        self._stage(state, "plan", "completed")
        return True

    def _subtask_context(self, state: TaskState, task: dict) -> str:
        done = "\n".join(f"- {d}: {clip(state.lanes[d]['result'], 600)}"
                         for d in task["depends_on"] if d in state.lanes)
        others = "\n".join(f"- {t['title']}" for t in state.subtasks if t["id"] != task["id"])
        parts = [self._context(state), f"## Plan\n{state.plan_summary}",
                 f"## Context Digest\n{clip(state.digest, 4000)}",
                 f"## Your sub-task: {task['title']}\n{task['instructions']}",
                 "Files you own: " + (", ".join(task["files"]) or "not specified")]
        if done:
            parts.append(f"## Results of sub-tasks you depend on\n{done}")
        if others:
            parts.append(f"## Handled by other sub-tasks (do not do these)\n{others}")
        return "\n\n".join(parts)

    def _builder_endpoints(self) -> list[str]:
        return [p.endpoint_id for p, tier in self.store.endpoints() if tier == "builder"]

    def _build(self, state: TaskState, shared: Workspace) -> bool:
        def status(task_id: str) -> str:
            return state.lanes.get(task_id, {}).get("status", "pending")

        pending = [t for t in state.subtasks if status(t["id"]) != "completed"]
        if not pending:
            return True
        self._stage(state, "build", "running")
        builders = self._builder_endpoints()
        running: dict = {}  # future -> task
        failures: list[str] = []
        stop = threading.Event()
        limit = max(1, min(int(self.store.config.max_parallel), 4))

        def work(task: dict, lane: dict) -> None:
            self.runner.run(state, lane, shared, BUILD_PROMPT)

        with ThreadPoolExecutor(max_workers=limit, thread_name_prefix="builder") as pool:
            while pending or running:
                for task in list(pending):
                    if self.cancel.is_set() or stop.is_set() or len(running) >= limit:
                        break
                    if any(status(d) != "completed" for d in task["depends_on"]):
                        continue
                    active = list(running.values())
                    # A task with unknown files runs alone; others need disjoint file sets.
                    if active and (not task["files"] or any(
                            not a["files"] or {f.lower() for f in a["files"]} & {f.lower() for f in task["files"]}
                            for a in active)):
                        continue
                    lane = self._lane(state, task["id"], task["title"], "builder",
                                      self._subtask_context(state, task))
                    with self.lock:
                        lane["files"] = list(dict.fromkeys(lane["files"] + task["files"]))
                        if builders and not lane["endpoint"]:  # spread sub-tasks across models
                            lane["endpoint"] = builders[state.subtasks.index(task) % len(builders)]
                        shared.claims.update({f: task["id"] for f in task["files"]})
                    running[pool.submit(work, task, lane)] = task
                    pending.remove(task)
                if not running:
                    break  # everything left is blocked or we were told to stop
                finished, _ = wait(list(running), return_when=FIRST_COMPLETED)
                for future in finished:
                    task = running.pop(future)
                    with self.lock:
                        for path in [p for p, owner in shared.claims.items() if owner == task["id"]]:
                            del shared.claims[path]
                    error = future.exception()
                    if error:
                        failures.append(f"{task['id']} {task['title']}: {error}")
                    elif status(task["id"]) != "completed":
                        failures.append(f"{task['id']} {task['title']}: "
                                        f"{state.lanes[task['id']]['error'] or 'stopped'}")

        if self.cancel.is_set():
            return False
        if failures or pending:
            blocked = [f"{t['id']} {t['title']}: waiting on a sub-task that did not finish" for t in pending]
            self._stage(state, "build", "failed")
            self._fail(state, "Some sub-tasks did not finish. Press Resume to retry only those.\n"
                       + "\n".join(failures + blocked))
            return False
        self._stage(state, "build", "completed")
        return True

    def _merge(self, state: TaskState, shared: Workspace) -> bool:
        project = Path(state.project)
        self._stage(state, "merge", "running")
        problems = check_changes(project, list(state.modified_files))
        summaries = "\n".join(f"- {t['title']}: {clip(state.lanes[t['id']]['result'], 900)}"
                              for t in state.subtasks)
        if len(state.subtasks) == 1 and not problems and "merge" not in state.lanes:
            # Nothing to reconcile: spending another model call would only waste tokens.
            self._finish(state, state.lanes["t1"]["result"], [])
            self._stage(state, "merge", "completed")
            return True
        context = (f"{self._context(state)}\n\n## Builder reports\n{summaries}\n\n"
                   f"## Local check failures\n{chr(10).join(problems) or 'none'}\n\n"
                   f"## Diffs\n{self.runner.compressor.diffs(state, budget=14_000) or 'none'}")
        if state.lanes.get("merge", {}).get("status") == "completed":
            del state.lanes["merge"]  # a previous pass left problems: start a fresh one
        lane = self._lane(state, "merge", "Merge and verify",
                          "architect" if problems else "builder", context)
        self.runner.run(state, lane, shared, MERGE_PROMPT, max_steps=16)
        if lane["status"] != "completed":
            if not self.cancel.is_set():
                self._fail(state, lane["error"] or "The merge step did not finish.")
            return False
        remaining = check_changes(project, list(state.modified_files))
        self._finish(state, lane["result"], remaining)
        self._stage(state, "merge", "failed" if remaining else "completed")
        return True

    def _finish(self, state: TaskState, summary: str, problems: list[str]) -> None:
        checked = f"{len(state.modified_files)} changed file(s)"
        if problems:
            with self.lock:
                state.result = summary
            self._fail(state, f"Checks still failing on {checked}:\n" + "\n".join(problems))
            return
        with self.lock:
            state.result, state.status = summary, "completed"
        if state.modified_files:
            self.emit("note", title="Verification", lane="merge",
                      text=f"Local checks found no syntax errors or conflict markers in {checked}. "
                           "This does not prove the code behaves correctly.")
