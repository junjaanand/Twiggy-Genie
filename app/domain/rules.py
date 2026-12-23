"""Code-enforced safety and business rules (one rule per function)."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from app.auth_utils import normalize_allergens, normalize_diet
from app.config import get_settings

IST = timezone(timedelta(hours=5, minutes=30))
HIGH_VALUE_CAP_INR = 2000

_DIET_RANK = {
    "nonveg": 0,
    "eggetarian": 1,
    "veg": 2,
    "jain": 3,
}


@dataclass(frozen=True)
class RuleResult:
    """Outcome of evaluating one safety or business rule."""

    ok: bool
    code: str = "OK"
    reason: str = ""


def check_diet_allowed(
    veg_type: str,
    jain_friendly: bool,
    user_diet: str,
) -> RuleResult:
    """Enforce non-overridable dietary restrictions (veg, jain, eggetarian, nonveg)."""
    diet = normalize_diet(user_diet)
    dish_type = veg_type.strip().lower()

    if diet == "jain":
        if dish_type == "veg" and jain_friendly:
            return RuleResult(True)
        return RuleResult(
            False,
            "DIET_VIOLATION",
            "Dish is not Jain-friendly.",
        )

    if diet == "veg":
        if dish_type == "veg":
            return RuleResult(True)
        return RuleResult(
            False,
            "DIET_VIOLATION",
            f"Vegetarian profile cannot order {dish_type} dishes.",
        )

    if diet == "eggetarian":
        if dish_type in {"veg", "egg"}:
            return RuleResult(True)
        return RuleResult(
            False,
            "DIET_VIOLATION",
            "Eggetarian profile cannot order nonveg dishes.",
        )

    return RuleResult(True)


def check_allergens_safe(
    dish_allergens: list[str] | None,
    user_allergens: list[str] | None,
) -> RuleResult:
    """Enforce non-overridable allergen exclusion."""
    dish_set = {a.strip().lower() for a in (dish_allergens or []) if a and a.strip()}
    user_set = {a.strip().lower() for a in (user_allergens or []) if a and a.strip()}
    overlap = sorted(dish_set & user_set)
    if overlap:
        joined = ", ".join(overlap)
        return RuleResult(
            False,
            "ALLERGEN_VIOLATION",
            f"Dish contains restricted allergen(s): {joined}.",
        )
    return RuleResult(True)


def _parse_hhmm(value: str) -> int:
    hh, mm = value.strip().split(":")
    return int(hh) * 60 + int(mm)


def is_within_ist_open_hours(open_hours: str, now_utc: datetime) -> bool:
    """Check HH:MM-HH:MM window in IST, handling windows that cross midnight."""
    if "-" not in open_hours:
        return True
    start_str, end_str = open_hours.split("-", 1)
    start_min = _parse_hhmm(start_str)
    end_min = _parse_hhmm(end_str)

    aware_utc = now_utc if now_utc.tzinfo else now_utc.replace(tzinfo=timezone.utc)
    now_ist = aware_utc.astimezone(IST)
    cur_min = now_ist.hour * 60 + now_ist.minute

    if start_min < end_min:
        return start_min <= cur_min < end_min
    # Crosses midnight (e.g., 18:00-02:00)
    return cur_min >= start_min or cur_min < end_min


def check_restaurant_open(
    is_open: bool,
    open_hours: str,
    now_utc: datetime | None = None,
    enforce_open_hours: bool | None = None,
) -> RuleResult:
    """Refuse closed restaurants (and optionally IST opening hours behind a switch)."""
    if not is_open:
        return RuleResult(
            False,
            "RESTAURANT_CLOSED",
            "Restaurant is currently closed and cannot accept orders.",
        )

    enforce = (
        get_settings().enforce_open_hours
        if enforce_open_hours is None
        else enforce_open_hours
    )
    if enforce:
        ts = now_utc or datetime.now(timezone.utc)
        if not is_within_ist_open_hours(open_hours, ts):
            return RuleResult(
                False,
                "OUTSIDE_OPEN_HOURS",
                f"Restaurant is outside IST operating hours ({open_hours}).",
            )
    return RuleResult(True)


def check_single_restaurant_cart(
    cart_restaurant_id: str | None,
    dish_restaurant_id: str,
) -> RuleResult:
    """Ensure a cart only holds dishes from one restaurant at a time."""
    if cart_restaurant_id is not None and cart_restaurant_id != dish_restaurant_id:
        return RuleResult(
            False,
            "DIFFERENT_RESTAURANT",
            (
                f"Your cart already has items from restaurant {cart_restaurant_id}. "
                "Clear or replace the cart before adding from another restaurant."
            ),
        )
    return RuleResult(True)


def check_budget_and_cap_warnings(
    total: int,
    user_budget: int | None,
    high_value_cap: int = HIGH_VALUE_CAP_INR,
) -> list[str]:
    """Return explicit warnings when order total exceeds ₹2,000 or user's budget."""
    warnings: list[str] = []
    if total > high_value_cap:
        warnings.append(
            f"Order total ₹{total} exceeds ₹{high_value_cap:,}; second explicit confirmation required."
        )
    if user_budget is not None and total > user_budget:
        warnings.append(
            f"Order total ₹{total} exceeds your budget of ₹{user_budget}."
        )
    return warnings


