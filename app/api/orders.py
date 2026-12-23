"""Order preview, placement, listing, tracking, and cancellation REST routes."""

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth_utils import get_current_user
from app.db import get_db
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
