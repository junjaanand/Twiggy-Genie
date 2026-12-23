"""Restaurant search and menu REST routes."""

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth_utils import get_current_user
from app.db import get_db
from app.domain.search import get_menu_domain, search_restaurants_domain
from app.models import User

router = APIRouter(prefix="/api/restaurants", tags=["restaurants"])


@router.get("")
async def list_restaurants(
    query: str | None = None,
    cuisine: str | None = None,
    veg_only: bool = False,
    max_price: int | None = Query(default=None, gt=0),
    min_rating: float | None = Query(default=None, ge=0.0, le=5.0),
    max_eta_min: int | None = Query(default=None, gt=0),
    min_spice: int | None = Query(default=None, ge=0, le=5),
    max_spice: int | None = Query(default=None, ge=0, le=5),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await search_restaurants_domain(
        db,
        user.profile,
        query=query,
        cuisine=cuisine,
        veg_only=veg_only,
        max_price=max_price,
        min_rating=min_rating,
        max_eta_min=max_eta_min,
        min_spice=min_spice,
        max_spice=max_spice,
    )


@router.get("/{restaurant_id}/menu")
async def get_restaurant_menu(
    restaurant_id: str,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    result = await get_menu_domain(db, user.profile, restaurant_id)
    if not result.get("found"):
        raise HTTPException(status_code=404, detail=result)
    return result
