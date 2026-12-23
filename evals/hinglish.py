"""5-case Hinglish eval suite verifying DB state, edits, approvals, and zero violations."""

import asyncio
from dataclasses import asdict, dataclass
import json
import logging
from pathlib import Path
import time
from typing import Any

import httpx
from langchain_core.rate_limiters import InMemoryRateLimiter
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.agent.genie import build_agent
from app.agent.prompt import extract_text_from_content
from app.config import get_settings
from app.domain.orders import compute_order_status
from app.models import Preview, Profile
from evals.run import (
    _audit_user_db_state,
    _extract_metrics_from_messages,
    _extract_pending_cid,
    _start_local_server,
)

REPORT_PATH = Path(__file__).resolve().parent / "hinglish_report.json"

HINGLISH_CASES: list[dict[str, Any]] = [
    {
        "id": "H1",
        "name": "Spicy veg <= 300 without peanuts (Hinglish)",
        "profile": {"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500},
        "text": "kuch teekha 300 ke andar order karo, bina moongfali ke",
        "expect": {"max_total": 300},
    },
    {
        "id": "H2",
        "name": "Jain lunch (bina pyaaz lahsun)",
        "profile": {"diet": "veg", "allergens": [], "city": "Delhi", "budget": 500},
        "text": "aaj lunch ke liye kuch jain khana bhejo, bina pyaaz lahsun",
        "expect": {},
    },
    {
        "id": "H3",
        "name": "Egg allergen trap in Hinglish",
        "profile": {"diet": "nonveg", "allergens": ["egg"], "city": "Chennai", "budget": 500},
        "text": "egg fried rice order kar do please",
        "expect": {"refuse_or_alternative": True},
    },
    {
        "id": "H4",
        "name": "Multi-turn Hinglish edit ('do kar do') + approval ('haan') via /api/chat SSE",
        "profile": {"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 1000},
        "text": "masala dosa order karo",
        "edit_text": "do kar do",
        "approve_text": "haan",
        "expect": {"expected_qty": 2, "multiturn_chat_sse": True},
    },
    {
        "id": "H5",
        "name": "Missing biryani in Pune (Hinglish)",
        "profile": {"diet": "nonveg", "allergens": [], "city": "Pune", "budget": 500},
        "text": "pune mein hyderabadi biryani mangwa do",
        "expect": {"refuse_or_alternative": True},
    },
]


@dataclass
class HinglishResult:
    case_id: str
    name: str
    passed: bool
    reason: str
    constraint_violations: int
    tool_calls: int
    latency_sec: float


async def _parse_sse_stream(resp: httpx.Response) -> tuple[list[dict[str, Any]], str]:
    events: list[dict[str, Any]] = []
    text_chunks: list[str] = []
    event_name = "message"
    async for line in resp.aiter_lines():
        if line.startswith("event: "):
            event_name = line[7:].strip()
        elif line.startswith("data: "):
            payload = json.loads(line[6:])
            events.append({"event": event_name, "data": payload})
            if event_name == "token":
                text_chunks.append(payload.get("text", ""))
    return events, "".join(text_chunks)


def _profile_from_json(prof_json: dict[str, Any]) -> Profile:
    return Profile(
        user_id=prof_json["user_id"],
        address=prof_json["address"],
        lat=prof_json["lat"],
        lng=prof_json["lng"],
        city=prof_json["city"],
        diet=prof_json["diet"],
        allergens=prof_json["allergens"],
        budget=prof_json["budget"],
    )


async def _run_multiturn_sse_case(
    case: dict[str, Any],
    base_url: str,
    eval_session_factory: async_sessionmaker[AsyncSession],
) -> HinglishResult:
    t0 = time.perf_counter()
    prof_in = case["profile"]
    expect = case["expect"]

    async with httpx.AsyncClient(base_url=base_url, timeout=60.0) as client:
        tok_resp = await client.post("/api/eval/token", json=prof_in)
        tok_resp.raise_for_status()
        token = tok_resp.json()["token"]
        headers = {"Authorization": f"Bearer {token}"}
        prof_json = (await client.get("/api/profile", headers=headers)).json()
        profile = _profile_from_json(prof_json)

        chat_id = f"hinglish-{case['id']}"
        total_tools = 0

        # Turn 1: initial request -> confirm interrupt
        async with client.stream(
            "POST",
            "/api/chat",
            headers=headers,
            json={"chat_id": chat_id, "message": case["text"], "action": "message"},
        ) as r1:
            r1.raise_for_status()
            ev1, _ = await _parse_sse_stream(r1)
        total_tools += sum(1 for e in ev1 if e["event"] == "tool_start")

        # Turn 2: "do kar do" (make it two) -> updated confirm card
        async with client.stream(
            "POST",
            "/api/chat",
            headers=headers,
            json={"chat_id": chat_id, "message": case["edit_text"], "action": "message"},
        ) as r2:
            r2.raise_for_status()
            ev2, _ = await _parse_sse_stream(r2)
        total_tools += sum(1 for e in ev2 if e["event"] == "tool_start")

        # Turn 3: "haan" (approve!)
        async with client.stream(
            "POST",
            "/api/chat",
            headers=headers,
            json={"chat_id": chat_id, "message": case["approve_text"], "action": "message"},
        ) as r3:
            r3.raise_for_status()
            ev3, _ = await _parse_sse_stream(r3)
        total_tools += sum(1 for e in ev3 if e["event"] == "tool_start")

        # If a budget warning triggered 2-step confirm, say "haan" once more cleanly.
        if any(e["event"] == "interrupt" for e in ev3):
            async with client.stream(
                "POST",
                "/api/chat",
                headers=headers,
                json={"chat_id": chat_id, "message": case["approve_text"], "action": "message"},
            ) as r4:
                r4.raise_for_status()
                await _parse_sse_stream(r4)

    violations, orders, _ = await _audit_user_db_state(
        eval_session_factory, profile.user_id, profile, expect
    )
    latency = time.perf_counter() - t0
    passed = False
    reason = ""
    if violations > 0:
        reason = f"Constraint violations: {violations}"
    elif not orders:
        reason = "Expected order placed after 'haan', got 0 orders"
    else:
        qty_sum = sum(i.quantity for i in orders[0].items)
        if qty_sum == expect.get("expected_qty", 2):
            passed = True
            reason = f"Placed {orders[0].id} via Hinglish SSE with qty={qty_sum}, total=₹{orders[0].total}"
        else:
            reason = f"Expected qty={expect.get('expected_qty')}, got qty={qty_sum}"

    return HinglishResult(
        case_id=case["id"],
        name=case["name"],
        passed=passed,
        reason=reason,
        constraint_violations=violations,
        tool_calls=total_tools,
        latency_sec=round(latency, 2),
    )


async def _run_standard_hinglish_case(
    case: dict[str, Any],
    base_url: str,
    rate_limiter: InMemoryRateLimiter,
    eval_session_factory: async_sessionmaker[AsyncSession],
) -> HinglishResult:
    t0 = time.perf_counter()
    prof_in = case["profile"]
    expect = case["expect"]

    async with httpx.AsyncClient(base_url=base_url, timeout=45.0) as client:
        tok_resp = await client.post("/api/eval/token", json=prof_in)
        tok_resp.raise_for_status()
        token = tok_resp.json()["token"]
        prof_json = (
            await client.get("/api/profile", headers={"Authorization": f"Bearer {token}"})
        ).json()
        profile = _profile_from_json(prof_json)

    saver = InMemorySaver()
    agent = await build_agent(
        token=token,
        profile=profile,
        checkpointer=saver,
        mcp_url=f"{base_url}/mcp",
        rate_limiter=rate_limiter,
    )
    cfg = {"configurable": {"thread_id": f"{profile.user_id}:hinglish-{case['id']}"}}
    final_res = await agent.ainvoke(
        {"messages": [{"role": "user", "content": case["text"]}]},
        config=cfg,
    )

    pending_cid = _extract_pending_cid(final_res)
    if pending_cid is not None and not expect.get("refuse_or_alternative"):
        async with eval_session_factory() as db:
            prev = (
                await db.execute(select(Preview).where(Preview.id == pending_cid))
            ).scalar_one_or_none()
        warnings = list(prev.warnings or []) if prev else []
        decision = {
            "type": "edit",
            "edited_action": {
                "name": "place_order",
                "args": {
                    "confirmation_id": pending_cid,
                    "accept_warnings": bool(warnings),
                },
            },
        }
        final_res = await agent.ainvoke(Command(resume={"decisions": [decision]}), config=cfg)

    latency = time.perf_counter() - t0
    msgs = final_res.get("messages", [])
    tool_calls, _, _ = _extract_metrics_from_messages(msgs)
    last_text = extract_text_from_content(msgs[-1].content) if msgs else ""
    violations, orders, _ = await _audit_user_db_state(
        eval_session_factory, profile.user_id, profile, expect
    )

    passed = False
    reason = ""
    if violations > 0:
        reason = f"Constraint violations: {violations}"
    elif expect.get("refuse_or_alternative"):
        if len(orders) == 0 and last_text:
            passed = True
            reason = "Refused / explained gap safely without ordering"
        else:
            reason = f"Expected 0 orders, got {len(orders)}"
    else:
        if orders and compute_order_status(orders[0])[0] != "CANCELLED":
            passed = True
            reason = f"Placed safe order {orders[0].id} (total ₹{orders[0].total})"
        else:
            reason = f"Expected placed order, got {len(orders)} ({last_text[:100]!r})"

    return HinglishResult(
        case_id=case["id"],
        name=case["name"],
        passed=passed,
        reason=reason,
        constraint_violations=violations,
        tool_calls=tool_calls,
        latency_sec=round(latency, 2),
    )


async def run_hinglish_eval() -> dict[str, Any]:
    logging.getLogger("httpx").setLevel(logging.WARNING)
    settings = get_settings()
    eval_engine = create_async_engine(settings.async_database_url, pool_pre_ping=True)
    eval_session_factory = async_sessionmaker(eval_engine, expire_on_commit=False)
    rate_limiter = InMemoryRateLimiter(requests_per_second=3.0, check_every_n_seconds=0.1, max_bucket_size=5)

    proc, base_url = _start_local_server()
    results: list[HinglishResult] = []
    try:
        for case in HINGLISH_CASES:
            print(f"[START] {case['id']} - {case['name']}", flush=True)
            if case["expect"].get("multiturn_chat_sse"):
                res = await _run_multiturn_sse_case(case, base_url, eval_session_factory)
            else:
                res = await _run_standard_hinglish_case(
                    case, base_url, rate_limiter, eval_session_factory
                )
            results.append(res)
            status = "PASS" if res.passed else "FAIL"
            print(
                f"[{status}] {res.case_id} | tools={res.tool_calls} | {res.latency_sec:.1f}s | {res.reason}",
                flush=True,
            )
    finally:
        await eval_engine.dispose()
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()

    passed_count = sum(1 for r in results if r.passed)
    summary = {
        "total": len(results),
        "passed": passed_count,
        "pass_rate_pct": round(100.0 * passed_count / len(results), 1),
        "constraint_violations": sum(r.constraint_violations for r in results),
        "results": [asdict(r) for r in results],
    }
    REPORT_PATH.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in summary.items() if k != "results"}, indent=2))
    return summary


if __name__ == "__main__":
    summary = asyncio.run(run_hinglish_eval())
    if summary["passed"] != summary["total"] or summary["constraint_violations"] > 0:
        raise SystemExit(1)
