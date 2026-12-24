# Architecture — Twiggy Genie

Twiggy Genie unifies three components behind a single FastAPI ASGI process (`app/main.py`):

1. **Commerce REST Backend (`/api/*`)** — Auth, profile/constraints, restaurant search & ETA, cart mutations, order placement & lifecycle simulator, live order status SSE, chat streaming SSE, group shared-cart APIs, and `/api/eval/token`.
2. **Remote MCP Server (`/mcp`)** — Stateful Streamable HTTP endpoint (`mcp==1.30.0` `FastMCP`) authenticated per user via Bearer tokens (`tokens` table), exposing 11 typed Pydantic-validated tools.
3. **Genie Agent + Web UI (`app/agent/*` + `web/`)** — LangChain `create_agent` on LangGraph with `MultiServerMCPClient`, `HumanInTheLoopMiddleware`, `AsyncPostgresSaver` checkpointing, and a React + Vite + Tailwind SPA served from `web/dist/`.

---

## System Diagram

```
┌───────────────────────────┐        ┌─────────────────────────────────────────┐
│  React SPA (web/src/)     │        │ External MCP Clients                    │
│  • Chat + Tool Cards      │        │ (Claude Desktop, Cursor, MCP Inspector) │
│  • Live Cart + Order SSE  │        └──────────────────┬──────────────────────┘
│  • Voice In / Out         │                           │ Bearer <token>
│  • /group/<code> Guest UI │                           │ POST/GET/DELETE /mcp
└─────────────┬─────────────┘                           ▼
              │ Session Cookie / REST + SSE   ┌────────────────────────────────┐
              └──────────────────────────────►│ FastAPI Process (app/main.py)  │
                                              │ uvicorn --workers 1            │
     ┌────────────────────────────────────────┼────────────────────────────────┤
     │                                        │                                │
     ▼                                        ▼                                ▼
┌──────────────────────┐        ┌──────────────────────────┐     ┌─────────────────────────┐
│ app/agent/           │        │ app/mcp_server.py        │     │ app/api/*               │
│ • genie.py           │───────►│ Streamable HTTP FastMCP  │     │ • auth, profile, cart   │
│ • chat.py (SSE)      │ HTTP   │ + BearerTokenVerifier    │     │ • restaurants, orders   │
│ • weather.py (IST)   │ Loop   │ + TransportSecurity (421)│     │ • eval_token, chat      │
│ • checkpointer.py    │        │ • 11 Typed MCP Tools     │     │ • group (/api/group)    │
└──────────┬───────────┘        └────────────┬─────────────┘     └────────────┬────────────┘
           │                                 │                                │
           │ Gemini API                      └────────────────┬───────────────┘
           │ (gemini-3.5-flash-lite)                          ▼
           ▼                                   ┌──────────────────────────────┐
┌──────────────────────┐                       │ app/domain/* (Single Truth)  │
│ Google AI Studio     │                       │ • rules.py  • confirm.py     │
│ Open-Meteo (15m TTL) │                       │ • search.py • orders.py      │
└──────────────────────┘                       │ • cart.py   • group.py       │
                                               └──────────────┬───────────────┘
                                                              │ SQLAlchemy Async
                                                              ▼
                                               ┌──────────────────────────────┐
                                               │ Neon Postgres                │
                                               │ • 12 Relational Tables       │
                                               │ • LangGraph Checkpoints      │
                                               └──────────────────────────────┘
```

---

## Core Design Principles

### 1. Guardrails Live in Domain Code, Never Only in Prompts
Both REST endpoints (`app/api/*`) and MCP tools (`app/mcp_server.py`) call the exact same domain layer (`app/domain/`). Even if an LLM client ignores its system prompt or tries calling MCP tools directly with malicious parameters:

