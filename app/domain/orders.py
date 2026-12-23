"""Order lifecycle computation, tracking, cancellation, and history."""

from collections import Counter
from datetime import datetime, timezone
import math
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.config import get_settings
from app.domain.rules import (
    check_allergens_safe,
    check_can_cancel,
    check_diet_allowed,
    check_restaurant_open,
)
from app.models import Dish, Order, Profile, Restaurant


def utc_now() -> datetime:
    """Return timezone-aware UTC timestamp."""
    return datetime.now(timezone.utc)


def compute_order_status(
    order: Order,
    *,
    now_utc: datetime | None = None,
    sim_speed: float | None = None,
) -> tuple[str, int]:
    """Derive restart-proof order status and remaining ETA from elapsed time since placed_at."""
    if order.cancelled_at is not None:
        return "CANCELLED", 0

    now = now_utc or utc_now()
    speed = get_settings().sim_speed if sim_speed is None else sim_speed
    elapsed_mins = max(0.0, ((now - order.placed_at).total_seconds() / 60.0) * speed)

    prep_end = max(3.0, float(order.prep_minutes))
    total_end = prep_end + float(order.travel_minutes)

    if elapsed_mins < 1.0:
        status = "PLACED"
    elif elapsed_mins < 2.0:
        status = "ACCEPTED"
    elif elapsed_mins < prep_end:
        status = "PREPARING"
    elif elapsed_mins < total_end:
        status = "OUT_FOR_DELIVERY"
    else:
        status = "DELIVERED"

    remaining = 0 if status == "DELIVERED" else max(1, math.ceil(total_end - elapsed_mins))
    return status, remaining


def serialize_order(
    order: Order,
    *,
    now_utc: datetime | None = None,
    sim_speed: float | None = None,
) -> dict[str, Any]:
    """Serialize an Order with computed lifecycle status and item snapshots."""
    status, eta_remaining = compute_order_status(
        order, now_utc=now_utc, sim_speed=sim_speed
    )
    return {
        "order_id": order.id,
        "restaurant_id": order.restaurant_id,
        "restaurant_name": order.restaurant_name,
        "status": status,
        "eta_minutes": eta_remaining,
        "total": order.total,
        "placed_at": order.placed_at.isoformat(),
        "cancelled_at": order.cancelled_at.isoformat() if order.cancelled_at else None,
        "items": [
            {
                "dish_id": item.dish_id,
                "dish_name": item.dish_name,
                "unit_price": item.unit_price,
                "quantity": item.quantity,
                "line_total": item.unit_price * item.quantity,
                "added_by": item.added_by,
            }
            for item in order.items
        ],
    }


async def track_order_domain(
    db: AsyncSession,
    user_id: str,
    order_id: str,
) -> dict[str, Any]:
    """Fetch order status/ETA strictly scoped to the owning user."""
    stmt = (
        select(Order)
        .options(selectinload(Order.items))
        .where(Order.id == order_id.strip(), Order.user_id == user_id)
    )
    order = (await db.execute(stmt)).scalar_one_or_none()
    if order is None:
        return {
            "ok": False,
            "error_code": "ORDER_NOT_FOUND",
            "reason": f"Order '{order_id}' was not found for this user.",
        }
    return {"ok": True, **serialize_order(order)}


async def cancel_order_domain(
    db: AsyncSession,
    user_id: str,
    order_id: str,
) -> dict[str, Any]:
    """Cancel an order only if it belongs to the user and is still PLACED or ACCEPTED."""
    stmt = (
        select(Order)
        .options(selectinload(Order.items))
        .where(Order.id == order_id.strip(), Order.user_id == user_id)
    )
    order = (await db.execute(stmt)).scalar_one_or_none()
    if order is None:
        return {
            "ok": False,
            "error_code": "ORDER_NOT_FOUND",
            "reason": f"Order '{order_id}' was not found for this user.",
        }

    current_status, _ = compute_order_status(order)
    can_res = check_can_cancel(current_status, order.cancelled_at)
    if not can_res.ok:
        return {
            "ok": False,
            "error_code": can_res.code,
            "reason": can_res.reason,
            "status": current_status,
        }

    order.cancelled_at = utc_now()
    db.add(order)
    await db.commit()
    await db.refresh(order)
    return {"ok": True, **serialize_order(order)}


