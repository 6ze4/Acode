"""Tools the model may call. Every file path is confined to the project folder.

`run_command` is NOT sandboxed: it runs with your user account, hence the approval step.
"""
from __future__ import annotations

import hashlib
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from code.checkpoint import CheckpointManager, TaskState
from code.compressor import unified_diff
from code.config import AppConfig
from code.skills import SkillLibrary
from lib import archive as archives
from lib.fsutil import read_text, safe_join, write_text
from lib.scanner import build_tree, iter_files, summarize_file
from lib.terminal import is_dangerous, run_command
from lib.tokens import clip

MAX_ORIGINAL = 200_000
MAX_READ = 24_000


def _tool(name: str, description: str, required: list[str], /, **properties) -> dict:
    return {"name": name, "description": description,
            "parameters": {"type": "object", "properties": properties, "required": required}}


_S = {"type": "string"}
_I = {"type": "integer"}
_B = {"type": "boolean"}
_LIST = {"type": "array", "items": {"type": "string"}}

TOOL_SCHEMAS = [
    _tool("list_tree", "Show the file tree of the project or a subfolder.", [], path=_S),
    _tool("summarize_file", "Line-numbered symbols of a file. Cheaper than reading it.", ["path"], path=_S),
    _tool("read_file", "Read a file or a line range. Re-reading returns only a diff or 'unchanged'.",
          ["path"], path=_S, start_line=_I, end_line=_I),
    _tool("search_text", "Regex search across project files.", ["pattern"], pattern=_S, path=_S),
    _tool("write_file", "Create or overwrite a file.", ["path", "content"], path=_S, content=_S),
    _tool("edit_file", "Replace exact text in a file. old_text must be unique unless replace_all.",
          ["path", "old_text", "new_text"], path=_S, old_text=_S, new_text=_S, replace_all=_B),
    _tool("delete_file", "Delete one file (asks the user).", ["path"], path=_S),
    _tool("run_command", "Run a shell command in the project folder. Non-interactive only.",
          ["command"], command=_S, timeout=_I),
    _tool("list_archive", "List entries of a .zip/.rar/.7z inside the project.", ["path"], path=_S),
    _tool("extract_archive", "Extract an archive in the project into a new empty folder.",
          ["path", "destination"], path=_S, destination=_S),
    _tool("create_archive", "Pack a project folder into a new .zip/.7z/.rar.",
          ["source", "output"], source=_S, output=_S),
    _tool("update_plan", "Record the plan and the immediate next step. This survives provider switches.",
          ["plan", "next_step"], plan=_LIST, next_step=_S),
    _tool("load_skill", "Load a skill's instructions by name.", ["name"], name=_S),
    _tool("read_archive_file", "Read one text file inside a .zip/.rar/.7z without extracting it all.",
          ["path", "entry"], path=_S, entry=_S),
]

READ_ONLY = ("list_tree", "summarize_file", "read_file", "search_text", "list_archive",
             "read_archive_file", "load_skill")


def schemas(names: tuple[str, ...] | None = None) -> list[dict]:
    return [t for t in TOOL_SCHEMAS if names is None or t["name"] in names]


@dataclass
class Workspace:
    """Shared by every lane of one task, so parallel builders cannot clobber each other."""
    checkpoints: CheckpointManager
    approval_lock: threading.Lock = field(default_factory=threading.Lock)
    command_lock: threading.Lock = field(default_factory=threading.Lock)
    claims: dict[str, str] = field(default_factory=dict)  # path -> lane id running right now


class ToolError(Exception):
    pass


