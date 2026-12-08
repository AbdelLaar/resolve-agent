"""HTTP API (FastAPI).

Endpoints
  GET  /                         operator console (static UI)
  GET  /healthz, /readyz         liveness / readiness probes (Kubernetes, Cloud Run)
  GET  /metrics                  Prometheus metrics
  POST /v1/tickets               handle a support ticket with the agent
  POST /v1/tickets/stream        same, with live progress as Server-Sent Events
  GET  /v1/runs[/{id}]           run history and full traces
  POST /v1/runs/{id}/replay      re-run a stored ticket with the current code
  GET  /v1/stats                 automation rate, cost and latency KPIs
  GET  /v1/approvals             pending human-approval requests
  POST /v1/approvals/{id}        approve / reject (human in the loop)
  POST /v1/roi                   business-case calculator

Run locally:  uvicorn app.main:app --reload
"""

from __future__ import annotations

import json
import logging
import math
import queue
import secrets
import threading
import time
from collections.abc import Iterator
from contextlib import asynccontextmanager
from dataclasses import asdict
from typing import Annotated

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import BaseModel, Field

from app.agent.conversation import ConversationError
from app.agent.orders import OrderStore
from app.agent.workflow import RunResult, SupportWorkflow
from app.business.roi import ROIInputs, compute_roi, sensitivity
from app.config import BASE_DIR, get_settings
from app.llm import build_router
from app.observability.logging import configure_logging
from app.rag import build_kb
from app.storage import Store

STATIC_DIR = BASE_DIR / "static"
log = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    s = get_settings()
    configure_logging(s.log_level)
    app.state.settings = s
    app.state.rate_windows = {}
    app.state.store = Store(s.db_path)
    app.state.orders = OrderStore.from_file(s.orders_path)
    app.state.kb = build_kb(s)
    app.state.workflow = SupportWorkflow(build_router(s), app.state.kb, app.state.orders, app.state.store, s)
    yield


app = FastAPI(title="Resolve: agentic support resolution", version="0.1.0", lifespan=lifespan)


def require_api_key(request: Request, x_api_key: Annotated[str | None, Header()] = None) -> str:
    """API-key auth. If API_KEYS is unset the service runs in open dev mode.
    Production: put it behind an API gateway / IAP / OIDC and keep keys in a secret manager."""
    keys = request.app.state.settings.api_keys
    if not keys:
        return "dev"
    if x_api_key and any(secrets.compare_digest(x_api_key, k) for k in keys):  # constant-time compare
        return "key:" + x_api_key[:4]
    raise HTTPException(status_code=401, detail="invalid or missing X-API-Key")


Auth = Annotated[str, Depends(require_api_key)]


def rate_limit(request: Request, who: Auth) -> str:
    """At most N expensive requests per minute per caller (fixed one-minute window).
    In-memory and per replica; in production, enforce limits at the API gateway."""
    limit = request.app.state.settings.rate_limit_per_minute
    windows = request.app.state.rate_windows  # {caller: (window_start, count)}
    now = time.monotonic()
    start, count = windows.get(who, (now, 0))
    if now - start >= 60:
        start, count = now, 0
    if count >= limit:
        retry_after = max(1, math.ceil(start + 60 - now))
        raise HTTPException(429, "rate limit exceeded", headers={"Retry-After": str(retry_after)})
    windows[who] = (start, count + 1)
    return who


RateLimited = Annotated[str, Depends(rate_limit)]


