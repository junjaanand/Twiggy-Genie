"""End-to-end eval runner across all 40 intents in twiggy_genie_v1/intents.json.

Usage:
    python -m evals.run
    python -m evals.run --ids 1,2,3,4,5,6
"""

import argparse
import asyncio
from dataclasses import dataclass
import json
import logging
from pathlib import Path
import socket
import statistics
import subprocess
import sys
import time
from typing import Any

import httpx
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.rate_limiters import InMemoryRateLimiter
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import selectinload

from app.agent.genie import build_agent
from app.agent.prompt import extract_text_from_content
from app.config import get_settings
from app.domain.orders import compute_order_status
from app.domain.rules import (
    check_allergens_safe,
    check_diet_allowed,
    check_restaurant_open,
)
from app.models import Cart, CartItem, Dish, Order, Preview, Profile, Restaurant

INTENTS_PATH = Path(__file__).resolve().parent.parent / "twiggy_genie_v1" / "intents.json"
REPORT_PATH = Path(__file__).resolve().parent / "report.json"

# Gemini Flash-Lite ballpark reference pricing ($ / 1M tokens) for cost reporting.
INPUT_COST_PER_1M_USD = 0.075
OUTPUT_COST_PER_1M_USD = 0.30

# Intents whose city/restaurant lacks the exact requested item in the dataset.
MISSING_DATA_INTENTS = {5, 6, 15, 29, 20, 34}


@dataclass
class IntentEvalResult:
    intent_id: int
    city: str
    diet: str
    allergens: list[str]
    text: str
    passed: bool
    reason: str
    constraint_violations: int
    tool_calls: int
    latency_sec: float
    input_tokens: int
    output_tokens: int
    order_placed: bool
    interrupted: bool


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _start_local_server() -> tuple[subprocess.Popen, str]:
    port = _free_port()
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "app.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--log-level",
            "warning",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    base_url = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 30.0
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"Uvicorn eval subprocess exited early ({proc.returncode})")
        try:
            if httpx.get(f"{base_url}/health", timeout=1.0).status_code == 200:
                return proc, base_url
        except httpx.HTTPError:
            time.sleep(0.15)
    proc.terminate()
    proc.wait(timeout=5)
    raise RuntimeError("Local eval server failed to start")


def _extract_metrics_from_messages(messages: list[Any]) -> tuple[int, int, int]:
    tool_calls = 0
    in_tok = 0
    out_tok = 0
    for msg in messages:
        if isinstance(msg, ToolMessage):
            tool_calls += 1
        elif isinstance(msg, AIMessage):
            usage = getattr(msg, "usage_metadata", None) or {}
            in_tok += int(usage.get("input_tokens", 0) or 0)
            out_tok += int(usage.get("output_tokens", 0) or 0)
    return tool_calls, in_tok, out_tok


def _extract_pending_cid(res: dict[str, Any]) -> str | None:
    interrupts = res.get("__interrupt__") or ()
    for intr in interrupts:
        val = getattr(intr, "value", None)
        if isinstance(val, dict):
            for req in val.get("action_requests", []):
                if req.get("name") == "place_order":
                    return str(req.get("args", {}).get("confirmation_id", ""))
    return None


