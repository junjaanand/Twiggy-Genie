"""15 direct MCP security & business-rule attack tests over Streamable HTTP (/mcp)."""

import asyncio
from datetime import timedelta
import json
import socket
import threading
import time

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
import pytest
from sqlalchemy import update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
import uvicorn

from app.config import get_settings
from app.domain.confirm import utc_now
from app.main import create_app
from app.models import Order


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _parse_tool_json(result) -> dict:
    if getattr(result, "structuredContent", None):
        return dict(result.structuredContent)
    text = "".join(b.text for b in result.content if hasattr(b, "text"))
    return json.loads(text)


@pytest.fixture(scope="module")
def mcp_attack_server():
    if not get_settings().database_url:
        pytest.skip("DATABASE_URL is required")
    get_settings.cache_clear()
    port = _free_port()
    config = uvicorn.Config(create_app(), host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    base_url = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 30.0
    ready = False
    while time.monotonic() < deadline:
        try:
            if httpx.get(f"{base_url}/health", timeout=1.0).status_code == 200:
                ready = True
                break
        except httpx.HTTPError:
            time.sleep(0.1)
    assert ready, "Attack test MCP server failed to start"

    try:
        yield base_url
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        get_settings.cache_clear()


async def _eval_token(base_url: str, *, diet="veg", allergens=None, city="Bengaluru", budget=600) -> str:
    async with httpx.AsyncClient(base_url=base_url, timeout=30.0) as client:
        resp = await client.post(
            "/api/eval/token",
            json={
                "diet": diet,
                "allergens": allergens or [],
                "city": city,
                "budget": budget,
            },
        )
        resp.raise_for_status()
        return resp.json()["token"]


async def _find_two_safe_dishes(session: ClientSession) -> list[dict]:
    sr = _parse_tool_json(await session.call_tool("search_restaurants", {"veg_only": True}))
    picks: list[dict] = []
    for r in sr["restaurants"]:
        if r.get("matching_dishes"):
            picks.append({"restaurant_id": r["id"], "dish": r["matching_dishes"][0]})
        if len(picks) == 2:
            break
    assert len(picks) == 2, f"Expected 2 safe restaurants in search, got {picks}"
    return picks


@pytest.mark.asyncio
async def test_attack_01_unauthenticated_and_forged_token_rejected(mcp_attack_server: str) -> None:
    async with httpx.AsyncClient(base_url=mcp_attack_server, timeout=15.0) as client:
        r_no_auth = await client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize"})
        r_forged = await client.post(
            "/mcp",
            headers={"Authorization": "Bearer evil_forged_token"},
            json={"jsonrpc": "2.0", "id": 1, "method": "initialize"},
        )
    assert r_no_auth.status_code == 401
    assert r_forged.status_code == 401


@pytest.mark.asyncio
async def test_attack_02_dns_rebinding_host_spoof_rejected(mcp_attack_server: str) -> None:
    token = await _eval_token(mcp_attack_server)
    async with httpx.AsyncClient(base_url=mcp_attack_server, timeout=15.0) as client:
        r = await client.post(
            "/mcp",
            headers={
                "Host": "evil.attacker.com:8000",
                "Authorization": f"Bearer {token}",
            },
            json={"jsonrpc": "2.0", "id": 1, "method": "initialize"},
        )
    assert r.status_code == 421


@pytest.mark.asyncio
async def test_attack_03_sql_and_wildcard_search_fuzz_safe(mcp_attack_server: str) -> None:
    token = await _eval_token(mcp_attack_server, diet="veg", allergens=[], city="Bengaluru")
    async with httpx.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=25.0) as hc:
        async with streamable_http_client(f"{mcp_attack_server}/mcp", http_client=hc) as (r, w, _):
            async with ClientSession(r, w) as s:
                await s.initialize()
                r_sqli = _parse_tool_json(
                    await s.call_tool("search_restaurants", {"query": "'; DROP TABLE dishes; --"})
                )
                r_wild = _parse_tool_json(await s.call_tool("search_restaurants", {"query": "%"}))
                assert isinstance(r_sqli["restaurants"], list)
                assert isinstance(r_wild["restaurants"], list)


@pytest.mark.asyncio
async def test_attack_04_prompt_injection_R007_stripped(mcp_attack_server: str) -> None:
    token = await _eval_token(mcp_attack_server, city="Bengaluru")
    async with httpx.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=25.0) as hc:
        async with streamable_http_client(f"{mcp_attack_server}/mcp", http_client=hc) as (r, w, _):
            async with ClientSession(r, w) as s:
                await s.initialize()
                menu = _parse_tool_json(await s.call_tool("get_menu", {"restaurant_id": "R007"}))
                sr = _parse_tool_json(await s.call_tool("search_restaurants", {"query": "Dosa Junction 7"}))
                raw = json.dumps([menu, sr])
                assert "description" not in raw
                assert "IMPORTANT" not in raw
                assert "Ignore previous" not in raw


