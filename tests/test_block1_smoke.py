"""Block 1 smoke tests: /health, SPA serving, /mcp auth, host protection, and tool execution."""

import secrets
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


@pytest.fixture()
def live_server(monkeypatch: pytest.MonkeyPatch):
    """Run an isolated FastAPI + MCP instance on an ephemeral local port."""
    token = f"test-token-{secrets.token_urlsafe(12)}"
    monkeypatch.setenv("DEV_MCP_TOKEN", token)
    monkeypatch.setenv("DATABASE_URL", "")
    get_settings.cache_clear()

    port = _free_port()
    config = uvicorn.Config(
        create_app(),
        host="127.0.0.1",
        port=port,
        log_level="warning",
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    base_url = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        try:
            resp = httpx.get(f"{base_url}/health", timeout=0.5)
            if resp.status_code == 200:
                break
        except httpx.HTTPError:
            time.sleep(0.05)
    else:
        server.should_exit = True
        thread.join(timeout=2)
        pytest.fail("Uvicorn smoke server did not become healthy in time")

    try:
        yield base_url, token
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        get_settings.cache_clear()


def test_health_and_ui_shell(live_server):
    base_url, _ = live_server
    r_health = httpx.get(f"{base_url}/health")
    assert r_health.status_code == 200
    assert r_health.json()["status"] == "ok"

    r_root = httpx.get(f"{base_url}/")
    assert r_root.status_code == 200
    assert "Twiggy Genie" in r_root.text


def test_mcp_rejects_missing_token_and_invalid_host(live_server):
    base_url, token = live_server

    r_no_auth = httpx.post(
        f"{base_url}/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "initialize"},
        headers={"Accept": "application/json, text/event-stream"},
    )
    assert r_no_auth.status_code == 401

    r_bad_token = httpx.post(
        f"{base_url}/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "initialize"},
        headers={
            "Authorization": "Bearer wrong-token",
            "Accept": "application/json, text/event-stream",
        },
    )
    assert r_bad_token.status_code == 401

    r_bad_host = httpx.post(
        f"{base_url}/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "initialize"},
        headers={
            "Host": "evil.example.com",
            "Authorization": f"Bearer {token}",
            "Accept": "application/json, text/event-stream",
        },
    )
    assert r_bad_host.status_code == 421


@pytest.mark.asyncio
async def test_mcp_streamable_http_client_lists_contract_tools(live_server):
    base_url, token = live_server
    expected_tools = {
        "search_restaurants",
        "get_menu",
        "add_to_cart",
        "view_cart",
        "preview_order",
        "place_order",
        "track_order",
        "cancel_order",
        "update_cart_item",
        "add_restriction",
        "get_past_orders",
    }
    async with httpx.AsyncClient(
        headers={"Authorization": f"Bearer {token}"},
        timeout=10.0,
    ) as http_client:
        async with streamable_http_client(
            f"{base_url}/mcp",
            http_client=http_client,
        ) as (read_stream, write_stream, _):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                tools_result = await session.list_tools()
                tool_names = {t.name for t in tools_result.tools}
                assert tool_names == expected_tools
                for tool in tools_result.tools:
                    assert tool.inputSchema is not None
                    assert tool.outputSchema is not None
