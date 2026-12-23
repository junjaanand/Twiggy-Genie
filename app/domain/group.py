"""Group shared-cart domain logic with per-participant safety enforcement."""

from datetime import timedelta
import secrets
from typing import Any
import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth_utils import normalize_allergens, normalize_diet, utc_now
from app.domain.cart import (
    add_to_cart_domain,
    get_or_create_cart,
    serialize_cart,
    update_cart_item_domain,
)
from app.domain.geo import travel_minutes
from app.domain.rules import (
    check_allergens_safe,
    check_diet_allowed,
    check_restaurant_open,
)
from app.models import Dish, GroupGuest, GroupLink, Profile, Restaurant


def _guest_profile_view(host: Profile, guest: GroupGuest) -> Profile:
    """Ephemeral Profile copy enforcing a guest's diet/allergens within host's city."""
    return Profile(
        user_id=host.user_id,
        address=host.address,
        lat=host.lat,
        lng=host.lng,
        city=host.city,
        diet=guest.diet,
        allergens=list(guest.allergens or []),
        budget=host.budget,
    )


async def _load_active_group(
    db: AsyncSession, code: str
) -> tuple[GroupLink | None, Profile | None, dict[str, Any] | None]:
    clean_code = code.strip()
    link = (
        await db.execute(select(GroupLink).where(GroupLink.code == clean_code))
    ).scalar_one_or_none()
    if link is None:
        return None, None, {
            "ok": False,
            "error_code": "GROUP_LINK_NOT_FOUND",
            "reason": "Group order link was not found.",
        }
    if link.expires_at <= utc_now():
        return None, None, {
            "ok": False,
            "error_code": "GROUP_LINK_EXPIRED",
            "reason": "This group order link has expired.",
        }
    host_profile = (
        await db.execute(select(Profile).where(Profile.user_id == link.host_user_id))
    ).scalar_one_or_none()
    if host_profile is None:
        return None, None, {
            "ok": False,
            "error_code": "GROUP_HOST_NOT_FOUND",
            "reason": "Group host profile was not found.",
        }
    return link, host_profile, None


async def create_group_link_domain(
    db: AsyncSession,
    host_profile: Profile,
) -> dict[str, Any]:
    """Create (or reuse active) 6-hour shareable group cart link for host user."""
    now = utc_now()
    existing = (
        await db.execute(
            select(GroupLink)
            .where(
                GroupLink.host_user_id == host_profile.user_id,
                GroupLink.expires_at > now,
            )
            .order_by(GroupLink.created_at.desc())
        )
    ).scalars().first()
    if existing is not None:
        return {
            "ok": True,
            "code": existing.code,
            "share_path": f"/group/{existing.code}",
            "expires_at": existing.expires_at.isoformat(),
        }

    code = f"grp_{secrets.token_urlsafe(6)}"
    expires_at = now + timedelta(hours=6)
    link = GroupLink(
        code=code,
        host_user_id=host_profile.user_id,
        expires_at=expires_at,
    )
    db.add(link)
    await db.commit()
    return {
        "ok": True,
        "code": code,
        "share_path": f"/group/{code}",
        "expires_at": expires_at.isoformat(),
    }


async def join_group_domain(
    db: AsyncSession,
    code: str,
    *,
    name: str,
    diet: str,
    allergens: list[str] | None = None,
) -> dict[str, Any]:
    """Register or update a friend's dietary constraints on a shared group cart."""
    link, _host, err = await _load_active_group(db, code)
    if err is not None or link is None:
        return err or {"ok": False, "error_code": "GROUP_LINK_NOT_FOUND", "reason": "Missing link."}

    clean_name = " ".join(name.strip().split())
    if not clean_name or len(clean_name) > 40 or clean_name.lower() == "user":
        return {
            "ok": False,
            "error_code": "INVALID_GUEST_NAME",
            "reason": "Enter a display name (1–40 chars, not 'user').",
        }

    try:
        norm_diet = normalize_diet(diet)
    except ValueError as exc:
        return {"ok": False, "error_code": "INVALID_DIET", "reason": str(exc)}
    norm_allergens = normalize_allergens(allergens or [])

    existing = (
        await db.execute(
            select(GroupGuest).where(
                GroupGuest.group_code == link.code,
                func.lower(GroupGuest.name) == clean_name.lower(),
            )
        )
    ).scalar_one_or_none()

    if existing is not None:
        existing.name = clean_name
        existing.diet = norm_diet
        existing.allergens = norm_allergens
        guest = existing
    else:
        guest = GroupGuest(
            id=f"gst_{uuid.uuid4().hex[:14]}",
            group_code=link.code,
            name=clean_name,
            diet=norm_diet,
            allergens=norm_allergens,
        )
        db.add(guest)
    await db.commit()
    return {
        "ok": True,
        "guest": {
            "guest_id": guest.id,
            "name": guest.name,
            "diet": guest.diet,
            "allergens": list(guest.allergens or []),
        },
    }


