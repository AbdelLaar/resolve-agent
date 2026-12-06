"""Provider-neutral types: the contract every LLM adapter implements.

The rest of the codebase (agent loop, workflow, evals) only ever sees these types,
which is what lets us swap Claude, OpenAI, Gemini on Vertex, or a local open-source
model without touching business logic.

Design note: abstractions over LLM APIs are *leaky*. Providers return things that have
no neutral equivalent (Claude's thinking blocks, Gemini's thought signatures, fallback
markers). Dropping them can silently degrade quality, so every assistant `Message`
also carries `raw`: the provider-native payload. When the same provider sees its own
message again it replays `raw` verbatim; a different provider uses the neutral fields.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

Role = Literal["user", "assistant", "tool"]
StopReason = Literal["end_turn", "tool_use", "max_tokens", "refusal", "other"]
# Receives text pieces while the model is still writing (streaming). Adapters that can't
# stream simply never call it; the full text still arrives in the LLMResponse.
TextSink = Callable[[str], None]


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class Message:
    role: Role
    content: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    # Set when role == "tool": which call this result answers.
    tool_call_id: str | None = None
    tool_name: str | None = None
    is_error: bool = False
    # Provider-native payload for lossless replay (see module docstring).
    raw: Any = None
    raw_provider: str | None = None


@dataclass
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]  # JSON Schema


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0

    def __add__(self, other: Usage) -> Usage:
        return Usage(self.input_tokens + other.input_tokens, self.output_tokens + other.output_tokens)


@dataclass
class LLMResponse:
    message: Message
    stop_reason: StopReason
    usage: Usage
    provider: str
    model: str
    latency_ms: float = 0.0
    cost_usd: float = 0.0


class ProviderError(Exception):
    """Raised by adapters. `retryable` tells the router whether to retry or move on."""

    def __init__(self, message: str, *, retryable: bool) -> None:
        super().__init__(message)
        self.retryable = retryable


class LLMProvider(Protocol):
    name: str
    model: str

    def complete(
        self, system: str, messages: list[Message], tools: list[ToolSpec], on_text: TextSink | None = None
    ) -> LLMResponse: ...
