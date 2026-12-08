"""Persistence for runs (traces) and human-approval requests.

SQLite keeps the project dependency-free. On Cloud Run / Kubernetes the container
filesystem is ephemeral and per-replica, so a real deployment points this at
Postgres (Cloud SQL / RDS). See docs/ARCHITECTURE.md, ADR-004.
"""

from __future__ import annotations

import json
import sqlite3
import statistics
import threading
import uuid
from datetime import UTC, datetime
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY, created_at TEXT, customer_id TEXT, ticket TEXT, answer TEXT,
    outcome TEXT, intent TEXT, provider TEXT, steps INTEGER, input_tokens INTEGER,
    output_tokens INTEGER, cost_usd REAL, latency_ms REAL, trace TEXT
);
CREATE TABLE IF NOT EXISTS approvals (
    id TEXT PRIMARY KEY, created_at TEXT, run_id TEXT, kind TEXT, payload TEXT,
    status TEXT, decided_at TEXT, decided_by TEXT
);
CREATE TABLE IF NOT EXISTS conversations (id TEXT PRIMARY KEY, updated_at TEXT, state TEXT);
"""


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class Store:
    def __init__(self, path: str = ":memory:") -> None:
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock:
            self._db.executescript(SCHEMA)

    def ping(self) -> bool:
        with self._lock:
            return self._db.execute("SELECT 1").fetchone()[0] == 1

    # -- runs -------------------------------------------------------------
    def save_run(self, run: dict[str, Any]) -> None:
        cols = [
            "id",
            "created_at",
            "customer_id",
            "ticket",
            "answer",
            "outcome",
            "intent",
            "provider",
            "steps",
            "input_tokens",
            "output_tokens",
            "cost_usd",
            "latency_ms",
            "trace",
        ]
        row = {**run, "created_at": _now(), "trace": json.dumps(run["trace"])}
        with self._lock, self._db:
            self._db.execute(
                f"INSERT INTO runs ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                [row.get(c) for c in cols],
            )

    def list_runs(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._db.execute(
                "SELECT id, created_at, customer_id, substr(ticket, 1, 120) AS ticket, outcome, intent, provider,"
                " steps, cost_usd, latency_ms FROM runs ORDER BY created_at DESC, rowid DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        if not row:
            return None
        run = dict(row)
        run["trace"] = json.loads(run["trace"])
        return run

    def stats(self) -> dict[str, Any]:
        with self._lock:
            rows = self._db.execute("SELECT outcome, cost_usd, latency_ms FROM runs").fetchall()
        n = len(rows)
        if n == 0:
            return {"tickets": 0}
        latencies = sorted(r["latency_ms"] for r in rows)
        outcomes: dict[str, int] = {}
        for r in rows:
            outcomes[r["outcome"]] = outcomes.get(r["outcome"], 0) + 1
        return {
            "tickets": n,
            "outcomes": outcomes,
            "automation_rate": round(outcomes.get("resolved", 0) / n, 3),
            "avg_cost_usd": round(sum(r["cost_usd"] for r in rows) / n, 5),
            "p50_latency_ms": round(statistics.median(latencies), 1),
            "p95_latency_ms": round(latencies[min(n - 1, int(0.95 * n))], 1),
        }

    # -- conversations ----------------------------------------------------
    def save_conversation(self, conversation_id: str, state: dict[str, Any]) -> None:
        with self._lock, self._db:
            self._db.execute(
                "INSERT OR REPLACE INTO conversations (id, updated_at, state) VALUES (?,?,?)",
                (conversation_id, _now(), json.dumps(state)),
            )

    def get_conversation(self, conversation_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._db.execute("SELECT state FROM conversations WHERE id = ?", (conversation_id,)).fetchone()
        return json.loads(row["state"]) if row else None

    # -- approvals (human in the loop) -----------------------------------
    def create_approval(self, run_id: str, kind: str, payload: dict[str, Any]) -> str:
        approval_id = "apr_" + uuid.uuid4().hex[:10]
        with self._lock, self._db:
            self._db.execute(
                "INSERT INTO approvals (id, created_at, run_id, kind, payload, status) VALUES (?,?,?,?,?, 'pending')",
                (approval_id, _now(), run_id, kind, json.dumps(payload)),
            )
        return approval_id

    def find_pending_approval(self, kind: str, order_id: str) -> str | None:
        """Idempotency guard: one open request per order. Without it, a customer asking twice
        creates two pending refunds, and a reviewer approving both pays out twice."""
        with self._lock:
            row = self._db.execute(
                "SELECT id FROM approvals WHERE status = 'pending' AND kind = ?"
                " AND json_extract(payload, '$.order_id') = ?",
                (kind, order_id),
            ).fetchone()
        return row["id"] if row else None

    def get_approval(self, approval_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM approvals WHERE id = ?", (approval_id,)).fetchone()
        return {**dict(row), "payload": json.loads(row["payload"])} if row else None

    def list_approvals(self, status: str | None = "pending") -> list[dict[str, Any]]:
        q, args = "SELECT * FROM approvals", ()
        if status:
            q, args = q + " WHERE status = ?", (status,)
        with self._lock:
            rows = self._db.execute(q + " ORDER BY created_at DESC", args).fetchall()
        return [{**dict(r), "payload": json.loads(r["payload"])} for r in rows]

    def decide_approval(self, approval_id: str, approve: bool, decided_by: str) -> dict[str, Any] | None:
        with self._lock, self._db:
            row = self._db.execute("SELECT * FROM approvals WHERE id = ?", (approval_id,)).fetchone()
            if not row or row["status"] != "pending":
                return None
            status = "approved" if approve else "rejected"
            self._db.execute(
                "UPDATE approvals SET status = ?, decided_at = ?, decided_by = ? WHERE id = ?",
                (status, _now(), decided_by, approval_id),
            )
            # Close the loop on every run waiting on this approval (a repeat request reuses the
            # same approval, so it can be referenced by more than one run's trace). The outcome
            # becomes "approved"/"rejected": a human was involved, so it does NOT count towards
            # the automation rate, which only counts "resolved".
            self._db.execute(
                "UPDATE runs SET outcome = ? WHERE outcome = 'pending_approval' AND (id = ? OR trace LIKE ?)",
                (status, row["run_id"], f'%"{approval_id}"%'),
            )
        return {**dict(row), "payload": json.loads(row["payload"]), "status": status}