async def get_group_state_domain(
    db: AsyncSession,
    code: str,
    *,
    guest_id: str | None = None,
    restaurant_id: str | None = None,
) -> dict[str, Any]:
    """Return privacy-safe group cart state, guests, and menu annotated for participant."""
    link, host, err = await _load_active_group(db, code)
    if err is not None or link is None or host is None:
        return err or {"ok": False, "error_code": "GROUP_LINK_NOT_FOUND", "reason": "Missing link."}

    guests = (
        await db.execute(
            select(GroupGuest)
            .where(GroupGuest.group_code == link.code)
            .order_by(GroupGuest.created_at.asc())
        )
    ).scalars().all()

    active_guest = next((g for g in guests if g.id == (guest_id or "").strip()), None)
    rule_diet = active_guest.diet if active_guest else host.diet
    rule_allergens = list(
        active_guest.allergens if active_guest else (host.allergens or [])
    )

    cart = await get_or_create_cart(db, host.user_id)
    serialized_cart = await serialize_cart(db, host, cart)

    open_rests = (
        await db.execute(
            select(Restaurant)
            .where(
                func.lower(Restaurant.city) == host.city.lower(),
                Restaurant.is_open.is_(True),
            )
            .order_by(Restaurant.rating.desc(), Restaurant.id.asc())
            .limit(20)
        )
    ).scalars().all()

    # Never expose host PII (email, user_id, address) or restaurant.description.
    open_rest_list = [
        {
            "id": r.id,
            "name": r.name,
            "cuisine": r.cuisine,
            "city": r.city,
            "rating": r.rating,
            "travel_minutes": travel_minutes(host.lat, host.lng, r.lat, r.lng),
        }
        for r in open_rests
        if check_restaurant_open(r.is_open, r.open_hours).ok
    ]

    selected_rest_id = cart.restaurant_id or (
        restaurant_id.strip() if restaurant_id else None
    )
    if not selected_rest_id and open_rest_list:
        selected_rest_id = open_rest_list[0]["id"]

    menu_payload: dict[str, Any] | None = None
    if selected_rest_id:
        rest = (
            await db.execute(
                select(Restaurant).where(
                    Restaurant.id == selected_rest_id,
                    func.lower(Restaurant.city) == host.city.lower(),
                )
            )
        ).scalar_one_or_none()
        if rest is not None:
            dishes = (
                await db.execute(
                    select(Dish)
                    .where(Dish.restaurant_id == rest.id)
                    .order_by(Dish.category.asc(), Dish.price.asc(), Dish.id.asc())
                )
            ).scalars().all()
            menu_dishes: list[dict[str, Any]] = []
            for d in dishes:
                diet_res = check_diet_allowed(d.veg_type, d.jain_friendly, rule_diet)
                allergy_res = check_allergens_safe(d.allergens, rule_allergens)
                blocked_reason = (
                    None
                    if (diet_res.ok and allergy_res.ok)
                    else (diet_res.reason if not diet_res.ok else allergy_res.reason)
                )
                menu_dishes.append(
                    {
                        "id": d.id,
                        "name": d.name,
                        "category": d.category,
                        "veg_type": d.veg_type,
                        "jain_friendly": d.jain_friendly,
                        "spice_level": d.spice_level,
                        "allergens": list(d.allergens or []),
                        "price": d.price,
                        "prep_minutes": d.prep_minutes,
                        "is_safe": blocked_reason is None,
                        "blocked_reason": blocked_reason,
                    }
                )
            menu_payload = {
                "restaurant": {
                    "id": rest.id,
                    "name": rest.name,
                    "cuisine": rest.cuisine,
                    "city": rest.city,
                    "is_open": check_restaurant_open(rest.is_open, rest.open_hours).ok,
                },
                "dishes": menu_dishes,
            }

    return {
        "ok": True,
        "code": link.code,
        "expires_at": link.expires_at.isoformat(),
        "city": host.city,
        "host_diet": host.diet,
        "host_allergens": list(host.allergens or []),
        "cart": serialized_cart,
        "guests": [
            {
                "guest_id": g.id,
                "name": g.name,
                "diet": g.diet,
                "allergens": list(g.allergens or []),
            }
            for g in guests
        ],
        "active_guest": (
            {
                "guest_id": active_guest.id,
                "name": active_guest.name,
                "diet": active_guest.diet,
                "allergens": list(active_guest.allergens or []),
            }
            if active_guest
            else None
        ),
        "open_restaurants": open_rest_list,
        "menu": menu_payload,
    }


