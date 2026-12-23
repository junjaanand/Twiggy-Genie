"""Remote Streamable HTTP MCP server mounted at /mcp."""

import hmac

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken, TokenVerifier
from mcp.server.auth.settings import AuthSettings
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings

from app.auth_utils import resolve_user_by_token
from app.config import get_settings
from app.db import get_session_factory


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


def create_mcp_server() -> FastMCP:
    """Build and configure the FastMCP server with transport security and auth."""
    settings = get_settings()
    base_url = settings.public_base_url
    mcp = FastMCP(
        name="Twiggy Genie",
        instructions=(
            "Order food safely on Twiggy. Every diet, allergen, restaurant-open, "
            "budget, and confirmation rule is enforced server-side."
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
    def ping() -> dict[str, str]:
        """Smoke-test tool returning the authenticated MCP user id."""
        access = get_access_token()
        user_id = access.client_id if access else "anonymous"
        return {"status": "ok", "user_id": user_id}

    return mcp
