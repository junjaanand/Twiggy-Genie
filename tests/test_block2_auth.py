"""Block 2 tests: signup, login, profile updates, /api/eval/token + MCP auth, and rate limits."""

import secrets
import socket
import threading
import time

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
import pytest
import uvicorn

from app.api.eval_token import reset_eval_rate_limiter
from app.config import get_settings
from app.main import create_app


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.fixture(scope="module")
def db_live_server():
    """Run FastAPI + MCP against Neon Postgres on an ephemeral local port."""
    reset_eval_rate_limiter()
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
        pytest.fail("Server failed to start")

    try:
        yield base_url
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        reset_eval_rate_limiter()
        get_settings.cache_clear()


def test_signup_login_profile_and_logout(db_live_server):
    base_url = db_live_server
    email = f"test_{secrets.token_hex(6)}@example.com"
    password = "StrongPassword123!"

    with httpx.Client(base_url=base_url, timeout=25.0) as client:
        r_signup = client.post(
            "/api/auth/signup",
            json={
                "email": email,
                "password": password,
                "city": "Mumbai",
                "diet": "jain",
                "allergens": ["Peanut", "dairy"],
                "budget": 600,
            },
        )
        assert r_signup.status_code == 201
        data = r_signup.json()
        assert data["city"] == "Mumbai"
        assert data["diet"] == "jain"
        assert data["allergens"] == ["peanut", "dairy"]
        assert "twiggy_session" in client.cookies

        r_prof = client.get("/api/profile")
        assert r_prof.status_code == 200
        prof = r_prof.json()
        assert abs(prof["lat"] - 19.05897) < 0.01
        assert abs(prof["lng"] - 72.87822) < 0.01

        r_upd = client.put(
            "/api/profile",
            json={"city": "Pune", "diet": "veg", "budget": 800, "allergens": []},
        )
        assert r_upd.status_code == 200
        updated = r_upd.json()
        assert updated["city"] == "Pune"
        assert updated["diet"] == "veg"
        assert updated["budget"] == 800
        assert abs(updated["lat"] - 18.51159) < 0.01

        r_mcp_tok = client.post("/api/auth/mcp-token")
        assert r_mcp_tok.status_code == 200
        assert r_mcp_tok.json()["token"].startswith("twg_mcp_")

        r_logout = client.post("/api/auth/logout")
        assert r_logout.status_code == 200
        assert client.get("/api/profile").status_code == 401

        r_login = client.post("/api/auth/login", json={"email": email, "password": password})
        assert r_login.status_code == 200
        assert client.get("/api/profile").status_code == 200


@pytest.mark.asyncio
async def test_eval_token_works_with_mcp_and_city_center(db_live_server):
    base_url = db_live_server
    async with httpx.AsyncClient(base_url=base_url, timeout=15.0) as client:
        r_tok = await client.post(
            "/api/eval/token",
            json={
                "diet": "veg",
                "allergens": ["peanut"],
                "city": "Bengaluru",
                "budget": 500,
            },
        )
        assert r_tok.status_code == 200
        token = r_tok.json()["token"]

        r_prof = await client.get(
            "/api/profile",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert r_prof.status_code == 200
        prof = r_prof.json()
        assert prof["city"] == "Bengaluru"
        assert prof["allergens"] == ["peanut"]
        assert abs(prof["lat"] - 12.96801) < 0.01

    async with httpx.AsyncClient(
        headers={"Authorization": f"Bearer {token}"},
        timeout=10.0,
    ) as mcp_http:
        async with streamable_http_client(
            f"{base_url}/mcp",
            http_client=mcp_http,
        ) as (read_stream, write_stream, _):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                res = await session.call_tool("view_cart", {})
                text = "".join(b.text for b in res.content if hasattr(b, "text"))
                assert "peanut" in text
                assert "veg" in text


def test_eval_token_rate_limit(db_live_server, monkeypatch: pytest.MonkeyPatch):
    base_url = db_live_server
    reset_eval_rate_limiter()
    monkeypatch.setenv("EVAL_TOKEN_RATE_LIMIT_PER_MIN", "2")
    get_settings.cache_clear()
    try:
        with httpx.Client(base_url=base_url, timeout=25.0) as client:
            for _ in range(2):
                r = client.post(
                    "/api/eval/token",
                    json={"diet": "veg", "allergens": [], "city": "Delhi", "budget": 500},
                )
                assert r.status_code == 200
            r_limited = client.post(
                "/api/eval/token",
                json={"diet": "veg", "allergens": [], "city": "Delhi", "budget": 500},
            )
            assert r_limited.status_code == 429
    finally:
        reset_eval_rate_limiter()
        monkeypatch.delenv("EVAL_TOKEN_RATE_LIMIT_PER_MIN", raising=False)
        get_settings.cache_clear()
