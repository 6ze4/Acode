"""Local, token-free checks on changed files. Nothing from the project is executed."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import tomllib
from pathlib import Path

from lib.fsutil import read_text, safe_join

_CONFLICT = re.compile(r"^(<{7} |>{7} )", re.MULTILINE)


def check_file(path: Path) -> str | None:
    """Return a problem description, or None if the file passes (or has no checker)."""
    try:
        text = read_text(path)[0]
    except (OSError, ValueError):
        return None
    if _CONFLICT.search(text):
        return "contains merge conflict markers"
    suffix = path.suffix.lower()
    try:
        if suffix == ".py":
            compile(text, str(path), "exec", dont_inherit=True)
        elif suffix == ".json" and not path.name.startswith(("tsconfig", "jsconfig")) \
                and path.parent.name != ".vscode":
            json.loads(text)
        elif suffix == ".toml":
            tomllib.loads(text)
        elif suffix in (".js", ".mjs", ".cjs") and (node := shutil.which("node")):
            done = subprocess.run([node, "--check", str(path)], capture_output=True, text=True,
                                  errors="replace", timeout=30)  # parses only, never runs
            if done.returncode:
                return done.stderr.strip()[-500:]
    except SyntaxError as exc:
        return f"syntax error on line {exc.lineno}: {exc.msg}"
    except (ValueError, RecursionError) as exc:
        return f"parse error: {exc}"
    except (OSError, subprocess.TimeoutExpired):
        return None
    return None


def check_changes(project: Path, paths: list[str]) -> list[str]:
    problems = []
    for relative in paths:
        try:
            target = safe_join(Path(project), relative)
        except ValueError:
            continue
        if target.is_file() and (problem := check_file(target)):
            problems.append(f"{relative}: {problem}")
    return problems
