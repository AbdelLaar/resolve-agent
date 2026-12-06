"""OpenAI Chat Completions adapter.

The same adapter serves OpenAI *and* open-source models: Ollama, vLLM, LM Studio and
most inference servers expose an OpenAI-compatible endpoint, so pointing `base_url`
at them gives us Llama / Qwen / Mistral with zero extra code.
"""

from __future__ import annotations

import json
import os
from typing import Any

from app.llm.base import LLMResponse, Message, ProviderError, StopReason, TextSink, ToolCall, ToolSpec, Usage

_STOP_MAP: dict[str, StopReason] = {
    "stop": "end_turn",
    "tool_calls": "tool_use",
    "length": "max_tokens",
    "content_filter": "refusal",
}


def to_openai_messages(system: str, messages: list[Message]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = [{"role": "system", "content": system}]
    for m in messages:
        if m.role == "user":
            out.append({"role": "user", "content": m.content})
        elif m.role == "tool":
            out.append({"role": "tool", "tool_call_id": m.tool_call_id, "content": m.content})
        else:
            msg: dict[str, Any] = {"role": "assistant", "content": m.content or None}
            if m.tool_calls:
                msg["tool_calls"] = [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {"name": tc.name, "arguments": json.dumps(tc.arguments)},
                    }
                    for tc in m.tool_calls
                ]
            out.append(msg)
    return out


def to_openai_tools(tools: list[ToolSpec]) -> list[dict[str, Any]]:
    return [
        {"type": "function", "function": {"name": t.name, "description": t.description, "parameters": t.parameters}}
        for t in tools
    ]


class OpenAICompatibleProvider:
    def __init__(self, name: str, model: str, base_url: str | None = None, api_key: str | None = None) -> None:
        import openai

        self._sdk = openai
        self.name = name
        self.model = model
        key = api_key or os.getenv("OPENAI_API_KEY") or "not-needed-for-local-servers"
        self.client = openai.OpenAI(base_url=base_url, api_key=key, max_retries=0)

    def complete(
        self, system: str, messages: list[Message], tools: list[ToolSpec], on_text: TextSink | None = None
    ) -> LLMResponse:
        sdk = self._sdk
        request: dict[str, Any] = {
            "model": self.model,
            "messages": to_openai_messages(system, messages),
            "tools": to_openai_tools(tools),
        }
        try:
            if on_text is None:
                resp = self.client.chat.completions.create(**request)
                choice = resp.choices[0]
                content, finish = choice.message.content or "", choice.finish_reason
                raw_calls = [(tc.id, tc.function.name, tc.function.arguments) for tc in choice.message.tool_calls or []]
                usage = Usage(resp.usage.prompt_tokens, resp.usage.completion_tokens) if resp.usage else Usage()
            else:
                content, finish, raw_calls, usage = self._stream(request, on_text)
        except (sdk.RateLimitError, sdk.InternalServerError, sdk.APIConnectionError) as e:
            raise ProviderError(f"{type(e).__name__}: {e}", retryable=True) from e
        except sdk.APIStatusError as e:
            raise ProviderError(f"{type(e).__name__} {e.status_code}: {e}", retryable=False) from e

        calls = []
        for call_id, name, arguments in raw_calls:
            try:
                args = json.loads(arguments or "{}")
            except json.JSONDecodeError:
                args = {"__invalid_json__": arguments}  # executor returns a validation error
            calls.append(ToolCall(call_id, name, args))
        return LLMResponse(
            message=Message("assistant", content, calls, raw_provider=self.name),
            stop_reason="tool_use" if calls else _STOP_MAP.get(finish or "", "other"),
            usage=usage,
            provider=self.name,
            model=self.model,
        )

    def _stream(
        self, request: dict[str, Any], on_text: TextSink
    ) -> tuple[str, str | None, list[tuple[str, str, str]], Usage]:
        """Streamed variant: text deltas go to on_text as they arrive. Tool calls arrive in
        fragments (id and name first, then the JSON arguments in pieces), keyed by index."""
        stream = self.client.chat.completions.create(**request, stream=True, stream_options={"include_usage": True})
        text: list[str] = []
        calls: dict[int, list[str]] = {}  # index -> [id, name, arguments so far]
        finish, usage = None, Usage()
        for chunk in stream:
            if chunk.usage:  # final chunk (include_usage) carries token counts and no choices
                usage = Usage(chunk.usage.prompt_tokens, chunk.usage.completion_tokens)
            if not chunk.choices:
                continue
            choice = chunk.choices[0]
            delta = choice.delta
            if delta.content:
                text.append(delta.content)
                on_text(delta.content)
            for tc in delta.tool_calls or []:
                slot = calls.setdefault(tc.index, ["", "", ""])
                if tc.id:
                    slot[0] = tc.id
                if tc.function and tc.function.name:
                    slot[1] = tc.function.name
                if tc.function and tc.function.arguments:
                    slot[2] += tc.function.arguments
            finish = choice.finish_reason or finish
        raw_calls = [(c[0] or f"call_{i}", c[1], c[2]) for i, c in sorted(calls.items())]
        return "".join(text), finish, raw_calls, usage
