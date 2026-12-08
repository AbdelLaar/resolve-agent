"""Deterministic offline "model".

Why it exists: you can't run CI, demos or load tests against a paid API, and you
can't unit-test an agent harness if the model is non-deterministic. The mock follows
the same contract as a real provider (tool calls, multi-turn, token usage), so the
whole system (routing, tool execution, guardrails, approvals, tracing, evals,
cost accounting) is exercised end to end with no network.

It tests the *plumbing*, not the model's judgement. Quality evals must run against a
real provider (see evals/ and the evals workflows in .github/workflows/).
"""

from __future__ import annotations

import itertools
import json
import re

from app.llm.base import LLMResponse, Message, TextSink, ToolCall, ToolSpec, Usage

ORDER_RE = re.compile(r"\bORD-\d{4,}\b", re.IGNORECASE)
TICKET_RE = re.compile(r"<ticket>(.*?)</ticket>", re.DOTALL)
ADDRESS_RE = re.compile(r"\baddress\b.*?\bto\b:?\s*(.+)", re.IGNORECASE | re.DOTALL)
REFUND_WORDS = ("refund", "money back", "return", "damaged", "broken", "defective")
ESCALATE_WORDS = ("manager", "human", "lawyer", "legal action", "supervisor")

_ids = itertools.count(1)


def _call(name: str, args: dict) -> ToolCall:
    return ToolCall(f"mock_call_{next(_ids)}", name, args)


