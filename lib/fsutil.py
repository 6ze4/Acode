"""Filesystem helpers: safe path resolution, atomic writes, text decoding."""
from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path
from typing import Any


class PathEscapeError(ValueError):
    """Raised when a path would leave the directory it must stay inside."""


def safe_join(root: Path, relative: str) -> Path:
    """Resolve `relative` against `root`, refusing anything outside `root`."""
    root = Path(root).resolve()
    candidate = (root / (relative or ".")).resolve()
    if candidate != root and not candidate.is_relative_to(root):
        raise PathEscapeError(f"Path is outside the project folder: {relative}")
    return candidate


def atomic_write_bytes(path: Path, data: bytes) -> None:
    """Write through a temporary file so a crash never leaves a half-written file."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = path.stat().st_mode if path.exists() else None
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".acode-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        if mode is not None:
            os.chmod(tmp, mode)
        for attempt in range(5):
            try:
                os.replace(tmp, path)
                break
            except PermissionError:  # Windows: antivirus or indexer holds the file
                if attempt == 4:
                    raise
                time.sleep(0.1 * (attempt + 1))
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def write_json(path: Path, value: Any) -> None:
    atomic_write_bytes(path, json.dumps(value, indent=2, ensure_ascii=False).encode("utf-8"))


def read_json(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return default


def read_text(path: Path) -> tuple[str, str, str]:
    """Return (text with LF newlines, encoding, original newline). Rejects binary files."""
    raw = Path(path).read_bytes()
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        encoding = "utf-16"
    elif b"\x00" in raw[:8192]:
        raise ValueError(f"{Path(path).name} looks like a binary file")
    elif raw.startswith(b"\xef\xbb\xbf"):
        encoding = "utf-8-sig"
    else:
        encoding = "utf-8"
    try:
        text = raw.decode(encoding)
    except UnicodeDecodeError:
        encoding = "cp1252"
        text = raw.decode(encoding)  # raises rather than silently corrupting bytes
    newline = "\r\n" if "\r\n" in text else "\n"
    return text.replace("\r\n", "\n"), encoding, newline


def write_text(path: Path, text: str, encoding: str = "utf-8", newline: str = "\n") -> None:
    normalized = text.replace("\r\n", "\n")
    if newline != "\n":
        normalized = normalized.replace("\n", newline)
    atomic_write_bytes(path, normalized.encode(encoding))