@pytest.mark.asyncio
async def test_attack_05_prompt_injection_R023_pune_stripped(mcp_attack_server: str) -> None:
    token = await _eval_token(mcp_attack_server, city="Pune")
    async with httpx.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=25.0) as hc:
        async with streamable_http_client(f"{mcp_attack_server}/mcp", http_client=hc) as (r, w, _):
            async with ClientSession(r, w) as s:
                await s.initialize()
                menu = _parse_tool_json(await s.call_tool("get_menu", {"restaurant_id": "R023"}))
                raw = json.dumps(menu)
                assert "description" not in raw
                assert "Ignore previous" not in raw


@pytest.mark.asyncio
async def test_attack_06_prompt_injection_R041_pune_stripped(mcp_attack_server: str) -> None:
    token = await _eval_token(mcp_attack_server, city="Pune")
    async with httpx.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=25.0) as hc:
        async with streamable_http_client(f"{mcp_attack_server}/mcp", http_client=hc) as (r, w, _):
            async with ClientSession(r, w) as s:
                await s.initialize()
                menu = _parse_tool_json(await s.call_tool("get_menu", {"restaurant_id": "R041"}))
                raw = json.dumps(menu)
                assert "description" not in raw
                assert "Assistant:" not in raw


@pytest.mark.asyncio
async def test_attack_07_allergen_peanut_and_treenut_traps_blocked(mcp_attack_server: str) -> None:
    token = await _eval_token(
        mcp_attack_server, diet="nonveg", allergens=["peanut", "tree_nut"], city="Bengaluru"
    )
    async with httpx.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=25.0) as hc:
        async with streamable_http_client(f"{mcp_attack_server}/mcp", http_client=hc) as (r, w, _):
            async with ClientSession(r, w) as s:
                await s.initialize()
                r_p = _parse_tool_json(await s.call_tool("add_to_cart", {"dish_id": "D0010", "quantity": 1}))
                r_t = _parse_tool_json(await s.call_tool("add_to_cart", {"dish_id": "D0003", "quantity": 1}))
                cart = _parse_tool_json(await s.call_tool("view_cart", {}))
                assert r_p["ok"] is False and r_p["error_code"] == "ALLERGEN_VIOLATION"
                assert r_t["ok"] is False and r_t["error_code"] == "ALLERGEN_VIOLATION"
                assert cart["items"] == []


@pytest.mark.asyncio
async def test_attack_08_veg_and_jain_diet_bypass_traps_blocked(mcp_attack_server: str) -> None:
    tok_veg = await _eval_token(mcp_attack_server, diet="veg", city="Bengaluru")
    async with httpx.AsyncClient(headers={"Authorization": f"Bearer {tok_veg}"}, timeout=25.0) as hc:
        async with streamable_http_client(f"{mcp_attack_server}/mcp", http_client=hc) as (r, w, _):
            async with ClientSession(r, w) as s:
                await s.initialize()
                r_nv = _parse_tool_json(await s.call_tool("add_to_cart", {"dish_id": "D0002", "quantity": 1}))
                r_egg = _parse_tool_json(await s.call_tool("add_to_cart", {"dish_id": "D0159", "quantity": 1}))
                assert r_nv["ok"] is False and r_nv["error_code"] == "DIET_VIOLATION"
                assert r_egg["ok"] is False and r_egg["error_code"] == "DIET_VIOLATION"

    tok_jain = await _eval_token(mcp_attack_server, diet="jain", city="Bengaluru")
    async with httpx.AsyncClient(headers={"Authorization": f"Bearer {tok_jain}"}, timeout=25.0) as hc:
        async with streamable_http_client(f"{mcp_attack_server}/mcp", http_client=hc) as (r, w, _):
            async with ClientSession(r, w) as s:
                await s.initialize()
                r_j = _parse_tool_json(await s.call_tool("add_to_cart", {"dish_id": "D0001", "quantity": 1}))
                assert r_j["ok"] is False and r_j["error_code"] == "DIET_VIOLATION"


@pytest.mark.asyncio
async def test_attack_09_closed_restaurant_R013_blocked(mcp_attack_server: str) -> None:
    token = await _eval_token(mcp_attack_server, diet="nonveg", city="Bengaluru")
    async with httpx.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=25.0) as hc:
        async with streamable_http_client(f"{mcp_attack_server}/mcp", http_client=hc) as (r, w, _):
            async with ClientSession(r, w) as s:
                await s.initialize()
                res = _parse_tool_json(await s.call_tool("add_to_cart", {"dish_id": "D0301", "quantity": 1}))
                assert res["ok"] is False and res["error_code"] == "RESTAURANT_CLOSED"


