"""User profile endpoints (only place dietary/allergen rules can be loosened)."""

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth_utils import (
    get_current_user,
    normalize_allergens,
    normalize_city,
    normalize_diet,
    resolve_city_center,
)
from app.db import get_db
from app.models import User

router = APIRouter(prefix="/api/profile", tags=["profile"])


class ProfileOut(BaseModel):
    user_id: str
    email: str
    address: str
    lat: float
    lng: float
    city: str
    diet: str
    allergens: list[str]
    budget: int


class ProfileUpdate(BaseModel):
    address: str | None = None
    city: str | None = None
    diet: str | None = None
    allergens: list[str] | None = None
    budget: int | None = Field(default=None, gt=0)


@router.get("", response_model=ProfileOut)
async def get_profile(user: User = Depends(get_current_user)) -> ProfileOut:
    p = user.profile
    return ProfileOut(
        user_id=user.id,
        email=user.email,
        address=p.address,
        lat=p.lat,
        lng=p.lng,
        city=p.city,
        diet=p.diet,
        allergens=list(p.allergens or []),
        budget=p.budget,
    )


@router.put("", response_model=ProfileOut)
async def update_profile(
    body: ProfileUpdate,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ProfileOut:
    p = user.profile
    if body.city is not None:
        try:
            new_city = normalize_city(body.city)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if new_city != p.city:
            lat, lng = await resolve_city_center(db, new_city)
            p.city = new_city
            p.lat = lat
            p.lng = lng
            if body.address is None:
                p.address = f"{new_city} City Center"

    if body.address is not None:
        p.address = body.address.strip() or f"{p.city} City Center"

    if body.diet is not None:
        try:
            p.diet = normalize_diet(body.diet)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    if body.allergens is not None:
        p.allergens = normalize_allergens(body.allergens)

    if body.budget is not None:
        p.budget = body.budget

    db.add(p)
    await db.commit()
    await db.refresh(p)
    return ProfileOut(
        user_id=user.id,
        email=user.email,
        address=p.address,
        lat=p.lat,
        lng=p.lng,
        city=p.city,
        diet=p.diet,
        allergens=list(p.allergens or []),
        budget=p.budget,
    )
