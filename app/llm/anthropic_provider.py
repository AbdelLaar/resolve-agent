"""Claude adapter: first-party Anthropic API or Claude on Google Vertex AI.

Notable choices:
- `max_retries=0` on the SDK client: the router owns retries + cross-provider fallback,
  so we don't want two retry layers multiplying latency.
- Assistant turns are replayed with their raw content blocks (thinking blocks included).
  Current Claude models expect the conversation history to be append-only.
- On the first-party API we opt into server-side refusal fallbacks, so a declined
  request is re-routed by Anthropic instead of failing the ticket.
- `strict: true` on tools guarantees tool inputs validate against our JSON Schema.
"""

from __future__ import annotations

from typing import Any

from app.llm.base import LLMResponse, Message, ProviderError, StopReason, TextSink, ToolCall, ToolSpec, Usage

_STOP_MAP: dict[str, StopReason] = {
    "end_turn": "end_turn",
    "stop_sequence": "end_turn",
    "tool_use": "tool_use",
    "max_tokens": "max_tokens",
    "refusal": "refusal",
}

# Models that accept the server-side fallback beta on the first-party API.
_SERVER_FALLBACK_MODELS = {"claude-opus-5-5", "claude-sonnet-5-5", "claude-fable-5-2"}


def to_anthropic_messages(messages: list[Message], provider_name: str) -> list[dict[str, Any]]:
    """Neutral history -> Anthropic `messages`. Consecutive tool results become ONE user turn."""
    out: list[dict[str, Any]] = []
    pending_results: list[dict[str, Any]] = []

    def flush() -> None:
        if pending_results:
            out.append({"role": "user", "content": list(pending_results)})
            pending_results.clear()

    for m in messages:
        if m.role == "tool":
            pending_results.append(
                {"type": "tool_result", "tool_use_id": m.tool_call_id, "content": m.content, "is_error": m.is_error}
            )
            continue
        flush()
        if m.role == "user":
            out.append({"role": "user", "content": m.content})
        elif m.raw_provider == provider_name and m.raw is not None:
            out.append({"role": "assistant", "content": m.raw})  # lossless replay
        else:
            blocks: list[dict[str, Any]] = []
            if m.content:
                blocks.append({"type": "text", "text": m.content})
            blocks += [{"type": "tool_use", "id": tc.id, "name": tc.name, "input": tc.arguments} for tc in m.tool_calls]
            out.append({"role": "assistant", "content": blocks})
    flush()
    return out


def to_anthropic_tools(tools: list[ToolSpec]) -> list[dict[str, Any]]:
    return [{"name": t.name, "description": t.description, "input_schema": t.parameters, "strict": True} for t in tools]


class AnthropicProvider:
    def __init__(
        self,
        model: str,
        effort: str | None = "medium",
        *,
        vertex_project: str | None = None,
        vertex_region: str | None = None,
    ) -> None:
        import anthropic

        self._sdk = anthropic
        self.model = model
        self.effort = effort
        if vertex_project:
            self.name = "anthropic-vertex"
            self.client = anthropic.AnthropicVertex(project_id=vertex_project, region=vertex_region, max_retries=0)
            self._server_fallback = False  # not offered on Vertex; the router's fallback chain covers it
        else:
            self.name = "anthropic"
            self.client = anthropic.Anthropic(max_retries=0)
            self._server_fallback = model in _SERVER_FALLBACK_MODELS

    def complete(
        self, system: str, messages: list[Message], tools: list[ToolSpec], on_text: TextSink | None = None
    ) -> LLMResponse:
        # Streaming not implemented for this adapter: on_text is ignored, the answer arrives whole (ADR-009).
        kwargs: dict[str, Any] = {
            "model": self.model,
            "max_tokens": 16000,
            "system": system,
            "messages": to_anthropic_messages(messages, self.name),
            "tools": to_anthropic_tools(tools),
        }
        if self.effort:
            kwargs["output_config"] = {"effort": self.effort}
        sdk = self._sdk
        try:
            if self._server_fallback:
                resp = self.client.beta.messages.create(
                    **kwargs, betas=["server-side-fallback-2026-07-01"], fallbacks="default"
                )
            else:
                resp = self.client.messages.create(**kwargs)
        except (sdk.RateLimitError, sdk.InternalServerError, sdk.APIConnectionError) as e:
            raise ProviderError(f"{type(e).__name__}: {e}", retryable=True) from e
        except sdk.APIStatusError as e:  # 4xx: bad request, auth... retrying won't help
            raise ProviderError(f"{type(e).__name__} {e.status_code}: {e}", retryable=False) from e

        text = "".join(b.text for b in resp.content if b.type == "text")
        calls = [ToolCall(b.id, b.name, dict(b.input)) for b in resp.content if b.type == "tool_use"]
        return LLMResponse(
            message=Message("assistant", text, calls, raw=resp.content, raw_provider=self.name),
            stop_reason=_STOP_MAP.get(resp.stop_reason or "", "other"),
            usage=Usage(resp.usage.input_tokens, resp.usage.output_tokens),
            provider=self.name,
            model=self.model,
        )
