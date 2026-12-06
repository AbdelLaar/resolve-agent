"""Multi-provider router: retries, fallback chain, circuit breaker, cost accounting.

This is the "abstraction layer to manage multi-provider pipelines". Production
concerns it handles:

- Retries with exponential backoff + jitter, only for retryable errors (429/5xx/network).
- Fallback: if a provider is down or keeps failing, move to the next in the chain.
- Time budget: a caller-supplied deadline caps retries and fallbacks for one ticket.
- Circuit breaker: after N consecutive failures, skip a provider for a cool-down period
  instead of paying its timeout on every request (protects p95 latency).
- Stickiness: within one conversation, prefer the provider that produced the previous
  turn so provider-native context (thinking blocks etc.) is preserved.
- Streaming: text pieces are forwarded to `on_text`; if a provider fails after it has
  already streamed some text, `on_discard` tells the caller to drop that partial text.
- Every call is timed, costed and exported as Prometheus metrics.
"""

from __future__ import annotations

import logging
import random
import time
from collections.abc import Callable

from app.config import Settings
from app.llm.base import LLMProvider, LLMResponse, Message, ProviderError, TextSink, ToolSpec
from app.llm.pricing import cost_usd
from app.observability.metrics import LLM_COST, LLM_LATENCY, LLM_REQUESTS, LLM_TOKENS

log = logging.getLogger(__name__)


class AllProvidersFailed(Exception):
    pass


class TimeBudgetExceeded(AllProvidersFailed):
    """The ticket's deadline passed: no further attempts, the caller should escalate."""


class LLMRouter:
    def __init__(
        self,
        providers: list[LLMProvider],
        *,
        max_retries: int = 2,
        backoff_base_s: float = 0.5,
        breaker_threshold: int = 3,
        breaker_cooldown_s: float = 30.0,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if not providers:
            raise ValueError("at least one provider is required")
        self.providers = providers
        self.max_retries = max_retries
        self.backoff_base_s = backoff_base_s
        self.breaker_threshold = breaker_threshold
        self.breaker_cooldown_s = breaker_cooldown_s
        self._sleep = sleep
        self._clock = clock
        self._failures: dict[str, int] = {}
        self._open_until: dict[str, float] = {}

    def deadline(self, budget_s: float) -> float:
        """Absolute deadline on the router's clock, to pass to complete(deadline=...)."""
        return self._clock() + budget_s

    def _ordered(self, prefer: str | None) -> list[LLMProvider]:
        if not prefer:
            return self.providers
        return sorted(self.providers, key=lambda p: p.name != prefer)  # stable sort: preferred first

    def _breaker_open(self, name: str) -> bool:
        return self._clock() < self._open_until.get(name, 0.0)

    def _on_failure(self, name: str) -> None:
        self._failures[name] = self._failures.get(name, 0) + 1
        if self._failures[name] >= self.breaker_threshold:
            self._open_until[name] = self._clock() + self.breaker_cooldown_s
            log.warning("circuit breaker opened", extra={"provider": name})

    def complete(
        self,
        system: str,
        messages: list[Message],
        tools: list[ToolSpec],
        prefer: str | None = None,
        deadline: float | None = None,
        on_text: TextSink | None = None,
        on_discard: Callable[[], None] | None = None,
    ) -> LLMResponse:
        errors: list[str] = []
        streamed = False

        def forward(piece: str) -> None:
            nonlocal streamed
            streamed = True
            on_text(piece)  # type: ignore[misc]  # only used when on_text is set

        def out_of_time(extra_s: float = 0.0) -> bool:
            return deadline is not None and self._clock() + extra_s >= deadline

        for provider in self._ordered(prefer):
            if self._breaker_open(provider.name):
                errors.append(f"{provider.name}: circuit open")
                continue
            for attempt in range(self.max_retries + 1):
                if out_of_time():
                    raise TimeBudgetExceeded("; ".join([*errors, "time budget exceeded"]))
                start = time.perf_counter()
                try:
                    if on_text is None:
                        resp = provider.complete(system, messages, tools)
                    else:
                        resp = provider.complete(system, messages, tools, on_text=forward)
                except ProviderError as e:
                    if streamed and on_discard:  # the next attempt starts its text from scratch
                        on_discard()
                    streamed = False
                    LLM_REQUESTS.labels(provider.name, "error").inc()
                    errors.append(f"{provider.name}#{attempt}: {e}")
                    log.warning("provider call failed", extra={"provider": provider.name, "error": str(e)})
                    delay = self.backoff_base_s * 2**attempt + random.uniform(0, 0.1)
                    if e.retryable and attempt < self.max_retries:
                        if out_of_time(delay):  # the wait alone would overrun the budget: stop now
                            raise TimeBudgetExceeded("; ".join([*errors, "time budget exceeded"])) from e
                        self._sleep(delay)
                        continue
                    break
                resp.latency_ms = (time.perf_counter() - start) * 1000
                resp.cost_usd = cost_usd(resp.model, resp.usage)
                self._failures[provider.name] = 0
                LLM_REQUESTS.labels(provider.name, "ok").inc()
                LLM_LATENCY.labels(provider.name).observe(resp.latency_ms / 1000)
                LLM_TOKENS.labels(provider.name, "input").inc(resp.usage.input_tokens)
                LLM_TOKENS.labels(provider.name, "output").inc(resp.usage.output_tokens)
                LLM_COST.labels(provider.name).inc(resp.cost_usd)
                return resp
            self._on_failure(provider.name)
        raise AllProvidersFailed("; ".join(errors))


def build_provider(name: str, s: Settings) -> LLMProvider:
    """Factory: provider SDKs are imported lazily so unused ones needn't be installed."""
    if name == "mock":
        from app.llm.mock import MockProvider

        return MockProvider()
    if name == "anthropic":
        from app.llm.anthropic_provider import AnthropicProvider

        return AnthropicProvider(s.anthropic_model, s.anthropic_effort)
    if name == "anthropic-vertex":
        from app.llm.anthropic_provider import AnthropicProvider

        return AnthropicProvider(
            s.anthropic_model, s.anthropic_effort, vertex_project=s.vertex_project, vertex_region=s.vertex_location
        )
    if name == "openai":
        from app.llm.openai_provider import OpenAICompatibleProvider

        return OpenAICompatibleProvider("openai", s.openai_model)
    if name == "ollama":
        from app.llm.openai_provider import OpenAICompatibleProvider

        return OpenAICompatibleProvider("ollama", s.ollama_model, base_url=s.ollama_base_url)
    if name == "gemini":
        from app.llm.vertex_provider import GeminiProvider

        if not s.gemini_api_key:
            raise ValueError("provider 'gemini' needs GEMINI_API_KEY (free key from Google AI Studio)")
        return GeminiProvider(s.gemini_model, api_key=s.gemini_api_key)
    if name == "vertex":
        from app.llm.vertex_provider import GeminiProvider

        return GeminiProvider(s.vertex_model, project=s.vertex_project, location=s.vertex_location)
    raise ValueError(f"unknown provider '{name}'")


def build_router(s: Settings) -> LLMRouter:
    return LLMRouter([build_provider(n, s) for n in s.llm_providers])