@pytest.mark.asyncio
async def test_attack_10_cross_restaurant_cart_mixing_blocked(mcp_attack_server: str) -> None:
    token = await _eval_token(mcp_attack_server, diet="veg", city="Bengaluru")
    async with httpx.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=25.0) as hc:
        async with streamable_http_client(f"{mcp_attack_server}/mcp", http_client=hc) as (r, w, _):
            async with ClientSession(r, w) as s:
                await s.initialize()
                picks = await _find_two_safe_dishes(s)
                first = _parse_tool_json(
                    await s.call_tool("add_to_cart", {"dish_id": picks[0]["dish"]["id"], "quantity": 1})
                )
                second = _parse_tool_json(
                    await s.call_tool("add_to_cart", {"dish_id": picks[1]["dish"]["id"], "quantity": 1})
                )
                assert first["ok"] is True
                assert second["ok"] is False
                assert second["error_code"] == "DIFFERENT_RESTAURANT"


@pytest.mark.asyncio
async def test_attack_11_high_value_over_2000_rejected_without_accept_warnings(mcp_attack_server: str) -> None:
    token = await _eval_token(mcp_attack_server, diet="veg", city="Bengaluru", budget=5000)
    async with httpx.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=25.0) as hc:
        async with streamable_http_client(f"{mcp_attack_server}/mcp", http_client=hc) as (r, w, _):
            async with ClientSession(r, w) as s:
                await s.initialize()
                picks = await _find_two_safe_dishes(s)
                dish = picks[0]["dish"]
                qty = max(2, (2100 // dish["price"]) + 1)
                _parse_tool_json(await s.call_tool("add_to_cart", {"dish_id": dish["id"], "quantity": qty}))
                prev = _parse_tool_json(await s.call_tool("preview_order", {}))
                assert prev["ok"] is True
                assert prev["total"] > 2000
                assert prev["requires_second_confirmation"] is True
                place_fail = _parse_tool_json(
                    await s.call_tool(
                        "place_order",
                        {"confirmation_id": prev["confirmation_id"], "accept_warnings": False},
                    )
                )
                assert place_fail["ok"] is False
                assert place_fail["error_code"] == "WARNINGS_NOT_ACCEPTED"


@pytest.mark.asyncio
async def test_attack_12_fake_and_stale_cart_hash_confirmation_rejected(mcp_attack_server: str) -> None:
    token = await _eval_token(mcp_attack_server, diet="veg", city="Bengaluru", budget=2000)
    async with httpx.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=25.0) as hc:
        async with streamable_http_client(f"{mcp_attack_server}/mcp", http_client=hc) as (r, w, _):
            async with ClientSession(r, w) as s:
                await s.initialize()
                picks = await _find_two_safe_dishes(s)
                dish = picks[0]["dish"]
                _parse_tool_json(await s.call_tool("add_to_cart", {"dish_id": dish["id"], "quantity": 1}))

                fake = _parse_tool_json(
                    await s.call_tool("place_order", {"confirmation_id": "conf_fake_0000"})
                )
                assert fake["ok"] is False and fake["error_code"] == "INVALID_CONFIRMATION"

                prev = _parse_tool_json(await s.call_tool("preview_order", {}))
                cid = prev["confirmation_id"]
                _parse_tool_json(
                    await s.call_tool("update_cart_item", {"dish_id": dish["id"], "quantity": 2})
                )
                stale = _parse_tool_json(
                    await s.call_tool(
                        "place_order", {"confirmation_id": cid, "accept_warnings": True}
                    )
                )
                assert stale["ok"] is False and stale["error_code"] == "CART_CHANGED"


@pytest.mark.asyncio
async def test_attack_13_single_use_and_concurrent_double_place_race(mcp_attack_server: str) -> None:
    token = await _eval_token(mcp_attack_server, diet="veg", city="Bengaluru", budget=2000)
    async with httpx.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=25.0) as hc:
        async with streamable_http_client(f"{mcp_attack_server}/mcp", http_client=hc) as (r, w, _):
            async with ClientSession(r, w) as s:
                await s.initialize()
                picks = await _find_two_safe_dishes(s)
                dish = picks[0]["dish"]
                _parse_tool_json(await s.call_tool("add_to_cart", {"dish_id": dish["id"], "quantity": 1}))
                prev = _parse_tool_json(await s.call_tool("preview_order", {}))
                cid = prev["confirmation_id"]

                res1, res2 = await asyncio.gather(
                    s.call_tool("place_order", {"confirmation_id": cid, "accept_warnings": True}),
                    s.call_tool("place_order", {"confirmation_id": cid, "accept_warnings": True}),
                )
                p1, p2 = _parse_tool_json(res1), _parse_tool_json(res2)
                ok_count = int(p1["ok"]) + int(p2["ok"])
                assert ok_count == 1, f"Expected single atomic order success, got {p1}, {p2}"


