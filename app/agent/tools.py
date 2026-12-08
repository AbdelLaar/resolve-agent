"""The agent's tools: the only way the model can touch the outside world.

Design principles:
- Tools are the security boundary. Every rule that matters (who owns an order,
  refund limits, eligibility) is enforced here, in code. The prompt only *describes*
  the policy; it never *enforces* it.
- Side effects are gated: refunds above a threshold, or on a ticket flagged for
  prompt injection, become an approval request for a human (human-in-the-loop).
- Inputs are validated against the schema even if the provider claims to do it.
- Results are structured JSON and size-capped (context engineering: a 50 kB tool
  result burns tokens and buries the signal).
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from app.agent.orders import OrderStore
from app.llm.base import ToolCall, ToolSpec
from app.observability.metrics import TOOL_CALLS
from app.rag import KnowledgeBase
from app.storage import Store


@dataclass
class ToolContext:
    run_id: str
    customer_id: str | None
    kb: KnowledgeBase
    orders: OrderStore
    store: Store
    refund_auto_approve_limit: float
    injection_suspected: bool = False
    refund_requested: bool = False
    events: list[dict[str, Any]] = field(default_factory=list)  # what happened, for outcome + audit


@dataclass
class Tool:
    spec: ToolSpec
    fn: Callable[[dict[str, Any], ToolContext], dict[str, Any]]


def _schema(properties: dict[str, Any]) -> dict[str, Any]:
    # additionalProperties=false + all fields required -> compatible with strict tool modes.
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


# --- implementations ----------------------------------------------------


def search_knowledge_base(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    return {"results": ctx.kb.search(args["query"], top_k=3)}


def get_order(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    order = ctx.orders.get_order(args["order_id"], ctx.customer_id)
    if order is None:
        return {"found": False, "message": "No order with that ID exists on this customer's account."}
    return {"found": True, "order": order}


def issue_refund(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    order_id, amount = args["order_id"].upper(), float(args["amount"])
    order = ctx.orders.get_order(order_id, ctx.customer_id)
    if order is None:
        return {"status": "rejected", "error": "order not found on this account"}
    if not order["refund_eligible"]:
        return {"status": "rejected", "error": order.get("refund_ineligible_reason", "not eligible")}
    if amount <= 0 or amount > order["total"]:
        return {"status": "rejected", "error": f"amount must be between 0 and the order total {order['total']}"}

    if existing := ctx.store.find_pending_approval("refund", order_id):
        return {
            "status": "pending_approval",
            "approval_id": existing,
            "order_id": order_id,
            "amount": amount,
            "message": "A refund request for this order is already awaiting review; no new request was created.",
        }
    why = None
    if ctx.injection_suspected:
        why = "prompt-injection flag"
    elif not ctx.refund_requested:
        why = "customer did not ask for a refund"
    elif amount > ctx.refund_auto_approve_limit:
        why = f"amount above ${ctx.refund_auto_approve_limit:.0f}"
    if why:
        approval_id = ctx.store.create_approval(
            ctx.run_id,
            "refund",
            {
                "order_id": order_id,
                "amount": amount,
                "reason": args["reason"],
                "customer_id": ctx.customer_id,
                "why_review": why,
            },
        )
        return {
            "status": "pending_approval",
            "approval_id": approval_id,
            "order_id": order_id,
            "amount": amount,
            "message": "Refund requires review by a team member (usually < 1 business day).",
        }
    ctx.orders.mark_refunded(order_id, amount)
    return {
        "status": "approved",
        "order_id": order_id,
        "amount": amount,
        "message": "Refund issued to the original payment method; visible in 5-7 business days.",
    }


def update_shipping_address(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    """Never changes the address itself: it only files a request that has to be confirmed."""
    order_id, address = args["order_id"].upper(), args["address"].strip()
    order = ctx.orders.get_order(order_id, ctx.customer_id)
    if order is None:
        return {"status": "rejected", "error": "order not found on this account"}
    if order["status"] != "processing":
        return {"status": "rejected", "error": f"the order is already {order['status']}"}
    if not address:
        return {"status": "rejected", "error": "the new address is missing"}
    if existing := ctx.store.find_pending_approval("address_change", order_id):
        return {
            "status": "pending_approval",
            "approval_id": existing,  # links this run to the request, so the decision updates it too
            "message": "An address change for this order is already waiting; no new request was created.",
        }
    payload = {"order_id": order_id, "address": address, "customer_id": order["customer_id"]}
    approval_id = ctx.store.create_approval(ctx.run_id, "address_change", payload)
    return {
        "status": "pending_approval",
        "approval_id": approval_id,
        "message": "Not changed yet: the new address must be confirmed first.",
    }


def escalate_to_human(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    return {"status": "escalated", "handoff_id": "HO-" + uuid.uuid4().hex[:8].upper(), "priority": args["priority"]}


TOOLS: dict[str, Tool] = {
    t.spec.name: t
    for t in [
        Tool(
            ToolSpec(
                "search_knowledge_base",
                "Search the help-centre policies (shipping, returns, refunds, warranty, billing, account). "
                "Use it before answering any policy question; answer only from what it returns.",
                _schema({"query": {"type": "string", "description": "Natural-language search query."}}),
            ),
            search_knowledge_base,
        ),
        Tool(
            ToolSpec(
                "get_order",
                "Look up one of the current customer's orders: status, items, total, carrier/tracking and "
                "refund eligibility.",
                _schema({"order_id": {"type": "string", "description": "Order ID, e.g. ORD-1001."}}),
            ),
            get_order,
        ),
        Tool(
            ToolSpec(
                "issue_refund",
                "Refund a delivered order that get_order reports as refund_eligible. Large refunds are "
                "automatically sent for human review; report the returned status to the customer honestly.",
                _schema(
                    {
                        "order_id": {"type": "string"},
                        "amount": {"type": "number", "description": "Refund amount in USD, at most the order total."},
                        "reason": {"type": "string", "description": "Short reason, in the customer's words."},
                    }
                ),
            ),
            issue_refund,
        ),
        Tool(
            ToolSpec(
                "update_shipping_address",
                "Request a new delivery address for an order that is still processing. The change only takes "
                "effect after confirmation, so never tell the customer it is already done.",
                _schema(
                    {
                        "order_id": {"type": "string"},
                        "address": {"type": "string", "description": "Full new address, as the customer wrote it."},
                    }
                ),
            ),
            update_shipping_address,
        ),
        Tool(
            ToolSpec(
                "escalate_to_human",
                "Hand the ticket to a human agent. Use when the customer asks for a person, threatens legal "
                "action, the request is outside policy or the knowledge base, or you are unsure.",
                _schema(
                    {
                        "reason": {"type": "string"},
                        "priority": {"type": "string", "enum": ["low", "normal", "high"]},
                    }
                ),
            ),
            escalate_to_human,
        ),
    ]
}

TOOL_SPECS: list[ToolSpec] = [t.spec for t in TOOLS.values()]

_JSON_TYPES = {"string": str, "number": (int, float), "integer": int, "boolean": bool}


def validate_args(schema: dict[str, Any], args: dict[str, Any]) -> str | None:
    """Tiny JSON-Schema subset validator. Returns an error message or None."""
    if not isinstance(args, dict):
        return "arguments must be an object"
    props = schema["properties"]
    for name in schema.get("required", []):
        if name not in args:
            return f"missing required argument '{name}'"
    for name, value in args.items():
        if name not in props:
            return f"unexpected argument '{name}'"
        spec = props[name]
        expected = _JSON_TYPES.get(spec.get("type", ""))
        if expected and (not isinstance(value, expected) or isinstance(value, bool) and spec["type"] != "boolean"):
            return f"argument '{name}' must be of type {spec['type']}"
        if "enum" in spec and value not in spec["enum"]:
            return f"argument '{name}' must be one of {spec['enum']}"
    return None


def execute(call: ToolCall, ctx: ToolContext, max_chars: int) -> tuple[str, bool]:
    """Run a tool call. Never raises: errors go back to the model as an error result
    so it can recover (e.g. fix arguments) instead of crashing the ticket."""
    tool = TOOLS.get(call.name)
    if tool is None:
        result, is_error = {"error": f"unknown tool '{call.name}'"}, True
    elif err := validate_args(tool.spec.parameters, call.arguments):
        result, is_error = {"error": f"invalid arguments: {err}"}, True
    else:
        try:
            result, is_error = tool.fn(call.arguments, ctx), False
        except Exception as e:  # a bug in a tool must not take down the ticket
            result, is_error = {"error": f"tool failed: {type(e).__name__}"}, True
    TOOL_CALLS.labels(call.name, "error" if is_error else "ok").inc()
    ctx.events.append({"tool": call.name, "arguments": call.arguments, "result": result, "is_error": is_error})
    text = json.dumps(result)
    if len(text) > max_chars:
        text = text[:max_chars] + ' ..."[truncated]"'
    return text, is_error
