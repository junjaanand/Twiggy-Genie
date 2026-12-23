"""Restaurant and menu search domain logic (never exposes restaurant.description)."""

from difflib import SequenceMatcher
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.domain.geo import dish_eta_minutes, travel_minutes
from app.domain.rules import (
    check_allergens_safe,
    check_diet_allowed,
    check_restaurant_open,
    check_spice_range,
    tighten_restrictions,
)
from app.models import Profile, Restaurant


def _serialize_dish(dish: Any, eta_mins: int) -> dict[str, Any]:
    return {
        "id": dish.id,
        "restaurant_id": dish.restaurant_id,
        "name": dish.name,
        "category": dish.category,
        "veg_type": dish.veg_type,
        "jain_friendly": dish.jain_friendly,
        "spice_level": dish.spice_level,
        "allergens": list(dish.allergens or []),
        "price": dish.price,
        "prep_minutes": dish.prep_minutes,
        "eta_minutes": eta_mins,
        "rating": dish.rating,
    }


_GENERIC_QUERY_STOPWORDS = {
    "a",
    "an",
    "and",
    "any",
    "breakfast",
    "dinner",
    "dish",
    "dishes",
    "food",
    "for",
    "free",
    "gluten",
    "jain",
    "light",
    "lunch",
    "meal",
    "meals",
    "me",
    "no",
    "nonveg",
    "non-veg",
    "order",
    "please",
    "something",
    "the",
    "under",
    "veg",
    "vegetarian",
    "with",
    "without",
}


def _dish_matches_query(query: str, rest: Restaurant, dish: Any) -> bool:
    q = query.strip().lower()
    if not q:
        return True
    # Note: strictly exclude rest.description from matching to prevent prompt-injection leaks.
    haystack = f"{rest.name} {rest.cuisine} {dish.name} {dish.category}".lower()
    if q in haystack:
        return True
    raw_tokens = [tok for tok in q.split() if len(tok) >= 2]
    tokens = [tok for tok in raw_tokens if tok not in _GENERIC_QUERY_STOPWORDS]
    if not tokens:
        return True
    return all(tok in haystack for tok in tokens)


def _name_similarity(a: str, b: str) -> float:
    return SequenceMatcher(None, a.lower().strip(), b.lower().strip()).ratio()


async def search_restaurants_domain(
    db: AsyncSession,
    profile: Profile,
    *,
    query: str | None = None,
    cuisine: str | None = None,
    veg_only: bool = False,
    max_price: int | None = None,
    min_rating: float | None = None,
    max_eta_min: int | None = None,
    min_spice: int | None = None,
    max_spice: int | None = None,
) -> dict[str, Any]:
    """Search safe, open restaurants/dishes in user's city without returning description."""
    stmt = (
        select(Restaurant)
        .options(selectinload(Restaurant.dishes))
        .where(Restaurant.city == profile.city)
        .order_by(Restaurant.rating.desc(), Restaurant.id.asc())
    )
    restaurants = (await db.execute(stmt)).scalars().all()

    hidden_reasons = {"diet": 0, "allergen": 0, "closed": 0, "filters": 0}
    results: list[dict[str, Any]] = []
    closed_matches: list[dict[str, Any]] = []
    safe_pool: list[tuple[dict[str, Any], Restaurant, int]] = []

    q_clean = (query or "").strip()
    cuisine_clean = (cuisine or "").strip().lower()

    for rest in restaurants:
        t_mins = travel_minutes(profile.lat, profile.lng, rest.lat, rest.lng)
        open_res = check_restaurant_open(rest.is_open, rest.open_hours)

        if not open_res.ok:
            hidden_reasons["closed"] += len(rest.dishes)
            if q_clean and q_clean.lower() in rest.name.lower():
                closed_matches.append(
                    {
                        "id": rest.id,
                        "name": rest.name,
                        "cuisine": rest.cuisine,
                        "rating": rest.rating,
                        "is_open": False,
                        "closed_reason": open_res.reason,
                    }
                )
            continue

        if min_rating is not None and rest.rating < min_rating:
            hidden_reasons["filters"] += len(rest.dishes)
            continue

        if cuisine_clean and cuisine_clean not in rest.cuisine.lower():
            hidden_reasons["filters"] += len(rest.dishes)
            continue

        matching_dishes: list[dict[str, Any]] = []
        for dish in rest.dishes:
            diet_res = check_diet_allowed(dish.veg_type, dish.jain_friendly, profile.diet)
            if not diet_res.ok:
                hidden_reasons["diet"] += 1
                continue
            if veg_only and dish.veg_type != "veg":
                hidden_reasons["diet"] += 1
                continue

            allergy_res = check_allergens_safe(dish.allergens, profile.allergens)
            if not allergy_res.ok:
                hidden_reasons["allergen"] += 1
                continue

            eta = dish_eta_minutes(dish.prep_minutes, t_mins)
            serialized = _serialize_dish(dish, eta)
            safe_pool.append((serialized, rest, t_mins))

            if q_clean and not _dish_matches_query(q_clean, rest, dish):
                hidden_reasons["filters"] += 1
                continue
            if max_price is not None and dish.price > max_price:
                hidden_reasons["filters"] += 1
                continue
            if max_eta_min is not None and eta > max_eta_min:
                hidden_reasons["filters"] += 1
                continue
            if not check_spice_range(dish.spice_level, min_spice=min_spice, max_spice=max_spice):
                hidden_reasons["filters"] += 1
                continue

            matching_dishes.append(serialized)

        if matching_dishes:
            matching_dishes.sort(key=lambda d: (-d["rating"], d["price"], d["eta_minutes"]))
            results.append(
                {
                    "id": rest.id,
                    "name": rest.name,
                    "city": rest.city,
                    "cuisine": rest.cuisine,
                    "rating": rest.rating,
                    "price_band": rest.price_band,
                    "is_open": True,
                    "travel_minutes": t_mins,
                    "eta_minutes": min(d["eta_minutes"] for d in matching_dishes),
                    "matching_dishes": matching_dishes[:5],
                }
            )

    payload: dict[str, Any] = {
        "city": profile.city,
        "diet": profile.diet,
        "allergens": list(profile.allergens or []),
        "restaurants": results[:10],
        "total_matching_restaurants": len(results),
        "hidden_count": sum(hidden_reasons.values()),
        "hidden_reasons": hidden_reasons,
    }

    if closed_matches:
        payload["closed_matches"] = closed_matches

    if not results:
        payload["close_matches"] = _build_close_matches(
            restaurants=restaurants,
            safe_pool=safe_pool,
            query=q_clean,
            cuisine=cuisine_clean,
        )

    return payload


