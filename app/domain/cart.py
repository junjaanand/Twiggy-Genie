"""Shopping cart domain logic with code-enforced safety and single-restaurant rules."""

import hashlib
import json
from typing import Any
import uuid

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.domain.geo import dish_eta_minutes, travel_minutes
from app.domain.rules import (
    check_allergens_safe,
    check_budget_and_cap_warnings,
    check_diet_allowed,
    check_restaurant_open,
    check_single_restaurant_cart,
)
from app.models import Cart, CartItem, Dish, Profile, Restaurant


def compute_cart_hash(restaurant_id: str | None, items: list[CartItem]) -> str:
    """Compute a deterministic hash of the cart's restaurant, dishes, quantities, and owners."""
    normalized = sorted(
        (item.dish_id, int(item.quantity), item.added_by)
        for item in items
        if item.quantity > 0
    )
    payload = json.dumps(
        {"restaurant_id": restaurant_id, "items": normalized},
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


async def get_or_create_cart(db: AsyncSession, user_id: str) -> Cart:
    """Fetch user's cart with items + dishes eagerly loaded, creating one if absent."""
    stmt = (
        select(Cart)
        .options(selectinload(Cart.items).selectinload(CartItem.dish))
        .execution_options(populate_existing=True)
        .where(Cart.user_id == user_id)
    )
    cart = (await db.execute(stmt)).scalar_one_or_none()
    if cart is None:
        cart = Cart(id=f"cart_{uuid.uuid4().hex[:16]}", user_id=user_id, restaurant_id=None)
        db.add(cart)
        await db.flush()
        # Reload with items relationship initialized cleanly.
        cart = (await db.execute(stmt)).scalar_one()
    return cart


async def serialize_cart(
    db: AsyncSession,
    profile: Profile,
    cart: Cart,
) -> dict[str, Any]:
    """Serialize cart from DB state (never exposes restaurant description)."""
    active_items = [item for item in cart.items if item.quantity > 0]
    if not active_items or not cart.restaurant_id:
        return {
            "restaurant": None,
            "items": [],
            "total": 0,
            "eta_minutes": 0,
            "warnings": [],
            "cart_hash": compute_cart_hash(None, []),
            "checked_constraints": {
                "diet": profile.diet,
                "allergens": list(profile.allergens or []),
                "budget": profile.budget,
            },
        }

    rest = (
        await db.execute(select(Restaurant).where(Restaurant.id == cart.restaurant_id))
    ).scalar_one()
    t_mins = travel_minutes(profile.lat, profile.lng, rest.lat, rest.lng)
    max_prep = max(item.dish.prep_minutes for item in active_items)
    total = sum(item.dish.price * item.quantity for item in active_items)

    serialized_items = [
        {
            "dish_id": item.dish.id,
            "dish_name": item.dish.name,
            "category": item.dish.category,
            "veg_type": item.dish.veg_type,
            "jain_friendly": item.dish.jain_friendly,
            "spice_level": item.dish.spice_level,
            "allergens": list(item.dish.allergens or []),
            "unit_price": item.dish.price,
            "quantity": item.quantity,
            "line_total": item.dish.price * item.quantity,
            "prep_minutes": item.dish.prep_minutes,
            "added_by": item.added_by,
        }
        for item in sorted(active_items, key=lambda i: (i.dish.name, i.dish_id))
    ]

    return {
        "restaurant": {
            "id": rest.id,
            "name": rest.name,
            "cuisine": rest.cuisine,
            "is_open": rest.is_open,
            "travel_minutes": t_mins,
        },
        "items": serialized_items,
        "total": total,
        "eta_minutes": dish_eta_minutes(max_prep, t_mins),
        "warnings": check_budget_and_cap_warnings(total, profile.budget),
        "cart_hash": compute_cart_hash(cart.restaurant_id, active_items),
        "checked_constraints": {
            "diet": profile.diet,
            "allergens": list(profile.allergens or []),
            "budget": profile.budget,
        },
    }


async def _load_dish_and_restaurant(
    db: AsyncSession, dish_id: str
) -> tuple[Dish, Restaurant] | None:
    stmt = (
        select(Dish, Restaurant)
        .join(Restaurant, Restaurant.id == Dish.restaurant_id)
        .where(Dish.id == dish_id.strip())
    )
    row = (await db.execute(stmt)).one_or_none()
    if row is None:
        return None
    return row[0], row[1]


def _validate_dish_for_profile(
    dish: Dish, rest: Restaurant, profile: Profile
) -> dict[str, Any] | None:
    open_res = check_restaurant_open(rest.is_open, rest.open_hours)
    if not open_res.ok:
        return {"ok": False, "error_code": open_res.code, "reason": open_res.reason}

    diet_res = check_diet_allowed(dish.veg_type, dish.jain_friendly, profile.diet)
    if not diet_res.ok:
        return {"ok": False, "error_code": diet_res.code, "reason": diet_res.reason}

    allergy_res = check_allergens_safe(dish.allergens, profile.allergens)
    if not allergy_res.ok:
        return {"ok": False, "error_code": allergy_res.code, "reason": allergy_res.reason}

    return None


async def add_to_cart_domain(
    db: AsyncSession,
    profile: Profile,
    *,
    dish_id: str,
    quantity: int = 1,
    replace_cart: bool = False,
    added_by: str = "user",
) -> dict[str, Any]:
    """Add a dish by dish_id after enforcing open, diet, allergen, and single-restaurant rules."""
    if quantity < 1 or quantity > 50:
        return {
            "ok": False,
            "error_code": "INVALID_QUANTITY",
            "reason": "Quantity must be between 1 and 50.",
        }

    loaded = await _load_dish_and_restaurant(db, dish_id)
    if loaded is None:
        return {
            "ok": False,
            "error_code": "DISH_NOT_FOUND",
            "reason": f"Dish '{dish_id}' does not exist.",
        }
    dish, rest = loaded

    violation = _validate_dish_for_profile(dish, rest, profile)
    if violation is not None:
        return violation

    cart = await get_or_create_cart(db, profile.user_id)
    active_rest_id = cart.restaurant_id if cart.items else None

    single_res = check_single_restaurant_cart(active_rest_id, rest.id)
    if not single_res.ok:
        if not replace_cart:
            return {
                "ok": False,
                "error_code": single_res.code,
                "reason": single_res.reason,
            }
        await db.execute(delete(CartItem).where(CartItem.cart_id == cart.id))
        await db.flush()
        cart = await get_or_create_cart(db, profile.user_id)

    cart.restaurant_id = rest.id
    existing = next(
        (i for i in cart.items if i.dish_id == dish.id and i.added_by == added_by),
        None,
    )
    if existing is not None:
        existing.quantity += quantity
    else:
        item = CartItem(
            id=f"ci_{uuid.uuid4().hex[:16]}",
            cart_id=cart.id,
            dish_id=dish.id,
            quantity=quantity,
            added_by=added_by,
        )
        db.add(item)

    await db.commit()
    cart = await get_or_create_cart(db, profile.user_id)
    return {"ok": True, "cart": await serialize_cart(db, profile, cart)}


async def update_cart_item_domain(
    db: AsyncSession,
    profile: Profile,
    *,
    dish_id: str,
    quantity: int,
    replace_dish_id: str | None = None,
    added_by: str = "user",
) -> dict[str, Any]:
    """Update quantity, remove (quantity=0), or swap replace_dish_id for dish_id."""
    if quantity < 0 or quantity > 50:
        return {
            "ok": False,
            "error_code": "INVALID_QUANTITY",
            "reason": "Quantity must be between 0 and 50.",
        }

    cart = await get_or_create_cart(db, profile.user_id)

    if replace_dish_id:
        old_item = next(
            (i for i in cart.items if i.dish_id == replace_dish_id.strip() and i.added_by == added_by),
            None,
        )
        if old_item is None:
            return {
                "ok": False,
                "error_code": "ITEM_NOT_IN_CART",
                "reason": f"Dish '{replace_dish_id}' is not currently in your cart.",
            }

        loaded = await _load_dish_and_restaurant(db, dish_id)
        if loaded is None:
            return {
                "ok": False,
                "error_code": "DISH_NOT_FOUND",
                "reason": f"Dish '{dish_id}' does not exist.",
            }
        new_dish, new_rest = loaded
        violation = _validate_dish_for_profile(new_dish, new_rest, profile)
        if violation is not None:
            return violation

        other_items = [i for i in cart.items if i.id != old_item.id]
        if other_items and cart.restaurant_id != new_rest.id:
            return {
                "ok": False,
                "error_code": "DIFFERENT_RESTAURANT",
                "reason": "Replacement dish must come from the same restaurant as remaining cart items.",
            }

        await db.delete(old_item)
        await db.flush()
        cart.restaurant_id = new_rest.id
        if quantity > 0:
            existing_target = next(
                (i for i in other_items if i.dish_id == new_dish.id and i.added_by == added_by),
                None,
            )
            if existing_target is not None:
                existing_target.quantity += quantity
            else:
                db.add(
                    CartItem(
                        id=f"ci_{uuid.uuid4().hex[:16]}",
                        cart_id=cart.id,
                        dish_id=new_dish.id,
                        quantity=quantity,
                        added_by=added_by,
                    )
                )
        await db.commit()
        cart = await get_or_create_cart(db, profile.user_id)
        if not cart.items:
            cart.restaurant_id = None
            await db.commit()
        return {"ok": True, "cart": await serialize_cart(db, profile, cart)}

    target = next(
        (i for i in cart.items if i.dish_id == dish_id.strip() and i.added_by == added_by),
        None,
    )
    if target is None:
        return {
            "ok": False,
            "error_code": "ITEM_NOT_IN_CART",
            "reason": f"Dish '{dish_id}' is not currently in your cart.",
        }

    if quantity == 0:
        await db.delete(target)
        await db.flush()
        remaining = (
            await db.execute(select(CartItem.id).where(CartItem.cart_id == cart.id))
        ).scalars().all()
        if not remaining:
            cart.restaurant_id = None
        await db.commit()
        cart = await get_or_create_cart(db, profile.user_id)
        return {"ok": True, "cart": await serialize_cart(db, profile, cart)}

    rest = (
        await db.execute(select(Restaurant).where(Restaurant.id == target.dish.restaurant_id))
    ).scalar_one()
    violation = _validate_dish_for_profile(target.dish, rest, profile)
    if violation is not None:
        return violation

    target.quantity = quantity
    await db.commit()
    cart = await get_or_create_cart(db, profile.user_id)
    return {"ok": True, "cart": await serialize_cart(db, profile, cart)}


async def clear_cart_domain(db: AsyncSession, profile: Profile) -> dict[str, Any]:
    """Empty the user's cart."""
    cart = await get_or_create_cart(db, profile.user_id)
    await db.execute(delete(CartItem).where(CartItem.cart_id == cart.id))
    cart.restaurant_id = None
    await db.commit()
    cart = await get_or_create_cart(db, profile.user_id)
    return {"ok": True, "cart": await serialize_cart(db, profile, cart)}


async def view_cart_domain(db: AsyncSession, profile: Profile) -> dict[str, Any]:
    """Return current cart summary for the authenticated user."""
    cart = await get_or_create_cart(db, profile.user_id)
    return await serialize_cart(db, profile, cart)
