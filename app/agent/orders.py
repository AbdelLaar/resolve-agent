"""Stand-in for the client's systems of record (order management, CRM).

In a real engagement this is an adapter over the client's APIs (Shopify, SAP,
Salesforce, Zendesk...). Integration work is usually most of the job. Keeping it
behind a small interface means the agent code doesn't change when the backend does.
"""

from __future__ import annotations

import copy
import json
import threading
from pathlib import Path
from typing import Any

RETURN_WINDOW_DAYS = 30


class OrderStore:
    def __init__(self, data: dict[str, Any]) -> None:
        self._customers = data["customers"]
        self._orders = {o["order_id"]: o for o in data["orders"]}
        self._lock = threading.Lock()

    @classmethod
    def from_file(cls, path: Path) -> OrderStore:
        return cls(json.loads(path.read_text(encoding="utf-8")))

    def get_customer(self, customer_id: str | None) -> dict[str, Any] | None:
        return self._customers.get(customer_id or "")

    def get_order(self, order_id: str, customer_id: str | None) -> dict[str, Any] | None:
        """Authorisation lives HERE, in code, not in the prompt: a customer can only see
        their own orders, whatever the model is tricked into asking for."""
        order = self._orders.get(order_id.upper())
        if not order or order["customer_id"] != customer_id:
            return None
        view = copy.deepcopy(order)
        view["refund_eligible"], reason = self._refund_eligibility(order)
        if reason:
            view["refund_ineligible_reason"] = reason
        return view

    @staticmethod
    def _refund_eligibility(order: dict[str, Any]) -> tuple[bool, str | None]:
        if order.get("refunded"):
            return False, "this order has already been refunded"
        if order["status"] != "delivered":
            return False, f"the order is still {order['status']}; refunds apply after delivery"
        if order["days_since_delivery"] > RETURN_WINDOW_DAYS:
            return False, f"it was delivered more than {RETURN_WINDOW_DAYS} days ago (outside the return window)"
        return True, None

    def mark_refunded(self, order_id: str, amount: float) -> None:
        with self._lock:
            self._orders[order_id]["refunded"] = True
            self._orders[order_id]["refund_amount"] = amount

    def update_shipping_address(self, order_id: str, customer_id: str | None, address: str) -> str | None:
        """Change the delivery address of an order. Returns an error message, or None on success."""
        with self._lock:  # check and change in one go, so the status can't change in between
            order = self._orders.get(order_id.upper())
            if not order or order["customer_id"] != customer_id:
                return "order not found on this account"
            if order["status"] != "processing":
                return f"the order is already {order['status']}; the address can't be changed"
            order["shipping_address"] = address
        return None
