"""Orchestration: deterministic workflow steps around one bounded agent loop.

    guard_input -> triage -> agent loop (LLM <-> tools, max N steps) -> guard_output -> outcome

Why not "let the agent do everything"? Every step that can be plain code should be:
it's cheaper, faster, testable and predictable. The LLM is used for the part that
genuinely needs judgement (understanding the request, choosing tools, writing the reply).
The loop is bounded (max steps), and any failure degrades to a human hand-off.
"""

from __future__ import annotations

import logging
import re
import threading
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from typing import Any

from app.agent import tools
from app.agent.context import SYSTEM_PROMPT, build_user_turn
from app.agent.conversation import Conversation, ConversationError
from app.agent.guardrails import StreamRedactor, claims_refund, detect_injection, redact_pii
from app.agent.handoff import handoff_summary
from app.agent.orders import OrderStore
from app.config import Settings
from app.llm import AllProvidersFailed, LLMRouter, Message, TimeBudgetExceeded, Usage
from app.observability.logging import run_id_var
from app.observability.metrics import GUARDRAIL_EVENTS, TICKET_LATENCY, TICKETS
from app.observability.tracing import Trace
from app.rag import KnowledgeBase
from app.storage import Store

log = logging.getLogger(__name__)

ORDER_RE = re.compile(r"\bORD-\d{4,}\b", re.IGNORECASE)
INTENT_KEYWORDS = {
    "refund_return": ("refund", "return", "money back", "broken", "damaged", "defective"),
    "order_status": ("where is", "tracking", "shipped", "delivery", "arrive", "late"),
    "billing": ("charged", "charge", "invoice", "payment", "card"),
    "account": ("password", "login", "account", "sign in"),
    "warranty": ("warranty", "guarantee"),
}
NEGATIVE_WORDS = ("ridiculous", "angry", "terrible", "unacceptable", "worst", "lawyer", "furious")

FALLBACK_ANSWER = (
    "Sorry, I couldn't complete this automatically. I've passed your request to our support "
    "team and someone will get back to you within one business day."
)


def triage(text: str) -> dict[str, Any]:
    """Cheap deterministic classification. Good enough for routing hints and metrics;
    swap for a small, cheap model if the eval set shows it is the bottleneck."""
    lower = text.lower()
    intent = next((name for name, words in INTENT_KEYWORDS.items() if any(w in lower for w in words)), "other")
    return {
        "intent": intent,
        "sentiment": "negative" if any(w in lower for w in NEGATIVE_WORDS) else "neutral",
        "order_ids": sorted({m.upper() for m in ORDER_RE.findall(text)}),
    }


@dataclass
class RunResult:
    run_id: str
    answer: str
    outcome: str  # resolved | pending_approval | escalated
    intent: str
    provider: str | None
    steps: int
    usage: Usage
    cost_usd: float
    latency_ms: float
    tools_called: list[str] = field(default_factory=list)
    trace: list[dict[str, Any]] = field(default_factory=list)
    conversation_id: str = ""  # send it with the next message to continue