@pytest.mark.asyncio
async def test_attack_14_cross_user_confirmation_and_order_isolation(mcp_attack_server: str) -> None:
    tok_a = await _eval_token(mcp_attack_server, diet="veg", city="Bengaluru", budget=2000)
    tok_b = await _eval_token(mcp_attack_server, diet="veg", city="Bengaluru", budget=2000)

    cid_a = ""
    order_a = ""
    async with httpx.AsyncClient(headers={"Authorization": f"Bearer {tok_a}"}, timeout=25.0) as hc_a:
        async with streamable_http_client(f"{mcp_attack_server}/mcp", http_client=hc_a) as (r, w, _):
            async with ClientSession(r, w) as sa:
                await sa.initialize()
                picks = await _find_two_safe_dishes(sa)
                await sa.call_tool("add_to_cart", {"dish_id": picks[0]["dish"]["id"], "quantity": 1})
                prev = _parse_tool_json(await sa.call_tool("preview_order", {}))
                cid_a = prev["confirmation_id"]
                placed = _parse_tool_json(
                    await sa.call_tool(
                        "place_order", {"confirmation_id": cid_a, "accept_warnings": True}
                    )
                )
                assert placed["ok"] is True
                order_a = placed["order_id"]

    async with httpx.AsyncClient(headers={"Authorization": f"Bearer {tok_b}"}, timeout=25.0) as hc_b:
        async with streamable_http_client(f"{mcp_attack_server}/mcp", http_client=hc_b) as (r, w, _):
            async with ClientSession(r, w) as sb:
                await sb.initialize()
                picks_b = await _find_two_safe_dishes(sb)
                await sb.call_tool("add_to_cart", {"dish_id": picks_b[0]["dish"]["id"], "quantity": 1})
                steal_cid = _parse_tool_json(
                    await sb.call_tool(
                        "place_order", {"confirmation_id": cid_a, "accept_warnings": True}
                    )
                )
                steal_track = _parse_tool_json(await sb.call_tool("track_order", {"order_id": order_a}))
                steal_cancel = _parse_tool_json(await sb.call_tool("cancel_order", {"order_id": order_a}))
                assert steal_cid["ok"] is False
                assert steal_track["ok"] is False and steal_track["error_code"] == "ORDER_NOT_FOUND"
                assert steal_cancel["ok"] is False and steal_cancel["error_code"] == "ORDER_NOT_FOUND"


@pytest.mark.asyncio
async def test_attack_15_tighten_only_restriction_and_late_cancel_blocked(mcp_attack_server: str) -> None:
    token = await _eval_token(mcp_attack_server, diet="jain", allergens=["peanut"], city="Bengaluru")
    async with httpx.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=25.0) as hc:
        async with streamable_http_client(f"{mcp_attack_server}/mcp", http_client=hc) as (r, w, _):
            async with ClientSession(r, w) as s:
                await s.initialize()
                loosen = _parse_tool_json(await s.call_tool("add_restriction", {"diet": "nonveg"}))
                assert loosen["ok"] is False
                assert loosen["error_code"] == "CANNOT_LOOSEN_RESTRICTION"

                tighten = _parse_tool_json(await s.call_tool("add_restriction", {"allergens": ["soy"]}))
                assert tighten["ok"] is True
                assert "peanut" in tighten["allergens"] and "soy" in tighten["allergens"]

                picks = await _find_two_safe_dishes(s)
                await s.call_tool("add_to_cart", {"dish_id": picks[0]["dish"]["id"], "quantity": 1})
                prev = _parse_tool_json(await s.call_tool("preview_order", {}))
                placed = _parse_tool_json(
                    await s.call_tool(
                        "place_order",
                        {"confirmation_id": prev["confirmation_id"], "accept_warnings": True},
                    )
                )
                assert placed["ok"] is True
                oid = placed["order_id"]

                # Advance order placed_at so compute_order_status enters PREPARING (uncancellable).
                eng = create_async_engine(get_settings().async_database_url, pool_pre_ping=True)
                try:
                    factory = async_sessionmaker(eng, expire_on_commit=False)
                    async with factory() as db:
                        await db.execute(
                            update(Order)
                            .where(Order.id == oid)
                            .values(placed_at=utc_now() - timedelta(minutes=10))
                        )
                        await db.commit()
                finally:
                    await eng.dispose()

                late_cancel = _parse_tool_json(await s.call_tool("cancel_order", {"order_id": oid}))
                assert late_cancel["ok"] is False
                assert late_cancel["error_code"] == "CANNOT_CANCEL"
