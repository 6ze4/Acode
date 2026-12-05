"""Append-only JSONL session logs in data/logs, with API keys redacted."""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Callable, Iterable


class SessionLog:
    def __init__(self, log_dir: Path, secrets: Callable[[], Iterable[str]] = lambda: ()):
        log_dir = Path(log_dir)
        log_dir.mkdir(parents=True, exist_ok=True)
        self.path = log_dir / f"session-{time.strftime('%Y%m%d-%H%M%S')}.jsonl"
        self._secrets = secrets
        self._lock = threading.Lock()

    def write(self, kind: str, payload: dict) -> None:
        line = json.dumps({"time": time.strftime("%Y-%m-%dT%H:%M:%S"), "kind": kind, **payload},
                          ensure_ascii=False, default=str)
        for secret in self._secrets():
            line = line.replace(secret, "***")
        with self._lock, open(self.path, "a", encoding="utf-8") as handle:
            handle.write(line + "\n")
