"""Streaming chat REST endpoint: POST /api/chat and GET /api/chat/state."""

import os
from typing import Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.chat import get_chat_state, stream_chat_turn
from app.auth_utils import get_current_user
from app.db import get_db
from app.models import User

router = APIRouter(prefix="/api/chat", tags=["chat"])


class ChatRequest(BaseModel):
    chat_id: str = "default"
    message: str | None = None
    action: Literal["message", "approve", "reject"] = "message"


def _resolve_internal_mcp_url(request: Request) -> str:
    explicit = os.environ.get("MCP_URL", "").strip()
    if explicit:
        return explicit
    if request.url.hostname in {"127.0.0.1", "localhost"} and request.url.port:
        return f"http://127.0.0.1:{request.url.port}/mcp"
    port = os.environ.get("PORT", "8000").strip() or "8000"
    return f"http://127.0.0.1:{port}/mcp"


@router.post("")
async def chat_stream(
    body: ChatRequest,
    request: Request,
    user: User = Depends(get_current_user),
):
    """Stream Genie replies, live tool-call traces, DB confirm cards, and cart updates."""
    mcp_url = _resolve_internal_mcp_url(request)
    return StreamingResponse(
        stream_chat_turn(
            user.id,
            chat_id=body.chat_id,
            message=body.message,
            action=body.action,
            mcp_url=mcp_url,
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/state")
async def chat_state(
    request: Request,
    chat_id: str = Query(default="default"),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Return persisted thread history, pending confirm card, cart, and latest order."""
    mcp_url = _resolve_internal_mcp_url(request)
    return await get_chat_state(db, user, chat_id=chat_id, mcp_url=mcp_url)