class ToolExecutor:
    """One per lane. `names` limits which tools the lane may use."""

    def __init__(self, state: TaskState, lane: dict, shared: Workspace, config: AppConfig,
                 skills: SkillLibrary, approve: Callable[[str], bool],
                 on_output: Callable[[str], None], on_diff: Callable[[str, str], None],
                 cancel: threading.Event, hide_env: list[str], names: tuple[str, ...] | None = None):
        self.state, self.lane, self.shared = state, lane, shared
        self.config, self.skills = config, skills
        self._approve, self.on_output, self.on_diff = approve, on_output, on_diff
        self.cancel, self.hide_env = cancel, hide_env
        self.names = {t["name"] for t in schemas(names)}
        self.root = Path(state.project).resolve()
        self._seen: dict[str, str] = {}    # path -> text already present in the model's context
        self._hashes: dict[str, str] = {}  # path -> hash when this lane last saw or wrote it

    def forget_reads(self) -> None:
        """Call after history compression: the model no longer has those file contents."""
        self._seen.clear()

    def approve(self, question: str) -> bool:
        with self.shared.approval_lock:  # one dialog at a time
            return not self.cancel.is_set() and self._approve(question)

    @staticmethod
    def describe(name: str, args: dict) -> str:
        detail = args.get("command") or args.get("path") or args.get("output") \
            or args.get("pattern") or args.get("name") or ""
        return f"{name} {clip(str(detail), 160)}".strip()

    def execute(self, name: str, args: dict) -> tuple[str, bool]:
        """Return (result text, success). Errors go back to the model instead of crashing."""
        try:
            if "__invalid__" in args:
                raise ToolError("Arguments were not valid JSON (possibly cut off). Send smaller content.")
            if name not in self.names:
                raise ToolError(f"Tool not available here: {name}")
            return getattr(self, f"_{name}")(**args), True
        except TypeError as exc:
            return f"ERROR: bad arguments for {name}: {exc}", False
        except Exception as exc:
            return f"ERROR: {type(exc).__name__}: {exc}", False

    # ---- reading -------------------------------------------------------------
    def _path(self, path: str) -> Path:
        return safe_join(self.root, path)

    def _rel(self, path: Path) -> str:
        return path.relative_to(self.root).as_posix()

    def _list_tree(self, path: str = ".") -> str:
        return build_tree(self._path(path))

    def _summarize_file(self, path: str) -> str:
        return summarize_file(self._path(path))

    def _read_file(self, path: str, start_line: int | None = None, end_line: int | None = None) -> str:
        target = self._path(path)
        text = read_text(target)[0]
        key = self._rel(target)
        self._hashes[key] = self._hash(text)
        lines = text.split("\n")
        if start_line or end_line:
            first = max(int(start_line or 1), 1)
            chunk = lines[first - 1:int(end_line) if end_line else None]
            return clip("\n".join(f"{first + i}|{line}" for i, line in enumerate(chunk)), MAX_READ)
        previous = self._seen.get(key)
        if previous == text:
            return "(unchanged since you last read it)"
        if previous is not None:
            return "Changed since your last read:\n" + unified_diff(previous, text, key)
        if len(text) > MAX_READ:
            return (f"File is large ({len(lines)} lines). Use start_line/end_line.\n"
                    + summarize_file(target))
        self._seen[key] = text
        return "\n".join(f"{i}|{line}" for i, line in enumerate(lines, 1))

    def _read_archive_file(self, path: str, entry: str) -> str:
        return clip(archives.read_entry(self._path(path), entry), MAX_READ)

    def _search_text(self, pattern: str, path: str = ".") -> str:
        regex = re.compile(pattern)
        base = self._path(path)
        files = [base] if base.is_file() else iter_files(base)
        hits: list[str] = []
        for file in files:
            try:
                if file.stat().st_size > 1_000_000:
                    continue
                text = read_text(file)[0]
            except (OSError, ValueError):
                continue
            for number, line in enumerate(text.split("\n"), 1):
                if regex.search(line):
                    hits.append(f"{self._rel(file)}:{number}: {line.strip()[:200]}")
                    if len(hits) >= 80:
                        return "\n".join(hits + ["... (more matches)"])
        return "\n".join(hits) or "No matches."

    # ---- writing -------------------------------------------------------------
    def _current(self, target: Path) -> tuple[str | None, str, str]:
        if not target.exists():
            return None, "utf-8", "\n"
        return read_text(target)

    @staticmethod
    def _hash(text: str) -> str:
        return hashlib.sha1(text.encode("utf-8", "replace")).hexdigest()

    def _guard(self, key: str, before: str | None, whole_file: bool) -> None:
        """Refuse writes that would silently destroy another builder's work."""
        owner = self.shared.claims.get(key)
        if owner and owner != self.lane["id"]:
            raise ToolError(f"{key} is being edited by sub-task {owner}. Leave it alone and mention the "
                            "needed change in your final summary.")
        if whole_file and before is not None and key in self.state.modified_files \
                and self._hashes.get(key) != self._hash(before):
            raise ToolError(f"{key} changed since you last saw it. Read it again, then keep those changes.")

    def _remember(self, key: str, before: str | None, action: str) -> None:
        entry = self.state.modified_files.get(key)
        if entry is None:
            keep = before if before is not None and len(before) <= MAX_ORIGINAL else None
            if before is not None and keep is None:
                action = "modified (large)"
            self.state.modified_files[key] = {"action": action, "original": keep}
        elif action == "deleted":
            entry["action"] = "deleted"
        elif entry["action"] == "deleted":
            entry["action"] = "modified"
        if key not in self.lane["files"]:
            self.lane["files"].append(key)

    def _save(self, target: Path, before: str | None, after: str, encoding: str, newline: str,
              full_content_known: bool) -> str:
        key = self._rel(target)
        write_text(target, after, encoding, newline)
        self._remember(key, before, "created" if before is None else "modified")
        normal = after.replace("\r\n", "\n")
        self._hashes[key] = self._hash(normal)
        # Only treat the file as "in context" if the model has seen all of it.
        if full_content_known or key in self._seen:
            self._seen[key] = normal
        diff = unified_diff(before, normal, key, 6000)
        self.on_diff(key, diff)
        return f"Saved {key} (#{self._hashes[key][:8]}).\n{clip(diff, 2000)}"

    def _write_file(self, path: str, content: str) -> str:
        target = self._path(path)
        with self.shared.checkpoints.lock:
            before, encoding, newline = self._current(target)
            self._guard(self._rel(target), before, whole_file=True)
            return self._save(target, before, content, encoding, newline, True)

    def _edit_file(self, path: str, old_text: str, new_text: str, replace_all: bool = False) -> str:
        target = self._path(path)
        with self.shared.checkpoints.lock:
            before, encoding, newline = self._current(target)
            if before is None:
                raise ToolError(f"File does not exist: {path}")
            self._guard(self._rel(target), before, whole_file=False)
            old, new = old_text.replace("\r\n", "\n"), new_text.replace("\r\n", "\n")
            count = before.count(old) if old else 0
            if count == 0:
                raise ToolError("old_text was not found. Read the file again and copy it exactly.")
            if count > 1 and not replace_all:
                raise ToolError(f"old_text appears {count} times. Add context or set replace_all.")
            return self._save(target, before, before.replace(old, new), encoding, newline, False)

    def _delete_file(self, path: str) -> str:
        target = self._path(path)
        if not target.is_file():
            raise ToolError(f"Not a file: {path}")
        key = self._rel(target)
        if not self.approve(f"Delete file:\n{key}"):
            raise ToolError("The user declined.")
        with self.shared.checkpoints.lock:
            try:
                before = read_text(target)[0]
            except ValueError:
                before = None
            self._guard(key, before, whole_file=True)
            target.unlink()
            self._remember(key, before, "deleted")
        self.on_diff(key, unified_diff(before, None, key, 6000))
        return f"Deleted {key}"

    # ---- commands and archives ------------------------------------------------
    def _run_command(self, command: str, timeout: int | None = None) -> str:
        if self.config.command_approval != "auto" or is_dangerous(command):
            if not self.approve(f"Run command in {self.root}:\n\n{command}"):
                raise ToolError("The user declined to run this command.")
        with self.shared.command_lock:  # builds and tests must not overlap
            self.on_output(f"$ {command}\n")
            result = run_command(command, self.root, min(float(timeout or self.config.command_timeout), 1800),
                                 self.on_output, self.cancel, self.hide_env)
        self.on_output(f"[exit {result.exit_code}]\n")
        return clip(result.summary(), 8000)

    def _list_archive(self, path: str) -> str:
        entries = archives.list_archive(self._path(path))
        lines = [f"{name} ({size} B)" for name, size in entries[:300]]
        return "\n".join(lines + ([f"... {len(entries) - 300} more"] if len(entries) > 300 else []))

    def _extract_archive(self, path: str, destination: str) -> str:
        target = self._path(destination)
        files = archives.extract_archive(self._path(path), target)
        return f"Extracted {len(files)} files to {self._rel(target)}\n" + build_tree(target, 100)

    def _create_archive(self, source: str, output: str) -> str:
        target = self._path(output)
        if target.exists() and not self.approve(f"Overwrite existing archive:\n{self._rel(target)}"):
            raise ToolError("The user declined to overwrite the archive.")
        archives.create_archive(self._path(source), target)
        return f"Created {self._rel(target)} ({target.stat().st_size} bytes)"

    # ---- agent state -----------------------------------------------------------
    def _update_plan(self, plan: list[str], next_step: str) -> str:
        with self.shared.checkpoints.lock:
            self.lane["plan"] = [str(item) for item in plan][:30]
            self.lane["next_step"] = str(next_step)
        return "Plan saved."

    def _load_skill(self, name: str) -> str:
        skill = self.skills.all().get(name)
        if skill is None:
            raise ToolError(f"No skill named {name}. Available:\n{self.skills.index()}")
        return skill.body