def validate_confirmation(
    *,
    preview_exists: bool,
    preview_user_id: str | None,
    request_user_id: str,
    preview_cart_hash: str | None,
    current_cart_hash: str,
    expires_at: datetime | None,
    used_at: datetime | None,
    warnings: list[str] | None,
    accept_warnings: bool,
    now_utc: datetime | None = None,
) -> RuleResult:
    """Verify confirmation id belongs to user, matches current cart, is unused and unexpired."""
    if not preview_exists or preview_user_id != request_user_id:
        return RuleResult(
            False,
            "INVALID_CONFIRMATION",
            "Confirmation id is invalid or does not belong to this user.",
        )
    if used_at is not None:
        return RuleResult(
            False,
            "CONFIRMATION_ALREADY_USED",
            "Confirmation id has already been used. Call preview_order again.",
        )
    now = now_utc or datetime.now(timezone.utc)
    if expires_at is None or expires_at <= now:
        return RuleResult(
            False,
            "CONFIRMATION_EXPIRED",
            "Confirmation id has expired. Call preview_order again.",
        )
    if preview_cart_hash != current_cart_hash:
        return RuleResult(
            False,
            "CART_CHANGED",
            "Cart changed after preview_order. Generate a fresh preview.",
        )
    if warnings and not accept_warnings:
        return RuleResult(
            False,
            "WARNINGS_NOT_ACCEPTED",
            "Preview has budget/high-value warnings; set accept_warnings=True after user confirms.",
        )
    return RuleResult(True)


def check_can_cancel(status: str, cancelled_at: datetime | None) -> RuleResult:
    """Allow cancellation only while order is PLACED or ACCEPTED."""
    if cancelled_at is not None or status == "CANCELLED":
        return RuleResult(False, "ALREADY_CANCELLED", "Order is already cancelled.")
    if status in {"PLACED", "ACCEPTED"}:
        return RuleResult(True)
    return RuleResult(
        False,
        "CANNOT_CANCEL",
        f"Cannot cancel order once it is {status}.",
    )


def check_spice_range(
    spice_level: int,
    min_spice: int | None = None,
    max_spice: int | None = None,
) -> bool:
    """Accept dataset spice_level 0..5 against optional bounds (3+ is spicy)."""
    if spice_level < 0:
        return False
    if min_spice is not None and spice_level < min_spice:
        return False
    if max_spice is not None and spice_level > max_spice:
        return False
    return True


def tighten_restrictions(
    current_diet: str,
    new_diet: str | None,
    current_allergens: list[str] | None,
    add_allergens: list[str] | None,
) -> tuple[str, list[str]]:
    """Apply tighten-only dietary/allergen updates from chat (profile page loosens)."""
    cur_diet = normalize_diet(current_diet)
    target_diet = cur_diet
    if new_diet is not None:
        candidate = normalize_diet(new_diet)
        if _DIET_RANK[candidate] < _DIET_RANK[cur_diet]:
            raise ValueError(
                f"Cannot loosen diet from '{cur_diet}' to '{candidate}' in chat; use the profile page."
            )
        target_diet = candidate

    merged = normalize_allergens(list(current_allergens or []) + list(add_allergens or []))
    return target_diet, merged
