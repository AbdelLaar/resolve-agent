import pytest
from fastapi.testclient import TestClient

from app.config import get_settings


@pytest.fixture
def client(monkeypatch):
    def make(api_keys: str = ""):
        monkeypatch.setenv("API_KEYS", api_keys)
        get_settings.cache_clear()
        from app.main import app

        return TestClient(app)

    yield make
    get_settings.cache_clear()


def test_health_and_ready(client):
    with client() as c:
        assert c.get("/healthz").json() == {"status": "ok"}
        assert c.get("/readyz").json()["status"] == "ready"
        assert "llm_requests_total" in c.get("/metrics").text or c.get("/metrics").status_code == 200


def test_ticket_roundtrip_and_human_approval(client):
    with client() as c:
        r = c.post("/v1/tickets", json={"message": "Refund ORD-1001, tent zipper defective", "customer_id": "C-100"})
        assert r.status_code == 200 and r.json()["outcome"] == "pending_approval"
        run = c.get(f"/v1/runs/{r.json()['run_id']}").json()
        assert run["trace"]["tool_events"]
        approval = c.get("/v1/approvals").json()[0]
        decided = c.post(f"/v1/approvals/{approval['id']}", json={"approve": True}).json()
        assert decided["status"] == "approved"
        assert c.post(f"/v1/approvals/{approval['id']}", json={"approve": True}).status_code == 404
        assert c.get("/v1/stats").json()["tickets"] >= 1


REFUND_1001 = {"message": "Please refund ORD-1001, the tent zipper is defective.", "customer_id": "C-100"}


def test_repeat_request_reuses_approval_and_decision_updates_all_runs(client):
    with client() as c:
        first = c.post("/v1/tickets", json=REFUND_1001).json()
        second = c.post("/v1/tickets", json=REFUND_1001).json()
        approvals = c.get("/v1/approvals").json()
        assert len(approvals) == 1  # no duplicate request -> no double payout
        c.post(f"/v1/approvals/{approvals[0]['id']}", json={"approve": True})
        for run in (first, second):
            assert c.get(f"/v1/runs/{run['run_id']}").json()["outcome"] == "approved"
        stats = c.get("/v1/stats").json()
        assert stats["outcomes"]["approved"] == 2 and stats["automation_rate"] == 0  # human-touched != automated


def test_rejection_updates_run(client):
    with client() as c:
        run = c.post("/v1/tickets", json=REFUND_1001).json()
        approval = c.get("/v1/approvals").json()[0]
        c.post(f"/v1/approvals/{approval['id']}", json={"approve": False})
        assert c.get(f"/v1/runs/{run['run_id']}").json()["outcome"] == "rejected"


def test_cannot_approve_refund_for_order_no_longer_eligible(client):
    with client() as c:
        c.post("/v1/tickets", json=REFUND_1001)
        approval = c.get("/v1/approvals").json()[0]
        c.app.state.orders.mark_refunded("ORD-1001", 189.0)  # refunded through another channel meanwhile
        r = c.post(f"/v1/approvals/{approval['id']}", json={"approve": True})
        assert r.status_code == 409 and "already been refunded" in r.json()["detail"]
        assert c.get("/v1/approvals").json()[0]["status"] == "pending"  # still open, reviewer must reject


def test_api_key_enforced(client):
    with client("secret-key") as c:
        assert c.post("/v1/tickets", json={"message": "hi"}).status_code == 401
        ok = c.post("/v1/tickets", json={"message": "How do I reset my password?"}, headers={"X-API-Key": "secret-key"})
        assert ok.status_code == 200


def test_roi_endpoint(client):
    with client() as c:
        r = c.post("/v1/roi", json={"automation_rate": 0.5}).json()
        assert r["monthly_net_savings"] > 0 and len(r["sensitivity"]) == 5
        assert c.post("/v1/roi", json={"bogus": 1}).status_code == 422


