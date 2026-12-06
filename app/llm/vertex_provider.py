"""Gemini via the `google-genai` SDK, in two modes that share one adapter:

- `gemini`: Google AI Studio API key. Has a free tier: good for development and demos.
  Free-tier prompts may be used by Google to improve its products, so only send
  fictional or public data (as in this project), never real customer data.
- `vertex`: Google Cloud Vertex AI (enterprise: data stays in your GCP org, IAM, SLAs).
  Auth uses Application Default Credentials, so no API key lives in the app.

Same SDK, same request shapes. Only the client construction differs, which is a nice
illustration of why the adapter boundary sits where it does.
"""

from __future__ import annotations

import uuid
from typing import Any

from app.llm.base import LLMResponse, Message, ProviderError, TextSink, ToolCall, ToolSpec, Usage


class GeminiProvider:
    def __init__(
        self, model: str, *, api_key: str | None = None, project: str | None = None, location: str = "global"
    ) -> None:
        from google import genai
        from google.genai import errors, types

        self._types = types
        self._errors = errors
        self.model = model
        if api_key:
            self.name = "gemini"
            self.client = genai.Client(api_key=api_key, http_options=types.HttpOptions(timeout=30000))
        else:
            self.name = "vertex"
            self.client = genai.Client(
                vertexai=True, project=project, location=location, http_options=types.HttpOptions(timeout=30000)
            )

    def _contents(self, messages: list[Message]) -> list[Any]:
        t = self._types
        out: list[Any] = []
        pending: list[Any] = []

        def flush() -> None:
            if pending:
                out.append(t.Content(role="user", parts=list(pending)))
                pending.clear()

        for m in messages:
            if m.role == "tool":
                pending.append(
                    t.Part.from_function_response(name=m.tool_name or "tool", response={"result": m.content})
                )
                continue
            flush()
            if m.role == "user":
                out.append(t.Content(role="user", parts=[t.Part.from_text(text=m.content)]))
            elif m.raw_provider == self.name and m.raw is not None:
                out.append(m.raw)  # preserves thought signatures
            else:
                parts = [t.Part.from_text(text=m.content)] if m.content else []
                parts += [t.Part.from_function_call(name=tc.name, args=tc.arguments) for tc in m.tool_calls]
                out.append(t.Content(role="model", parts=parts))
        flush()
        return out

    def complete(
        self, system: str, messages: list[Message], tools: list[ToolSpec], on_text: TextSink | None = None
    ) -> LLMResponse:
        # Streaming not implemented for this adapter: on_text is ignored, the answer arrives whole (ADR-009).
        t = self._types
        config = t.GenerateContentConfig(
            system_instruction=system,
            tools=[
                t.Tool(
                    function_declarations=[
                        t.FunctionDeclaration(
                            name=s.name, description=s.description, parameters_json_schema=s.parameters
                        )
                        for s in tools
                    ]
                )
            ],
            # We run the tool loop ourselves (guardrails, approvals, tracing), so turn off the SDK's.
            automatic_function_calling=t.AutomaticFunctionCallingConfig(disable=True),
        )
        try:
            resp = self.client.models.generate_content(
                model=self.model, contents=self._contents(messages), config=config
            )
        except self._errors.APIError as e:
            retryable = e.code in (429, 500, 502, 503, 504)
            raise ProviderError(f"{self.name} {e.code}: {e.message}", retryable=retryable) from e

        except Exception as e:  # no answer at all (timeout, network failure): worth retrying
            raise ProviderError(f"{self.name} no response: {type(e).__name__}", retryable=True) from e

        candidate = resp.candidates[0] if resp.candidates else None
        if candidate is None or candidate.content is None:
            return LLMResponse(Message("assistant", ""), "refusal", Usage(), self.name, self.model)
        text, calls = "", []
        for part in candidate.content.parts or []:
            if part.function_call:
                fc = part.function_call
                calls.append(ToolCall(fc.id or f"call_{uuid.uuid4().hex[:12]}", fc.name, dict(fc.args or {})))
            elif part.text and not getattr(part, "thought", False):
                text += part.text
        finish = str(candidate.finish_reason or "")
        stop = (
            "tool_use"
            if calls
            else "max_tokens"
            if "MAX_TOKENS" in finish
            else ("refusal" if "SAFETY" in finish else "end_turn")
        )
        meta = resp.usage_metadata
        usage = Usage(meta.prompt_token_count or 0, meta.candidates_token_count or 0) if meta else Usage()
        return LLMResponse(
            message=Message("assistant", text, calls, raw=candidate.content, raw_provider=self.name),
            stop_reason=stop,
            usage=usage,
            provider=self.name,
            model=self.model,
        )
