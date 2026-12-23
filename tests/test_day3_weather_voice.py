"""Unit tests for IST time-of-day, Open-Meteo cached weather helper, and prompt adaptation."""

from datetime import datetime
from unittest.mock import AsyncMock, patch

import pytest

from app.agent.prompt import prompt_for
from app.agent.weather import (
    IST,
    build_weather_context,
    clear_weather_cache,
    get_city_weather_summary,
    meal_slot_for_ist,
)
from app.models import Profile


def _dummy_profile(city: str = "Bengaluru") -> Profile:
    return Profile(
        user_id="usr_weather_test",
        address="Indiranagar",
        lat=12.9716,
        lng=77.5946,
        city=city,
        diet="veg",
        allergens=["peanut"],
        budget=500,
    )


def test_ist_meal_slots_and_weather_context_variants() -> None:
    morning = datetime(2026, 12, 23, 8, 30, tzinfo=IST)
    lunch = datetime(2026, 12, 23, 13, 15, tzinfo=IST)
    evening = datetime(2026, 12, 23, 17, 10, tzinfo=IST)
    dinner = datetime(2026, 12, 23, 20, 45, tzinfo=IST)
    late = datetime(2026, 12, 23, 1, 15, tzinfo=IST)

    assert meal_slot_for_ist(morning) == "Breakfast"
    assert meal_slot_for_ist(lunch) == "Lunch"
    assert meal_slot_for_ist(evening) == "Evening snacks"
    assert meal_slot_for_ist(dinner) == "Dinner"
    assert meal_slot_for_ist(late) == "Late night"

    rainy = build_weather_context("Bengaluru", temp_c=21.4, weather_code=63, now_ist=evening)
    assert "Evening snacks" in rainy
    assert "21°C, rainy" in rainy
    assert "warm snacks" in rainy

    hot = build_weather_context("Delhi", temp_c=36.2, weather_code=0, now_ist=lunch)
    assert "Lunch" in hot
    assert "36°C, clear" in hot
    assert "refreshing drinks" in hot

    fallback = build_weather_context("Mumbai", temp_c=None, weather_code=None, now_ist=dinner)
    assert "Dinner" in fallback
    assert "weather unavailable" in fallback

    prompt_rainy = prompt_for(_dummy_profile("Bengaluru"), context_banner=rainy)
    assert "21°C, rainy" in prompt_rainy
    assert "Allergens (strictly forbidden): peanut" in prompt_rainy
    assert "kuch teekha 300 ke andar" in prompt_rainy


@pytest.mark.asyncio
async def test_weather_cache_and_graceful_fallback() -> None:
    clear_weather_cache()
    evening = datetime(2026, 12, 23, 17, 30, tzinfo=IST)

    class _FakeResp:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict:
            return {"current": {"temperature_2m": 22.8, "weather_code": 61}}

    with patch("app.agent.weather.httpx.AsyncClient") as mock_cls:
        mock_client = AsyncMock()
        mock_client.get = AsyncMock(return_value=_FakeResp())
        mock_cls.return_value.__aenter__.return_value = mock_client

        first = await get_city_weather_summary("Bengaluru", now_ist=evening)
        second = await get_city_weather_summary("Bengaluru", now_ist=evening)

        assert "23°C, rainy" in first
        assert second == first
        # Second call served from 15-min TTL cache without hitting HTTP again.
        assert mock_client.get.await_count == 1

    clear_weather_cache()
    with patch("app.agent.weather.httpx.AsyncClient") as mock_cls:
        mock_client = AsyncMock()
        mock_client.get = AsyncMock(side_effect=RuntimeError("network offline"))
        mock_cls.return_value.__aenter__.return_value = mock_client

        degraded = await get_city_weather_summary("Mumbai", now_ist=evening)
        assert "Mumbai: weather unavailable" in degraded
