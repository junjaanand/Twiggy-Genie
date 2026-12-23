"""Genie agent builder using create_agent, MultiServerMCPClient, and LangGraph HITL middleware."""

import os

from langchain.agents import create_agent
from langchain.agents.middleware import (
    HumanInTheLoopMiddleware,
    ModelCallLimitMiddleware,
    ModelRetryMiddleware,
)
from langchain.chat_models import init_chat_model
from langchain_core.language_models import BaseChatModel
from langchain_core.rate_limiters import InMemoryRateLimiter
from langchain_mcp_adapters.client import MultiServerMCPClient
from langgraph.checkpoint.base import BaseCheckpointSaver

from app.agent.prompt import prompt_for
from app.agent.weather import get_city_weather_summary
from app.config import get_settings
from app.models import Profile


def default_internal_mcp_url() -> str:
    """Return the local loopback MCP URL for in-process calls."""
    explicit = os.environ.get("MCP_URL", "").strip()
    if explicit:
        return explicit
    port = os.environ.get("PORT", "8000").strip() or "8000"
    return f"http://127.0.0.1:{port}/mcp"


def build_chat_model(rate_limiter: InMemoryRateLimiter | None = None) -> BaseChatModel:
    """Initialize configured chat model from environment settings."""
    settings = get_settings()
    kwargs: dict = {}
    if settings.google_api_key and settings.model.startswith("google_genai:"):
        kwargs["api_key"] = settings.google_api_key
    if rate_limiter is not None:
        kwargs["rate_limiter"] = rate_limiter
    return init_chat_model(settings.model, **kwargs)


async def build_agent(
    token: str,
    profile: Profile,
    checkpointer: BaseCheckpointSaver,
    *,
    mcp_url: str | None = None,
    model: BaseChatModel | None = None,
    rate_limiter: InMemoryRateLimiter | None = None,
    context_banner: str | None = None,
):
    """Build Genie agent connected to the user-authenticated /mcp Streamable HTTP server."""
    target_mcp = mcp_url or default_internal_mcp_url()
    client = MultiServerMCPClient(
        {
            "twiggy": {
                "transport": "http",
                "url": target_mcp,
                "headers": {"Authorization": f"Bearer {token}"},
            }
        }
    )
    tools = await client.get_tools()
    llm = model or build_chat_model(rate_limiter=rate_limiter)
    banner = (
        context_banner
        if context_banner is not None
        else await get_city_weather_summary(profile.city, profile.lat, profile.lng)
    )

    return create_agent(
        model=llm,
        tools=tools,
        system_prompt=prompt_for(profile, context_banner=banner),
        middleware=[
            ModelCallLimitMiddleware(run_limit=8, exit_behavior="end"),
            ModelRetryMiddleware(max_retries=2, initial_delay=1.0),
            HumanInTheLoopMiddleware(
                interrupt_on={"place_order": True},
                edit_notice=None,
            ),
        ],
        checkpointer=checkpointer,
    )
