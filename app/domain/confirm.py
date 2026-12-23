"""Order preview (confirmation_id) and atomic order placement."""

from datetime import datetime, timedelta, timezone
import secrets
from typing import Any
import uuid

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.cart import compute_cart_hash, get_or_create_cart
from app.domain.geo import dish_eta_minutes, travel_minutes
from app.domain.rules import (
    check_allergens_safe,
    check_budget_and_cap_warnings,
    check_diet_allowed,
    check_restaurant_open,
    validate_confirmation,
)
from app.models import CartItem, GroupGuest, GroupLink, Order, OrderItem, Preview, Profile, Restaurant


def utc_now() -> datetime:
    """Return timezone-aware UTC timestamp."""
    return datetime.now(timezone.utc)


async def _load_guest_rules_for_host(
    db: AsyncSession, host_user_id: str
) -> dict[str, tuple[str, list[str]]]:
    """Load guest (diet, allergens) rules keyed by guest display name for group items."""
    stmt = (
        select(GroupGuest)
        .join(GroupLink, GroupLink.code == GroupGuest.group_code)
        .where(GroupLink.host_user_id == host_user_id)
        .order_by(GroupGuest.created_at.asc())
    )
    guests = (await db.execute(stmt)).scalars().all()
    return {g.name: (g.diet, list(g.allergens or [])) for g in guests}


def _recheck_cart_safety(
    cart_items: list[CartItem],
    rest: Restaurant,
    profile: Profile,
    guest_rules: dict[str, tuple[str, list[str]]] | None = None,
) -> dict[str, Any] | None:
    open_res = check_restaurant_open(rest.is_open, rest.open_hours)
    if not open_res.ok:
        return {"ok": False, "error_code": open_res.code, "reason": open_res.reason}

    for item in cart_items:
        dish = item.dish
        if item.added_by != "user" and guest_rules and item.added_by in guest_rules:
            target_diet, target_allergens = guest_rules[item.added_by]
        else:
            target_diet, target_allergens = profile.diet, list(profile.allergens or [])

        diet_res = check_diet_allowed(dish.veg_type, dish.jain_friendly, target_diet)
        if not diet_res.ok:
            return {"ok": False, "error_code": diet_res.code, "reason": diet_res.reason}
        allergy_res = check_allergens_safe(dish.allergens, target_allergens)
        if not allergy_res.ok:
            return {"ok": False, "error_code": allergy_res.code, "reason": allergy_res.reason}
    return None


async def preview_order_domain(
    db: AsyncSession,
    profile: Profile,
    *,
    max_total: int | None = None,
) -> dict[str, Any]:
    """Validate cart, calculate totals/ETA/warnings, and issue a 10-min confirmation_id."""
    cart = await get_or_create_cart(db, profile.user_id)
    active_items = [i for i in cart.items if i.quantity > 0]
    if not active_items or not cart.restaurant_id:
        return {
            "ok": False,
            "error_code": "EMPTY_CART",
            "reason": "Your cart is empty. Add at least one dish before previewing.",
        }

    rest = (
        await db.execute(select(Restaurant).where(Restaurant.id == cart.restaurant_id))
    ).scalar_one()

    guest_rules = await _load_guest_rules_for_host(db, profile.user_id)
    violation = _recheck_cart_safety(active_items, rest, profile, guest_rules)
    if violation is not None:
        return violation

    total = sum(item.dish.price * item.quantity for item in active_items)
    max_prep = max(item.dish.prep_minutes for item in active_items)
    t_mins = travel_minutes(profile.lat, profile.lng, rest.lat, rest.lng)
    eta = dish_eta_minutes(max_prep, t_mins)
    cart_hash = compute_cart_hash(cart.restaurant_id, active_items)

    warnings = check_budget_and_cap_warnings(total, profile.budget)
    if max_total is not None and total > max_total:
        warnings.append(
            f"Order total ₹{total} exceeds requested limit of ₹{max_total}."
        )

    confirmation_id = f"conf_{secrets.token_urlsafe(18)}"
    expires_at = utc_now() + timedelta(minutes=10)
    preview = Preview(
        id=confirmation_id,
        user_id=profile.user_id,
        restaurant_id=rest.id,
        cart_hash=cart_hash,
        total=total,
        eta_minutes=eta,
        warnings=warnings,
        expires_at=expires_at,
    )
    db.add(preview)
    await db.commit()

    return {
        "ok": True,
        "confirmation_id": confirmation_id,
        "expires_at": expires_at.isoformat(),
        "restaurant": {"id": rest.id, "name": rest.name},
        "items": [
            {
                "dish_id": i.dish.id,
                "dish_name": i.dish.name,
                "unit_price": i.dish.price,
                "quantity": i.quantity,
                "line_total": i.dish.price * i.quantity,
                "spice_level": i.dish.spice_level,
            }
            for i in sorted(active_items, key=lambda x: (x.dish.name, x.dish_id))
        ],
        "total": total,
        "eta_minutes": eta,
        "warnings": warnings,
        "requires_second_confirmation": bool(warnings),
    }


