"""Minimal per-run tracing.

Each ticket produces a trace: an ordered list of spans (guardrails, triage, every
LLM call, every tool call) with timings, tokens, cost and errors. When a client says
"the bot gave a customer a wrong answer yesterday", you open the run and see exactly
what the model saw, which tools it called, and what they returned.

In a larger deployment you would emit these as OpenTelemetry spans to Tempo, Jaeger,
Cloud Trace, or an LLM-specific tool (Langfuse, LangSmith, Arize). The shape is the same.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any


class Trace:
    def __init__(self, run_id: str) -> None:
        self.run_id = run_id
        self.spans: list[dict[str, Any]] = []
        self._t0 = time.perf_counter()

    @contextmanager
    def span(self, name: str, **attributes: Any) -> Iterator[dict[str, Any]]:
        span: dict[str, Any] = {
            "name": name,
            "start_ms": round((time.perf_counter() - self._t0) * 1000, 1),
            "attributes": dict(attributes),
        }
        start = time.perf_counter()
        try:
            yield span["attributes"]
        except Exception as e:
            span["error"] = repr(e)
            raise
        finally:
            span["duration_ms"] = round((time.perf_counter() - start) * 1000, 1)
            self.spans.append(span)

    @property
    def elapsed_ms(self) -> float:
        return (time.perf_counter() - self._t0) * 1000
