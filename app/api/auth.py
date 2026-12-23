"""Authentication endpoints: signup, login, logout, and MCP token issuance."""

import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.auth_utils import (
    SESSION_COOKIE_NAME,
    extract_request_token,
    get_current_user,
    hash_password,
    hash_token,
    issue_token,
    normalize_allergens,
    normalize_city,
    normalize_diet,
    resolve_city_center,
    verify_password,
)
from app.config import get_settings
from app.db import get_db
from app.models import Profile, Token, User

router = APIRouter(prefix="/api/auth", tags=["auth"])


class SignupRequest(BaseModel):
    email: str = Field(min_length=3, max_length=255)
    password: str = Field(min_length=6, max_length=128)
    city: str = "Bengaluru"
    address: str = ""
    diet: str = "veg"
    allergens: list[str] = Field(default_factory=list)
    budget: int = Field(default=500, gt=0)


class LoginRequest(BaseModel):
    email: str
    password: str


class AuthResponse(BaseModel):
    user_id: str
    email: str
    city: str
    diet: str
    allergens: list[str]
    budget: int
    address: str


def _set_session_cookie(response: Response, raw_token: str) -> None:
    settings = get_settings()
    secure = settings.public_base_url.startswith("https://")
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=raw_token,
        httponly=True,
        samesite="lax",
        secure=secure,
        max_age=7 * 24 * 3600,
        path="/",
    )


def _auth_payload(user: User, profile: Profile) -> AuthResponse:
    return AuthResponse(
        user_id=user.id,
        email=user.email,
        city=profile.city,
        diet=profile.diet,
        allergens=list(profile.allergens or []),
        budget=profile.budget,
        address=profile.address,
    )


@router.post("/signup", response_model=AuthResponse, status_code=status.HTTP_201_CREATED)
async def signup(
    body: SignupRequest,
    response: Response,
    db: AsyncSession = Depends(get_db),
) -> AuthResponse:
    email = body.email.strip().lower()
    if "@" not in email:
        raise HTTPException(status_code=422, detail="Valid email is required")

    try:
        city = normalize_city(body.city)
        diet = normalize_diet(body.diet)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    existing = (
        await db.execute(select(User.id).where(User.email == email))
    ).scalar_one_or_none()
    if existing is not None:
        raise HTTPException(status_code=409, detail="Email already registered")

    lat, lng = await resolve_city_center(db, city)
    user_id = f"usr_{uuid.uuid4().hex[:16]}"
    user = User(id=user_id, email=email, password_hash=hash_password(body.password))
    profile = Profile(
        user_id=user_id,
        city=city,
        address=body.address.strip() or f"{city} City Center",
        lat=lat,
        lng=lng,
        diet=diet,
        allergens=normalize_allergens(body.allergens),
        budget=body.budget,
    )
    db.add(user)
    db.add(profile)
    await db.flush()

    raw_token = await issue_token(db, user_id=user_id, kind="web", ttl_hours=24 * 7)
    await db.commit()
    _set_session_cookie(response, raw_token)
    return _auth_payload(user, profile)


@router.post("/login", response_model=AuthResponse)
async def login(
    body: LoginRequest,
    response: Response,
    db: AsyncSession = Depends(get_db),
) -> AuthResponse:
    email = body.email.strip().lower()
    stmt = (
        select(User).options(selectinload(User.profile)).where(User.email == email)
    )
    user = (await db.execute(stmt)).scalar_one_or_none()
    if user is None or not verify_password(body.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Invalid email or password")

    raw_token = await issue_token(db, user_id=user.id, kind="web", ttl_hours=24 * 7)
    await db.commit()
    _set_session_cookie(response, raw_token)
    return _auth_payload(user, user.profile)


@router.post("/logout")
async def logout(
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
) -> dict[str, str]:
    raw_token = extract_request_token(request)
    if raw_token:
        await db.execute(
            delete(Token).where(Token.token_hash == hash_token(raw_token))
        )
        await db.commit()
    response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
    return {"status": "logged_out"}


@router.post("/mcp-token")
async def create_personal_mcp_token(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, str]:
    """Generate a copyable personal MCP bearer token for Claude Desktop / Cursor / Inspector."""
    raw = await issue_token(db, user_id=user.id, kind="mcp", ttl_hours=24 * 7)
    await db.commit()
    return {"token": raw}