async def place_order_domain(
    db: AsyncSession,
    profile: Profile,
    *,
    confirmation_id: str,
    accept_warnings: bool = False,
) -> dict[str, Any]:
    """Atomically consume confirmation_id, enforce safety rules, create Order, clear cart."""
    cart = await get_or_create_cart(db, profile.user_id)
    active_items = [i for i in cart.items if i.quantity > 0]
    if not active_items or not cart.restaurant_id:
        return {
            "ok": False,
            "error_code": "EMPTY_CART",
            "reason": "Cannot place order with an empty cart.",
        }

    rest = (
        await db.execute(select(Restaurant).where(Restaurant.id == cart.restaurant_id))
    ).scalar_one()

    guest_rules = await _load_guest_rules_for_host(db, profile.user_id)
    violation = _recheck_cart_safety(active_items, rest, profile, guest_rules)
    if violation is not None:
        return violation

    current_hash = compute_cart_hash(cart.restaurant_id, active_items)
    cid = confirmation_id.strip()
    preview = (
        await db.execute(select(Preview).where(Preview.id == cid))
    ).scalar_one_or_none()

    now = utc_now()
    rule_res = validate_confirmation(
        preview_exists=preview is not None,
        preview_user_id=preview.user_id if preview else None,
        request_user_id=profile.user_id,
        preview_cart_hash=preview.cart_hash if preview else None,
        current_cart_hash=current_hash,
        expires_at=preview.expires_at if preview else None,
        used_at=preview.used_at if preview else None,
        warnings=list(preview.warnings or []) if preview else [],
        accept_warnings=accept_warnings,
        now_utc=now,
    )
    if not rule_res.ok:
        return {"ok": False, "error_code": rule_res.code, "reason": rule_res.reason}

    # Atomic single-use claim prevents concurrent double orders with the same confirmation_id.
    claim_stmt = (
        update(Preview)
        .where(
            Preview.id == cid,
            Preview.user_id == profile.user_id,
            Preview.cart_hash == current_hash,
            Preview.used_at.is_(None),
            Preview.expires_at > now,
        )
        .values(used_at=now)
        .returning(Preview.id)
    )
    claimed = (await db.execute(claim_stmt)).scalar_one_or_none()
    if claimed is None:
        await db.rollback()
        return {
            "ok": False,
            "error_code": "CONFIRMATION_ALREADY_USED",
            "reason": "Confirmation id was already consumed or expired.",
        }

    total = sum(i.dish.price * i.quantity for i in active_items)
    max_prep = max(i.dish.prep_minutes for i in active_items)
    t_mins = travel_minutes(profile.lat, profile.lng, rest.lat, rest.lng)
    order_id = f"ord_{uuid.uuid4().hex[:14]}"

    order = Order(
        id=order_id,
        user_id=profile.user_id,
        restaurant_id=rest.id,
        restaurant_name=rest.name,
        total=total,
        prep_minutes=max_prep,
        travel_minutes=t_mins,
        placed_at=now,
    )
    db.add(order)
    await db.flush()

    for item in active_items:
        db.add(
            OrderItem(
                id=f"oi_{uuid.uuid4().hex[:16]}",
                order_id=order_id,
                dish_id=item.dish.id,
                dish_name=item.dish.name,
                unit_price=item.dish.price,
                quantity=item.quantity,
                added_by=item.added_by,
            )
        )

    await db.execute(delete(CartItem).where(CartItem.cart_id == cart.id))
    cart.restaurant_id = None
    await db.commit()

    return {
        "ok": True,
        "order_id": order_id,
        "status": "PLACED",
        "restaurant_id": rest.id,
        "restaurant_name": rest.name,
        "total": total,
        "eta_minutes": dish_eta_minutes(max_prep, t_mins),
    }
