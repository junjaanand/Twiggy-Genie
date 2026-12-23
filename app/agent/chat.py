"""Streaming chat orchestration, HITL pause/resume, and DB-backed confirm cards."""

from collections.abc import AsyncGenerator
import json
from typing import Any

from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage, ToolMessage
from langgraph.types import Command
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.agent.checkpointer import get_checkpointer_manager
from app.agent.genie import build_agent
from app.agent.prompt import extract_text_from_content
from app.auth_utils import issue_token
from app.db import get_session_factory
from app.domain.cart import view_cart_domain
from app.domain.orders import get_past_orders_domain, track_order_domain
from app.models import Preview, User

_APPROVAL_PHRASES = {
    "yes",
    "y",
    "ok",
    "okay",
    "confirm",
    "yes, place order",
    "yes place order",
    "place order",
    "haan",
    "han",
    "kar do",
    "kardo",
    "theek hai",
    "thik hai",
    "bhej do",
    "chalo kar do",
    "haan kar do",
    "haanji",
    "hanji",
}

_CART_MUTATING_TOOLS = {
    "add_to_cart",
    "update_cart_item",
    "place_order",
    "add_restriction",
}


def sse_event(event: str, data: dict[str, Any]) -> str:
    """Format a Server-Sent Event frame."""
    return f"event: {event}\ndata: {json.dumps(data, default=str)}\n\n"


def is_approval_message(text: str | None) -> bool:
    """Recognize explicit approval replies including Hinglish."""
    if not text:
        return False
    cleaned = text.strip().lower().rstrip(".!?,")
    return cleaned in _APPROVAL_PHRASES


def make_thread_id(user_id: str, chat_id: str) -> str:
    """Scope LangGraph thread IDs strictly to the owning user."""
    safe_chat = (chat_id or "default").strip() or "default"
    return f"{user_id}:{safe_chat}"


async def _load_user_with_profile(db: AsyncSession, user_id: str) -> User:
    stmt = select(User).options(selectinload(User.profile)).where(User.id == user_id)
    return (await db.execute(stmt)).scalar_one()


async def build_confirm_card_from_db(
    db: AsyncSession,
    user: User,
    confirmation_id: str,
) -> dict[str, Any] | None:
    """Construct confirm card strictly from Postgres Preview and Cart state."""
    preview = (
        await db.execute(
            select(Preview).where(
                Preview.id == confirmation_id,
                Preview.user_id == user.id,
            )
        )
    ).scalar_one_or_none()
    if preview is None or preview.used_at is not None:
        return None

    cart = await view_cart_domain(db, user.profile)
    warnings = list(preview.warnings or [])
    return {
        "confirmation_id": preview.id,
        "restaurant": cart.get("restaurant"),
        "items": cart.get("items", []),
        "total": preview.total,
        "eta_minutes": preview.eta_minutes,
        "warnings": warnings,
        "requires_second_confirmation": bool(warnings),
        "awaiting_second_yes": bool(warnings and preview.warning_acked),
        "expires_at": preview.expires_at.isoformat(),
    }


def _extract_pending_place_order(snapshot: Any) -> dict[str, Any] | None:
    """Read pending place_order action_request from a paused LangGraph state snapshot."""
    tasks = getattr(snapshot, "tasks", None) or ()
    for task in tasks:
        interrupts = getattr(task, "interrupts", None) or ()
        for intr in interrupts:
            val = getattr(intr, "value", None)
            if isinstance(val, dict):
                for req in val.get("action_requests", []):
                    if req.get("name") == "place_order":
                        return req
    return None


def _parse_json_content(content: Any) -> Any:
    if isinstance(content, dict):
        return content
    if isinstance(content, list):
        for block in reversed(content):
            if isinstance(block, dict) and block.get("type") == "text":
                try:
                    return json.loads(str(block.get("text", "")))
                except (ValueError, TypeError):
                    continue
    text = extract_text_from_content(content)
    try:
        return json.loads(text)
    except (ValueError, TypeError):
        brace_idx = text.find("{")
        if brace_idx != -1:
            try:
                return json.loads(text[brace_idx:])
            except (ValueError, TypeError):
                pass
        return {"raw": text}


