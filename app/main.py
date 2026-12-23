"""FastAPI entrypoint joining /health, /api, /mcp, and the React web app."""

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from starlette.routing import Route

from app.agent.checkpointer import get_checkpointer_manager
from app.api.auth import router as auth_router
from app.api.cart import router as cart_router
from app.api.chat import router as chat_router
from app.api.eval_token import router as eval_token_router
from app.api.group import router as group_router
from app.api.orders import router as orders_router
from app.api.profile import router as profile_router
from app.api.restaurants import router as restaurants_router
from app.config import get_settings
from app.db import dispose_engine, init_db
from app.mcp_server import create_mcp_server

WEB_DIST_DIR = Path(__file__).resolve().parent.parent / "web" / "dist"


def create_app() -> FastAPI:
    """Create a FastAPI application with an isolated MCP session manager."""
    mcp_server = create_mcp_server()
    mcp_asgi_app = mcp_server.streamable_http_app()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        settings = get_settings()
        if settings.database_url:
            await init_db()
            await get_checkpointer_manager().startup()
        try:
            async with mcp_server.session_manager.run():
                yield
        finally:
            await get_checkpointer_manager().shutdown()
            await dispose_engine()

    application = FastAPI(
        title="Twiggy Genie",
        version="0.1.0",
        lifespan=lifespan,
    )

    @application.get("/health")
    async def health() -> dict[str, str]:
        """Keep-alive and readiness probe endpoint."""
        return {"status": "ok", "service": "twiggy-genie"}

    application.include_router(auth_router)
    application.include_router(profile_router)
    application.include_router(eval_token_router)
    application.include_router(restaurants_router)
    application.include_router(cart_router)
    application.include_router(orders_router)
    application.include_router(chat_router)
    application.include_router(group_router)

    # Mount MCP directly on /mcp so POST /mcp never triggers a 307 redirect.
    application.router.routes.append(
        Route("/mcp", endpoint=mcp_asgi_app, methods=["GET", "POST", "DELETE"])
    )
    application.router.routes.append(
        Route(
            "/.well-known/oauth-protected-resource/mcp",
            endpoint=mcp_asgi_app,
            methods=["GET"],
        )
    )

    assets_dir = WEB_DIST_DIR / "assets"
    if assets_dir.is_dir():
        application.mount("/assets", StaticFiles(directory=assets_dir), name="web-assets")

    @application.get("/{full_path:path}", include_in_schema=False)
    async def serve_spa(full_path: str):
        """Serve built React SPA for non-API, non-MCP routes."""
        if full_path.startswith(("api/", "mcp")) or full_path in {"api", "mcp", "health"}:
            raise HTTPException(status_code=404, detail="Not found")
        index_file = WEB_DIST_DIR / "index.html"
        if index_file.is_file():
            return FileResponse(index_file)
        return {"service": "twiggy-genie", "ui": "not built yet"}

    return application


app = create_app()
