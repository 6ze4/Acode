"""Configuration model persisted in data/config.json (version 2, migrates version 1)."""
from __future__ import annotations

import os
import threading
from dataclasses import asdict, dataclass, field, fields, replace
from pathlib import Path

from code.model_catalog import TIERS, detect_tier
from lib.fsutil import read_json, write_json

APPROVAL_MODES = ("ask", "auto")
RUN_MODES = ("auto", "solo")


@dataclass
class ProviderConfig:
    name: str
    kind: str = "openai"            # "openai" (any compatible endpoint) or "anthropic"
    base_url: str = ""
    api_key: str = ""
    api_key_env: str = ""           # used when api_key is empty
    model: str = ""                 # filled per endpoint from the selected model slot
    priority: int = 100             # lower number = tried first
    enabled: bool = False
    max_output_tokens: int = 8192
    context_window: int = 128_000
    timeout: float = 180.0          # read timeout in seconds
    max_tokens_param: str = "max_tokens"  # OpenAI's own API wants "max_completion_tokens"
    models_cache: list[str] = field(default_factory=list)  # last fetched /models result

    def resolved_key(self) -> str:
        return self.api_key or (os.environ.get(self.api_key_env, "") if self.api_key_env else "")

    def usable(self) -> bool:
        local = "localhost" in self.base_url or "127.0.0.1" in self.base_url
        return bool(self.enabled and self.base_url and (self.resolved_key() or local))

    @property
    def endpoint_id(self) -> str:
        return f"{self.name}::{self.model}"


@dataclass
class ModelSlot:
    """One activated model and the tier it serves."""
    provider: str
    model: str
    tier: str = "builder"


@dataclass
class ProjectSettings:
    failover_enabled: bool = True


def default_providers() -> list[ProviderConfig]:
    return [
        ProviderConfig("Anthropic", "anthropic", "https://api.anthropic.com/v1",
                       api_key_env="ANTHROPIC_API_KEY", priority=1, context_window=200_000),
        ProviderConfig("OpenAI", "openai", "https://api.openai.com/v1", api_key_env="OPENAI_API_KEY",
                       priority=2, max_tokens_param="max_completion_tokens"),
        ProviderConfig("DeepSeek", "openai", "https://api.deepseek.com",
                       api_key_env="DEEPSEEK_API_KEY", priority=3),
        ProviderConfig("OpenRouter", "openai", "https://openrouter.ai/api/v1",
                       api_key_env="OPENROUTER_API_KEY", priority=4),
        ProviderConfig("Local", "openai", "http://localhost:11434/v1", priority=5, context_window=32_000),
    ]


@dataclass
class AppConfig:
    version: int = 2
    providers: list[ProviderConfig] = field(default_factory=default_providers)
    slots: list[ModelSlot] = field(default_factory=list)
    projects: dict[str, ProjectSettings] = field(default_factory=dict)
    theme: str = "light"
    command_approval: str = "ask"
    command_timeout: float = 180.0
    compress_threshold_tokens: int = 40_000
    max_steps: int = 60
    run_mode: str = "auto"
    max_parallel: int = 2
    last_project: str = ""
    recent_projects: list[str] = field(default_factory=list)


def _known(cls, data: dict) -> dict:
    names = {f.name for f in fields(cls)}
    return {k: v for k, v in data.items() if k in names}


class ConfigStore:
    def __init__(self, data_dir: Path):
        self.data_dir = Path(data_dir)
        self.path = self.data_dir / "config.json"
        self.lock = threading.RLock()
        self.config = self._load()

    def _load(self) -> AppConfig:
        raw = read_json(self.path)
        if raw is None:
            config = AppConfig()
            self.config = config
            self.save()
            return config
        values = _known(AppConfig, raw)
        values["providers"] = [ProviderConfig(**_known(ProviderConfig, p)) for p in raw.get("providers", [])]
        values["slots"] = [ModelSlot(**_known(ModelSlot, s)) for s in raw.get("slots", [])]
        values["projects"] = {k: ProjectSettings(**_known(ProjectSettings, v))
                              for k, v in raw.get("projects", {}).items()}
        config = AppConfig(**values)
        if raw.get("version", 1) < 2:  # v1 had one model per provider
            config.slots = [ModelSlot(p.name, p.model, detect_tier(p.model))
                            for p in config.providers if p.enabled and p.model]
            config.version = 2
        config.slots = [s for s in config.slots if s.tier in TIERS]
        if config.command_approval not in APPROVAL_MODES:
            config.command_approval = "ask"
        if config.run_mode not in RUN_MODES:
            config.run_mode = "auto"
        return config

    def save(self) -> None:
        with self.lock:
            write_json(self.path, asdict(self.config))
            if os.name != "nt":
                os.chmod(self.path, 0o600)

    def project(self, root: Path) -> ProjectSettings:
        key = os.path.normcase(str(Path(root).resolve()))
        return self.config.projects.setdefault(key, ProjectSettings())

    def remember_project(self, root: Path) -> None:
        value = str(Path(root).resolve())
        self.config.last_project = value
        others = [p for p in self.config.recent_projects if p != value]
        self.config.recent_projects = [value, *others][:8]
        self.save()

    def endpoints(self) -> list[tuple[ProviderConfig, str]]:
        """Every usable (provider-with-model, tier), best provider priority first."""
        providers = {p.name: p for p in self.config.providers if p.usable()}
        found = [(replace(providers[s.provider], model=s.model), s.tier)
                 for s in self.config.slots if s.provider in providers and s.model]
        return sorted(found, key=lambda pair: pair[0].priority)  # stable: keeps slot order

    def secrets(self) -> list[str]:
        return [key for p in self.config.providers if len(key := p.resolved_key()) >= 6]

    def secret_env_names(self) -> list[str]:
        return [p.api_key_env for p in self.config.providers if p.api_key_env]