def _build_close_matches(
    *,
    restaurants: list[Restaurant],
    safe_pool: list[tuple[dict[str, Any], Restaurant, int]],
    query: str,
    cuisine: str,
) -> dict[str, Any]:
    """Provide safe fallback restaurants/dishes when strict filters find zero matches."""
    q_lower = query.lower()
    similar_restaurants = []
    if query:
        scored = [
            (_name_similarity(query, r.name), r)
            for r in restaurants
            if r.is_open
        ]
        scored.sort(key=lambda item: -item[0])
        for score, r in scored[:3]:
            if score >= 0.35:
                similar_restaurants.append(
                    {
                        "id": r.id,
                        "name": r.name,
                        "cuisine": r.cuisine,
                        "rating": r.rating,
                        "is_open": r.is_open,
                    }
                )

    # Prefer safe dishes matching any query token or cuisine, otherwise cheapest safe options.
    tokens = [tok for tok in q_lower.split() if len(tok) >= 3]
    relevant: list[tuple[dict[str, Any], Restaurant]] = []
    for dish_dict, rest, _ in safe_pool:
        hay = f"{rest.name} {rest.cuisine} {dish_dict['name']} {dish_dict['category']}".lower()
        if (cuisine and cuisine in rest.cuisine.lower()) or any(t in hay for t in tokens):
            relevant.append((dish_dict, rest))

    source = relevant if relevant else [(d, r) for d, r, _ in safe_pool]
    source.sort(key=lambda item: (item[0]["price"], item[0]["eta_minutes"], -item[0]["rating"]))

    cheapest_safe = [
        {
            "restaurant_id": rest.id,
            "restaurant_name": rest.name,
            "cuisine": rest.cuisine,
            **dish_dict,
        }
        for dish_dict, rest in source[:5]
    ]
    return {
        "similar_restaurants": similar_restaurants,
        "nearest_safe_dishes": cheapest_safe,
    }


async def get_menu_domain(
    db: AsyncSession,
    profile: Profile,
    restaurant_id: str,
) -> dict[str, Any]:
    """Return safe menu dishes and hidden counts for a restaurant (no description)."""
    stmt = (
        select(Restaurant)
        .options(selectinload(Restaurant.dishes))
        .where(Restaurant.id == restaurant_id.strip())
    )
    rest = (await db.execute(stmt)).scalar_one_or_none()
    if rest is None:
        all_rests = (
            await db.execute(select(Restaurant).where(Restaurant.city == profile.city))
        ).scalars().all()
        close = [
            {"id": r.id, "name": r.name, "cuisine": r.cuisine}
            for r in all_rests[:5]
        ]
        return {
            "found": False,
            "error_code": "RESTAURANT_NOT_FOUND",
            "reason": f"Restaurant '{restaurant_id}' does not exist.",
            "close_matches": close,
        }

    open_res = check_restaurant_open(rest.is_open, rest.open_hours)
    t_mins = travel_minutes(profile.lat, profile.lng, rest.lat, rest.lng)

    hidden_reasons = {"diet": 0, "allergen": 0}
    safe_dishes: list[dict[str, Any]] = []
    for dish in sorted(rest.dishes, key=lambda d: (d.name, d.price, d.id)):
        diet_res = check_diet_allowed(dish.veg_type, dish.jain_friendly, profile.diet)
        if not diet_res.ok:
            hidden_reasons["diet"] += 1
            continue
        allergy_res = check_allergens_safe(dish.allergens, profile.allergens)
        if not allergy_res.ok:
            hidden_reasons["allergen"] += 1
            continue
        eta = dish_eta_minutes(dish.prep_minutes, t_mins)
        safe_dishes.append(_serialize_dish(dish, eta))

    return {
        "found": True,
        "restaurant": {
            "id": rest.id,
            "name": rest.name,
            "city": rest.city,
            "cuisine": rest.cuisine,
            "rating": rest.rating,
            "price_band": rest.price_band,
            "is_open": open_res.ok,
            "closed_reason": None if open_res.ok else open_res.reason,
            "travel_minutes": t_mins,
        },
        "safe_dishes": safe_dishes,
        "hidden_count": sum(hidden_reasons.values()),
        "hidden_reasons": hidden_reasons,
    }


async def add_restriction_domain(
    db: AsyncSession,
    profile: Profile,
    *,
    diet: str | None = None,
    allergens: list[str] | None = None,
) -> dict[str, Any]:
    """Tighten dietary/allergen restrictions in chat (never loosens)."""
    new_diet, new_allergens = tighten_restrictions(
        profile.diet,
        diet,
        list(profile.allergens or []),
        allergens,
    )
    profile.diet = new_diet
    profile.allergens = new_allergens
    db.add(profile)
    await db.commit()
    await db.refresh(profile)
    return {
        "diet": profile.diet,
        "allergens": list(profile.allergens or []),
    }
