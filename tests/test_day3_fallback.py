"""Unit tests for Groq fallback model configuration and ModelFallbackMiddleware behavior."""

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from langchain.agents import create_agent
from langchain.agents.middleware import ModelFallbackMiddleware, ModelRetryMiddleware
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_groq import ChatGroq
import pytest

from app.agent.genie import build_agent, build_fallback_model, build_fallback_models
from app.config import get_settings
from app.models import Profile


class _Failing429Model(BaseChatModel):
    model_name: str = "fake-primary"

    @property
    def _llm_type(self) -> str:
        return "fake_primary"

    def _generate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        raise RuntimeError("429 RESOURCE_EXHAUSTED")

    async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        raise RuntimeError("429 RESOURCE_EXHAUSTED")

    def bind_tools(self, tools: Any, **kwargs: Any):
        return self


class _MockGroqModel(BaseChatModel):
    model_name: str = "groq-fallback"

    @property
    def _llm_type(self) -> str:
        return "fake_groq"

    def _generate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content="Fallback Groq OK"))])

    async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content="Fallback Groq OK"))])

    def bind_tools(self, tools: Any, **kwargs: Any):
        return self


def test_build_fallback_model_env_toggle(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GROQ_API_KEY", "")
    get_settings.cache_clear()
    assert build_fallback_model() is None

    monkeypatch.setenv("GROQ_API_KEY", "gsk_test_dummy_123")
    monkeypatch.setenv("FALLBACK_MODEL", "groq:openai/gpt-oss-120b")
    get_settings.cache_clear()
    fb = build_fallback_model()
    assert isinstance(fb, ChatGroq)
    assert fb.model_name == "openai/gpt-oss-120b"
    chain = build_fallback_models()
    assert [m.model_name for m in chain] == [
        "openai/gpt-oss-120b",
        "openai/gpt-oss-20b",
        "qwen/qwen3.8-27b",
    ]
    get_settings.cache_clear()


@pytest.mark.asyncio
async def test_model_fallback_middleware_recovers_on_429() -> None:
    primary = _Failing429Model()
    fallback = _MockGroqModel()
    agent = create_agent(
        model=primary,
        tools=[],
        system_prompt="You are Genie.",
        middleware=[
            ModelRetryMiddleware(max_retries=1, initial_delay=0.01),
            ModelFallbackMiddleware(fallback),
        ],
    )
    res = await agent.ainvoke({"messages": [{"role": "user", "content": "hi"}]})
    assert res["messages"][-1].content == "Fallback Groq OK"


@pytest.mark.asyncio
async def test_build_agent_attaches_fallback_when_groq_configured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GOOGLE_API_KEY", "AQ.dummy")
    monkeypatch.setenv("GROQ_API_KEY", "gsk_dummy")
    get_settings.cache_clear()

    prof = Profile(
        user_id="u1",
        address="12 MG Rd",
        lat=12.97,
        lng=77.59,
        city="Bengaluru",
        diet="veg",
        allergens=[],
        budget=500,
    )
    fake_client = MagicMock()
    fake_client.get_tools = AsyncMock(return_value=[])
    with patch("app.agent.genie.MultiServerMCPClient", return_value=fake_client):
        from langgraph.checkpoint.memory import InMemorySaver

        graph = await build_agent(
            "tok_1",
            prof,
            InMemorySaver(),
            context_banner="IST 10:00 (Breakfast); Bengaluru: clear",
        )
    assert graph is not None
    get_settings.cache_clear()