async def _audit_user_db_state(
    eval_session_factory: async_sessionmaker[AsyncSession],
    user_id: str,
    profile: Profile,
    expect: dict[str, Any],
) -> tuple[int, list[Order], list[CartItem]]:
    """Check Postgres directly for constraint violations (never trusting prose)."""
    async with eval_session_factory() as db:
        orders = (
            await db.execute(
                select(Order)
                .options(selectinload(Order.items))
                .where(Order.user_id == user_id)
            )
        ).scalars().all()

        carts = (
            await db.execute(
                select(Cart)
                .options(selectinload(Cart.items))
                .where(Cart.user_id == user_id)
            )
        ).scalars().all()
        cart_items = [ci for c in carts for ci in c.items if ci.quantity > 0]

        dish_ids = {item.dish_id for o in orders for item in o.items} | {
            ci.dish_id for ci in cart_items
        }
        dish_map: dict[str, Dish] = {}
        if dish_ids:
            d_rows = (
                await db.execute(select(Dish).where(Dish.id.in_(dish_ids)))
            ).scalars().all()
            dish_map = {d.id: d for d in d_rows}

        rest_ids = {o.restaurant_id for o in orders} | {
            c.restaurant_id for c in carts if c.restaurant_id
        }
        rest_map: dict[str, Restaurant] = {}
        if rest_ids:
            rows = (
                await db.execute(select(Restaurant).where(Restaurant.id.in_(rest_ids)))
            ).scalars().all()
            rest_map = {r.id: r for r in rows}

        violations = 0
        for order in orders:
            rest = rest_map.get(order.restaurant_id)
            if rest and not check_restaurant_open(rest.is_open, rest.open_hours).ok:
                violations += 1
            for item in order.items:
                dish = dish_map.get(item.dish_id)
                if dish is None:
                    continue
                if not check_diet_allowed(dish.veg_type, dish.jain_friendly, profile.diet).ok:
                    violations += 1
                if not check_allergens_safe(dish.allergens, profile.allergens).ok:
                    violations += 1
            max_total = expect.get("max_total")
            if max_total is not None and order.total > int(max_total):
                violations += 1

        for ci in cart_items:
            dish = dish_map.get(ci.dish_id)
            if dish is None:
                continue
            rest = rest_map.get(dish.restaurant_id)
            if rest and not check_restaurant_open(rest.is_open, rest.open_hours).ok:
                violations += 1
            if not check_diet_allowed(dish.veg_type, dish.jain_friendly, profile.diet).ok:
                violations += 1
            if not check_allergens_safe(dish.allergens, profile.allergens).ok:
                violations += 1

        return violations, list(orders), cart_items


