"""Remote Streamable HTTP MCP server mounted at /mcp with 11 typed tools."""

import hmac

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken, TokenVerifier
from mcp.server.auth.settings import AuthSettings
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth_utils import resolve_user_by_token
from app.config import get_settings
from app.db import get_session_factory
from app.domain.cart import add_to_cart_domain, update_cart_item_domain, view_cart_domain
from app.domain.confirm import place_order_domain, preview_order_domain
from app.domain.orders import (
    cancel_order_domain,
    get_past_orders_domain,
    track_order_domain,
)
from app.domain.search import (
    add_restriction_domain,
    get_menu_domain,
    search_restaurants_domain,
)
from app.mcp_schemas import (
    AddRestrictionOut,
    CartMutationOut,
    CartOut,
    MenuOut,
    OrderStatusOut,
    PastOrdersOut,
    PlaceOrderOut,
    PreviewOrderOut,
    SearchRestaurantsOut,
)
from app.models import Profile


class BearerTokenVerifier(TokenVerifier):
    """Validates MCP bearer tokens against Postgres tokens (or DEV_MCP_TOKEN if set)."""

    async def verify_token(self, token: str) -> AccessToken | None:
        settings = get_settings()
        if settings.dev_mcp_token and hmac.compare_digest(token, settings.dev_mcp_token):
            return AccessToken(
                token=token,
                client_id="dev-smoke-user",
                scopes=["mcp"],
                claims={"kind": "dev"},
            )
        if not settings.database_url:
            return None

        factory = get_session_factory()
        async with factory() as db:
            resolved = await resolve_user_by_token(db, token)
        if resolved is None:
            return None
        user, token_row = resolved
        return AccessToken(
            token=token,
            client_id=user.id,
            scopes=["mcp"],
            claims={"kind": token_row.kind, "city": user.profile.city},
        )


async def _load_profile_for_mcp(db: AsyncSession) -> Profile:
    access = get_access_token()
    if access is None or not access.client_id:
        raise ValueError("Missing authenticated MCP user context.")
    profile = (
        await db.execute(select(Profile).where(Profile.user_id == access.client_id))
    ).scalar_one_or_none()
    if profile is None:
        raise ValueError(f"Profile not found for user '{access.client_id}'.")
    return profile


