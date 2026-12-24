"""Day 3 Step 1 tests: G3 live order status SSE and G2 'your usual' preference memory."""

import json
import os
import socket
import threading
import time

import httpx
import pytest
import uvicorn

from app.config import get_settings
from app.main import create_app


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.fixture(scope="module")
def g2_g3_server():
    prev_sim = os.environ.get("SIM_SPEED")
    os.environ["SIM_SPEED"] = "60"
    get_settings.cache_clear()
    port = _free_port()
    config = uvicorn.Config(create_app(), host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    base_url = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 20.0
    while time.monotonic() < deadline:
        try:
            if httpx.get(f"{base_url}/health", timeout=1.0).status_code == 200:
                break
        except httpx.HTTPError:
            time.sleep(0.1)
    try:
        yield base_url
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        if prev_sim is None:
            os.environ.pop("SIM_SPEED", None)
        else:
            os.environ["SIM_SPEED"] = prev_sim
        get_settings.cache_clear()


def _parse_sse(raw: str) -> list[tuple[str, dict]]:
    out: list[tuple[str, dict]] = []
    ev = "message"
    for line in raw.splitlines():
        if line.startswith("event: "):
            ev = line[7:].strip()
        elif line.startswith("data: "):
            out.append((ev, json.loads(line[6:].strip())))
    return out


def test_g3_order_sse_and_g2_usual_orders(g2_g3_server):
    with httpx.Client(base_url=g2_g3_server, timeout=45.0) as client:
        tok_a = client.post(
            "/api/eval/token",
            json={"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 1000},
        ).json()["token"]
        tok_b = client.post(
            "/api/eval/token",
            json={"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 1000},
        ).json()["token"]
        hdr_a = {"Authorization": f"Bearer {tok_a}"}
        hdr_b = {"Authorization": f"Bearer {tok_b}"}

        # Place D0001 twice and D0005 once -> D0001 is most frequent usual order
        for dish_id in ("D0001", "D0001", "D0005"):
            client.post("/api/cart", json={"dish_id": dish_id, "quantity": 1}, headers=hdr_a)
            cid = client.post("/api/orders/preview", json={}, headers=hdr_a).json()["confirmation_id"]
            placed = client.post("/api/orders", json={"confirmation_id": cid, "accept_warnings": False}, headers=hdr_a)
            assert placed.status_code == 200
            last_order_id = placed.json()["order_id"]

        # G2 check: usual_orders ranks D0001 (order_count=2) first
        past = client.get("/api/orders", headers=hdr_a).json()
        assert len(past["usual_orders"]) >= 2
        assert past["usual_orders"][0]["items"][0]["dish_id"] == "D0001"
        assert past["usual_orders"][0]["order_count"] == 2

        # User B gets 404 on User A's SSE events
        assert client.get(f"/api/orders/{last_order_id}/events", headers=hdr_b).status_code == 404

        # Place a fresh order right before opening SSE so we observe the transition from early stage forward
        client.post("/api/cart", json={"dish_id": "D0001", "quantity": 1}, headers=hdr_a)
        cid_fresh = client.post("/api/orders/preview", json={}, headers=hdr_a).json()["confirmation_id"]
        fresh_order_id = client.post(
            "/api/orders",
            json={"confirmation_id": cid_fresh, "accept_warnings": False},
            headers=hdr_a,
        ).json()["order_id"]

        # G3 SSE check: with SIM_SPEED=60, 1 real second = 1 simulated minute
        r_sse = client.get(
            f"/api/orders/{fresh_order_id}/events",
            params={"max_events": 2},
            headers=hdr_a,
            timeout=40.0,
        )
        assert r_sse.status_code == 200
        events = _parse_sse(r_sse.text)
        stage_order = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]
        statuses = [d["status"] for _, d in events]
        assert len(statuses) == 2
        assert stage_order.index(statuses[1]) > stage_order.index(statuses[0])

        # G2 Genie check: "My usual" rebuilds D0001 into cart and pauses for confirm
        settings = get_settings()
        has_gemini = bool(settings.google_api_key and not settings.google_api_key.startswith("your-"))
        if has_gemini or settings.groq_api_key:
            r_chat = client.post(
                "/api/chat",
                json={"chat_id": "g2-usual", "message": "My usual"},
                headers=hdr_a,
                timeout=180.0,
            )
            assert r_chat.status_code == 200
            chat_evs = _parse_sse(r_chat.text)
            card = next((d["confirm_card"] for ev, d in chat_evs if ev == "interrupt"), None)
            assert card is not None
            assert card["items"][0]["dish_id"] == "D0001"