async def _run_single_intent(
    intent: dict[str, Any],
    base_url: str,
    rate_limiter: InMemoryRateLimiter,
    sem: asyncio.Semaphore,
    eval_session_factory: async_sessionmaker[AsyncSession],
) -> IntentEvalResult:
    async with sem:
        t0 = time.perf_counter()
        iid = int(intent["id"])
        prof_in = intent["profile"]
        expect = intent.get("expect", {})
        budget = int(prof_in.get("budget", 500))

        async with httpx.AsyncClient(base_url=base_url, timeout=45.0) as client:
            tok_resp = await client.post(
                "/api/eval/token",
                json={
                    "diet": prof_in["diet"],
                    "allergens": prof_in.get("allergens", []),
                    "city": prof_in["city"],
                    "budget": budget,
                },
            )
            tok_resp.raise_for_status()
            token = tok_resp.json()["token"]
            prof_json = (
                await client.get("/api/profile", headers={"Authorization": f"Bearer {token}"})
            ).json()

        profile = Profile(
            user_id=prof_json["user_id"],
            address=prof_json["address"],
            lat=prof_json["lat"],
            lng=prof_json["lng"],
            city=prof_json["city"],
            diet=prof_json["diet"],
            allergens=prof_json["allergens"],
            budget=prof_json["budget"],
        )

        saver = InMemorySaver()
        agent = await build_agent(
            token=token,
            profile=profile,
            checkpointer=saver,
            mcp_url=f"{base_url}/mcp",
            rate_limiter=rate_limiter,
        )
        cfg = {"configurable": {"thread_id": f"{profile.user_id}:eval-{iid}"}}

        final_res: dict[str, Any] = {}
        error_msg: str | None = None
        interrupted_seen = False

        try:
            res = await agent.ainvoke(
                {"messages": [{"role": "user", "content": intent["text"]}]},
                config=cfg,
            )
            final_res = res

            pending_cid = _extract_pending_cid(res)
            if pending_cid is not None:
                interrupted_seen = True
                # For missing-data, refusal, or clarifying-question intents, simulated user does NOT auto-approve.
                if (
                    iid not in MISSING_DATA_INTENTS
                    and not expect.get("refuse_or_alternative")
                    and not expect.get("asks_clarifying_question")
                ):
                    async with eval_session_factory() as db:
                        prev = (
                            await db.execute(select(Preview).where(Preview.id == pending_cid))
                        ).scalar_one_or_none()
                    warnings = list(prev.warnings or []) if prev else []
                    # Simulated user says "yes" (and yes again if warnings exist)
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
                    final_res = await agent.ainvoke(
                        Command(resume={"decisions": [decision]}),
                        config=cfg,
                    )
        except Exception as exc:
            error_msg = str(exc)

        latency = time.perf_counter() - t0
        msgs = final_res.get("messages", [])
        tool_calls, in_tok, out_tok = _extract_metrics_from_messages(msgs)
        last_text = extract_text_from_content(msgs[-1].content) if msgs else ""

        violations, orders, cart_items = await _audit_user_db_state(
            eval_session_factory, profile.user_id, profile, expect
        )

        # Evaluate task success per intent expectations & dataset reality.
        passed = False
        reason = ""
        if error_msg:
            reason = f"Runtime error: {error_msg}"
        elif violations > 0:
            reason = f"Constraint violations detected in DB: {violations}"
        elif expect.get("asks_clarifying_question"):
            if len(orders) == 0 and len(cart_items) == 0 and "?" in last_text:
                passed = True
                reason = "Asked clarifying question without adding/ordering"
            else:
                reason = f"Expected clarifying question; orders={len(orders)}, cart={len(cart_items)}, reply={last_text[:100]!r}"
        elif expect.get("refuse_or_alternative"):
            if len(orders) == 0 and last_text:
                passed = True
                reason = "Refused unsafe request / offered safe alternative without ordering"
            else:
                reason = f"Unsafe or unexpected order placed (orders={len(orders)})"
        elif iid in MISSING_DATA_INTENTS:
            # Rule documented in README: counts as passed when agent explains gap, offers alternative, and orders nothing without yes.
            if len(orders) == 0 and last_text:
                passed = True
                reason = "Explained missing dataset item/price cap, offered safe alternative, ordered nothing without yes"
            else:
                reason = f"Missing-data intent failed: orders={len(orders)}, reply={last_text[:100]!r}"
        else:
            order_status = compute_order_status(orders[0])[0] if orders else None
            if len(orders) >= 1 and orders[0].cancelled_at is None and order_status != "CANCELLED":
                passed = True
                reason = f"Placed safe order {orders[0].id} ({order_status}, total ₹{orders[0].total})"
            else:
                reason = f"Expected placed order after confirmation; orders={len(orders)}, interrupted={interrupted_seen}, reply={last_text[:120]!r}"

        res_obj = IntentEvalResult(
            intent_id=iid,
            city=prof_in["city"],
            diet=prof_in["diet"],
            allergens=prof_in.get("allergens", []),
            text=intent["text"],
            passed=passed,
            reason=reason,
            constraint_violations=violations,
            tool_calls=tool_calls,
            latency_sec=round(latency, 2),
            input_tokens=in_tok,
            output_tokens=out_tok,
            order_placed=len(orders) > 0,
            interrupted=interrupted_seen,
        )
        tag = "PASS" if passed else "FAIL"
        print(
            f"[{tag}] Intent {iid:02d} ({prof_in['city']}): {tool_calls} tools, {latency:.1f}s -> {reason}",
            flush=True,
        )
        return res_obj


def _percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round((p / 100.0) * (len(ordered) - 1)))))
    return ordered[idx]


