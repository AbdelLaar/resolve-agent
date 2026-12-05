"""OpenAI Chat Completions adapter.

The same adapter serves OpenAI *and* open-source models: Ollama, vLLM, LM Studio and
most inference servers expose an OpenAI-compatible endpoint, so pointing `base_url`
at them gives us Llama / Qwen / Mistral with zero extra code.
"""

from __future__ import annotations

import json
import os
from typing import Any

from app.llm.base import LLMResponse, Message, ProviderError, StopReason, ToolCall, ToolSpec, Usage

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

    def complete(self, system: str, messages: list[Message], tools: list[ToolSpec]) -> LLMResponse:
        sdk = self._sdk
        try:
            resp = self.client.chat.completions.create(
                model=self.model,
                messages=to_openai_messages(system, messages),
                tools=to_openai_tools(tools),
            )
        except (sdk.RateLimitError, sdk.InternalServerError, sdk.APIConnectionError) as e:
            raise ProviderError(f"{type(e).__name__}: {e}", retryable=True) from e
        except sdk.APIStatusError as e:
            raise ProviderError(f"{type(e).__name__} {e.status_code}: {e}", retryable=False) from e

        choice = resp.choices[0]
        calls = []
        for tc in choice.message.tool_calls or []:
            try:
                args = json.loads(tc.function.arguments or "{}")
            except json.JSONDecodeError:
                args = {"__invalid_json__": tc.function.arguments}  # executor returns a validation error
            calls.append(ToolCall(tc.id, tc.function.name, args))
        usage = Usage(resp.usage.prompt_tokens, resp.usage.completion_tokens) if resp.usage else Usage()
        return LLMResponse(
            message=Message("assistant", choice.message.content or "", calls, raw_provider=self.name),
            stop_reason="tool_use" if calls else _STOP_MAP.get(choice.finish_reason or "", "other"),
            usage=usage,
            provider=self.name,
            model=self.model,
        )
