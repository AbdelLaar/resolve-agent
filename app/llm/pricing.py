"""Token pricing, USD per 1M tokens (input, output).

Unit economics are a first-class concern: every LLM call is costed so we can report
cost-per-ticket to finance. Claude prices are Anthropic first-party list prices.
The OpenAI / Gemini / open-source rows are PLACEHOLDERS: check the provider's pricing
page and update before quoting numbers to a client.
"""

from __future__ import annotations

from app.llm.base import Usage

PRICES_PER_MTOK: dict[str, tuple[float, float]] = {
    # Anthropic (first-party API list prices)
    "claude-opus-5-5": (4.00, 20.00),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-haiku-5-5": (0.10, 0.50),
    # Placeholders: verify before use
    "gpt-5-mini": (0.25, 2.00),
    "gemini-2.5-flash": (0.30, 2.50),
    # Gemini free tier costs you $0 in development, but we price it at an assumed PAID rate:
    # the business case must reflect what production would cost, not what the demo costs.
    "gemini-3.8-flash": (0.30, 2.50),
    "gemini-3.5-flash-lite": (0.10, 0.40),
    # Self-hosted open-source: token cost is ~0; you pay for GPUs (put that in platform cost).
    "qwen2.5:3b": (0.0, 0.0),
    "qwen2.5:7b": (0.0, 0.0),
    # The mock is priced like Opus 5.5 so offline demos produce realistic unit economics.
    "mock-1": (4.00, 20.00),
}


def cost_usd(model: str, usage: Usage) -> float:
    in_price, out_price = PRICES_PER_MTOK.get(model, (0.0, 0.0))
    return (usage.input_tokens * in_price + usage.output_tokens * out_price) / 1_000_000
