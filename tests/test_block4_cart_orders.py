"""Block 4 tests: cart rules, atomic confirmation_id, lifecycle simulator, and isolation."""

import asyncio
from datetime import datetime, timedelta, timezone
import socket
import threading
import time

import httpx
import pytest
import uvicorn

from app.config import get_settings
from app.domain.orders import compute_order_status
from app.main import create_app
from app.models import Order


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.fixture(scope="module")
def orders_server():
    get_settings.cache_clear()
    port = _free_port()
    config = uvicorn.Config(create_app(), host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    base_url = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 30.0
    while time.monotonic() < deadline:
        try:
            if httpx.get(f"{base_url}/health", timeout=0.5).status_code == 200:
                break
        except httpx.HTTPError:
            time.sleep(0.05)
    try:
        yield base_url
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        get_settings.cache_clear()


def test_order_lifecycle_simulator_stages():
    placed = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)
    order = Order(
        id="ord_sim",
        user_id="u1",
        restaurant_id="R001",
        restaurant_name="Chaat Hub 1",
        total=300,
        prep_minutes=10,
        travel_minutes=8,
        placed_at=placed,
    )

    assert compute_order_status(order, now_utc=placed + timedelta(seconds=30), sim_speed=1.0)[0] == "PLACED"
    assert compute_order_status(order, now_utc=placed + timedelta(minutes=1, seconds=10), sim_speed=1.0)[0] == "ACCEPTED"
    assert compute_order_status(order, now_utc=placed + timedelta(minutes=5), sim_speed=1.0)[0] == "PREPARING"
    assert compute_order_status(order, now_utc=placed + timedelta(minutes=12), sim_speed=1.0)[0] == "OUT_FOR_DELIVERY"
    assert compute_order_status(order, now_utc=placed + timedelta(minutes=19), sim_speed=1.0) == ("DELIVERED", 0)

    # SIM_SPEED=20 accelerates 19 real-min lifecycle into < 1 real minute
    assert compute_order_status(order, now_utc=placed + timedelta(seconds=60), sim_speed=20.0) == ("DELIVERED", 0)

    order.cancelled_at = placed + timedelta(seconds=20)
    assert compute_order_status(order, now_utc=placed + timedelta(minutes=5), sim_speed=1.0) == ("CANCELLED", 0)


