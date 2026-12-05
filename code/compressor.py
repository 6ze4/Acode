"""Context compression: replace a lane's long history with a brief and a State Digest.

Computed locally, so it costs no API tokens and works when a provider is unreachable.
"""
from __future__ import annotations

import difflib
from pathlib import Path

from code.checkpoint import TaskState
from lib.fsutil import read_text, safe_join
from lib.scanner import build_tree, project_skeleton
from lib.tokens import clip, estimate_tokens


def unified_diff(before: str | None, after: str | None, path: str, limit: int = 4000) -> str:
    lines = difflib.unified_diff(
        (before or "").splitlines(), (after or "").splitlines(),
        f"a/{path}" if before is not None else "/dev/null",
        f"b/{path}" if after is not None else "/dev/null", lineterm="", n=2)
    return clip("\n".join(lines), limit) or "(no textual change)"


class ContextCompressor:
    def state_digest(self, state: TaskState, lane: dict) -> str:
        done = lane["completed_steps"]
        shown = done[-30:]
        if len(done) > len(shown):
            shown = [f"({len(done) - len(shown)} earlier steps omitted)"] + shown
        changed = ", ".join(f"{p} ({i['action']})" for p, i in state.modified_files.items()) or "none"
        current = [f"Files changed in this task so far: {changed}"]
        if lane["plan"]:
            current.append("Plan:\n" + "\n".join(f"  {item}" for item in lane["plan"]))
        if lane["pending_call"]:
            current.append(f"WARNING: `{lane['pending_call']['summary']}` was interrupted; check whether it "
                           "took effect before repeating it.")
        return "\n".join([
            "### Goal", lane["title"],
            "### Completed Work", "\n".join(f"- {s}" for s in shown) or "- nothing yet",
            "### Current State", "\n".join(current),
            "### Next Step", lane["next_step"],
        ])

    def diffs(self, state: TaskState, paths: list[str] | None = None, budget: int = 12_000) -> str:
        root = Path(state.project)
        parts: list[str] = []
        used = 0
        for path, info in list(state.modified_files.items()):
            if paths and path not in paths:
                continue
            try:
                target = safe_join(root, path)
                after = read_text(target)[0] if target.is_file() else None
            except (OSError, ValueError):
                continue
            if info.get("original") is None and info["action"] not in ("created", "deleted"):
                continue  # original was not captured (binary or very large)
            block = unified_diff(info.get("original"), after, path, 3000)
            if used + len(block) > budget:
                parts.append(f"(diff for {path} omitted; read the file if needed)")
                continue
            parts.append(block)
            used += len(block)
        return "\n".join(parts)

    def build_brief(self, state: TaskState, lane: dict) -> str:
        """The single message that lets any model continue a lane from where it stopped."""
        sections = [
            lane["context"],
            "---\nThis work is already in progress. Do not restart it or redo completed work. "
            "Continue from Next Step.",
            "## State Digest", self.state_digest(state, lane),
        ]
        if lane["workspace"]:
            root = Path(state.project)
            sections += ["## Project tree", build_tree(root, 120),
                         "## Symbol skeleton", project_skeleton(root, lane["files"], 5000)]
            diffs = self.diffs(state, lane["files"] or None)
            if diffs:
                sections += ["## Changes so far (diffs)", diffs]
        if lane["recent_results"]:
            sections += ["## Most recent tool results",
                         "\n\n".join(clip(r, 2500) for r in lane["recent_results"])]
        return "\n\n".join(sections)

    def compress(self, state: TaskState, lane: dict, force: bool = False) -> int:
        """Rewrite the lane history and return estimated tokens saved.

        `force` rebuilds even if not smaller (handover and resume), because a plain text
        brief is valid for every provider while a foreign tool history may not be.
        """
        before = estimate_tokens(lane["messages"])
        if not lane["completed_steps"] and not lane["pending_call"] and len(lane["messages"]) == 1:
            return 0  # nothing has happened yet
        messages = [{"role": "user", "content": self.build_brief(state, lane)}]
        saved = before - estimate_tokens(messages)
        if saved <= 0 and not force:
            return 0
        lane["messages"] = messages
        return max(saved, 0)
