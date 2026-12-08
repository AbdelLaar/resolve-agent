"""Summary for the human who takes over an escalated ticket.

Built by code from what the tools recorded, not written by the model: it still works when
the model is down (a common reason to escalate), and it can't claim things that never happened.
"""

from __future__ import annotations

from typing import Any

FAILURES = {
    "llm_unavailable": "the model could not be reached",
    "time_budget_exceeded": "the model took too long",
    "max_steps_exceeded": "the agent did not finish within its step limit",
    "model_refusal": "the model declined to answer",
    "empty_answer": "the model returned no answer",
    "false_refund_promise": "the answer promised a refund that was never made, so it was not sent",
}


def _describe(event: dict[str, Any]) -> str:
    tool, args, result = event["tool"], event["arguments"], event["result"]
    if event["is_error"]:
        return f"{tool} failed"
    if tool == "issue_refund":
        return f"refund of ${args['amount']:.2f} for {args['order_id']}: {result['status']}"
    if tool == "get_order":
        return f"looked up {args['order_id']}: {result['order']['status'] if result['found'] else 'not found'}"
    if tool == "update_shipping_address":
        return f"address change for {args['order_id']}: {result['status']}"
    if tool == "search_knowledge_base":
        return f"searched the help articles ({len(result['results'])} found)"
    return tool


def handoff_summary(ticket: str, order_ids: list[str], events: list[dict[str, Any]], failure: str | None) -> list[str]:
    asked = [e["arguments"]["reason"] for e in events if e["tool"] == "escalate_to_human" and not e["is_error"]]
    done = [_describe(e) for e in events if e["tool"] != "escalate_to_human"]
    return [
        f"Request ({', '.join(order_ids) or 'no order number'}): {ticket[:200]}",
        f"Done so far: {'; '.join(done) or 'nothing'}",
        f"Why escalated: {FAILURES.get(failure or '', failure) or '; '.join(asked) or 'unknown'}",
    ]