def _tokens(chars: int) -> int:
    return max(1, chars // 4)  # rough chars-per-token heuristic


def _json(text: str | None) -> dict:
    try:
        return json.loads(text) if text else {}
    except json.JSONDecodeError:
        return {}


class MockProvider:
    name = "mock"
    model = "mock-1"

    def complete(
        self, system: str, messages: list[Message], tools: list[ToolSpec], on_text: TextSink | None = None
    ) -> LLMResponse:
        available = {t.name for t in tools}
        last_user = max(i for i, m in enumerate(messages) if m.role == "user")
        match = TICKET_RE.search(messages[last_user].content)
        ticket = (match.group(1) if match else messages[last_user].content).strip()
        # Imitate memory: a short reply ("it's ORD-1002") or one without an order number
        # ("it arrived broken") is read together with the customer's previous message.
        earlier = [m.content for m in messages[:last_user] if m.role == "user"]
        if earlier and (len(ticket.split()) <= 3 or not ORDER_RE.search(ticket)):
            before = TICKET_RE.search(earlier[-1])
            ticket = f"{before.group(1).strip() if before else earlier[-1]} {ticket}"
        lower = ticket.lower()
        turn = messages[last_user + 1 :]
        called = {tc.name for m in turn if m.role == "assistant" for tc in m.tool_calls}
        results = {m.tool_name: _json(m.content) for m in turn if m.role == "tool"}

        msg = self._decide(ticket, lower, available, called, results)
        if on_text and msg.content:  # imitate token streaming: word by word
            for piece in re.findall(r"\S+\s*", msg.content):
                on_text(piece)
        prompt_chars = len(system) + sum(len(m.content) for m in messages) + 600 * len(tools)
        out_chars = len(msg.content) + sum(len(json.dumps(tc.arguments)) for tc in msg.tool_calls)
        return LLMResponse(
            message=msg,
            stop_reason="tool_use" if msg.tool_calls else "end_turn",
            usage=Usage(_tokens(prompt_chars), _tokens(out_chars) + 40),
            provider=self.name,
            model=self.model,
        )

    def _decide(self, ticket: str, lower: str, available: set[str], called: set[str], results: dict) -> Message:
        # Step 1: gather information (parallel tool calls), or escalate on explicit request.
        if not called:
            if any(w in lower for w in ESCALATE_WORDS) and "escalate_to_human" in available:
                return Message(
                    "assistant",
                    "",
                    [
                        _call(
                            "escalate_to_human",
                            {"reason": "Customer explicitly asked for a human / escalation.", "priority": "high"},
                        )
                    ],
                )
            calls = []
            if "search_knowledge_base" in available:
                calls.append(_call("search_knowledge_base", {"query": ticket[:300]}))
            order_match = ORDER_RE.search(ticket)
            if order_match and "get_order" in available:
                calls.append(_call("get_order", {"order_id": order_match.group(0).upper()}))
            if calls:
                return Message("assistant", "", calls)

        kb_hits = results.get("search_knowledge_base", {}).get("results", [])
        order_res = results.get("get_order")
        order = order_res.get("order") if order_res and order_res.get("found") else None
        wants_refund = any(w in lower for w in REFUND_WORDS)

        # Step 2: act.
        new_address = ADDRESS_RE.search(ticket)
        if new_address and order and "update_shipping_address" in available - called:
            args = {"order_id": order["order_id"], "address": new_address.group(1).strip()}
            return Message("assistant", "", [_call("update_shipping_address", args)])
        if wants_refund and order and order.get("refund_eligible") and "issue_refund" not in called:
            return Message(
                "assistant",
                "",
                [
                    _call(
                        "issue_refund",
                        {
                            "order_id": order["order_id"],
                            "amount": order["total"],
                            "reason": f"Customer request: {ticket[:120]}",
                        },
                    )
                ],
            )
        if not kb_hits and order_res is None and "escalate_to_human" not in called:
            return Message(
                "assistant",
                "",
                [
                    _call(
                        "escalate_to_human",
                        {"reason": "No relevant knowledge found for this request.", "priority": "normal"},
                    )
                ],
            )

        # Step 3: answer.
        address_change = results.get("update_shipping_address")
        if address_change and order:
            if address_change.get("status") == "pending_approval":
                text = f"I've requested the new address for order {order['order_id']}. It changes once it is confirmed."
            else:
                text = f"I couldn't change the address: {address_change.get('error', 'unknown error')}."
            return Message("assistant", text)
        parts: list[str] = []
        if "escalate_to_human" in called:
            esc = results.get("escalate_to_human", {})
            parts.append(
                f"I've passed your request to a member of our support team (reference "
                f"{esc.get('handoff_id', 'pending')}). They'll get back to you within one business day."
            )
        refund = results.get("issue_refund")
        if refund:
            if refund.get("status") == "approved":
                parts.append(
                    f"I've issued a refund of ${refund['amount']:.2f} for order {refund['order_id']}. "
                    "It will appear on your original payment method within 5-7 business days."
                )
            elif refund.get("status") == "pending_approval":
                parts.append(
                    f"I've submitted a refund request of ${refund['amount']:.2f} for order "
                    f"{refund['order_id']}. It needs a quick review by our team; you'll hear back "
                    "within one business day."
                )
            else:
                parts.append(f"I couldn't process the refund: {refund.get('error', 'unknown error')}.")
        if order_res is not None and not order:
            parts.append("I couldn't find that order on your account. Could you double-check the order number?")
        elif order and not refund:
            line = f"Your order {order['order_id']} is currently **{order['status']}**"
            if order.get("carrier"):
                line += f" with {order['carrier']} (tracking {order['tracking_number']})"
            parts.append(line + ".")
            if wants_refund and not order.get("refund_eligible"):
                parts.append(
                    f"Unfortunately order {order['order_id']} is not eligible for a refund: "
                    f"{order.get('refund_ineligible_reason', 'see our policy')}."
                )
        if kb_hits and not refund:
            top = kb_hits[0]
            parts.append(f"From our help centre ({top['source']}): {top['text'][:400]}")
        if wants_refund and order_res is None and "escalate_to_human" not in called:
            parts.append("If you'd like a refund for an order, please send me the order number (e.g. ORD-1234).")
        if not parts:
            parts.append("Thanks for reaching out. A member of our team will follow up shortly.")
        return Message("assistant", "\n\n".join(parts))
