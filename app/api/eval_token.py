"""Automated grader contract endpoint: POST /api/eval/token."""

from collections import defaultdict, deque
import time
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth_utils import (
    hash_password,
    issue_token,
    normalize_allergens,
    normalize_city,
    normalize_diet,
    resolve_city_center,
)
from app.config import get_settings
from app.db import get_db
from app.models import Profile, User

router = APIRouter(prefix="/api/eval", tags=["eval"])

# Simple sliding-window rate limiter per client IP to prevent token spam.
_RATE_BUCKETS: dict[str, deque[float]] = defaultdict(deque)


def reset_eval_rate_limiter() -> None:
    """Clear in-memory rate limit buckets (for unit tests)."""
    _RATE_BUCKETS.clear()


def _enforce_rate_limit(request: Request) -> None:
    limit = get_settings().eval_token_rate_limit_per_min
    if limit <= 0:
        return
    forwarded = request.headers.get("x-forwarded-for", "")
    client_ip = (
        forwarded.split(",")[0].strip()
        if forwarded
        else (request.client.host if request.client else "unknown")
    )
    now = time.monotonic()
    bucket = _RATE_BUCKETS[client_ip]
    cutoff = now - 60.0
    while bucket and bucket[0] < cutoff:
        bucket.popleft()
    if len(bucket) >= limit:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Rate limit exceeded for /api/eval/token",
        )
    bucket.append(now)


class EvalTokenRequest(BaseModel):
    diet: str = "veg"
    allergens: list[str] = Field(default_factory=list)
    city: str = "Bengaluru"
    budget: int = Field(default=500, gt=0)


class EvalTokenResponse(BaseModel):
    token: str


@router.post("/token", response_model=EvalTokenResponse)
async def create_eval_token(
    body: EvalTokenRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> EvalTokenResponse:
    """Create a fresh isolated user with the requested profile and return an MCP bearer token."""
    _enforce_rate_limit(request)

    try:
        city = normalize_city(body.city)
        diet = normalize_diet(body.diet)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    lat, lng = await resolve_city_center(db, city)
    user_id = f"eval_{uuid.uuid4().hex[:16]}"
    user = User(
        id=user_id,
        email=f"{user_id}@eval.twiggy.local",
        password_hash=hash_password(uuid.uuid4().hex),
    )
    profile = Profile(
        user_id=user_id,
        city=city,
        address=f"{city} City Center",
        lat=lat,
        lng=lng,
        diet=diet,
        allergens=normalize_allergens(body.allergens),
        budget=body.budget,
    )
    db.add(user)
    db.add(profile)
    await db.flush()

    raw_token = await issue_token(db, user_id=user_id, kind="eval", ttl_hours=24)
    await db.commit()
    return EvalTokenResponse(token=raw_token)