class TicketIn(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    customer_id: str | None = Field(default=None, examples=["C-100"])
    # From an earlier answer, to continue that conversation. Leave it out to start a new one.
    conversation_id: str | None = None


class DecisionIn(BaseModel):
    approve: bool


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/healthz")
def healthz() -> dict:
    return {"status": "ok"}


@app.get("/readyz")
def readyz(request: Request) -> dict:
    st = request.app.state
    if not (st.store.ping() and st.kb.chunks):
        raise HTTPException(503, "not ready")
    return {"status": "ready", "kb_chunks": len(st.kb.chunks), "providers": st.settings.llm_providers}


@app.get("/metrics", include_in_schema=False)
def metrics() -> Response:
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


@app.exception_handler(ConversationError)
def conversation_error(_: Request, e: ConversationError) -> JSONResponse:
    return JSONResponse({"detail": e.detail}, status_code=e.status)


def result_dict(r: RunResult) -> dict:
    out = asdict(r)
    out["usage"] = {"input_tokens": r.usage.input_tokens, "output_tokens": r.usage.output_tokens}
    return out


@app.post("/v1/tickets")
def create_ticket(body: TicketIn, request: Request, _: RateLimited) -> dict:
    workflow = request.app.state.workflow
    return result_dict(workflow.handle(body.message, body.customer_id, conversation_id=body.conversation_id))


@app.post("/v1/tickets/stream")
def stream_ticket(body: TicketIn, request: Request, _: RateLimited) -> StreamingResponse:
    """Server-Sent Events: `step`, `text` (redacted answer pieces), `discard`, `tool`, then one
    `done` with the full result (or `error`). The workflow runs in a worker thread and pushes
    events into a queue; this generator drains it. If the client disconnects, the ticket still
    finishes and is stored, so an approval request is never left half-made."""
    events: queue.Queue[dict | None] = queue.Queue()
    workflow = request.app.state.workflow
    if body.conversation_id:  # fail with a proper status code while we still can: before streaming starts
        workflow.load_conversation(body.conversation_id, body.customer_id)

    def work() -> None:
        try:
            result = workflow.handle(body.message, body.customer_id, events.put, body.conversation_id)
            events.put({"type": "done", "result": result_dict(result)})
        except ConversationError as e:
            events.put({"type": "error", "detail": e.detail})
        except Exception:
            log.exception("streamed ticket failed")
            events.put({"type": "error", "detail": "internal error"})
        finally:
            events.put(None)  # end of stream

    threading.Thread(target=work, daemon=True).start()

    def sse() -> Iterator[str]:
        while (event := events.get()) is not None:
            yield f"event: {event['type']}\ndata: {json.dumps(event)}\n\n"

    # no-cache + X-Accel-Buffering: stop proxies (nginx, ingress) from holding events back
    return StreamingResponse(
        sse(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
    )


@app.get("/v1/runs")
def list_runs(request: Request, _: Auth, limit: int = 50) -> list[dict]:
    return request.app.state.store.list_runs(min(limit, 500))


@app.get("/v1/runs/{run_id}")
def get_run(run_id: str, request: Request, _: Auth) -> dict:
    run = request.app.state.store.get_run(run_id)
    if not run:
        raise HTTPException(404, "run not found")
    return run


@app.post("/v1/runs/{run_id}/replay")
def replay_run(run_id: str, request: Request, _: RateLimited) -> dict:
    """Re-run a stored ticket with the current code and compare outcomes (regression debugging).
    The stored ticket is the redacted text, so personal data is never replayed. A follow-up
    message is replayed on its own, without the conversation before it."""
    old_run = request.app.state.store.get_run(run_id)
    if not old_run:
        raise HTTPException(404, "run not found")
    result = request.app.state.workflow.handle(old_run["ticket"], old_run["customer_id"])
    return {"original_run_id": run_id, "original_outcome": old_run["outcome"], "replay": result_dict(result)}


@app.get("/v1/stats")
def stats(request: Request, _: Auth) -> dict:
    return request.app.state.store.stats()


@app.get("/v1/approvals")
def list_approvals(request: Request, _: Auth, status: str | None = "pending") -> list[dict]:
    return request.app.state.store.list_approvals(status)


@app.post("/v1/approvals/{approval_id}")
def decide(approval_id: str, body: DecisionIn, request: Request, who: Auth) -> dict:
    st = request.app.state
    pending = st.store.get_approval(approval_id)
    if not pending or pending["status"] != "pending":
        raise HTTPException(404, "approval not found or already decided")
    if body.approve and pending["kind"] == "refund":
        # Re-check policy at decision time: the world may have changed since the request
        # (e.g. the order was refunded through another ticket). Never pay out twice.
        p = pending["payload"]
        order = st.orders.get_order(p["order_id"], p["customer_id"])
        if not order or not order["refund_eligible"]:
            reason = order.get("refund_ineligible_reason", "not eligible") if order else "order not found"
            raise HTTPException(409, f"cannot approve: {reason}. Reject this request instead.")
    if body.approve and pending["kind"] == "address_change":
        # Checks ownership and status again: the order may have shipped since the request.
        p = pending["payload"]
        if error := st.orders.update_shipping_address(p["order_id"], p["customer_id"], p["address"]):
            raise HTTPException(409, f"cannot approve: {error}. Reject this request instead.")
    decided = st.store.decide_approval(approval_id, body.approve, who)
    if not decided:
        raise HTTPException(404, "approval not found or already decided")
    if decided["status"] == "approved" and decided["kind"] == "refund":
        p = decided["payload"]
        st.orders.mark_refunded(p["order_id"], p["amount"])
    return decided


@app.post("/v1/roi")
def roi(body: dict, _: Auth) -> dict:
    try:
        inputs = ROIInputs(**{**asdict(ROIInputs()), **body})
    except TypeError as e:
        raise HTTPException(422, str(e)) from e
    return {**compute_roi(inputs), "sensitivity": sensitivity(inputs)}


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
