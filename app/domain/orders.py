"""Order lifecycle computation, tracking, cancellation, and history."""

from datetime import datetime, timezone
import math
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.config import get_settings
from app.domain.rules import check_can_cancel
from app.models import Order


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


async def get_past_orders_domain(
    db: AsyncSession,
    user_id: str,
    limit: int = 20,
) -> dict[str, Any]:
    """List past and active orders for the authenticated user newest-first."""
    stmt = (
        select(Order)
        .options(selectinload(Order.items))
        .where(Order.user_id == user_id)
        .order_by(Order.placed_at.desc())
        .limit(limit)
    )
    orders = (await db.execute(stmt)).scalars().all()
    return {
        "orders": [serialize_order(o) for o in orders],
    }
