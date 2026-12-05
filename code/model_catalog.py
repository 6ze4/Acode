"""Group model ids by maker and guess a tier for each. Pure functions, no network.

Both are heuristics based on naming conventions; the UI lets the user override the tier.
"""
from __future__ import annotations

import re

TIERS = ("architect", "builder", "scout")

VENDORS: list[tuple[str, str]] = [
    ("Anthropic / Claude", r"claude|anthropic"),
    ("OpenAI / GPT", r"gpt|chatgpt|openai|codex|(?<![a-z0-9])o[1-9](?![a-z0-9])"),
    ("Google / Gemini", r"gemini|gemma|google"),
    ("DeepSeek", r"deepseek"),
    ("Meta / Llama", r"llama|(?<![a-z])meta(?![a-z])"),
    ("Qwen", r"qwen|qwq"),
    ("Mistral", r"mistral|mixtral|codestral|devstral|ministral|magistral|pixtral"),
    ("Moonshot / Kimi", r"kimi|moonshot"),
    ("Zhipu / GLM", r"glm|zhipu|(?<![a-z])z-ai"),
]
OTHER = "Other / Custom"

_NOT_CHAT = re.compile(r"embed|whisper|(?<![a-z])tts|dall-e|moderation|rerank|transcri|realtime|"
                       r"(?<![a-z])audio|(?<![a-z])image|(?<![a-z])sora|(?<![a-z])veo")
_SCOUT = {"haiku", "mini", "nano", "flash", "lite", "small", "instant", "tiny", "turbo", "air",
          "scout", "fast", "1b", "3b", "7b", "8b"}
_ARCHITECT = {"opus", "fable", "mythos", "pro", "reasoner", "reasoning", "thinking", "max", "large",
              "ultra", "heavy", "r1", "o1", "o3", "405b"}


def _earliest_vendor(text: str) -> str | None:
    hits = [(match.start(), name) for name, pattern in VENDORS if (match := re.search(pattern, text))]
    return min(hits)[1] if hits else None


def vendor_of(model_id: str) -> str:
    """The model name wins over the route prefix: `groq/llama-3` is a Llama model."""
    lowered = model_id.lower()
    base = lowered.rsplit("/", 1)[-1]
    return _earliest_vendor(base) or _earliest_vendor(lowered) or OTHER


def is_chat_model(model_id: str) -> bool:
    return not _NOT_CHAT.search(model_id.lower())


def detect_tier(model_id: str) -> str:
    # Whole tokens only, so "gemini" does not count as "mini".
    tokens = set(re.split(r"[-_./:@ ]+", model_id.lower()))
    if tokens & _SCOUT:
        return "scout"
    if tokens & _ARCHITECT:
        return "architect"
    return "builder"


def categorize(model_ids: list[str]) -> list[dict]:
    """[{vendor, models: [{id, tier}]}] in the fixed vendor order, non-chat models removed."""
    groups: dict[str, list[dict]] = {}
    for model_id in sorted(set(model_ids), key=str.lower):
        if is_chat_model(model_id):
            groups.setdefault(vendor_of(model_id), []).append({"id": model_id, "tier": detect_tier(model_id)})
    order = [name for name, _ in VENDORS] + [OTHER]
    return [{"vendor": name, "models": groups[name]} for name in order if name in groups]
