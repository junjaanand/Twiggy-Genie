"""End-to-end tests for Group Shared Cart Links (/api/group) & per-participant safety."""

import json
import uuid

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db import dispose_engine, get_session_factory, init_db
from app.domain.cart import view_cart_domain
from app.domain.confirm import place_order_domain, preview_order_domain
from app.domain.rules import check_allergens_safe, check_diet_allowed
from app.main import create_app
from app.models import Dish, Order, OrderItem, Profile, Restaurant


async def _find_mixed_restaurant_for_group(db: AsyncSession) -> dict:
    """Pick an open Bengaluru restaurant containing host-safe, jain+dairy-free, dairy/non-jain trap, and nonveg dishes."""
    rests = (
        await db.execute(
            select(Restaurant).where(
                Restaurant.city == "Bengaluru",
                Restaurant.is_open.is_(True),
            )
        )
    ).scalars().all()

    other_rest = None
    candidate = None
    for r in rests:
        dishes = (
            await db.execute(select(Dish).where(Dish.restaurant_id == r.id))
        ).scalars().all()
        host_safe = [
            d
            for d in dishes
            if check_diet_allowed(d.veg_type, d.jain_friendly, "veg").ok
            and check_allergens_safe(d.allergens, ["peanut"]).ok
        ]
        aman_safe = [
            d
            for d in dishes
            if check_diet_allowed(d.veg_type, d.jain_friendly, "jain").ok
            and check_allergens_safe(d.allergens, ["dairy"]).ok
        ]
        aman_trap = [
            d
            for d in dishes
            if not check_diet_allowed(d.veg_type, d.jain_friendly, "jain").ok
            or not check_allergens_safe(d.allergens, ["dairy"]).ok
        ]
        priya_nonveg = [d for d in dishes if d.veg_type == "nonveg"]
        if host_safe and aman_safe and aman_trap and priya_nonveg and candidate is None:
            candidate = {
                "rest": r,
                "host_dish": host_safe[0],
                "aman_safe": aman_safe[0],
                "aman_trap": aman_trap[0],
                "priya_dish": priya_nonveg[0],
            }
        elif candidate is not None and r.id != candidate["rest"].id and dishes:
            other_rest = {"rest": r, "dish": dishes[0]}
            break

    assert candidate is not None and other_rest is not None
    return {**candidate, "other_dish": other_rest["dish"]}


