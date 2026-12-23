"""Group shared-cart REST API routes."""

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth_utils import get_current_user
from app.db import get_db
from app.domain.group import (
    add_group_item_domain,
    create_group_link_domain,
    get_group_state_domain,
    join_group_domain,
    update_group_item_domain,
)
from app.models import User

router = APIRouter(prefix="/api/group", tags=["group"])


class GroupJoinRequest(BaseModel):
    name: str = Field(min_length=1, max_length=40)
    diet: str = "veg"
    allergens: list[str] = Field(default_factory=list)


class GroupAddItemRequest(BaseModel):
    guest_id: str
    dish_id: str
    quantity: int = Field(default=1, ge=1, le=50)


class GroupUpdateItemRequest(BaseModel):
    guest_id: str
    dish_id: str
    quantity: int = Field(ge=0, le=50)


def _raise_group_error(res: dict) -> None:
    code = res.get("error_code", "")
    if code in {
        "GROUP_LINK_NOT_FOUND",
        "DISH_NOT_FOUND",
        "GROUP_GUEST_NOT_FOUND",
        "ITEM_NOT_IN_CART",
    }:
        raise HTTPException(status_code=404, detail=res)
    if code == "GROUP_LINK_EXPIRED":
        raise HTTPException(status_code=410, detail=res)
    raise HTTPException(status_code=400, detail=res)


@router.post("")
async def create_group_link(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Create or reuse an active 6-hour shareable link for the host's cart."""
    return await create_group_link_domain(db, user.profile)


@router.get("/{code}")
async def get_group_state(
    code: str,
    guest_id: str | None = Query(default=None),
    restaurant_id: str | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
):
    """Public view of shared group cart, joined guests, and safe menu items (no host PII/descriptions)."""
    res = await get_group_state_domain(
        db, code, guest_id=guest_id, restaurant_id=restaurant_id
    )
    if not res.get("ok"):
        _raise_group_error(res)
    return res


@router.post("/{code}/join")
async def join_group(
    code: str,
    body: GroupJoinRequest,
    db: AsyncSession = Depends(get_db),
):
    """Join a shared group link with a guest display name, diet, and allergens."""
    res = await join_group_domain(
        db, code, name=body.name, diet=body.diet, allergens=body.allergens
    )
    if not res.get("ok"):
        _raise_group_error(res)
    return res


@router.post("/{code}/items")
async def add_group_item(
    code: str,
    body: GroupAddItemRequest,
    db: AsyncSession = Depends(get_db),
):
    """Add an item to host's cart tagged added_by=guest.name, enforcing guest & open rules."""
    res = await add_group_item_domain(
        db,
        code,
        guest_id=body.guest_id,
        dish_id=body.dish_id,
        quantity=body.quantity,
    )
    if not res.get("ok"):
        _raise_group_error(res)
    return res


@router.patch("/{code}/items")
async def update_group_item(
    code: str,
    body: GroupUpdateItemRequest,
    db: AsyncSession = Depends(get_db),
):
    """Update or remove a dish added by the requesting guest."""
    res = await update_group_item_domain(
        db,
        code,
        guest_id=body.guest_id,
        dish_id=body.dish_id,
        quantity=body.quantity,
    )
    if not res.get("ok"):
        _raise_group_error(res)
    return res
