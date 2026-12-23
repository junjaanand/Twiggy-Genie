"""Order preview, placement, listing, tracking, and cancellation REST routes."""

import asyncio
import json

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth_utils import get_current_user
from app.config import get_settings
from app.db import get_db, get_session_factory
from app.domain.confirm import place_order_domain, preview_order_domain
from app.domain.orders import (
    cancel_order_domain,
    get_past_orders_domain,
    track_order_domain,
)
from app.models import User

router = APIRouter(prefix="/api/orders", tags=["orders"])


class PreviewOrderRequest(BaseModel):
    max_total: int | None = Field(default=None, gt=0)


class PlaceOrderRequest(BaseModel):
    confirmation_id: str
    accept_warnings: bool = False


@router.post("/preview")
async def preview_order(
    body: PreviewOrderRequest | None = None,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    max_total = body.max_total if body else None
    res = await preview_order_domain(db, user.profile, max_total=max_total)
    if not res.get("ok"):
        raise HTTPException(status_code=400, detail=res)
    return res


@router.post("")
async def place_order(
    body: PlaceOrderRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    res = await place_order_domain(
        db,
        user.profile,
        confirmation_id=body.confirmation_id,
        accept_warnings=body.accept_warnings,
    )
    if not res.get("ok"):
        raise HTTPException(status_code=400, detail=res)
    return res


@router.get("")
async def list_orders(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await get_past_orders_domain(db, user.id)


@router.get("/{order_id}/events")
async def stream_order_events(
    order_id: str,
    max_events: int | None = Query(default=None, ge=1, le=20),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Stream live order status updates over SSE (used by browser EventSource)."""
    initial = await track_order_domain(db, user.id, order_id)
    if not initial.get("ok"):
        raise HTTPException(status_code=404, detail=initial)

    user_id = user.id

    async def event_generator():
        last_key = (initial["status"], initial["eta_minutes"])
        sent = 1
        yield f"event: status\ndata: {json.dumps(initial)}\n\n"
        if initial["status"] in {"DELIVERED", "CANCELLED"} or (
            max_events is not None and sent >= max_events
        ):
            return

        speed = max(1.0, get_settings().sim_speed)
        poll_interval = 1.0 if speed >= 10.0 else 2.5
        factory = get_session_factory()
        ticks = 0

        while ticks < 240:
            await asyncio.sleep(poll_interval)
            ticks += 1
            async with factory() as session:
                current = await track_order_domain(session, user_id, order_id)
            if not current.get("ok"):
                break
            cur_key = (current["status"], current["eta_minutes"])
            if cur_key != last_key:
                last_key = cur_key
                sent += 1
                yield f"event: status\ndata: {json.dumps(current)}\n\n"
                if current["status"] in {"DELIVERED", "CANCELLED"} or (
                    max_events is not None and sent >= max_events
                ):
                    break
            elif ticks % 4 == 0:
                yield ": keepalive\n\n"

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/{order_id}")
async def get_order(
    order_id: str,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    res = await track_order_domain(db, user.id, order_id)
    if not res.get("ok"):
        raise HTTPException(status_code=404, detail=res)
    return res


@router.post("/{order_id}/cancel")
async def cancel_order(
    order_id: str,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    res = await cancel_order_domain(db, user.id, order_id)
    if not res.get("ok"):
        status_code = 404 if res.get("error_code") == "ORDER_NOT_FOUND" else 400
        raise HTTPException(status_code=status_code, detail=res)
    return res