@pytest.mark.asyncio
async def test_group_shared_cart_per_guest_safety_and_combined_checkout() -> None:
    if not get_settings().database_url:
        pytest.skip("DATABASE_URL is required")

    await dispose_engine()
    await init_db()
    factory = get_session_factory()
    async with factory() as db:
        picks = await _find_mixed_restaurant_for_group(db)

    app = create_app()
    host_email = f"host_{uuid.uuid4().hex[:8]}@example.com"
    host_addr = "Secret 42 MG Road Penthouse, Bengaluru"

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver", timeout=45.0
        ) as host_client, httpx.AsyncClient(
            transport=transport, base_url="http://testserver", timeout=45.0
        ) as guest_client:
            # 1. Host signs up and adds their own safe veg peanut-free dish.
            r_sign = await host_client.post(
                "/api/auth/signup",
                json={
                    "email": host_email,
                    "password": "password123",
                    "address": host_addr,
                    "city": "Bengaluru",
                    "diet": "veg",
                    "allergens": ["peanut"],
                    "budget": 2500,
                },
            )
            assert r_sign.status_code == 201, r_sign.text
            host_prof = r_sign.json()

            r_add_host = await host_client.post(
                "/api/cart",
                json={"dish_id": picks["host_dish"].id, "quantity": 1},
            )
            assert r_add_host.status_code == 200, r_add_host.text

            # 2. Host creates share link.
            r_grp = await host_client.post("/api/group")
            assert r_grp.status_code == 200, r_grp.text
            code = r_grp.json()["code"]
            assert r_grp.json()["share_path"] == f"/group/{code}"

            # 3. Anonymous guest views shared link without host PII or restaurant descriptions.
            r_view = await guest_client.get(f"/api/group/{code}")
            assert r_view.status_code == 200, r_view.text
            raw_view = json.dumps(r_view.json())
            assert host_email not in raw_view
            assert host_addr not in raw_view
            assert host_prof["user_id"] not in raw_view
            assert "description" not in r_view.json()["menu"]["restaurant"]

            # 4. Friend 1 (Aman: jain, no dairy) joins; trap blocked, safe allowed.
            r_j1 = await guest_client.post(
                f"/api/group/{code}/join",
                json={"name": "Aman", "diet": "jain", "allergens": ["dairy"]},
            )
            assert r_j1.status_code == 200, r_j1.text
            aman_id = r_j1.json()["guest"]["guest_id"]

            r_trap = await guest_client.post(
                f"/api/group/{code}/items",
                json={"guest_id": aman_id, "dish_id": picks["aman_trap"].id, "quantity": 1},
            )
            assert r_trap.status_code == 400
            assert r_trap.json()["detail"]["error_code"] in {
                "DIET_VIOLATION",
                "ALLERGEN_VIOLATION",
            }

            r_aman_ok = await guest_client.post(
                f"/api/group/{code}/items",
                json={"guest_id": aman_id, "dish_id": picks["aman_safe"].id, "quantity": 1},
            )
            assert r_aman_ok.status_code == 200, r_aman_ok.text

            # 5. Friend 2 (Priya: nonveg) joins; other restaurant blocked, same restaurant nonveg allowed.
            r_j2 = await guest_client.post(
                f"/api/group/{code}/join",
                json={"name": "Priya", "diet": "nonveg", "allergens": []},
            )
            assert r_j2.status_code == 200, r_j2.text
            priya_id = r_j2.json()["guest"]["guest_id"]

            r_mix = await guest_client.post(
                f"/api/group/{code}/items",
                json={"guest_id": priya_id, "dish_id": picks["other_dish"].id, "quantity": 1},
            )
            assert r_mix.status_code == 400
            assert r_mix.json()["detail"]["error_code"] == "DIFFERENT_RESTAURANT"

            r_priya_ok = await guest_client.post(
                f"/api/group/{code}/items",
                json={"guest_id": priya_id, "dish_id": picks["priya_dish"].id, "quantity": 2},
            )
            assert r_priya_ok.status_code == 200, r_priya_ok.text

            # 6. Aman cannot mutate Priya's or Host's items.
            r_cross_edit = await guest_client.patch(
                f"/api/group/{code}/items",
                json={"guest_id": aman_id, "dish_id": picks["priya_dish"].id, "quantity": 0},
            )
            assert r_cross_edit.status_code == 404

            # 7. Host views combined cart and places combined order respecting per-guest safety.
            r_cart = await host_client.get("/api/cart")
            assert r_cart.status_code == 200
            owners = {i["added_by"] for i in r_cart.json()["items"]}
            assert {"user", "Aman", "Priya"} <= owners

            async with factory() as db:
                prof = (
                    await db.execute(
                        select(Profile).where(Profile.user_id == host_prof["user_id"])
                    )
                ).scalar_one()
                prev = await preview_order_domain(db, prof)
                assert prev["ok"] is True, prev
                placed = await place_order_domain(
                    db,
                    prof,
                    confirmation_id=prev["confirmation_id"],
                    accept_warnings=bool(prev["warnings"]),
                )
                assert placed["ok"] is True, placed

                order = (
                    await db.execute(select(Order).where(Order.id == placed["order_id"]))
                ).scalar_one()
                order_items = (
                    await db.execute(
                        select(OrderItem).where(OrderItem.order_id == order.id)
                    )
                ).scalars().all()
                assert {oi.added_by for oi in order_items} >= {"user", "Aman", "Priya"}
                cart_after = await view_cart_domain(db, prof)
                assert cart_after["items"] == []