async def stream_chat_turn(
    user_id: str,
    *,
    chat_id: str,
    message: str | None,
    action: str,
    mcp_url: str,
) -> AsyncGenerator[str, None]:
    """Run one streaming Genie turn over SSE using short-lived DB sessions."""
    thread_id = make_thread_id(user_id, chat_id)
    config = {"configurable": {"thread_id": thread_id}}
    factory = get_session_factory()

    async with factory() as db:
        user = await _load_user_with_profile(db, user_id)
        mcp_token = await issue_token(db, user_id=user.id, kind="mcp", ttl_hours=1)
        await db.commit()

    checkpointer = get_checkpointer_manager().saver
    try:
        agent = await build_agent(
            token=mcp_token,
            profile=user.profile,
            checkpointer=checkpointer,
            mcp_url=mcp_url,
        )
    except Exception as exc:
        yield sse_event("error", {"code": "AGENT_INIT_ERROR", "message": str(exc)})
        yield sse_event("done", {"thread_id": thread_id, "interrupted": False})
        return

    snapshot = await agent.aget_state(config)
    pending_req = _extract_pending_place_order(snapshot)
    agent_input: Any

    if pending_req is not None:
        cid = str(pending_req.get("args", {}).get("confirmation_id", ""))
        async with factory() as db:
            user = await _load_user_with_profile(db, user_id)
            preview = (
                await db.execute(
                    select(Preview).where(Preview.id == cid, Preview.user_id == user.id)
                )
            ).scalar_one_or_none()

            wants_approve = action == "approve" or (
                action == "message" and is_approval_message(message)
            )

            if wants_approve and preview is not None and preview.used_at is None:
                warnings = list(preview.warnings or [])
                if warnings and not preview.warning_acked:
                    preview.warning_acked = True
                    db.add(preview)
                    await db.commit()

                    card = await build_confirm_card_from_db(db, user, cid)
                    warn_text = (
                        "Please confirm a second time before placing this order: "
                        + " ".join(warnings)
                    )
                    yield sse_event("token", {"text": warn_text})
                    if card is not None:
                        yield sse_event("interrupt", {"confirm_card": card})
                    yield sse_event(
                        "done",
                        {
                            "thread_id": thread_id,
                            "interrupted": True,
                            "text": warn_text,
                            "tool_calls": [],
                        },
                    )
                    return

                decision = {
                    "type": "edit",
                    "edited_action": {
                        "name": "place_order",
                        "args": {
                            "confirmation_id": cid,
                            "accept_warnings": bool(warnings),
                        },
                    },
                }
                agent_input = Command(resume={"decisions": [decision]})
            else:
                feedback = (message or "").strip() or (
                    "User cancelled confirmation and wants to change the order."
                )
                agent_input = Command(
                    resume={
                        "decisions": [
                            {
                                "type": "reject",
                                "message": f"User did not confirm; instead they said: {feedback}",
                            }
                        ]
                    }
                )
    else:
        user_msg = (message or "").strip()
        if not user_msg:
            yield sse_event("error", {"code": "EMPTY_MESSAGE", "message": "Message cannot be empty."})
            yield sse_event("done", {"thread_id": thread_id, "interrupted": False})
            return
        agent_input = {"messages": [{"role": "user", "content": user_msg}]}

    full_text_parts: list[str] = []
    seen_tool_calls: set[str] = set()
    tool_trace: list[dict[str, Any]] = []
    interrupted = False
    placed_order_id: str | None = None

    try:
        async for mode, chunk in agent.astream(
            agent_input,
            config=config,
            stream_mode=["messages", "updates"],
        ):
            if mode == "messages":
                msg, _meta = chunk
                if isinstance(msg, AIMessageChunk):
                    for tc in getattr(msg, "tool_call_chunks", None) or []:
                        tc_id = tc.get("id") or ""
                        tc_name = tc.get("name") or ""
                        if tc_name and tc_id and tc_id not in seen_tool_calls:
                            seen_tool_calls.add(tc_id)
                            entry = {"tool_call_id": tc_id, "name": tc_name, "status": "running"}
                            tool_trace.append(entry)
                            yield sse_event("tool_start", entry)

                    delta = extract_text_from_content(msg.content)
                    if delta:
                        full_text_parts.append(delta)
                        yield sse_event("token", {"text": delta})

                elif isinstance(msg, ToolMessage):
                    parsed = _parse_json_content(msg.content)
                    tool_name = getattr(msg, "name", None) or ""
                    tc_id = getattr(msg, "tool_call_id", "") or ""
                    result_event = {
                        "tool_call_id": tc_id,
                        "name": tool_name,
                        "status": "done",
                        "result": parsed,
                    }
                    tool_trace.append(result_event)
                    yield sse_event("tool_result", result_event)

                    if tool_name in _CART_MUTATING_TOOLS:
                        async with factory() as db:
                            fresh_user = await _load_user_with_profile(db, user_id)
                            cart = await view_cart_domain(db, fresh_user.profile)
                        yield sse_event("cart_update", {"cart": cart})

                    if tool_name == "place_order" and isinstance(parsed, dict) and parsed.get("ok"):
                        placed_order_id = parsed.get("order_id")
                        if placed_order_id:
                            async with factory() as db:
                                order_data = await track_order_domain(db, user_id, placed_order_id)
                            if order_data.get("ok"):
                                yield sse_event("order_placed", {"order": order_data})

            elif mode == "updates" and isinstance(chunk, dict) and "__interrupt__" in chunk:
                interrupted = True
                intr_tuple = chunk["__interrupt__"]
                if intr_tuple:
                    val = getattr(intr_tuple[0], "value", None)
                    if isinstance(val, dict):
                        for req in val.get("action_requests", []):
                            if req.get("name") == "place_order":
                                cid = str(req.get("args", {}).get("confirmation_id", ""))
                                async with factory() as db:
                                    fresh_user = await _load_user_with_profile(db, user_id)
                                    card = await build_confirm_card_from_db(db, fresh_user, cid)
                                    cart = await view_cart_domain(db, fresh_user.profile)
                                yield sse_event("cart_update", {"cart": cart})
                                if card is not None:
                                    yield sse_event("interrupt", {"confirm_card": card})
    except Exception as exc:
        yield sse_event(
            "error",
            {"code": "MODEL_ERROR", "message": f"Genie encountered an error: {exc}"},
        )

    yield sse_event(
        "done",
        {
            "thread_id": thread_id,
            "interrupted": interrupted,
            "text": "".join(full_text_parts),
            "tool_calls": tool_trace,
            "order_id": placed_order_id,
        },
    )


