"""Offline token estimation (roughly 4 ASCII characters or 1 non-ASCII character per token)."""
from __future__ import annotations

import json
from typing import Any


def estimate_tokens(value: Any) -> int:
    if value is None:
        return 0
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    non_ascii = sum(1 for ch in text if ord(ch) > 127)
    return (len(text) - non_ascii) // 4 + non_ascii + 1


def clip(text: str, limit: int) -> str:
    """Keep the head and tail of long text; the middle is rarely the useful part."""
    if len(text) <= limit:
        return text
    head = limit * 2 // 3
    tail = limit - head
    return f"{text[:head]}\n... [{len(text) - limit} characters omitted] ...\n{text[-tail:]}"
