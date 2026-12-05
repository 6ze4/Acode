"""Tier-aware auto-failover with cooldowns. Safe to call from several builder threads.

Order of candidates for a request in tier T:
  1. the endpoint this lane is already using (if it belongs to T or is a working stand-in)
  2. other models of tier T, by provider priority
  3. stand-ins from other tiers (so a task is not lost when a whole tier is down)
"""
from __future__ import annotations

import threading
import time
from typing import Callable

from code.config import ProviderConfig
from code.providers import ProviderClient, ProviderError, Reply

COOLDOWNS = {"quota_exhausted": 3600.0, "auth_failed": 3600.0, "rate_limited": 60.0,
             "server_error": 30.0, "timeout": 30.0, "connection_error": 30.0,
             "bad_response": 15.0, "request_rejected": 0.0}
# These say something about the account or host, so every model of that provider is skipped.
PROVIDER_WIDE = {"quota_exhausted", "auth_failed", "connection_error"}
FALLBACK = {"architect": ("builder", "scout"), "builder": ("architect", "scout"),
            "scout": ("builder", "architect")}
MAX_WAIT = 20.0


class AllProvidersFailed(Exception):
    pass


Endpoint = tuple[ProviderConfig, str]  # (provider with model set, tier)


class FailoverManager:
    def __init__(self, endpoints: Callable[[], list[Endpoint]], client: ProviderClient,
                 clock: Callable[[], float] = time.monotonic):
        self._endpoints = endpoints
        self.client = client
        self._clock = clock
        self._blocked: dict[str, float] = {}  # endpoint id or provider name -> until
        self._lock = threading.Lock()

    def reset(self) -> None:
        with self._lock:
            self._blocked.clear()

    def _until(self, provider: ProviderConfig) -> float:
        with self._lock:
            return max(self._blocked.get(provider.endpoint_id, 0), self._blocked.get(provider.name, 0))

    def _block(self, provider: ProviderConfig, error: ProviderError) -> None:
        seconds = max(COOLDOWNS.get(error.kind, 15.0), min(error.retry_after or 0, 3600.0))
        key = provider.name if error.kind in PROVIDER_WIDE else provider.endpoint_id
        with self._lock:
            self._blocked[key] = max(self._blocked.get(key, 0), self._clock() + seconds)

    def ordered(self, tier: str, preferred: str = "") -> list[ProviderConfig]:
        endpoints = self._endpoints()
        result: list[ProviderConfig] = []
        for wanted in (tier, *FALLBACK[tier]):
            result += [p for p, t in endpoints if t == wanted
                       and p.endpoint_id not in {r.endpoint_id for r in result}]
        current = next((p for p in result if p.endpoint_id == preferred), None)
        if current:
            result.remove(current)
            result.insert(0, current)
        return result

    def _ready(self, queue: list[ProviderConfig], cancelled: Callable[[], bool]) -> list[ProviderConfig]:
        now = self._clock()
        ready = [p for p in queue if self._until(p) <= now]
        if ready:
            return ready
        wait = min(self._until(p) for p in queue) - now
        if wait > MAX_WAIT:
            raise AllProvidersFailed("Every model is cooling down after errors. Press Resume later, or "
                                     "save Settings to reset the cooldowns.")
        end = time.monotonic() + wait
        while time.monotonic() < end and not cancelled():
            time.sleep(0.1)
        return [p for p in queue if self._until(p) <= self._clock() + 0.2]

    def complete(
        self,
        tier: str,
        preferred: str,
        enabled: bool,
        system: str,
        messages: Callable[[], list[dict]],
        tools: list[dict],
        on_failure: Callable[[ProviderConfig, ProviderError], None],
        on_switch: Callable[[str, ProviderConfig], None],
        cancelled: Callable[[], bool] = lambda: False,
    ) -> tuple[ProviderConfig, Reply]:
        """Run one model turn.

        `on_failure` must persist the checkpoint; it runs before any switch.
        `on_switch(previous_endpoint_id, new)` may rewrite history, hence `messages` is callable.
        """
        queue = self.ordered(tier, preferred)
        if not queue:
            raise AllProvidersFailed("No active model. Open Settings, add a key, fetch models and tick some.")
        if enabled:
            queue = self._ready(queue, cancelled)
        else:
            queue = queue[:1]
        previous = preferred
        errors: list[str] = []
        for provider in queue:
            if cancelled():
                break
            if self._until(provider) > self._clock() + 0.2 and errors:
                continue  # blocked a moment ago by a provider-wide error
            if previous and previous != provider.endpoint_id:
                on_switch(previous, provider)
            try:
                reply = self.client.complete(provider, system, messages(), tools)
                return provider, reply
            except ProviderError as error:
                self._block(provider, error)
                errors.append(f"{provider.name} / {provider.model}: {error.describe()}")
                on_failure(provider, error)
                previous = provider.endpoint_id
        if cancelled():
            raise AllProvidersFailed("Stopped by user.")
        reason = "" if enabled else " (automatic failover is off for this project)"
        raise AllProvidersFailed("Request failed" + reason + ":\n" + "\n".join(errors))