async def add_group_item_domain(
    db: AsyncSession,
    code: str,
    *,
    guest_id: str,
    dish_id: str,
    quantity: int = 1,
) -> dict[str, Any]:
    """Add dish to host's cart on behalf of guest, enforcing guest diet/allergens & open/single-rest rules."""
    link, host, err = await _load_active_group(db, code)
    if err is not None or link is None or host is None:
        return err or {"ok": False, "error_code": "GROUP_LINK_NOT_FOUND", "reason": "Missing link."}

    guest = (
        await db.execute(
            select(GroupGuest).where(
                GroupGuest.id == guest_id.strip(),
                GroupGuest.group_code == link.code,
            )
        )
    ).scalar_one_or_none()
    if guest is None:
        return {
            "ok": False,
            "error_code": "GROUP_GUEST_NOT_FOUND",
            "reason": "Join the group with your name and diet before adding items.",
        }

    dish_row = (
        await db.execute(
            select(Dish, Restaurant)
            .join(Restaurant, Restaurant.id == Dish.restaurant_id)
            .where(Dish.id == dish_id.strip())
        )
    ).one_or_none()
    if dish_row is None:
        return {
            "ok": False,
            "error_code": "DISH_NOT_FOUND",
            "reason": f"Dish '{dish_id}' does not exist.",
        }
    _dish, rest = dish_row
    if rest.city.strip().lower() != host.city.strip().lower():
        return {
            "ok": False,
            "error_code": "CITY_MISMATCH",
            "reason": f"Group order is for {host.city}, but dish is in {rest.city}.",
        }

    res = await add_to_cart_domain(
        db,
        _guest_profile_view(host, guest),
        dish_id=dish_id,
        quantity=quantity,
        replace_cart=False,
        added_by=guest.name,
    )
    if not res.get("ok"):
        return res
    return await get_group_state_domain(db, link.code, guest_id=guest.id)


async def update_group_item_domain(
    db: AsyncSession,
    code: str,
    *,
    guest_id: str,
    dish_id: str,
    quantity: int,
) -> dict[str, Any]:
    """Allow a guest to update or remove only items they added (`added_by == guest.name`)."""
    link, host, err = await _load_active_group(db, code)
    if err is not None or link is None or host is None:
        return err or {"ok": False, "error_code": "GROUP_LINK_NOT_FOUND", "reason": "Missing link."}

    guest = (
        await db.execute(
            select(GroupGuest).where(
                GroupGuest.id == guest_id.strip(),
                GroupGuest.group_code == link.code,
            )
        )
    ).scalar_one_or_none()
    if guest is None:
        return {
            "ok": False,
            "error_code": "GROUP_GUEST_NOT_FOUND",
            "reason": "Guest not found in this group.",
        }

    res = await update_cart_item_domain(
        db,
        _guest_profile_view(host, guest),
        dish_id=dish_id,
        quantity=quantity,
        added_by=guest.name,
    )
    if not res.get("ok"):
        return res
    return await get_group_state_domain(db, link.code, guest_id=guest.id)