async def get_chat_state(
    db: AsyncSession,
    user: User,
    *,
    chat_id: str,
    mcp_url: str,
) -> dict[str, Any]:
    """Load persisted messages, active confirm card, cart, and latest order for a chat thread."""
    thread_id = make_thread_id(user.id, chat_id)
    config = {"configurable": {"thread_id": thread_id}}
    checkpointer = get_checkpointer_manager().saver
    tuple_data = await checkpointer.aget_tuple(config)

    messages_out: list[dict[str, Any]] = []
    confirm_card: dict[str, Any] | None = None

    if tuple_data is not None:
        raw_msgs = tuple_data.checkpoint.get("channel_values", {}).get("messages", [])
        for msg in raw_msgs:
            if isinstance(msg, HumanMessage):
                messages_out.append(
                    {"role": "user", "text": extract_text_from_content(msg.content)}
                )
            elif isinstance(msg, AIMessage):
                text = extract_text_from_content(msg.content)
                if text:
                    messages_out.append({"role": "assistant", "text": text})

        mcp_token = await issue_token(db, user_id=user.id, kind="mcp", ttl_hours=1)
        await db.commit()
        try:
            agent = await build_agent(
                token=mcp_token,
                profile=user.profile,
                checkpointer=checkpointer,
                mcp_url=mcp_url,
            )
            snapshot = await agent.aget_state(config)
            pending_req = _extract_pending_place_order(snapshot)
            if pending_req is not None:
                cid = str(pending_req.get("args", {}).get("confirmation_id", ""))
                confirm_card = await build_confirm_card_from_db(db, user, cid)
        except Exception:
            confirm_card = None

    cart = await view_cart_domain(db, user.profile)
    past = await get_past_orders_domain(db, user.id, limit=1)
    latest_order = past["orders"][0] if past["orders"] else None

    return {
        "thread_id": thread_id,
        "messages": messages_out,
        "confirm_card": confirm_card,
        "cart": cart,
        "latest_order": latest_order,
    }
