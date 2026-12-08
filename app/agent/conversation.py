"""Conversation memory: what is carried from one customer message to the next.

Models have no memory, so earlier messages are sent again with every new one. We keep the
customer's messages and the answers that were actually sent, not the tool results between
them: those are the bulk of the tokens, and order data goes stale, so the agent looks it up
again. The stored history only ever grows at the end (append-only).

The safety facts are carried too. Otherwise an attacker could send the injection in one
message and the refund request in the next, and the second message would look harmless.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.llm.base import Message


class ConversationError(Exception):
    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status, self.detail = status, detail


@dataclass
class Conversation:
    id: str
    customer_id: str | None
    turns: list[dict[str, str]] = field(default_factory=list)  # [{"user": ..., "assistant": ...}]
    events: list[dict[str, Any]] = field(default_factory=list)  # tool calls of earlier turns
    order_ids: list[str] = field(default_factory=list)
    injection_suspected: bool = False
    refund_requested: bool = False

    def history(self) -> list[Message]:
        return [m for t in self.turns for m in (Message("user", t["user"]), Message("assistant", t["assistant"]))]
