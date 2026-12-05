"""Prometheus metrics, scraped from GET /metrics.

Pick metrics that answer the questions people will actually ask you:
- On-call: "is it up, is it slow, is a provider failing?" -> request/latency/error metrics.
- Finance:  "what does it cost?"                           -> cost and token counters.
- Business: "is it working?"                                -> ticket outcome counter.
"""

from prometheus_client import Counter, Histogram

LLM_REQUESTS = Counter("llm_requests_total", "LLM calls by provider and outcome", ["provider", "outcome"])
LLM_LATENCY = Histogram(
    "llm_latency_seconds", "LLM call latency", ["provider"], buckets=(0.05, 0.25, 0.5, 1, 2, 5, 10, 30, 60)
)
LLM_TOKENS = Counter("llm_tokens_total", "Tokens consumed", ["provider", "direction"])
LLM_COST = Counter("llm_cost_usd_total", "Estimated LLM spend in USD", ["provider"])
TICKETS = Counter("tickets_total", "Tickets handled by final outcome", ["outcome", "intent"])
TICKET_LATENCY = Histogram(
    "ticket_latency_seconds", "End-to-end ticket handling time", buckets=(0.1, 0.5, 1, 2, 5, 10, 20, 40, 90)
)
TOOL_CALLS = Counter("tool_calls_total", "Agent tool invocations", ["tool", "outcome"])
GUARDRAIL_EVENTS = Counter("guardrail_events_total", "Guardrail triggers", ["kind"])