class SupportWorkflow:
    def __init__(self, router: LLMRouter, kb: KnowledgeBase, orders: OrderStore, store: Store, settings: Settings):
        self.router, self.kb, self.orders, self.store, self.settings = router, kb, orders, store, settings
        self._busy: set[str] = set()  # conversations being answered (per replica, like the rate limiter)
        self._busy_lock = threading.Lock()

    def load_conversation(self, conversation_id: str, customer_id: str | None) -> Conversation:
        """Raises ConversationError if this customer can't continue the conversation."""
        state = self.store.get_conversation(conversation_id)
        if not state or state["customer_id"] != customer_id:  # same answer for both: don't reveal that it exists
            raise ConversationError(404, "conversation not found")
        if len(state["turns"]) >= self.settings.max_conversation_turns:
            raise ConversationError(409, "this conversation has reached its limit, please start a new one")
        return Conversation(**state)

    def handle(
        self,
        message: str,
        customer_id: str | None = None,
        on_event: Callable[[dict], None] | None = None,
        conversation_id: str | None = None,
    ) -> RunResult:
        """Handle one ticket. on_event, if given, receives live progress events (used for
        streaming to the UI): step, text (redacted answer pieces), discard, tool."""
        run_id = uuid.uuid4().hex[:12]
        key = conversation_id or run_id  # a conversation is named after its first run
        with self._busy_lock:
            if key in self._busy:
                raise ConversationError(409, "the previous message is still being answered")
            self._busy.add(key)
        token = run_id_var.set(run_id)
        try:
            convo = (
                self.load_conversation(conversation_id, customer_id)
                if conversation_id
                else Conversation(run_id, customer_id)
            )
            return self._handle(run_id, message, convo, on_event)
        finally:
            run_id_var.reset(token)
            with self._busy_lock:
                self._busy.discard(key)

    def _handle(
        self, run_id: str, message: str, convo: Conversation, on_event: Callable[[dict], None] | None
    ) -> RunResult:
        s, customer_id = self.settings, convo.customer_id

        def emit(event: dict) -> None:
            if on_event:
                on_event(event)

        trace = Trace(run_id)

        with trace.span("guard_input") as span:
            redacted, pii = redact_pii(message)
            redacted = redacted.replace("<", "&lt;").replace(">", "&gt;")  # can't fake our XML sections
            injection = detect_injection(message)
            span.update(pii_redacted=pii, injection_patterns=injection)
            for kind in pii:
                GUARDRAIL_EVENTS.labels(f"pii_{kind.lower()}").inc()
            if injection:
                GUARDRAIL_EVENTS.labels("prompt_injection").inc()
                log.warning("possible prompt injection", extra={"patterns": injection})

        with trace.span("triage") as span:
            tri = triage(redacted)
            span.update(tri)

        # Facts about the whole conversation, not just this message (see conversation.py).
        convo.injection_suspected |= bool(injection)
        convo.refund_requested |= tri["intent"] == "refund_return"
        convo.order_ids = sorted({*convo.order_ids, *tri["order_ids"]})

        customer = self.orders.get_customer(customer_id)
        ctx = tools.ToolContext(
            run_id,
            customer_id if customer else None,
            self.kb,
            self.orders,
            self.store,
            s.refund_auto_approve_limit,
            injection_suspected=convo.injection_suspected,
            refund_requested=convo.refund_requested,
        )
        user_turn = build_user_turn(redacted, customer, tri)
        history = [*convo.history(), Message("user", user_turn)]
        usage, cost, provider, answer, forced_escalation = Usage(), 0.0, None, "", None

        def false_promise(text: str) -> bool:
            """The text claims a refund, but no tool call issued or requested one."""
            return claims_refund(text) and not any(
                e["tool"] == "issue_refund" and e["result"].get("status") in ("approved", "pending_approval")
                for e in convo.events + ctx.events
            )

        def emit_text(text: str) -> None:
            if not false_promise(text):  # never show it, not even until the final answer replaces it
                emit({"type": "text", "text": text})

        deadline = self.router.deadline(s.ticket_time_budget_s)
        step = 0
        for step in range(1, s.max_agent_steps + 1):  # noqa: B007 (step used after loop)
            emit({"type": "step", "step": step})
            # Streamed text passes the output PII guard sentence by sentence before it leaves.
            redactor = StreamRedactor(emit_text)

            def discard(r: StreamRedactor = redactor) -> None:
                r.discard()
                emit({"type": "discard"})

            with trace.span("llm_call", step=step) as span:
                try:
                    resp = self.router.complete(
                        SYSTEM_PROMPT,
                        history,
                        tools.TOOL_SPECS,
                        prefer=provider,
                        deadline=deadline,
                        on_text=redactor.feed if on_event else None,
                        on_discard=discard,
                    )
                except AllProvidersFailed as e:
                    span["error"] = str(e)
                    log.error("all providers failed", extra={"error": str(e)})
                    timed_out = isinstance(e, TimeBudgetExceeded)
                    forced_escalation = "time_budget_exceeded" if timed_out else "llm_unavailable"
                    break
                span.update(
                    provider=resp.provider,
                    model=resp.model,
                    stop_reason=resp.stop_reason,
                    input_tokens=resp.usage.input_tokens,
                    output_tokens=resp.usage.output_tokens,
                    cost_usd=round(resp.cost_usd, 6),
                    tool_calls=[tc.name for tc in resp.message.tool_calls],
                )
            provider = resp.provider
            usage, cost = usage + resp.usage, cost + resp.cost_usd
            history.append(resp.message)

            if resp.stop_reason == "tool_use" and resp.message.tool_calls:
                discard()  # text written before a tool call ("let me check...") is not the answer
                for call in resp.message.tool_calls:
                    with trace.span(f"tool:{call.name}", arguments=call.arguments) as span:
                        content, is_error = tools.execute(call, ctx, s.max_tool_result_chars)
                        span.update(is_error=is_error, result_preview=content[:300])
                    emit({"type": "tool", "name": call.name, "is_error": is_error})
                    history.append(
                        Message("tool", content, tool_call_id=call.id, tool_name=call.name, is_error=is_error)
                    )
                continue
            if resp.stop_reason == "refusal":
                forced_escalation = "model_refusal"
                break
            redactor.flush()
            answer = resp.message.content
            break
        else:
            forced_escalation = "max_steps_exceeded"

        with trace.span("guard_output") as span:
            if not forced_escalation and false_promise(answer):
                forced_escalation = "false_refund_promise"
                GUARDRAIL_EVENTS.labels("false_refund_promise").inc()
                log.warning("answer promised a refund that no tool issued")
            if not forced_escalation and not answer.strip():
                forced_escalation = "empty_answer"
            if forced_escalation:
                answer = FALLBACK_ANSWER
            answer, pii_out = redact_pii(answer)
            span.update(pii_redacted=pii_out, forced_escalation=forced_escalation)

        outcome = self._outcome(ctx.events, forced_escalation)
        if outcome == "escalated":
            with trace.span("handoff") as span:
                span["summary"] = handoff_summary(
                    redacted, convo.order_ids, convo.events + ctx.events, forced_escalation
                )
        latency_ms = trace.elapsed_ms
        TICKETS.labels(outcome, tri["intent"]).inc()
        TICKET_LATENCY.observe(latency_ms / 1000)
        result = RunResult(
            run_id,
            answer,
            outcome,
            tri["intent"],
            provider,
            step,
            usage,
            round(cost, 6),
            round(latency_ms, 1),
            [e["tool"] for e in ctx.events],
            trace.spans,
            convo.id,
        )
        self.store.save_run(
            {
                "id": run_id,
                "customer_id": customer_id,
                "ticket": redacted,
                "answer": answer,
                "outcome": outcome,
                "intent": tri["intent"],
                "provider": provider,
                "steps": step,
                "input_tokens": usage.input_tokens,
                "output_tokens": usage.output_tokens,
                "cost_usd": result.cost_usd,
                "latency_ms": result.latency_ms,
                "trace": {"spans": trace.spans, "tool_events": ctx.events, "conversation_id": convo.id},
            }
        )
        convo.turns.append({"user": user_turn, "assistant": answer})  # the answer the customer saw
        convo.events += ctx.events
        self.store.save_conversation(convo.id, asdict(convo))
        log.info(
            "ticket handled",
            extra={
                "outcome": outcome,
                "intent": tri["intent"],
                "provider": provider,
                "cost_usd": result.cost_usd,
                "latency_ms": result.latency_ms,
            },
        )
        return result

    @staticmethod
    def _outcome(events: list[dict[str, Any]], forced_escalation: str | None) -> str:
        """The business outcome is derived from what tools actually did, not from what the
        model *said*: a model claiming "refund issued" doesn't make it true."""
        if forced_escalation or any(e["tool"] == "escalate_to_human" and not e["is_error"] for e in events):
            return "escalated"
        if any(e["result"].get("status") == "pending_approval" for e in events):
            return "pending_approval"
        return "resolved"