async def compute_usual_orders(
    db: AsyncSession,
    profile: Profile,
    orders: list[Order],
) -> list[dict[str, Any]]:
    """Identify most frequent safe past order combos per restaurant for 'your usual' (G2)."""
    non_cancelled = [o for o in orders if o.cancelled_at is None and o.items]
    if not non_cancelled:
        return []

    signature_counts: Counter[tuple[str, tuple[tuple[str, int], ...]]] = Counter()
    latest_order_by_sig: dict[tuple[str, tuple[tuple[str, int], ...]], Order] = {}
    for order in non_cancelled:
        sig = (
            order.restaurant_id,
            tuple(sorted((it.dish_id, it.quantity) for it in order.items)),
        )
        signature_counts[sig] += 1
        prev = latest_order_by_sig.get(sig)
        if prev is None or order.placed_at > prev.placed_at:
            latest_order_by_sig[sig] = order

    rest_ids = {o.restaurant_id for o in non_cancelled}
    dish_ids = {it.dish_id for o in non_cancelled for it in o.items}
    rest_map = {
        r.id: r
        for r in (
            await db.execute(select(Restaurant).where(Restaurant.id.in_(rest_ids)))
        ).scalars().all()
    }
    dish_map = {
        d.id: d
        for d in (
            await db.execute(select(Dish).where(Dish.id.in_(dish_ids)))
        ).scalars().all()
    }

    usuals: list[dict[str, Any]] = []
    ranked = sorted(
        signature_counts.items(),
        key=lambda kv: (-kv[1], -latest_order_by_sig[kv[0]].placed_at.timestamp()),
    )
    for sig, count in ranked[:5]:
        sample_order = latest_order_by_sig[sig]
        rest = rest_map.get(sample_order.restaurant_id)
        if rest is None or not check_restaurant_open(rest.is_open, rest.open_hours).ok:
            continue
        safe_items = []
        all_safe = True
        for it in sample_order.items:
            dish = dish_map.get(it.dish_id)
            if (
                dish is None
                or not check_diet_allowed(dish.veg_type, dish.jain_friendly, profile.diet).ok
                or not check_allergens_safe(dish.allergens, profile.allergens).ok
            ):
                all_safe = False
                break
            safe_items.append(
                {
                    "dish_id": dish.id,
                    "dish_name": dish.name,
                    "quantity": it.quantity,
                    "unit_price": dish.price,
                }
            )
        if all_safe and safe_items:
            usuals.append(
                {
                    "restaurant_id": rest.id,
                    "restaurant_name": rest.name,
                    "order_count": count,
                    "items": safe_items,
                    "total": sum(x["unit_price"] * x["quantity"] for x in safe_items),
                }
            )
    return usuals


async def get_past_orders_domain(
    db: AsyncSession,
    user_id: str,
    limit: int = 20,
    profile: Profile | None = None,
) -> dict[str, Any]:
    """List past and active orders for the authenticated user newest-first + usual orders."""
    stmt = (
        select(Order)
        .options(selectinload(Order.items))
        .where(Order.user_id == user_id)
        .order_by(Order.placed_at.desc())
        .limit(limit)
    )
    orders = (await db.execute(stmt)).scalars().all()
    if profile is None:
        profile = (
            await db.execute(select(Profile).where(Profile.user_id == user_id))
        ).scalar_one_or_none()
    usual_orders = (
        await compute_usual_orders(db, profile, list(orders))
        if profile is not None
        else []
    )
    return {
        "orders": [serialize_order(o) for o in orders],
        "usual_orders": usual_orders,
    }