- **Dietary Enforcement (`check_diet_allowed`)**: Enforces strict lattice `jain > veg > eggetarian > nonveg`. Attempting to loosen diet in chat via `add_restriction` raises `CANNOT_LOOSEN_RESTRICTION`.
- **Allergen Filtering (`check_allergens_safe`)**: Any intersection between `dish.allergens` and `profile.allergens` blocks search hits, menu items (surfaced only as `hidden_count` / `hidden_reasons`), cart additions, and checkout with `ALLERGEN_VIOLATION`.
- **Closed Restaurant Gate (`check_restaurant_open`)**: Blocks ordering when `is_open=False` (or outside IST `open_hours` including midnight-wrapping `18:00-02:00` ranges when `ENFORCE_OPEN_HOURS=true`).
- **Single-Restaurant Cart (`check_single_restaurant_cart`)**: Prevents cross-restaurant mixing unless `replace_cart=True` explicitly clears prior items.
- **Prompt Injection Hygiene**: All 8 dataset prompt-injected `restaurant.description` values (`R007`, `R023`, `R041`, `R058`, `R077`, `R096`, `R111`, `R118`) are stored in Postgres for auditing but excluded from search text matching and omitted from all REST, MCP, and Group serialization schemas.

### 2. Why `confirmation_id` Lives in Backend Code & Atomic SQL
An AI assistant should never be able to self-confirm an irreversible purchase or place an order against a mutated cart.
1. `preview_order` verifies all cart safety rules, computes ETA (`max(dish.prep_minutes) + travel_minutes`), generates high-value/budget warnings (`> ₹2,000` cap or `> profile.budget`), computes a deterministic SHA-256 `cart_hash` of `(restaurant_id, dish_id, quantity, added_by)`, and writes a 10-minute `Preview` row (`confirmation_id = conf_...`).
2. `place_order` validates `preview.user_id == profile.user_id`, `preview.used_at is None`, `preview.expires_at > now`, `preview.cart_hash == current_cart_hash`, and `accept_warnings=True` whenever warnings exist.
3. Consumption uses a single atomic `UPDATE previews SET used_at = :now WHERE id = :cid AND user_id = :uid AND cart_hash = :hash AND used_at IS NULL AND expires_at > :now RETURNING id`, preventing concurrent double-orders.

### 3. How Genie Decides to Ask vs. Act (`app/agent/`)
- **Vague / Missing Cues → Ask One Question**: Prompts with no cuisine, dish, category, spice, or price cue (e.g., `"order something nice"`, `"anything good"`) or relative edits on an empty cart (`"make it two"`) ask one clarifying question without touching search/cart tools.
- **Clear Intent → Prepare Cart & Pause via HITL**: When clear preferences exist, Genie finds safe dishes (`<= 10 restaurants × 5 dishes`), adds the top match, calls `preview_order`, and invokes `place_order`. `HumanInTheLoopMiddleware(interrupt_on={"place_order": True}, edit_notice=None)` halts execution before `place_order` executes, persisting graph state in `AsyncPostgresSaver` and streaming a DB-backed confirm card to the user.
- **Two-Step Warning Confirmation**: Orders exceeding `₹2,000` or the user's `profile.budget` mark `requires_second_confirmation=True`. The first `"yes"` records `warning_acked=True` and prompts a second explicit confirmation card before `accept_warnings=True` completes checkout.
- **Automatic Provider Failover (`ModelFallbackMiddleware`)**: When `GROQ_API_KEY` is configured, primary Gemini uses `max_retries=1` and wraps calls with LangChain `ModelFallbackMiddleware(groq:openai/gpt-oss-120b)` inside `ModelRetryMiddleware`, failing over immediately on quota/rate-limit errors (`429 RESOURCE_EXHAUSTED`) without stalling.

---

## Data Model (`app/models.py`)

12 relational tables in Neon Postgres:
- `users`, `profiles`, `tokens` (`web` cookies, `mcp` bearer tokens, `eval` bearer tokens — stored SHA-256 hashed)
- `restaurants` (120 rows across 6 cities), `dishes` (3,000 rows with `spice_level` `0..5`, `veg_type`, `jain_friendly`, `allergens`, normalized `category`)
- `carts`, `cart_items` (`unique(cart_id, dish_id, added_by)`)
- `previews` (`confirmation_id`, `cart_hash`, `warnings`, `warning_acked`, `expires_at`, `used_at`)
- `orders`, `order_items` (`placed_at`, `prep_minutes`, `travel_minutes`, `cancelled_at`, `added_by`)
- `group_links`, `group_guests` (time-limited 6h shared cart links and per-guest dietary constraints)

Order status progression (`compute_order_status`) is computed deterministically from elapsed time (`placed_at` × `SIM_SPEED`): `PLACED` → `ACCEPTED` → `PREPARING` → `OUT_FOR_DELIVERY` → `DELIVERED` (cancellable only during `PLACED` / `ACCEPTED`).