def test_replay_reruns_a_stored_ticket(client):
    with client() as c:
        first = c.post("/v1/tickets", json={"message": "Where is my order ORD-1003?", "customer_id": "C-100"}).json()
        r = c.post(f"/v1/runs/{first['run_id']}/replay")
        assert r.status_code == 200
        body = r.json()
        assert body["original_outcome"] == first["outcome"]  # hint: what outcome did `first` have?
        assert body["replay"]["run_id"] != first["run_id"]  # hint: the replay must be a NEW run
        assert c.post("/v1/runs/does-not-exist/replay").status_code == 404


def test_rate_limit_on_expensive_endpoints(client, monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_PER_MINUTE", "2")
    ticket = {"message": "Where is my order ORD-1003?", "customer_id": "C-100"}
    with client() as c:
        assert c.post("/v1/tickets", json=ticket).status_code == 200
        assert c.post("/v1/tickets", json=ticket).status_code == 200
        blocked = c.post("/v1/tickets", json=ticket)
        assert blocked.status_code == 429  # (1) which code means "too many requests"?
        assert int(blocked.headers["Retry-After"]) >= 1  # (2) the smallest value Retry-After can have
        assert c.get("/v1/stats").status_code == 200  # (3) a cheap endpoint: is it still allowed?


def test_ticket_stream_sends_live_events_then_the_result(client):
    import json

    with client() as c:
        r = c.post("/v1/tickets/stream", json={"message": "Where is ORD-1003?", "customer_id": "C-100"})
        assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
        events = [json.loads(line[6:]) for line in r.text.splitlines() if line.startswith("data: ")]
        types = [e["type"] for e in events]
        assert types[0] == "step" and "tool" in types and types[-1] == "done"
        done = events[-1]["result"]
        streamed = "".join(e["text"] for e in events if e["type"] == "text")
        assert done["outcome"] == "resolved" and streamed.strip() == done["answer"].strip()
        assert c.get(f"/v1/runs/{done['run_id']}").status_code == 200  # stored like any ticket


ADDRESS_1005 = {"message": "Change the address of ORD-1005 to Lindenweg 4, 50667 Cologne", "customer_id": "C-100"}


def test_address_changes_only_after_confirmation(client):
    with client() as c:
        orders = c.app.state.orders
        first, repeat = (c.post("/v1/tickets", json=ADDRESS_1005).json() for _ in range(2))
        assert first["outcome"] == repeat["outcome"] == "pending_approval"
        assert "shipping_address" not in orders.get_order("ORD-1005", "C-100")  # only requested so far
        [request] = [a for a in c.get("/v1/approvals").json() if a["kind"] == "address_change"]
        assert c.post(f"/v1/approvals/{request['id']}", json={"approve": True}).status_code == 200
        assert orders.get_order("ORD-1005", "C-100")["shipping_address"] == "Lindenweg 4, 50667 Cologne"
        for run in (first, repeat):  # the decision reaches both runs
            assert c.get(f"/v1/runs/{run['run_id']}").json()["outcome"] == "approved"


def test_address_change_is_refused_if_the_order_shipped_meanwhile(client):
    with client() as c:
        c.post("/v1/tickets", json=ADDRESS_1005)
        [request] = [a for a in c.get("/v1/approvals").json() if a["kind"] == "address_change"]
        c.app.state.orders._orders["ORD-1005"]["status"] = "shipped"
        r = c.post(f"/v1/approvals/{request['id']}", json={"approve": True})
        assert r.status_code == 409 and "already shipped" in r.json()["detail"]
        assert "shipping_address" not in c.app.state.orders.get_order("ORD-1005", "C-100")
        assert c.post(f"/v1/approvals/{request['id']}", json={"approve": False}).json()["status"] == "rejected"


def test_conversation_over_http_and_stream(client):
    with client() as c:
        first = c.post("/v1/tickets", json={"message": "Where is ORD-1003?", "customer_id": "C-100"}).json()
        follow_up = {"message": "And ORD-1005?", "conversation_id": first["conversation_id"]}
        assert '"type": "done"' in c.post("/v1/tickets/stream", json={**follow_up, "customer_id": "C-100"}).text
        for path in ("/v1/tickets", "/v1/tickets/stream"):
            assert c.post(path, json={**follow_up, "customer_id": "C-200"}).status_code == 404
