"""Authentication, token hashing, city normalization, and user dependencies."""

from datetime import datetime, timedelta, timezone
import hashlib
import secrets
import uuid

import bcrypt
from fastapi import Depends, HTTPException, Request, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.db import get_db
from app.models import Profile, Restaurant, Token, User
from seed.seed import DEFAULT_CITY_CENTROIDS

SESSION_COOKIE_NAME = "twiggy_session"

VALID_DIETS = {"veg", "jain", "eggetarian", "nonveg"}
_DIET_ALIASES = {
    "veg": "veg",
    "vegetarian": "veg",
    "jain": "jain",
    "egg": "eggetarian",
    "eggetarian": "eggetarian",
    "nonveg": "nonveg",
    "non-veg": "nonveg",
    "non_veg": "nonveg",
}

_CITY_ALIASES = {
    "bangalore": "Bengaluru",
    "bengaluru": "Bengaluru",
    "mumbai": "Mumbai",
    "delhi": "Delhi",
    "new delhi": "Delhi",
    "hyderabad": "Hyderabad",
    "chennai": "Chennai",
    "pune": "Pune",
}


def utc_now() -> datetime:
    """Return current UTC timestamp."""
    return datetime.now(timezone.utc)


def normalize_diet(diet: str) -> str:
    """Normalize and validate dietary preference string."""
    key = diet.strip().lower()
    canonical = _DIET_ALIASES.get(key)
    if not canonical:
        raise ValueError(f"Unsupported diet '{diet}'. Expected one of: veg, jain, eggetarian, nonveg")
    return canonical


def normalize_allergens(allergens: list[str] | None) -> list[str]:
    """Deduplicate and lowercase allergen identifiers."""
    if not allergens:
        return []
    seen: list[str] = []
    for item in allergens:
        cleaned = item.strip().lower()
        if cleaned and cleaned not in seen:
            seen.append(cleaned)
    return seen


def normalize_city(city: str) -> str:
    """Normalize supported city names."""
    cleaned = city.strip()
    canonical = _CITY_ALIASES.get(cleaned.lower())
    if not canonical:
        raise ValueError(
            f"Unsupported city '{city}'. Supported cities: {', '.join(sorted(DEFAULT_CITY_CENTROIDS))}"
        )
    return canonical


def hash_password(password: str) -> str:
    """Hash a plaintext password using bcrypt."""
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verify_password(password: str, password_hash: str) -> bool:
    """Verify a plaintext password against a stored bcrypt hash."""
    if not password_hash:
        return False
    return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("utf-8"))


def hash_token(raw_token: str) -> str:
    """Compute SHA-256 hex digest of a bearer/session token."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def generate_raw_token(prefix: str = "twg") -> str:
    """Generate a high-entropy opaque token string."""
    return f"{prefix}_{secrets.token_urlsafe(32)}"


_CITY_CENTER_CACHE: dict[str, tuple[float, float]] = {}


async def resolve_city_center(db: AsyncSession, city: str) -> tuple[float, float]:
    """Return average (lat, lng) of restaurants in the given city (cached in memory)."""
    canonical = normalize_city(city)
    if canonical in _CITY_CENTER_CACHE:
        return _CITY_CENTER_CACHE[canonical]
    stmt = select(func.avg(Restaurant.lat), func.avg(Restaurant.lng)).where(
        Restaurant.city == canonical
    )
    row = (await db.execute(stmt)).one()
    coords = (
        (float(row[0]), float(row[1]))
        if row[0] is not None and row[1] is not None
        else DEFAULT_CITY_CENTROIDS[canonical]
    )
    _CITY_CENTER_CACHE[canonical] = coords
    return coords


async def issue_token(
    db: AsyncSession,
    user_id: str,
    kind: str,
    ttl_hours: int = 24,
) -> str:
    """Persist a hashed token for a user and return the plaintext token once."""
    raw = generate_raw_token(prefix=f"twg_{kind}")
    token_row = Token(
        id=f"tok_{uuid.uuid4().hex}",
        token_hash=hash_token(raw),
        user_id=user_id,
        kind=kind,
        expires_at=utc_now() + timedelta(hours=ttl_hours),
    )
    db.add(token_row)
    await db.flush()
    return raw


async def resolve_user_by_token(
    db: AsyncSession, raw_token: str
) -> tuple[User, Token] | None:
    """Look up a non-expired token and load its owning user + profile in one query."""
    if not raw_token:
        return None
    digest = hash_token(raw_token)
    stmt = (
        select(User, Token)
        .join(Token, Token.user_id == User.id)
        .options(selectinload(User.profile))
        .where(
            Token.token_hash == digest,
            Token.expires_at > utc_now(),
        )
    )
    row = (await db.execute(stmt)).one_or_none()
    if row is None:
        return None
    user, token_row = row
    return user, token_row


def extract_request_token(request: Request) -> str | None:
    """Read Bearer token from Authorization header, falling back to httpOnly session cookie."""
    auth_header = request.headers.get("authorization", "")
    if auth_header.lower().startswith("bearer "):
        token = auth_header[7:].strip()
        if token:
            return token
    cookie_token = request.cookies.get(SESSION_COOKIE_NAME)
    if cookie_token:
        return cookie_token.strip()
    return None


async def get_current_user(
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> User:
    """FastAPI dependency returning the authenticated User (with profile loaded)."""
    raw_token = extract_request_token(request)
    if not raw_token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
        )
    resolved = await resolve_user_by_token(db, raw_token)
    if resolved is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
        )
    user, _ = resolved
    return user