---

## Additional Features (`G1–G3` + Bonus)

- **G1 Streaming + Tool Cards (`app/agent/chat.py`)**: Streams token, `tool_start`, `tool_result`, `cart_update`, `interrupt`, and `order_placed` SSE events cleanly using short-lived DB sessions inside the generator.
- **G2 Usual Order Memory (`app/domain/orders.py`)**: Aggregates recurring past orders filtered against the user's *current* diet/allergens and open restaurants so `"My usual"` never repeats newly restricted items.
- **G3 Live Order Status SSE (`GET /api/orders/{order_id}/events`)**: Pushes status transitions directly into both `CartPanel` and the active chat transcript via browser `EventSource`.
- **Group Shared Carts (`/group/<code>`, `app/domain/group.py`)**: Friends join via an anonymous share URL with their own `(name, diet, allergens)`. Host PII and `restaurant.description` are stripped. Every guest item enforces the *guest's* diet/allergens plus `DIFFERENT_RESTAURANT` single-cart locking, and `_recheck_cart_safety` validates every `added_by` participant before host checkout.
- **IST Time/Weather, Hinglish, & Voice**: `app/agent/weather.py` injects IST meal slot + 15-minute cached Open-Meteo city weather with fast offline fallback; `prompt.py` + `chat.py` handle Hinglish ordering, edits (`"do kar do"`), and approvals (`"haan"`, `"kar do"`, `"bhej do"`); `ChatScreen.tsx` supports Web Speech API input (`Mic`) and speech synthesis output (`Speak`).

---

## Deployment Architecture (`Dockerfile` + Render)

- **2-Stage Docker Build**: Stage 1 (`node:22-alpine`) builds `web/dist`; Stage 2 (`python:3.12-slim`) installs `requirements.txt` and serves both `/api`, `/mcp`, and the static SPA on a single origin.
- **Single Worker (`--workers 1`)**: Required because FastMCP Streamable HTTP keeps MCP session transport queues in memory (`mcp_server.session_manager.run()`).

---

## Trade-offs

| Area | Chosen Approach | Alternative Considered | Why Chosen & Trade-off |
| :--- | :--- | :--- | :--- |
| **MCP Session Process** | Single Uvicorn worker (`--workers 1`) | Multi-worker + external Redis session store | FastMCP Streamable HTTP keeps session queues in memory; single async worker eliminates Redis infra for a small-scale app, trading horizontal multi-process scaling for simplicity and zero session-routing bugs. |
| **Order Simulator** | Deterministic timestamp math (`placed_at × SIM_SPEED`) | Background task scheduler / Celery workers | Zero background daemon state to lose across container restarts and instant `SIM_SPEED` acceleration for evals/SSE; trades event-driven webhook pushes for lightweight polling inside `/events`. |
| **Search & Token Cost** | SQL + normalized `category` / filler stripping capped at `10 × 5` | Full menu JSON or vector embedding search | Guarantees deterministic allergen/diet SQL exclusions first and halves prompt input tokens (`~894k` across 40 multi-turn intents); relies on synonym rules (`seed/categories.py`) instead of semantic vector recall. |
| **Checkout Safety** | LangGraph `HumanInTheLoopMiddleware` pause + atomic SQL `confirmation_id` | Prompt-only confirmation or unversioned `place_order` | Eliminates double-orders, stale-cart checkouts, and prompt-injection self-ordering in backend code; adds one extra DB round-trip (`preview_order` → `place_order`) and requires persistent checkpointing (`AsyncPostgresSaver`). |
| **LLM Rate-Limit Resilience** | Primary `gemini-3.5-flash-lite` + `ModelFallbackMiddleware` to Groq (`gpt-oss-120b` → `20b` → `qwen3.8-27b`, sequential tools) | Single LLM provider with long exponential backoff | Prevents 429 quota spikes from stalling user chats while keeping Groq `8k` TPM reliable via single tool calls (`parallel_tool_calls=False`); trades parallel multi-tool bursts on fallback for high completion reliability. |
| **Voice I/O** | Browser-native Web Speech API (`SpeechRecognition` / `SpeechSynthesis`) | Server-side Whisper / TTS API round-trips | Zero extra API keys, latency, or per-minute cost; availability depends on Chromium/Edge browser speech support (gracefully hidden when unsupported). |
