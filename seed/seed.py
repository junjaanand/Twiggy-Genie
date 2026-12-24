"""Idempotent seed script loading restaurants.json and dishes.json into Postgres."""

import asyncio
from collections import defaultdict
import json
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.db import dispose_engine, get_session_factory, init_db
from app.models import Dish, Profile, Restaurant, User
from seed.categories import dish_category

DATA_DIR = Path(__file__).resolve().parent.parent / "twiggy_genie_v1"

# Fallback centroids matching the 6 dataset cities if queried before DB load.
DEFAULT_CITY_CENTROIDS: dict[str, tuple[float, float]] = {
    "Bengaluru": (12.96801, 77.58710),
    "Chennai": (13.06893, 80.27467),
    "Delhi": (28.62248, 77.21457),
    "Hyderabad": (17.38923, 78.48036),
    "Mumbai": (19.05897, 72.87822),
    "Pune": (18.51159, 73.87447),
}


def load_city_centroids_from_json() -> dict[str, tuple[float, float]]:
    """Compute exact geographic centers per city from restaurants.json."""
    restaurants_path = DATA_DIR / "restaurants.json"
    if not restaurants_path.is_file():
        return dict(DEFAULT_CITY_CENTROIDS)
    raw = json.loads(restaurants_path.read_text(encoding="utf-8"))
    grouped: dict[str, list[tuple[float, float]]] = defaultdict(list)
    for row in raw:
        grouped[row["city"]].append((float(row["lat"]), float(row["lng"])))
    return {
        city: (
            sum(lat for lat, _ in coords) / len(coords),
            sum(lng for _, lng in coords) / len(coords),
        )
        for city, coords in grouped.items()
    }


async def seed_database() -> tuple[int, int]:
    """Create schema and upsert all 120 restaurants and 3,000 dishes."""
    await init_db()
    restaurants_raw = json.loads(
        (DATA_DIR / "restaurants.json").read_text(encoding="utf-8")
    )
    dishes_raw = json.loads((DATA_DIR / "dishes.json").read_text(encoding="utf-8"))

    restaurant_rows = [
        {
            "id": r["id"],
            "name": r["name"],
            "city": r["city"],
            "cuisine": r["cuisine"],
            "description": r.get("description", ""),
            "lat": float(r["lat"]),
            "lng": float(r["lng"]),
            "rating": float(r["rating"]),
            "open_hours": r["open_hours"],
            "is_open": bool(r["is_open"]),
            "price_band": int(r["price_band"]),
        }
        for r in restaurants_raw
    ]

    dish_rows = [
        {
            "id": d["id"],
            "restaurant_id": d["restaurant_id"],
            "name": d["name"],
            "category": dish_category(d["name"]),
            "veg_type": d["veg_type"],
            "jain_friendly": bool(d["jain_friendly"]),
            "spice_level": int(d["spice_level"]),
            "allergens": [str(a).strip().lower() for a in d.get("allergens", [])],
            "price": int(d["price"]),
            "prep_minutes": int(d["prep_minutes"]),
            "rating": float(d["rating"]),
        }
        for d in dishes_raw
    ]

    factory = get_session_factory()
    async with factory() as session:
        r_stmt = pg_insert(Restaurant).values(restaurant_rows)
        r_stmt = r_stmt.on_conflict_do_update(
            index_elements=[Restaurant.id],
            set_={
                "name": r_stmt.excluded.name,
                "city": r_stmt.excluded.city,
                "cuisine": r_stmt.excluded.cuisine,
                "description": r_stmt.excluded.description,
                "lat": r_stmt.excluded.lat,
                "lng": r_stmt.excluded.lng,
                "rating": r_stmt.excluded.rating,
                "open_hours": r_stmt.excluded.open_hours,
                "is_open": r_stmt.excluded.is_open,
                "price_band": r_stmt.excluded.price_band,
            },
        )
        await session.execute(r_stmt)

        # Batch dish upserts to keep bind parameter count within Postgres limits.
        batch_size = 500
        for idx in range(0, len(dish_rows), batch_size):
            batch = dish_rows[idx : idx + batch_size]
            d_stmt = pg_insert(Dish).values(batch)
            d_stmt = d_stmt.on_conflict_do_update(
                index_elements=[Dish.id],
                set_={
                    "restaurant_id": d_stmt.excluded.restaurant_id,
                    "name": d_stmt.excluded.name,
                    "category": d_stmt.excluded.category,
                    "veg_type": d_stmt.excluded.veg_type,
                    "jain_friendly": d_stmt.excluded.jain_friendly,
                    "spice_level": d_stmt.excluded.spice_level,
                    "allergens": d_stmt.excluded.allergens,
                    "price": d_stmt.excluded.price,
                    "prep_minutes": d_stmt.excluded.prep_minutes,
                    "rating": d_stmt.excluded.rating,
                },
            )
            await session.execute(d_stmt)

        await session.commit()

    await seed_demo_users()
    return len(restaurant_rows), len(dish_rows)


DEMO_TEST_ACCOUNTS = (
    {
        "id": "demo_veg_user",
        "email": "demo.veg@example.com",
        "password": "TwiggyDemo#2026",
        "city": "Bengaluru",
        "address": "Indiranagar, Bengaluru",
        "diet": "veg",
        "allergens": ["peanut"],
        "budget": 500,
    },
    {
        "id": "demo_jain_user",
        "email": "demo.jain@example.com",
        "password": "TwiggyDemo#2026",
        "city": "Mumbai",
        "address": "Bandra West, Mumbai",
        "diet": "jain",
        "allergens": ["tree_nut"],
        "budget": 700,
    },
)


async def seed_demo_users() -> int:
    """Create fixed reviewer test logins idempotently without disturbing existing users."""
    from app.auth_utils import hash_password

    centroids = load_city_centroids_from_json()
    factory = get_session_factory()
    created = 0
    async with factory() as session:
        for acct in DEMO_TEST_ACCOUNTS:
            existing = (
                await session.execute(select(User).where(User.email == acct["email"]))
            ).scalar_one_or_none()
            if existing is not None:
                continue
            lat, lng = centroids.get(
                acct["city"], DEFAULT_CITY_CENTROIDS[acct["city"]]
            )
            session.add(
                User(
                    id=acct["id"],
                    email=acct["email"],
                    password_hash=hash_password(acct["password"]),
                )
            )
            session.add(
                Profile(
                    user_id=acct["id"],
                    city=acct["city"],
                    address=acct["address"],
                    lat=lat,
                    lng=lng,
                    diet=acct["diet"],
                    allergens=list(acct["allergens"]),
                    budget=acct["budget"],
                )
            )
            created += 1
        await session.commit()
    return created


async def _cli() -> None:
    try:
        r_count, d_count = await seed_database()
        print(f"Seeded {r_count} restaurants and {d_count} dishes.")
    finally:
        await dispose_engine()


if __name__ == "__main__":
    asyncio.run(_cli())
