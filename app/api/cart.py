"""Shopping cart REST routes."""

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth_utils import get_current_user
from app.db import get_db
from app.domain.cart import (
    add_to_cart_domain,
    clear_cart_domain,
    update_cart_item_domain,
    view_cart_domain,
)
from app.models import User

router = APIRouter(prefix="/api/cart", tags=["cart"])


class AddToCartRequest(BaseModel):
    dish_id: str
    quantity: int = Field(default=1, ge=1, le=50)
    replace_cart: bool = False


class UpdateCartItemRequest(BaseModel):
    dish_id: str
    quantity: int = Field(ge=0, le=50)
    replace_dish_id: str | None = None


@router.get("")
async def get_cart(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await view_cart_domain(db, user.profile)


@router.post("")
async def add_to_cart(
    body: AddToCartRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    res = await add_to_cart_domain(
        db,
        user.profile,
        dish_id=body.dish_id,
        quantity=body.quantity,
        replace_cart=body.replace_cart,
    )
    if not res.get("ok"):
        status_code = 404 if res.get("error_code") == "DISH_NOT_FOUND" else 400
        raise HTTPException(status_code=status_code, detail=res)
    return res["cart"]


@router.patch("")
async def update_cart_item(
    body: UpdateCartItemRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    res = await update_cart_item_domain(
        db,
        user.profile,
        dish_id=body.dish_id,
        quantity=body.quantity,
        replace_dish_id=body.replace_dish_id,
    )
    if not res.get("ok"):
        status_code = 404 if res.get("error_code") in {"DISH_NOT_FOUND", "ITEM_NOT_IN_CART"} else 400
        raise HTTPException(status_code=status_code, detail=res)
    return res["cart"]


@router.delete("")
async def clear_cart(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    res = await clear_cart_domain(db, user.profile)
    return res["cart"]
