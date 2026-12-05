import pytest

from app.llm import AllProvidersFailed, LLMRouter, Message, ProviderError
from app.llm.mock import MockProvider


class Flaky:
    """Fails `failures` times with the given error, then delegates to the mock."""

    def __init__(self, name, failures, retryable=True):
        self.name, self.model, self.failures, self.retryable, self.calls = name, "mock-1", failures, retryable, 0

    def complete(self, system, messages, tools):
        self.calls += 1
        if self.calls <= self.failures:
            raise ProviderError("boom", retryable=self.retryable)
        resp = MockProvider().complete(system, messages, tools)
        resp.provider = self.name
        return resp


MSG = [Message("user", "<ticket>hello</ticket>")]


def test_retries_transient_errors_then_succeeds():
    p = Flaky("a", failures=2)
    resp = LLMRouter([p], max_retries=2, sleep=lambda s: None).complete("sys", MSG, [])
    assert resp.provider == "a" and p.calls == 3


def test_non_retryable_error_falls_back_immediately():
    a, b = Flaky("a", failures=99, retryable=False), Flaky("b", failures=0)
    resp = LLMRouter([a, b], sleep=lambda s: None).complete("sys", MSG, [])
    assert resp.provider == "b" and a.calls == 1


def test_all_failed_raises():
    with pytest.raises(AllProvidersFailed):
        LLMRouter([Flaky("a", 99, False)], sleep=lambda s: None).complete("sys", MSG, [])


def test_circuit_breaker_skips_failing_provider():
    now = [0.0]
    a, b = Flaky("a", failures=99, retryable=False), Flaky("b", failures=0)
    router = LLMRouter([a, b], breaker_threshold=2, breaker_cooldown_s=30, sleep=lambda s: None, clock=lambda: now[0])
    for _ in range(3):
        router.complete("sys", MSG, [])
    assert a.calls == 2  # third request skipped "a" entirely
    now[0] = 31.0
    router.complete("sys", MSG, [])
    assert a.calls == 3  # half-open: tried again after cool-down


def test_prefer_puts_sticky_provider_first():
    a, b = Flaky("a", 0), Flaky("b", 0)
    assert LLMRouter([a, b]).complete("sys", MSG, [], prefer="b").provider == "b"


def test_factory_free_defaults_and_clear_errors(settings):
    from dataclasses import replace

    from app.llm.router import build_provider

    assert build_provider("mock", settings).name == "mock"
    assert build_provider("ollama", settings).model == "qwen2.5:3b"  # free local model by default
    with pytest.raises(ValueError, match="GEMINI_API_KEY"):
        build_provider("gemini", replace(settings, gemini_api_key=None))
    assert build_provider("gemini", replace(settings, gemini_api_key="test-key")).name == "gemini"
    with pytest.raises(ValueError, match="unknown provider"):
        build_provider("nope", settings)


def test_cost_is_computed():
    resp = LLMRouter([MockProvider()]).complete("sys", MSG, [])
    assert resp.cost_usd > 0