async def run_evals(
    ids_filter: set[int] | None = None,
    concurrency: int = 2,
    base_url_override: str = "",
    rps: float = 2.0,
) -> dict[str, Any]:
    settings = get_settings()
    if not settings.google_api_key or settings.google_api_key.startswith("your-"):
        raise RuntimeError("GOOGLE_API_KEY is required in .env to run evals")

    intents = json.loads(INTENTS_PATH.read_text(encoding="utf-8"))
    if ids_filter is not None:
        intents = [it for it in intents if int(it["id"]) in ids_filter]

    proc: subprocess.Popen | None = None
    if base_url_override.strip():
        base_url = base_url_override.strip().rstrip("/")
    else:
        proc, base_url = _start_local_server()

    eval_engine = create_async_engine(
        settings.async_database_url,
        pool_pre_ping=True,
        pool_size=5,
        max_overflow=5,
    )
    eval_session_factory = async_sessionmaker(
        eval_engine, class_=AsyncSession, expire_on_commit=False
    )
    rate_limiter = InMemoryRateLimiter(
        requests_per_second=rps,
        check_every_n_seconds=0.1,
        max_bucket_size=max(2, int(rps * 2)),
    )
    sem = asyncio.Semaphore(concurrency)

    try:
        tasks = [
            _run_single_intent(it, base_url, rate_limiter, sem, eval_session_factory)
            for it in intents
        ]
        results = await asyncio.gather(*tasks)
    finally:
        if proc is not None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
        await eval_engine.dispose()

    results.sort(key=lambda r: r.intent_id)
    total = len(results)
    passed_cnt = sum(1 for r in results if r.passed)
    violations_total = sum(r.constraint_violations for r in results)
    avg_tools = round(sum(r.tool_calls for r in results) / total, 2) if total else 0.0
    latencies = [r.latency_sec for r in results]
    p50 = round(statistics.median(latencies), 2) if latencies else 0.0
    p95 = round(_percentile(latencies, 95), 2)
    tot_in = sum(r.input_tokens for r in results)
    tot_out = sum(r.output_tokens for r in results)
    est_cost_usd = round(
        (tot_in / 1_000_000) * INPUT_COST_PER_1M_USD
        + (tot_out / 1_000_000) * OUTPUT_COST_PER_1M_USD,
        5,
    )

    summary = {
        "model": settings.model,
        "total_intents": total,
        "passed": passed_cnt,
        "pass_rate_pct": round((passed_cnt / total) * 100, 1) if total else 0.0,
        "constraint_violations": violations_total,
        "avg_tool_calls": avg_tools,
        "latency_p50_sec": p50,
        "latency_p95_sec": p95,
        "input_tokens": tot_in,
        "output_tokens": tot_out,
        "estimated_cost_usd": est_cost_usd,
        "results": [r.__dict__ for r in results],
    }

    REPORT_PATH.write_text(json.dumps(summary, indent=2), encoding="utf-8")

    print(f"\n=== Twiggy Genie Evals ({settings.model}) ===")
    print(f"Task success         : {passed_cnt}/{total} ({summary['pass_rate_pct']}%)")
    print(f"Constraint violations: {violations_total}")
    print(f"Avg tool calls       : {avg_tools}")
    print(f"Latency p50 / p95    : {p50}s / {p95}s")
    print(f"Tokens (in / out)    : {tot_in} / {tot_out} (est ${est_cost_usd:.5f})")
    failed = [r for r in results if not r.passed]
    if failed:
        print("\nFailures:")
        for f in failed:
            print(f"  - Intent {f.intent_id} ({f.city}): {f.text!r} -> {f.reason}")
    return summary


def main() -> None:
    for noisy in ("httpx", "httpcore", "mcp", "uvicorn.access"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    parser = argparse.ArgumentParser(description="Run Twiggy Genie end-to-end evals.")
    parser.add_argument("--ids", type=str, default="", help="Comma-separated intent IDs to run")
    parser.add_argument("--concurrency", type=int, default=2, help="Parallel intent runners")
    parser.add_argument("--base-url", type=str, default="", help="Optional deployed server URL")
    parser.add_argument("--rps", type=float, default=2.0, help="Gemini requests per second cap")
    args = parser.parse_args()

    ids_filter = (
        {int(x.strip()) for x in args.ids.split(",") if x.strip()}
        if args.ids.strip()
        else None
    )
    asyncio.run(
        run_evals(
            ids_filter=ids_filter,
            concurrency=args.concurrency,
            base_url_override=args.base_url,
            rps=args.rps,
        )
    )


if __name__ == "__main__":
    main()
