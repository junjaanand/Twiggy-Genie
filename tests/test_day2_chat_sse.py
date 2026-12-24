"""Day 2 Step 2 tests: streaming /api/chat SSE, double-confirm warnings, and thread isolation."""

import json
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
def chat_server():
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
        get_settings.cache_clear()


def _parse_sse(raw_text: str) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []
    cur_event = "message"
    for line in raw_text.splitlines():
        if line.startswith("event: "):
            cur_event = line[7:].strip()
        elif line.startswith("data: "):
            events.append((cur_event, json.loads(line[6:].strip())))
    return events


@pytest.mark.asyncio
async def test_chat_sse_double_confirm_and_thread_isolation(chat_server):
    settings = get_settings()
    has_gemini = bool(settings.google_api_key and not settings.google_api_key.startswith("your-"))
    if not has_gemini and not settings.groq_api_key:
        pytest.skip("Neither GOOGLE_API_KEY nor GROQ_API_KEY is configured")

    async with httpx.AsyncClient(base_url=chat_server, timeout=120.0) as client:
        tok_a = (
            await client.post(
                "/api/eval/token",
                json={"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 400},
            )
        ).json()["token"]
        tok_b = (
            await client.post(
                "/api/eval/token",
                json={"diet": "veg", "allergens": [], "city": "Mumbai", "budget": 500},
            )
        ).json()["token"]
        hdr_a = {"Authorization": f"Bearer {tok_a}"}
        hdr_b = {"Authorization": f"Bearer {tok_b}"}

        # Turn 1: Order 2 Mysore Masala Dosas from R001 (2 * 343 = ₹686 > ₹400 budget -> triggers warning)
        r1 = await client.post(
            "/api/chat",
            json={
                "chat_id": "c1",
                "message": "Order 2 Mysore Masala Dosa from Chaat Hub 1 (R001)",
            },
            headers=hdr_a,
        )
        assert r1.status_code == 200
        ev1 = _parse_sse(r1.text)
        names1 = [e[0] for e in ev1]
        assert "tool_start" in names1
        assert "tool_result" in names1
        assert "cart_update" in names1
        assert "interrupt" in names1
        card1 = next(d["confirm_card"] for ev, d in ev1 if ev == "interrupt")
        assert card1["requires_second_confirmation"] is True
        assert card1["awaiting_second_yes"] is False
        assert card1["total"] > 400

        # Thread isolation: User B checking same chat_id="c1" sees empty thread and no confirm_card
        state_b = (await client.get("/api/chat/state", params={"chat_id": "c1"}, headers=hdr_b)).json()
        assert state_b["messages"] == []
        assert state_b["confirm_card"] is None

        # Turn 2: First "yes" with budget warning must ask a second time and NOT place order yet
        r2 = await client.post(
            "/api/chat",
            json={"chat_id": "c1", "action": "approve"},
            headers=hdr_a,
        )
        ev2 = _parse_sse(r2.text)
        card2 = next(d["confirm_card"] for ev, d in ev2 if ev == "interrupt")
        assert card2["awaiting_second_yes"] is True
        orders_mid = (await client.get("/api/orders", headers=hdr_a)).json()["orders"]
        assert len(orders_mid) == 0

        # Turn 3: Second "yes" (typed "haan") places the order and emits order_placed
        r3 = await client.post(
            "/api/chat",
            json={"chat_id": "c1", "message": "haan"},
            headers=hdr_a,
        )
        ev3 = _parse_sse(r3.text)
        names3 = [e[0] for e in ev3]
        assert "order_placed" in names3
        order = next(d["order"] for ev, d in ev3 if ev == "order_placed")
        assert order["status"] == "PLACED"
        assert order["total"] == card1["total"]
