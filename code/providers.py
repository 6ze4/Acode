"""Multi-provider API layer: one neutral message format, two wire formats.

Neutral messages:
  {"role": "user", "content": str}
  {"role": "assistant", "content": str, "tool_calls": [{"id", "name", "arguments": dict}]}
  {"role": "tool", "tool_call_id": str, "name": str, "content": str}
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

import httpx

from code.config import ProviderConfig


class ProviderError(Exception):
    """Any failure of a provider request. `kind` drives the failover cooldown."""

    def __init__(self, kind: str, message: str, status: int | None = None, retry_after: float | None = None):
        super().__init__(message)
        self.kind, self.status, self.retry_after = kind, status, retry_after

    def describe(self) -> str:
        code = f"HTTP {self.status} " if self.status else ""
        return f"{code}{self.kind.replace('_', ' ')}: {self}"


@dataclass
class Reply:
    text: str = ""
    tool_calls: list[dict] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    truncated: bool = False
    raw_blocks: list | None = None  # Anthropic content blocks, replayed to the same model only
    reasoning: str = ""             # OpenAI-compatible reasoning models want this echoed back


def classify_status(status: int) -> str:
    if status == 402:
        return "quota_exhausted"
    if status == 429:
        return "rate_limited"
    if status in (401, 403):
        return "auth_failed"
    if status in (408, 504):
        return "timeout"
    if status >= 500:
        return "server_error"
    return "request_rejected"


def to_openai(system: str, messages: list[dict], model: str = "") -> list[dict]:
    wire: list[dict] = [{"role": "system", "content": system}]
    for message in messages:
        if message["role"] == "assistant":
            item: dict = {"role": "assistant", "content": message.get("content") or ""}
            if message.get("tool_calls"):
                item["tool_calls"] = [
                    {"id": c["id"], "type": "function",
                     "function": {"name": c["name"], "arguments": json.dumps(c["arguments"])}}
                    for c in message["tool_calls"]]
            if message.get("reasoning_content") and message.get("raw_model") == model:
                item["reasoning_content"] = message["reasoning_content"]
            wire.append(item)
        elif message["role"] == "tool":
            wire.append({"role": "tool", "tool_call_id": message["tool_call_id"], "content": message["content"]})
        else:
            wire.append({"role": "user", "content": message["content"]})
    return wire


def _tool_id(value: str) -> str:
    """Anthropic only accepts [A-Za-z0-9_-] in tool ids; other providers are looser."""
    return re.sub(r"[^A-Za-z0-9_-]", "_", value)


def to_anthropic(messages: list[dict], model: str) -> list[dict]:
    wire: list[dict] = []

    def push(role: str, blocks: list) -> None:
        if wire and wire[-1]["role"] == role:
            wire[-1]["content"].extend(blocks)
        else:
            wire.append({"role": role, "content": list(blocks)})

    for message in messages:
        if message["role"] == "assistant":
            if message.get("raw_blocks") and message.get("raw_model") == model:
                push("assistant", message["raw_blocks"])
                continue
            blocks = [{"type": "text", "text": message["content"]}] if message.get("content") else []
            blocks += [{"type": "tool_use", "id": _tool_id(c["id"]), "name": c["name"], "input": c["arguments"]}
                       for c in message.get("tool_calls", [])]
            push("assistant", blocks or [{"type": "text", "text": "(no reply)"}])
        elif message["role"] == "tool":
            push("user", [{"type": "tool_result", "tool_use_id": _tool_id(message["tool_call_id"]),
                           "content": message["content"] or "(empty)"}])
        else:
            push("user", [{"type": "text", "text": message["content"]}])
    return wire


def _parse_arguments(raw) -> dict:
    if isinstance(raw, dict):
        return raw
    try:
        value = json.loads(raw or "{}")
        return value if isinstance(value, dict) else {"__invalid__": str(raw)[:500]}
    except json.JSONDecodeError:
        return {"__invalid__": str(raw)[:500]}


class ProviderClient:
    """Stateless HTTP client; `transport` exists so tests can run without a network."""

    def __init__(self, transport: httpx.BaseTransport | None = None):
        self._transport = transport

    def _request(self, provider: ProviderConfig, method: str, path: str, body: dict | None = None) -> dict:
        url = provider.base_url.rstrip("/") + path
        key = provider.resolved_key()
        if provider.kind == "anthropic":
            headers = {"x-api-key": key, "anthropic-version": "2023-06-01"}
        else:
            headers = {"Authorization": f"Bearer {key}"} if key else {}
        timeout = httpx.Timeout(provider.timeout, connect=15.0)
        try:
            with httpx.Client(timeout=timeout, transport=self._transport) as client:
                response = client.request(method, url, headers=headers, json=body)
        except httpx.TimeoutException as exc:
            raise ProviderError("timeout", f"request to {provider.name} timed out") from exc
        except (httpx.HTTPError, httpx.InvalidURL, UnicodeError) as exc:
            raise ProviderError("connection_error", f"{type(exc).__name__}: {exc}"[:300]) from exc

        if response.status_code >= 400:
            try:
                retry_after = float(response.headers.get("retry-after", ""))
            except ValueError:
                retry_after = None
            raise ProviderError(classify_status(response.status_code), response.text[:400],
                                response.status_code, retry_after)
        try:
            data = response.json()
        except ValueError as exc:
            raise ProviderError("bad_response", "response was not JSON", response.status_code) from exc
        if not isinstance(data, dict) or data.get("error"):
            raise ProviderError("server_error", str(data)[:400], response.status_code)
        return data

    def list_models(self, provider: ProviderConfig) -> list[str]:
        data = self._request(provider, "GET", "/models")
        return sorted(item["id"] for item in data.get("data", []) if "id" in item)

    def complete(self, provider: ProviderConfig, system: str, messages: list[dict], tools: list[dict]) -> Reply:
        try:
            if provider.kind == "anthropic":
                return self._anthropic(provider, system, messages, tools)
            return self._openai(provider, system, messages, tools)
        except (KeyError, IndexError, TypeError, AttributeError) as exc:
            raise ProviderError("bad_response", f"unexpected response shape: {exc!r}") from exc

    def _openai(self, provider, system, messages, tools) -> Reply:
        body = {"model": provider.model, "messages": to_openai(system, messages, provider.model),
                provider.max_tokens_param: provider.max_output_tokens}
        if tools:
            body["tools"] = [{"type": "function", "function": t} for t in tools]
        data = self._request(provider, "POST", "/chat/completions", body)
        choice = data["choices"][0]
        message = choice["message"]
        usage = data.get("usage") or {}
        calls = [{"id": c.get("id") or f"call_{i}", "name": c["function"]["name"],
                  "arguments": _parse_arguments(c["function"].get("arguments"))}
                 for i, c in enumerate(message.get("tool_calls") or [])]
        reply = Reply(message.get("content") or "", calls, usage.get("prompt_tokens", 0),
                      usage.get("completion_tokens", 0), choice.get("finish_reason") == "length")
        # Some reasoning models require this field to be echoed back during tool loops.
        if message.get("reasoning_content"):
            reply.reasoning = message["reasoning_content"]
        if not reply.text and not calls and not reply.truncated:
            raise ProviderError("bad_response", "empty reply")
        return reply

    def _anthropic(self, provider, system, messages, tools) -> Reply:
        body = {"model": provider.model, "system": system, "max_tokens": provider.max_output_tokens,
                "messages": to_anthropic(messages, provider.model)}
        if tools:
            body["tools"] = [{"name": t["name"], "description": t["description"],
                              "input_schema": t["parameters"]} for t in tools]
        data = self._request(provider, "POST", "/messages", body)
        blocks = data["content"]
        usage = data.get("usage") or {}
        calls = [{"id": b["id"], "name": b["name"], "arguments": _parse_arguments(b.get("input"))}
                 for b in blocks if b["type"] == "tool_use"]
        text = "\n".join(b["text"] for b in blocks if b["type"] == "text")
        if data.get("stop_reason") == "refusal":
            raise ProviderError("request_rejected", "the model declined this request")
        if not text and not calls and data.get("stop_reason") == "end_turn":
            text = "(finished)"  # a legitimately empty closing turn, not a failure
        reply = Reply(
            text, calls,
            usage.get("input_tokens", 0) + usage.get("cache_read_input_tokens", 0)
            + usage.get("cache_creation_input_tokens", 0),
            usage.get("output_tokens", 0), data.get("stop_reason") == "max_tokens", blocks)
        if not text and not calls and not reply.truncated:
            raise ProviderError("bad_response", "empty reply")
        return reply
