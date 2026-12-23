"""Unit tests for every safety rule in app/domain/rules.py (one test per rule)."""

from datetime import datetime, timedelta, timezone

import pytest

from app.domain.rules import (
    check_allergens_safe,
    check_budget_and_cap_warnings,
    check_can_cancel,
    check_diet_allowed,
    check_restaurant_open,
    check_single_restaurant_cart,
    check_spice_range,
    tighten_restrictions,
    validate_confirmation,
)


def test_rule_check_diet_allowed():
    assert check_diet_allowed("veg", False, "veg").ok is True
    assert check_diet_allowed("egg", False, "veg").ok is False
    assert check_diet_allowed("nonveg", False, "veg").ok is False

    assert check_diet_allowed("veg", True, "jain").ok is True
    assert check_diet_allowed("veg", False, "jain").ok is False

    assert check_diet_allowed("egg", False, "eggetarian").ok is True
    assert check_diet_allowed("nonveg", False, "eggetarian").ok is False

    assert check_diet_allowed("nonveg", False, "nonveg").ok is True


def test_rule_check_allergens_safe():
    assert check_allergens_safe(["dairy"], ["peanut"]).ok is True
    res = check_allergens_safe(["Peanut", "Soy"], ["soy"])
    assert res.ok is False
    assert res.code == "ALLERGEN_VIOLATION"
    assert "soy" in res.reason.lower()


def test_rule_check_restaurant_open_and_ist_midnight_wrap():
    # is_open=False is always refused even when open-hours switch is off
    closed_res = check_restaurant_open(False, "10:00-23:00", enforce_open_hours=False)
    assert closed_res.ok is False
    assert closed_res.code == "RESTAURANT_CLOSED"

    # 18:00-02:00 IST crossing midnight:
    # 20:00 UTC = 01:30 IST (should be OPEN)
    utc_0130_ist = datetime(2026, 12, 23, 20, 0, tzinfo=timezone.utc)
    assert check_restaurant_open(True, "18:00-02:00", utc_0130_ist, enforce_open_hours=True).ok is True

    # 12:00 UTC = 17:30 IST (before 18:00 IST -> CLOSED)
    utc_1730_ist = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)
    res_before = check_restaurant_open(True, "18:00-02:00", utc_1730_ist, enforce_open_hours=True)
    assert res_before.ok is False
    assert res_before.code == "OUTSIDE_OPEN_HOURS"

    # 21:00 UTC = 02:30 IST (after 02:00 IST -> CLOSED)
    utc_0230_ist = datetime(2026, 12, 23, 21, 0, tzinfo=timezone.utc)
    assert check_restaurant_open(True, "18:00-02:00", utc_0230_ist, enforce_open_hours=True).ok is False

    # 10:00-23:00 IST: 17:29 UTC = 22:59 IST (OPEN), 17:31 UTC = 23:01 IST (CLOSED)
    assert check_restaurant_open(True, "10:00-23:00", datetime(2026, 12, 23, 17, 29, tzinfo=timezone.utc), enforce_open_hours=True).ok is True
    assert check_restaurant_open(True, "10:00-23:00", datetime(2026, 12, 23, 17, 31, tzinfo=timezone.utc), enforce_open_hours=True).ok is False


def test_rule_check_single_restaurant_cart():
    assert check_single_restaurant_cart(None, "R001").ok is True
    assert check_single_restaurant_cart("R001", "R001").ok is True
    res = check_single_restaurant_cart("R001", "R002")
    assert res.ok is False
    assert res.code == "DIFFERENT_RESTAURANT"


def test_rule_check_budget_and_cap_warnings():
    assert check_budget_and_cap_warnings(450, 500) == []
    budget_warns = check_budget_and_cap_warnings(700, 500)
    assert len(budget_warns) == 1
    assert "budget" in budget_warns[0].lower()

    both_warns = check_budget_and_cap_warnings(2500, 500)
    assert len(both_warns) == 2


def test_rule_validate_confirmation():
    now = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)
    future = now + timedelta(minutes=5)
    past = now - timedelta(minutes=1)

    # Wrong user / missing
    assert validate_confirmation(
        preview_exists=False, preview_user_id=None, request_user_id="u1",
        preview_cart_hash="h1", current_cart_hash="h1", expires_at=future,
        used_at=None, warnings=[], accept_warnings=False, now_utc=now,
    ).code == "INVALID_CONFIRMATION"

    assert validate_confirmation(
        preview_exists=True, preview_user_id="u2", request_user_id="u1",
        preview_cart_hash="h1", current_cart_hash="h1", expires_at=future,
        used_at=None, warnings=[], accept_warnings=False, now_utc=now,
    ).code == "INVALID_CONFIRMATION"

    # Already used
    assert validate_confirmation(
        preview_exists=True, preview_user_id="u1", request_user_id="u1",
        preview_cart_hash="h1", current_cart_hash="h1", expires_at=future,
        used_at=now, warnings=[], accept_warnings=False, now_utc=now,
    ).code == "CONFIRMATION_ALREADY_USED"

    # Expired
    assert validate_confirmation(
        preview_exists=True, preview_user_id="u1", request_user_id="u1",
        preview_cart_hash="h1", current_cart_hash="h1", expires_at=past,
        used_at=None, warnings=[], accept_warnings=False, now_utc=now,
    ).code == "CONFIRMATION_EXPIRED"

    # Cart changed
    assert validate_confirmation(
        preview_exists=True, preview_user_id="u1", request_user_id="u1",
        preview_cart_hash="h1", current_cart_hash="h2", expires_at=future,
        used_at=None, warnings=[], accept_warnings=False, now_utc=now,
    ).code == "CART_CHANGED"

    # Warnings unaccepted
    assert validate_confirmation(
        preview_exists=True, preview_user_id="u1", request_user_id="u1",
        preview_cart_hash="h1", current_cart_hash="h1", expires_at=future,
        used_at=None, warnings=["Over 2000"], accept_warnings=False, now_utc=now,
    ).code == "WARNINGS_NOT_ACCEPTED"

    # Valid
    assert validate_confirmation(
        preview_exists=True, preview_user_id="u1", request_user_id="u1",
        preview_cart_hash="h1", current_cart_hash="h1", expires_at=future,
        used_at=None, warnings=["Over 2000"], accept_warnings=True, now_utc=now,
    ).ok is True


def test_rule_check_can_cancel():
    assert check_can_cancel("PLACED", None).ok is True
    assert check_can_cancel("ACCEPTED", None).ok is True
    assert check_can_cancel("PREPARING", None).code == "CANNOT_CANCEL"
    assert check_can_cancel("OUT_FOR_DELIVERY", None).code == "CANNOT_CANCEL"
    assert check_can_cancel("DELIVERED", None).code == "CANNOT_CANCEL"
    assert check_can_cancel("PLACED", datetime.now(timezone.utc)).code == "ALREADY_CANCELLED"


def test_rule_check_spice_range():
    assert check_spice_range(0) is True
    assert check_spice_range(0, max_spice=1) is True
    assert check_spice_range(2, min_spice=3) is False
    assert check_spice_range(3, min_spice=3) is True


def test_rule_tighten_restrictions():
    diet, allergens = tighten_restrictions("nonveg", "veg", ["peanut"], ["Soy", "peanut"])
    assert diet == "veg"
    assert allergens == ["peanut", "soy"]

    with pytest.raises(ValueError):
        tighten_restrictions("jain", "veg", [], [])
