"""Adapter conversion tests: no network, no API keys. These catch the most common
multi-provider bug: subtly wrong message shapes when replaying tool history."""

from app.agent.tools import TOOL_SPECS
from app.llm import Message, ToolCall
from app.llm.anthropic_provider import to_anthropic_messages, to_anthropic_tools
from app.llm.openai_provider import OpenAICompatibleProvider, to_openai_messages

HISTORY = [
    Message("user", "hi"),
    Message(
        "assistant",
        "",
        [ToolCall("c1", "get_order", {"order_id": "ORD-1"}), ToolCall("c2", "search_knowledge_base", {"query": "x"})],
        raw_provider="mock",
    ),
    Message("tool", '{"found": false}', tool_call_id="c1", tool_name="get_order"),
    Message("tool", '{"results": []}', tool_call_id="c2", tool_name="search_knowledge_base"),
]


def test_anthropic_groups_parallel_tool_results_into_one_user_turn():
    msgs = to_anthropic_messages(HISTORY, "anthropic")
    assert [m["role"] for m in msgs] == ["user", "assistant", "user"]
    assert [b["tool_use_id"] for b in msgs[2]["content"]] == ["c1", "c2"]
    assert msgs[1]["content"][0] == {
        "type": "tool_use",
        "id": "c1",
        "name": "get_order",
        "input": {"order_id": "ORD-1"},
    }


def test_anthropic_replays_its_own_raw_blocks():
    raw = [{"type": "thinking", "thinking": "", "signature": "sig"}, {"type": "text", "text": "ok"}]
    msgs = to_anthropic_messages(
        [Message("user", "hi"), Message("assistant", "ok", raw=raw, raw_provider="anthropic")], "anthropic"
    )
    assert msgs[1]["content"] is raw


def test_openai_uses_tool_role_and_json_arguments():
    msgs = to_openai_messages("sys", HISTORY)
    assert msgs[0] == {"role": "system", "content": "sys"}
    assert msgs[2]["tool_calls"][0]["function"]["arguments"] == '{"order_id": "ORD-1"}'
    assert [m["role"] for m in msgs[3:]] == ["tool", "tool"]


def test_tool_schemas_are_strict_compatible():
    for t in to_anthropic_tools(TOOL_SPECS):
        schema = t["input_schema"]
        assert schema["additionalProperties"] is False
        assert set(schema["required"]) == set(schema["properties"])


def test_openai_stream_reassembles_text_and_fragmented_tool_calls():
    """Streamed tool calls arrive in pieces: id + name first, then JSON arguments in chunks."""
    from types import SimpleNamespace as NS

    def chunk(content=None, calls=None, finish=None, usage=None):
        choices = [] if usage else [NS(delta=NS(content=content, tool_calls=calls), finish_reason=finish)]
        return NS(choices=choices, usage=usage)

    def frag(index, id=None, name=None, args=None):
        return NS(index=index, id=id, function=NS(name=name, arguments=args))

    stream = [
        chunk(content="Let me "),
        chunk(content="check."),
        chunk(calls=[frag(0, "c1", "get_order", '{"order_')]),
        chunk(calls=[frag(0, args='id": "ORD-1"}')]),
        chunk(finish="tool_calls"),
        chunk(usage=NS(prompt_tokens=50, completion_tokens=12)),
    ]
    p = OpenAICompatibleProvider("ollama", "qwen2.5:3b", base_url="http://localhost:1/v1")
    p.client = NS(chat=NS(completions=NS(create=lambda **kw: iter(stream) if kw.get("stream") else None)))
    seen: list[str] = []
    resp = p.complete("sys", [Message("user", "hi")], TOOL_SPECS, on_text=seen.append)
    assert seen == ["Let me ", "check."] and resp.message.content == "Let me check."
    assert resp.stop_reason == "tool_use"
    assert [(c.id, c.name, c.arguments) for c in resp.message.tool_calls] == [
        ("c1", "get_order", {"order_id": "ORD-1"})
    ]
    assert (resp.usage.input_tokens, resp.usage.output_tokens) == (50, 12)
