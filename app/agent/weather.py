"""IST time-of-day and cached Open-Meteo city weather helpers for Genie."""

from datetime import UTC, datetime, timedelta, timezone
import logging
import time

import httpx

logger = logging.getLogger(__name__)

IST = timezone(timedelta(hours=5, minutes=30))
WEATHER_CACHE_TTL_SEC = 15 * 60

CITY_COORDS: dict[str, tuple[float, float]] = {
    "bengaluru": (12.9716, 77.5946),
    "mumbai": (19.0760, 72.8777),
    "delhi": (28.6139, 77.2090),
    "hyderabad": (17.3850, 78.4867),
    "chennai": (13.0827, 80.2707),
    "pune": (18.5204, 73.8567),
}

# (fetched_monotonic, temp_c, weather_code)
_WEATHER_CACHE: dict[str, tuple[float, float | None, int | None]] = {}

_RAIN_CODES = {51, 53, 55, 56, 57, 61, 63, 65, 66, 67, 80, 81, 82, 95, 96, 99}
_SNOW_COLD_CODES = {71, 73, 75, 77, 85, 86}
_FOG_CODES = {45, 48}
_CLOUDY_CODES = {1, 2, 3}


def clear_weather_cache() -> None:
    """Clear in-memory Open-Meteo weather cache."""
    _WEATHER_CACHE.clear()


def ist_now() -> datetime:
    """Return current wall-clock time in IST (UTC+05:30)."""
    return datetime.now(UTC).astimezone(IST)


def meal_slot_for_ist(now_ist: datetime) -> str:
    """Map an IST datetime to a coarse meal-time slot."""
    hour = now_ist.hour
    if 5 <= hour < 11:
        return "Breakfast"
    if 11 <= hour < 16:
        return "Lunch"
    if 16 <= hour < 19:
        return "Evening snacks"
    if 19 <= hour < 23:
        return "Dinner"
    return "Late night"


def describe_weather(
    temp_c: float | None,
    weather_code: int | None,
) -> tuple[str, str]:
    """Return (condition_label, suggestion_hint) for a temperature and WMO code."""
    label = "unavailable"
    hint = ""

    if weather_code in _RAIN_CODES:
        label = "rainy"
        hint = (
            "warm snacks, soup, crispy starters, hot rice/biryani, or comfort "
            "dishes suit rainy weather if the user wants suggestions"
        )
    elif weather_code in _SNOW_COLD_CODES:
        label = "cold"
        hint = "hot hearty dishes suit cold weather if the user wants suggestions"
    elif weather_code in _FOG_CODES:
        label = "foggy"
        hint = "warm comfort bowls suit cool hazy weather if the user wants suggestions"
    elif weather_code in _CLOUDY_CODES:
        label = "cloudy"
    elif weather_code == 0:
        label = "clear"

    if temp_c is not None:
        if not hint and temp_c >= 33.0:
            hint = (
                "refreshing drinks, lassi, salads, or lighter meals suit hot "
                "weather if the user wants suggestions"
            )
        elif not hint and temp_c <= 18.0:
            hint = (
                "warm comfort dishes suit cool weather if the user wants suggestions"
            )
        if label == "unavailable":
            label = "clear" if temp_c >= 20.0 else "cool"

    return label, hint


def build_weather_context(
    city: str,
    temp_c: float | None = None,
    weather_code: int | None = None,
    now_ist: datetime | None = None,
) -> str:
    """Format IST time-of-day and weather context string for the system prompt."""
    current = (now_ist.astimezone(IST) if now_ist else ist_now())
    slot = meal_slot_for_ist(current)
    time_part = f"IST {current.strftime('%H:%M')} ({slot})"
    city_label = (city or "Bengaluru").strip() or "Bengaluru"

    if temp_c is None and weather_code is None:
        return f"{time_part}; {city_label}: weather unavailable"

    condition, hint = describe_weather(temp_c, weather_code)
    temp_str = f"{round(temp_c)}°C, " if temp_c is not None else ""
    base = f"{time_part}; {city_label}: {temp_str}{condition}"
    return f"{base} — {hint}" if hint else base


async def get_city_weather_summary(
    city: str,
    lat: float | None = None,
    lng: float | None = None,
    *,
    now_ist: datetime | None = None,
    timeout: float = 1.2,
) -> str:
    """Fetch cached Open-Meteo current weather for city with fast graceful fallback."""
    city_key = (city or "bengaluru").strip().lower()
    cached = _WEATHER_CACHE.get(city_key)
    now_mono = time.monotonic()
    if cached is not None and (now_mono - cached[0]) < WEATHER_CACHE_TTL_SEC:
        return build_weather_context(city, cached[1], cached[2], now_ist=now_ist)

    coords = (
        (float(lat), float(lng))
        if lat is not None and lng is not None
        else CITY_COORDS.get(city_key)
    )
    if coords is None:
        coords = CITY_COORDS["bengaluru"]

    temp_c: float | None = None
    weather_code: int | None = None
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.get(
                "https://api.open-meteo.com/v1/forecast",
                params={
                    "latitude": coords[0],
                    "longitude": coords[1],
                    "current": "temperature_2m,weather_code",
                },
            )
            resp.raise_for_status()
            current_obj = resp.json().get("current") or {}
            if current_obj.get("temperature_2m") is not None:
                temp_c = float(current_obj["temperature_2m"])
            if current_obj.get("weather_code") is not None:
                weather_code = int(current_obj["weather_code"])
    except Exception as exc:
        logger.debug("Open-Meteo weather lookup failed for %s: %s", city, exc)

    # Cache even unavailable briefly only on success; on failure let future calls retry later,
    # or cache brief negative backoff (60s) so offline test suites don't repeatedly wait 1.2s!
    cache_ts = now_mono if (temp_c is not None or weather_code is not None) else (
        now_mono - WEATHER_CACHE_TTL_SEC + 60.0
    )
    _WEATHER_CACHE[city_key] = (cache_ts, temp_c, weather_code)
    return build_weather_context(city, temp_c, weather_code, now_ist=now_ist)