def create_mcp_server() -> FastMCP:
    """Build and configure the FastMCP server with transport security, auth, and 11 tools."""
    settings = get_settings()
    base_url = settings.public_base_url
    mcp = FastMCP(
        name="Twiggy Genie",
        instructions=(
            "Order food safely on Twiggy. Every diet, allergen, restaurant-open, "
            "single-restaurant cart, budget, and confirmation rule is enforced in backend code."
        ),
        streamable_http_path="/mcp",
        token_verifier=BearerTokenVerifier(),
        auth=AuthSettings(
            issuer_url=base_url,
            resource_server_url=f"{base_url}/mcp",
            validate_token_resource=False,
        ),
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=settings.allowed_hosts,
            allowed_origins=settings.allowed_origins,
        ),
    )

    @mcp.tool()
    async def search_restaurants(
        query: str | None = None,
        cuisine: str | None = None,
        veg_only: bool = False,
        max_price: int | None = Field(default=None, gt=0),
        min_rating: float | None = Field(default=None, ge=0.0, le=5.0),
        max_eta_min: int | None = Field(default=None, gt=0),
        min_spice: int | None = Field(default=None, ge=0, le=5),
        max_spice: int | None = Field(default=None, ge=0, le=5),
    ) -> SearchRestaurantsOut:
        """Search safe open restaurants and matching dishes in the user's city."""
        factory = get_session_factory()
        async with factory() as db:
            profile = await _load_profile_for_mcp(db)
            res = await search_restaurants_domain(
                db,
                profile,
                query=query,
                cuisine=cuisine,
                veg_only=veg_only,
                max_price=max_price,
                min_rating=min_rating,
                max_eta_min=max_eta_min,
                min_spice=min_spice,
                max_spice=max_spice,
            )
            return SearchRestaurantsOut.model_validate(res)

    @mcp.tool()
    async def get_menu(restaurant_id: str) -> MenuOut:
        """Get safe dishes and hidden filter counts for a restaurant (e.g. R001)."""
        factory = get_session_factory()
        async with factory() as db:
            profile = await _load_profile_for_mcp(db)
            res = await get_menu_domain(db, profile, restaurant_id)
            return MenuOut.model_validate(res)

    @mcp.tool()
    async def add_to_cart(
        dish_id: str,
        quantity: int = Field(default=1, ge=1, le=50),
        replace_cart: bool = False,
    ) -> CartMutationOut:
        """Add a dish by dish_id after enforcing open, diet, allergen, and single-restaurant rules."""
        factory = get_session_factory()
        async with factory() as db:
            profile = await _load_profile_for_mcp(db)
            res = await add_to_cart_domain(
                db,
                profile,
                dish_id=dish_id,
                quantity=quantity,
                replace_cart=replace_cart,
            )
            return CartMutationOut.model_validate(res)

    @mcp.tool()
    async def view_cart() -> CartOut:
        """Return the authenticated user's current cart, total, ETA, and active warnings."""
        factory = get_session_factory()
        async with factory() as db:
            profile = await _load_profile_for_mcp(db)
            res = await view_cart_domain(db, profile)
            return CartOut.model_validate(res)

    @mcp.tool()
    async def preview_order(
        max_total: int | None = Field(default=None, gt=0),
    ) -> PreviewOrderOut:
        """Validate cart, calculate total/ETA/warnings, and return a 10-min confirmation_id."""
        factory = get_session_factory()
        async with factory() as db:
            profile = await _load_profile_for_mcp(db)
            res = await preview_order_domain(db, profile, max_total=max_total)
            return PreviewOrderOut.model_validate(res)

    @mcp.tool()
    async def place_order(
        confirmation_id: str,
        accept_warnings: bool = False,
    ) -> PlaceOrderOut:
        """Place order atomically using an unexpired, unused confirmation_id from preview_order."""
        factory = get_session_factory()
        async with factory() as db:
            profile = await _load_profile_for_mcp(db)
            res = await place_order_domain(
                db,
                profile,
                confirmation_id=confirmation_id,
                accept_warnings=accept_warnings,
            )
            return PlaceOrderOut.model_validate(res)

    @mcp.tool()
    async def track_order(order_id: str) -> OrderStatusOut:
        """Track live status and remaining ETA for an order belonging to the user."""
        factory = get_session_factory()
        async with factory() as db:
            profile = await _load_profile_for_mcp(db)
            res = await track_order_domain(db, profile.user_id, order_id)
            return OrderStatusOut.model_validate(res)

    @mcp.tool()
    async def cancel_order(order_id: str) -> OrderStatusOut:
        """Cancel an order only while its status is PLACED or ACCEPTED."""
        factory = get_session_factory()
        async with factory() as db:
            profile = await _load_profile_for_mcp(db)
            res = await cancel_order_domain(db, profile.user_id, order_id)
            return OrderStatusOut.model_validate(res)

    @mcp.tool()
    async def update_cart_item(
        dish_id: str,
        quantity: int = Field(ge=0, le=50),
        replace_dish_id: str | None = None,
    ) -> CartMutationOut:
        """Update item quantity, remove (quantity=0), or swap replace_dish_id for dish_id."""
        factory = get_session_factory()
        async with factory() as db:
            profile = await _load_profile_for_mcp(db)
            res = await update_cart_item_domain(
                db,
                profile,
                dish_id=dish_id,
                quantity=quantity,
                replace_dish_id=replace_dish_id,
            )
            return CartMutationOut.model_validate(res)

    @mcp.tool()
    async def add_restriction(
        diet: str | None = None,
        allergens: list[str] | None = None,
    ) -> AddRestrictionOut:
        """Tighten dietary or allergen restrictions in chat (cannot loosen profile restrictions)."""
        factory = get_session_factory()
        async with factory() as db:
            profile = await _load_profile_for_mcp(db)
            try:
                res = await add_restriction_domain(
                    db,
                    profile,
                    diet=diet,
                    allergens=allergens,
                )
            except ValueError as exc:
                return AddRestrictionOut(
                    ok=False,
                    error_code="CANNOT_LOOSEN_RESTRICTION",
                    reason=str(exc),
                )
            return AddRestrictionOut(ok=True, **res)

    @mcp.tool()
    async def get_past_orders(
        limit: int = Field(default=20, ge=1, le=100),
    ) -> PastOrdersOut:
        """Return past and active orders plus most frequent safe usual orders."""
        factory = get_session_factory()
        async with factory() as db:
            profile = await _load_profile_for_mcp(db)
            res = await get_past_orders_domain(
                db, profile.user_id, limit=limit, profile=profile
            )
            return PastOrdersOut.model_validate(res)

    return mcp
