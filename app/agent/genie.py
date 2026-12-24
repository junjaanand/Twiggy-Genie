"""Genie agent builder using create_agent, MultiServerMCPClient, and LangGraph HITL middleware."""

import os

from langchain.agents import create_agent
from langchain.agents.middleware import (
    HumanInTheLoopMiddleware,
    ModelCallLimitMiddleware,
    ModelFallbackMiddleware,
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


def build_chat_model(
    rate_limiter: InMemoryRateLimiter | None = None,
    *,
    max_retries: int | None = None,
) -> BaseChatModel:
    """Initialize primary chat model from environment settings."""
    settings = get_settings()
    kwargs: dict = {}
    if settings.google_api_key and settings.model.startswith("google_genai:"):
        kwargs["api_key"] = settings.google_api_key
    if rate_limiter is not None:
        kwargs["rate_limiter"] = rate_limiter
    if max_retries is not None:
        kwargs["max_retries"] = max_retries
    return init_chat_model(settings.model, **kwargs)


_GROQ_FAILOVER_CHAIN = (
    "groq:openai/gpt-oss-120b",
    "groq:openai/gpt-oss-20b",
    "groq:qwen/qwen3.8-27b",
)


def build_fallback_model(
    rate_limiter: InMemoryRateLimiter | None = None,
) -> BaseChatModel | None:
    """Initialize primary fallback chat model (for backwards compatibility & tests)."""
    models = build_fallback_models(rate_limiter=rate_limiter)
    return models[0] if models else None


def build_fallback_models(
    rate_limiter: InMemoryRateLimiter | None = None,
) -> list[BaseChatModel]:
    """Initialize ordered fallback chat models (Groq multi-model chain when GROQ_API_KEY is set)."""
    settings = get_settings()
    raw = (settings.fallback_model or "").strip()
    if not raw:
        return []

    names = [part.strip() for part in raw.split(",") if part.strip()]
    if raw == "groq:openai/gpt-oss-120b" and settings.groq_api_key:
        names = list(_GROQ_FAILOVER_CHAIN)

    models: list[BaseChatModel] = []
    for name in names:
        if name.startswith("groq:") and not settings.groq_api_key:
            continue
        kwargs: dict = {"max_retries": 0 if name.startswith("groq:") else 1}
        if settings.groq_api_key and name.startswith("groq:"):
            kwargs["api_key"] = settings.groq_api_key
            kwargs["model_kwargs"] = {"parallel_tool_calls": False}
        if rate_limiter is not None:
            kwargs["rate_limiter"] = rate_limiter
        models.append(init_chat_model(name, **kwargs))
    return models


async def build_agent(
    token: str,
    profile: Profile,
    checkpointer: BaseCheckpointSaver,
    *,
    mcp_url: str | None = None,
    model: BaseChatModel | None = None,
    fallback_model: BaseChatModel | None = None,
    rate_limiter: InMemoryRateLimiter | None = None,
    context_banner: str | None = None,
):
    """Build Genie agent connected to the user-authenticated /mcp Streamable HTTP server."""
    settings = get_settings()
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

    fbs = (
        [fallback_model]
        if fallback_model is not None
        else build_fallback_models(rate_limiter=rate_limiter)
    )
    has_primary_key = not (
        settings.model.startswith("google_genai:")
        and (not settings.google_api_key or settings.google_api_key.startswith("your-"))
    )
    if model is not None:
        llm = model
    elif not has_primary_key and fbs:
        llm = fbs[0]
        fbs = fbs[1:]
    else:
        llm = build_chat_model(
            rate_limiter=rate_limiter,
            max_retries=1 if fbs else None,
        )

    banner = (
        context_banner
        if context_banner is not None
        else await get_city_weather_summary(profile.city, profile.lat, profile.lng)
    )

    middlewares: list = [
        ModelCallLimitMiddleware(run_limit=8, exit_behavior="end"),
        # Keep ModelRetryMiddleware outer so ModelFallbackMiddleware rotates models first.
        ModelRetryMiddleware(max_retries=2, initial_delay=2.0),
    ]
    if fbs:
        middlewares.append(ModelFallbackMiddleware(*fbs))
    middlewares.append(
        HumanInTheLoopMiddleware(
            interrupt_on={"place_order": True},
            edit_notice=None,
        )
    )

    return create_agent(
        model=llm,
        tools=tools,
        system_prompt=prompt_for(profile, context_banner=banner),
        middleware=middlewares,
        checkpointer=checkpointer,
    )
