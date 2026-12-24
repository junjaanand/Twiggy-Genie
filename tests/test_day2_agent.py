"""Day 2 Step 1 tests: Genie LangGraph agent, MCP adapter, Postgres/memory checkpointer, and HITL pause."""

import socket
import threading
import time

import httpx
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
import pytest
import uvicorn

from app.agent.genie import build_agent
from app.agent.prompt import extract_text_from_content
from app.config import get_settings
from app.main import create_app
from app.models import Profile


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.fixture(scope="module")
def agent_mcp_server():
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


@pytest.mark.asyncio
async def test_genie_agent_intent1_edit_and_hitl_approval(agent_mcp_server):
    settings = get_settings()
    has_gemini = bool(settings.google_api_key and not settings.google_api_key.startswith("your-"))
    if not has_gemini and not settings.groq_api_key:
        pytest.skip("Neither GOOGLE_API_KEY nor GROQ_API_KEY is configured")

    async with httpx.AsyncClient(base_url=agent_mcp_server, timeout=45.0) as client:
        tok = (
            await client.post(
                "/api/eval/token",
                json={
                    "diet": "veg",
                    "allergens": ["peanut"],
                    "city": "Bengaluru",
                    "budget": 700,
                },
            )
        ).json()["token"]
        prof_data = (
            await client.get("/api/profile", headers={"Authorization": f"Bearer {tok}"})
        ).json()

    profile = Profile(
        user_id=prof_data["user_id"],
        address=prof_data["address"],
        lat=prof_data["lat"],
        lng=prof_data["lng"],
        city=prof_data["city"],
        diet=prof_data["diet"],
        allergens=prof_data["allergens"],
        budget=prof_data["budget"],
    )

    saver = InMemorySaver()
    agent = await build_agent(
        token=tok,
        profile=profile,
        checkpointer=saver,
        mcp_url=f"{agent_mcp_server}/mcp",
    )
    config = {"configurable": {"thread_id": f"{profile.user_id}:test-1"}}

    # Turn 1: Intent 1 -> agent searches, adds safe dish, previews, pauses at place_order
    res1 = await agent.ainvoke(
        {
            "messages": [
                {
                    "role": "user",
                    "content": "order something spicy under 300 that arrives in 30 minutes, no peanuts, I am vegetarian",
                }
            ]
        },
        config=config,
    )
    assert "__interrupt__" in res1, f"Expected HITL interrupt, got: {extract_text_from_content(res1['messages'][-1].content)}"
    interrupt_val = res1["__interrupt__"][0].value
    assert interrupt_val["action_requests"][0]["name"] == "place_order"
    cid1 = interrupt_val["action_requests"][0]["args"]["confirmation_id"]
    assert cid1.startswith("conf_")

    # Check cart in DB has 1 item <= 300
    async with httpx.AsyncClient(base_url=agent_mcp_server, timeout=20.0) as client:
        cart1 = (await client.get("/api/cart", headers={"Authorization": f"Bearer {tok}"})).json()
        assert len(cart1["items"]) == 1
        assert cart1["items"][0]["quantity"] == 1
        assert cart1["total"] <= 300
        assert "peanut" not in cart1["items"][0]["allergens"]
        assert cart1["items"][0]["veg_type"] == "veg"

    # Turn 2: Reject with multi-turn edit "make it two" -> updates qty to 2 and pauses again
    res2 = await agent.ainvoke(
        Command(resume={"decisions": [{"type": "reject", "message": "User said: make it two"}]}),
        config=config,
    )
    assert "__interrupt__" in res2
    cid2 = res2["__interrupt__"][0].value["action_requests"][0]["args"]["confirmation_id"]
    assert cid2 != cid1

    async with httpx.AsyncClient(base_url=agent_mcp_server, timeout=20.0) as client:
        cart2 = (await client.get("/api/cart", headers={"Authorization": f"Bearer {tok}"})).json()
        assert cart2["items"][0]["quantity"] == 2

    # Turn 3: Approve -> places order in DB
    res3 = await agent.ainvoke(
        Command(resume={"decisions": [{"type": "approve"}]}),
        config=config,
    )
    assert "__interrupt__" not in res3
    final_text = extract_text_from_content(res3["messages"][-1].content)
    assert final_text

    async with httpx.AsyncClient(base_url=agent_mcp_server, timeout=20.0) as client:
        orders = (await client.get("/api/orders", headers={"Authorization": f"Bearer {tok}"})).json()["orders"]
        assert len(orders) == 1
        assert orders[0]["status"] == "PLACED"
        assert orders[0]["items"][0]["quantity"] == 2
