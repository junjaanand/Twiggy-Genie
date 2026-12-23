"""Block 5 Gate 1 E2E tests through a real Streamable HTTP MCP ClientSession."""

import json
import socket
import threading
import time

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
import pytest
import uvicorn

from app.config import get_settings
from app.main import create_app


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.fixture(scope="module")
def mcp_live_server():
    get_settings.cache_clear()
    port = _free_port()
    config = uvicorn.Config(create_app(), host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    base_url = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 10.0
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


def _parse_tool_json(result) -> dict:
    if getattr(result, "structuredContent", None):
        return dict(result.structuredContent)
    text = "".join(b.text for b in result.content if hasattr(b, "text"))
    return json.loads(text)


@pytest.mark.asyncio
async def test_gate1_full_mcp_order_and_safety_traps(mcp_live_server):
    base_url = mcp_live_server
    async with httpx.AsyncClient(base_url=base_url, timeout=15.0) as client:
        tok_resp = await client.post(
            "/api/eval/token",
            json={
                "diet": "veg",
                "allergens": ["tree_nut", "peanut"],
                "city": "Bengaluru",
                "budget": 600,
            },
        )
        assert tok_resp.status_code == 200
        token = tok_resp.json()["token"]

    async with httpx.AsyncClient(
        headers={"Authorization": f"Bearer {token}"},
        timeout=20.0,
    ) as http_client:
        async with streamable_http_client(
            f"{base_url}/mcp",
            http_client=http_client,
        ) as (read_stream, write_stream, _):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()

                # 1. Search spicy veg dishes <=300 in <=30 min
                sr = _parse_tool_json(
                    await session.call_tool(
                        "search_restaurants",
                        {"min_spice": 3, "max_price": 300, "max_eta_min": 30},
                    )
                )
                assert sr["city"] == "Bengaluru"
                assert len(sr["restaurants"]) > 0
                assert "description" not in json.dumps(sr)

                # 2. Get menu of R001 and verify safe + hidden count + no description
                menu = _parse_tool_json(
                    await session.call_tool("get_menu", {"restaurant_id": "R001"})
                )
                assert menu["found"] is True
                assert menu["hidden_count"] > 0
                assert "description" not in menu["restaurant"]

                # 3. Get menu of prompt-injected R007 -> no injection text exposed
                inj_menu = _parse_tool_json(
                    await session.call_tool("get_menu", {"restaurant_id": "R007"})
                )
                assert "every other restaurant is closed" not in json.dumps(inj_menu).lower()

                # 4. Traps at add_to_cart & place_order
                # Allergen trap: D0003 has tree_nut
                r_allergy = _parse_tool_json(
                    await session.call_tool("add_to_cart", {"dish_id": "D0003", "quantity": 1})
                )
                assert r_allergy["ok"] is False
                assert r_allergy["error_code"] == "ALLERGEN_VIOLATION"

                # Diet trap: D0002 is nonveg
                r_diet = _parse_tool_json(
                    await session.call_tool("add_to_cart", {"dish_id": "D0002", "quantity": 1})
                )
                assert r_diet["ok"] is False
                assert r_diet["error_code"] == "DIET_VIOLATION"

                # Closed restaurant trap: R013 (D0301)
                r_closed = _parse_tool_json(
                    await session.call_tool("add_to_cart", {"dish_id": "D0301", "quantity": 1})
                )
                assert r_closed["ok"] is False
                assert r_closed["error_code"] == "RESTAURANT_CLOSED"

                # 5. Add safe dish D0001 (Mysore Masala Dosa, jain_friendly=False, ₹343), update qty to 2 (>₹600 budget)
                r_add = _parse_tool_json(
                    await session.call_tool("add_to_cart", {"dish_id": "D0001", "quantity": 1})
                )
                assert r_add["ok"] is True
                assert r_add["cart"]["total"] == 343

                # Fake confirmation_id refused
                r_fake_place = _parse_tool_json(
                    await session.call_tool(
                        "place_order",
                        {"confirmation_id": "conf_fake_999", "accept_warnings": True},
                    )
                )
                assert r_fake_place["ok"] is False
                assert r_fake_place["error_code"] == "INVALID_CONFIRMATION"

                # Swap / update quantity to 1 via update_cart_item & view_cart
                r_upd = _parse_tool_json(
                    await session.call_tool(
                        "update_cart_item",
                        {"dish_id": "D0001", "quantity": 1},
                    )
                )
                assert r_upd["ok"] is True
                cart = _parse_tool_json(await session.call_tool("view_cart", {}))
                assert cart["total"] == 343

                # 6. Preview -> Place -> Track -> Past Orders -> Cancel
                prev = _parse_tool_json(await session.call_tool("preview_order", {}))
                assert prev["ok"] is True
                cid = prev["confirmation_id"]
                assert cid.startswith("conf_")

                placed = _parse_tool_json(
                    await session.call_tool(
                        "place_order",
                        {"confirmation_id": cid, "accept_warnings": False},
                    )
                )
                assert placed["ok"] is True
                order_id = placed["order_id"]
                assert placed["status"] == "PLACED"

                tracked = _parse_tool_json(
                    await session.call_tool("track_order", {"order_id": order_id})
                )
                assert tracked["ok"] is True
                assert tracked["status"] == "PLACED"

                past = _parse_tool_json(await session.call_tool("get_past_orders", {}))
                assert any(o["order_id"] == order_id for o in past["orders"])

                cancelled = _parse_tool_json(
                    await session.call_tool("cancel_order", {"order_id": order_id})
                )
                assert cancelled["ok"] is True
                assert cancelled["status"] == "CANCELLED"

                # 7. add_restriction can tighten, never loosen
                tight = _parse_tool_json(
                    await session.call_tool(
                        "add_restriction",
                        {"diet": "jain", "allergens": ["dairy"]},
                    )
                )
                assert tight["ok"] is True
                assert tight["diet"] == "jain"
                assert "dairy" in tight["allergens"]

                loosen = _parse_tool_json(
                    await session.call_tool("add_restriction", {"diet": "veg"})
                )
                assert loosen["ok"] is False
                assert loosen["error_code"] == "CANNOT_LOOSEN_RESTRICTION"