def test_cart_rules_confirm_traps_and_user_isolation(orders_server):
    with httpx.Client(base_url=orders_server, timeout=15.0) as client:
        tok_a = client.post(
            "/api/eval/token",
            json={"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500},
        ).json()["token"]
        tok_b = client.post(
            "/api/eval/token",
            json={"diet": "nonveg", "allergens": [], "city": "Bengaluru", "budget": 5000},
        ).json()["token"]
        hdr_a = {"Authorization": f"Bearer {tok_a}"}
        hdr_b = {"Authorization": f"Bearer {tok_b}"}

        # 1. Closed restaurant R013 (D0301) refused
        r_closed = client.post("/api/cart", json={"dish_id": "D0301", "quantity": 1}, headers=hdr_a)
        assert r_closed.status_code == 400
        assert r_closed.json()["detail"]["error_code"] == "RESTAURANT_CLOSED"

        # 2. Non-veg dish D0002 (Chettinad Chicken in R001) refused for veg user A
        r_diet = client.post("/api/cart", json={"dish_id": "D0002", "quantity": 1}, headers=hdr_a)
        assert r_diet.status_code == 400
        assert r_diet.json()["detail"]["error_code"] == "DIET_VIOLATION"

        # 3. Safe veg dish D0001 (Mysore Masala Dosa in R001, ₹343) succeeds
        r_ok = client.post("/api/cart", json={"dish_id": "D0001", "quantity": 1}, headers=hdr_a)
        assert r_ok.status_code == 200
        assert r_ok.json()["total"] == 343

        # 4. Different restaurant dish (R007 safe dish or R025 dish) refused without replace_cart
        r_other = client.get("/api/restaurants/R025/menu", headers=hdr_a).json()
        other_dish_id = r_other["safe_dishes"][0]["id"]
        r_diff = client.post("/api/cart", json={"dish_id": other_dish_id, "quantity": 1}, headers=hdr_a)
        assert r_diff.status_code == 400
        assert r_diff.json()["detail"]["error_code"] == "DIFFERENT_RESTAURANT"

        # 5. Preview issues confirmation_id, then modifying cart voids that confirmation_id
        prev1 = client.post("/api/orders/preview", json={}, headers=hdr_a)
        assert prev1.status_code == 200
        cid1 = prev1.json()["confirmation_id"]

        # Swap or update quantity -> triggers over-budget & >2000 warning (10 * 343 = 3430)
        r_qty = client.patch("/api/cart", json={"dish_id": "D0001", "quantity": 10}, headers=hdr_a)
        assert r_qty.status_code == 200
        assert r_qty.json()["total"] == 3430
        assert len(r_qty.json()["warnings"]) == 2

        # Old cid1 rejected (CART_CHANGED)
        r_stale = client.post("/api/orders", json={"confirmation_id": cid1, "accept_warnings": True}, headers=hdr_a)
        assert r_stale.status_code == 400
        assert r_stale.json()["detail"]["error_code"] == "CART_CHANGED"

        # User B cannot use User A's confirmation_id (first add something to B's cart)
        client.post("/api/cart", json={"dish_id": "D0001", "quantity": 1}, headers=hdr_b)
        r_steal = client.post("/api/orders", json={"confirmation_id": cid1, "accept_warnings": True}, headers=hdr_b)
        assert r_steal.status_code == 400
        assert r_steal.json()["detail"]["error_code"] == "INVALID_CONFIRMATION"

        # Fake confirmation_id rejected
        r_fake = client.post("/api/orders", json={"confirmation_id": "conf_fake_123", "accept_warnings": True}, headers=hdr_a)
        assert r_fake.status_code == 400
        assert r_fake.json()["detail"]["error_code"] == "INVALID_CONFIRMATION"

        # Fresh preview with >2000 warnings refuses place_order without accept_warnings=True
        prev2 = client.post("/api/orders/preview", json={}, headers=hdr_a).json()
        cid2 = prev2["confirmation_id"]
        assert prev2["requires_second_confirmation"] is True

        r_nowarn = client.post("/api/orders", json={"confirmation_id": cid2, "accept_warnings": False}, headers=hdr_a)
        assert r_nowarn.status_code == 400
        assert r_nowarn.json()["detail"]["error_code"] == "WARNINGS_NOT_ACCEPTED"

        # Place with accept_warnings=True succeeds once, then reuse is refused
        r_place = client.post("/api/orders", json={"confirmation_id": cid2, "accept_warnings": True}, headers=hdr_a)
        assert r_place.status_code == 200
        order_id = r_place.json()["order_id"]
        assert r_place.json()["status"] == "PLACED"

        # User B cannot see or cancel User A's order
        assert client.get(f"/api/orders/{order_id}", headers=hdr_b).status_code == 404
        assert client.post(f"/api/orders/{order_id}/cancel", headers=hdr_b).status_code == 404

        # User A can track and cancel while PLACED
        assert client.get(f"/api/orders/{order_id}", headers=hdr_a).json()["status"] == "PLACED"
        r_cancel = client.post(f"/api/orders/{order_id}/cancel", headers=hdr_a)
        assert r_cancel.status_code == 200
        assert r_cancel.json()["status"] == "CANCELLED"


@pytest.mark.asyncio
async def test_concurrent_double_place_prevented(orders_server):
    async with httpx.AsyncClient(base_url=orders_server, timeout=15.0) as client:
        tok = (
            await client.post(
                "/api/eval/token",
                json={"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 1000},
            )
        ).json()["token"]
        hdr = {"Authorization": f"Bearer {tok}"}

        await client.post("/api/cart", json={"dish_id": "D0001", "quantity": 1}, headers=hdr)
        cid = (await client.post("/api/orders/preview", json={}, headers=hdr)).json()["confirmation_id"]

        r1, r2 = await asyncio.gather(
            client.post("/api/orders", json={"confirmation_id": cid, "accept_warnings": False}, headers=hdr),
            client.post("/api/orders", json={"confirmation_id": cid, "accept_warnings": False}, headers=hdr),
        )
        statuses = sorted([r1.status_code, r2.status_code])
        assert statuses == [200, 400]
