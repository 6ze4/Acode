"""Run shell commands with live output, timeouts, cancellation and process-tree cleanup."""
from __future__ import annotations

import os
import re
import signal
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable

IS_WINDOWS = os.name == "nt"
MAX_CAPTURE = 200_000

_DANGEROUS = [
    r"\brm\s+(-\w*[rf]\w*\s+)+", r"\b(rmdir|rd)\s+/s", r"\bdel\s+.*/[sq]\b",
    r"\bremove-item\b.*-recurse", r"\bformat\s+[a-z]:", r"\bmkfs\b", r"\bdiskpart\b",
    r"\bshutdown\b", r"\breg\s+(delete|add)\b", r"\bgit\s+push\b.*(--force|-f\b)",
    r"\bgit\s+reset\s+--hard", r"\bgit\s+clean\b", r"(curl|wget|iwr|irm).*\|\s*(sh|bash|iex|python)",
    r"\bsudo\b", r"\brunas\b", r">\s*/dev/sd",
]


def is_dangerous(command: str) -> bool:
    """Heuristic only: used to force a confirmation, never as a security boundary."""
    return any(re.search(pattern, command, re.IGNORECASE) for pattern in _DANGEROUS)


@dataclass
class CommandResult:
    command: str
    exit_code: int
    output: str
    duration: float
    timed_out: bool = False
    cancelled: bool = False

    def summary(self) -> str:
        state = "timed out" if self.timed_out else "cancelled" if self.cancelled else f"exit {self.exit_code}"
        return f"$ {self.command}\n[{state}, {self.duration:.1f}s]\n{self.output}"


def _decode(raw: bytes) -> str:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("oem" if IS_WINDOWS else "latin-1", errors="replace")


def _kill_tree(process: subprocess.Popen) -> None:
    if IS_WINDOWS:
        subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                       capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def run_command(
    command: str,
    cwd: Path,
    timeout: float = 120,
    on_output: Callable[[str], None] | None = None,
    cancel: threading.Event | None = None,
    hide_env: Iterable[str] = (),
) -> CommandResult:
    env = {k: v for k, v in os.environ.items() if k not in set(hide_env)}
    env.update(PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
    started = time.monotonic()
    options: dict = (
        {"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP}
        if IS_WINDOWS else {"start_new_session": True}
    )
    process = subprocess.Popen(
        command, shell=True, cwd=str(cwd), env=env, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **options,
    )
    chunks: list[str] = []
    size = 0

    def pump() -> None:
        nonlocal size
        assert process.stdout is not None
        for raw in iter(lambda: process.stdout.readline(4096), b""):
            line = _decode(raw).replace("\r\n", "\n")
            chunks.append(line)
            size += len(line)
            while size > MAX_CAPTURE and len(chunks) > 1:
                size -= len(chunks.pop(0))
            if on_output:
                on_output(line)

    reader = threading.Thread(target=pump, daemon=True)
    reader.start()
    timed_out = cancelled = False
    # Waiting on the reader too covers background children that keep the pipe open.
    while process.poll() is None or reader.is_alive():
        if cancel is not None and cancel.is_set():
            cancelled = True
        elif time.monotonic() - started > timeout:
            timed_out = True
        if cancelled or timed_out:
            _kill_tree(process)
            break
        time.sleep(0.05)
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
    reader.join(timeout=2)
    if not reader.is_alive() and process.stdout:
        process.stdout.close()
    return CommandResult(
        command=command,
        exit_code=process.returncode if process.returncode is not None else -1,
        output="".join(list(chunks)),
        duration=time.monotonic() - started,
        timed_out=timed_out,
        cancelled=cancelled,
    )
