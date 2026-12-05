"""Project tree scanning and symbol skeletons, so the model sees structure instead of full files."""
from __future__ import annotations

import ast
import os
import re
from pathlib import Path

from lib.fsutil import read_text

IGNORED_DIRS = {
    ".git", ".hg", ".svn", "__pycache__", "node_modules", ".venv", "venv", "env", "dist", "build",
    ".idea", ".vs", ".mypy_cache", ".pytest_cache", ".ruff_cache", "target", "bin", "obj", ".next",
}
CODE_SUFFIXES = {
    ".py", ".js", ".jsx", ".ts", ".tsx", ".java", ".cs", ".go", ".rs", ".c", ".h", ".cpp", ".hpp",
    ".php", ".rb", ".kt", ".swift", ".md",
}

_PATTERNS = re.compile(
    r"^\s*(?:export\s+)?(?:default\s+)?(?:pub(?:\([^)]*\))?\s+)?(?:public\s+|private\s+|protected\s+|internal\s+)?"
    r"(?:static\s+|abstract\s+|async\s+)*"
    r"(?:(?:function|class|interface|struct|enum|trait|impl|fn|func|type|def|module)\b[^{;=]*"
    r"|const\s+\w+\s*=\s*(?:async\s*)?\([^)]*\)\s*=>)"
)


def iter_files(root: Path, limit: int = 5000):
    """Yield project files (sorted, ignoring dependency and build folders)."""
    count = 0
    for current, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in IGNORED_DIRS and not d.startswith(".extract-"))
        for name in sorted(files):
            path = Path(current) / name
            if path.is_symlink():
                continue
            yield path
            count += 1
            if count >= limit:
                return


def build_tree(root: Path, max_entries: int = 300) -> str:
    root = Path(root)
    lines: list[str] = []
    seen_dirs: set[Path] = set()
    for path in iter_files(root):
        relative = path.relative_to(root)
        for depth in range(1, len(relative.parts)):
            folder = Path(*relative.parts[:depth])
            if folder not in seen_dirs:
                seen_dirs.add(folder)
                lines.append("  " * (depth - 1) + folder.name + "/")
        size = path.stat().st_size
        label = f"{size} B" if size < 1024 else f"{size / 1024:.1f} KB"
        lines.append("  " * (len(relative.parts) - 1) + f"{relative.name} ({label})")
        if len(lines) >= max_entries:
            lines.append("... (tree truncated; use list_tree on a subfolder)")
            break
    return "\n".join(lines) or "(empty project)"


def _python_symbols(source: str) -> list[str]:
    symbols: list[str] = []

    def visit(node: ast.AST, depth: int) -> None:
        for child in getattr(node, "body", []):
            pad = "  " * depth
            if isinstance(child, ast.ClassDef):
                bases = ", ".join(ast.unparse(b) for b in child.bases)
                symbols.append(f"{pad}L{child.lineno} class {child.name}({bases})")
                visit(child, depth + 1)
            elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                prefix = "async def" if isinstance(child, ast.AsyncFunctionDef) else "def"
                symbols.append(f"{pad}L{child.lineno} {prefix} {child.name}({ast.unparse(child.args)})")

    visit(ast.parse(source), 0)
    return symbols


def summarize_file(path: Path, max_symbols: int = 80) -> str:
    """Return line-numbered symbol names for one file."""
    try:
        if Path(path).stat().st_size > 1_000_000:
            return "(file too large to summarise)"
        text, _, _ = read_text(path)
    except (OSError, ValueError):
        return "(binary or unreadable)"
    suffix = Path(path).suffix.lower()
    symbols: list[str] = []
    if suffix == ".py":
        try:
            symbols = _python_symbols(text)
        except (SyntaxError, ValueError, RecursionError):
            symbols = ["(Python syntax error: file does not parse)"]
    else:
        for number, line in enumerate(text.splitlines(), 1):
            if suffix == ".md":
                if line.startswith("#"):
                    symbols.append(f"L{number} {line.strip()}")
            elif len(line) < 300 and _PATTERNS.match(line):
                symbols.append(f"L{number} {line.strip().rstrip('{').strip()}")
    if len(symbols) > max_symbols:
        symbols = symbols[:max_symbols] + [f"... {len(symbols) - max_symbols} more"]
    header = f"{len(text.splitlines())} lines"
    return "\n".join([header, *symbols])


def project_skeleton(root: Path, priority: list[str] | None = None, budget_chars: int = 8000) -> str:
    """Symbol summaries for as many code files as fit; `priority` files come first."""
    root = Path(root)
    wanted = [root / p for p in (priority or []) if (root / p).is_file()]
    others = [p for p in iter_files(root, 800) if p.suffix.lower() in CODE_SUFFIXES and p not in wanted]
    parts: list[str] = []
    used = 0
    for path in wanted + others:
        if path.suffix.lower() not in CODE_SUFFIXES:
            continue
        block = f"## {path.relative_to(root).as_posix()}\n{summarize_file(path, 40)}"
        if used + len(block) > budget_chars:
            break
        parts.append(block)
        used += len(block)
    return "\n".join(parts) or "(no code symbols)"
