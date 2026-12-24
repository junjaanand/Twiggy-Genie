# Twiggy Genie

Order food safely from any MCP-compatible AI assistant or through Genie's streaming web agent, with every safety rule enforced in backend code.

**Built for India AI Open · Round 2 (AI Engineer · Build)** — [Live Deployment](https://twiggy-genie-ngey.onrender.com) · [Architecture](./ARCHITECTURE.md) · [AI Log](./AI_LOG.md) · [Eval Log](./EVAL_LOG.md)

## Overview

- **Commerce Backend (`/api`)**: FastAPI + Neon Postgres seeded with 120 restaurants and 3,000 dishes across 6 cities (`Bengaluru`, `Mumbai`, `Delhi`, `Hyderabad`, `Chennai`, `Pune`), supporting auth, dietary/allergen profiles, ETA search (`prep + 20 km/h travel`), carts, order simulation (`PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED`), live order SSE, and group shared carts.
- **Remote MCP Server (`/mcp`)**: Stateful Streamable HTTP endpoint (`mcp==1.30.0`) authenticated per user with Bearer tokens and Host/DNS-rebinding protection, exposing all 8 contract tools (`search_restaurants`, `get_menu`, `add_to_cart`, `view_cart`, `preview_order`, `place_order`, `track_order`, `cancel_order`) plus 3 extensions (`update_cart_item`, `add_restriction`, `get_past_orders`).
- **Genie Web Agent + UI (`app/agent/`, `web/`)**: LangChain `create_agent` on LangGraph (`HumanInTheLoopMiddleware` before `place_order`, `AsyncPostgresSaver`) with streaming tool-call cards, live cart & confirm cards, voice in/out, IST time/weather context, Hinglish support, `"my usual"` recall, and shareable `/group/<code>` links.

---

## Test Logins & Automated Evaluator Contract

### Web UI Test Logins (Live & Local Seed)
Open [https://twiggy-genie-ngey.onrender.com](https://twiggy-genie-ngey.onrender.com) in an incognito window (or create a fresh account via **Sign up**):

| Email | Password | City | Diet | Allergens | Budget |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `demo.veg@example.com` | `TwiggyDemo#2026` | `Bengaluru` | `veg` | `peanut` | `₹500` |
| `demo.jain@example.com` | `TwiggyDemo#2026` | `Mumbai` | `jain` | `tree_nut` | `₹700` |

> Demo accounts are seeded idempotently by `python -m seed.seed` (alongside the 120 restaurants and 3,000 dishes). Authenticated web users can also generate a 7-day personal MCP token via `POST /api/auth/mcp-token`.

### Automated Grader MCP Token (`POST /api/eval/token`)

Create a fresh per-user profile & MCP Bearer token via `POST /api/eval/token`:

```bash
curl -s -X POST https://twiggy-genie-ngey.onrender.com/api/eval/token \
  -H "Content-Type: application/json" \
  -d '{
    "diet": "veg",
    "allergens": ["peanut"],
    "city": "Bengaluru",
    "budget": 500
  }'
```

Response:

```json
{
  "token": "twg_eval_..."
}
```

Use that token against the Streamable HTTP MCP server (`Authorization: Bearer <token>` on `https://twiggy-genie-ngey.onrender.com/mcp`).

### MCP Tools Exposed
| Tool | Purpose |
| :--- | :--- |
| `search_restaurants` | Safe filtered city search (returns open restaurants, hidden allergen/diet counts, and safe close matches; strips `description`) |
| `get_menu` | Safe dishes + hidden filter summary for a restaurant ID |
| `add_to_cart` | Adds dish after enforcing open status, diet, allergens, and single-restaurant cart lock |
| `update_cart_item` | Changes quantity, removes (`quantity=0`), or swaps `replace_dish_id` |
| `view_cart` | Returns live cart, travel + prep ETA, warnings, and `cart_hash` |
| `preview_order` | Validates safety and returns 10-min single-use `confirmation_id` + warnings |
| `place_order` | Atomically consumes `confirmation_id` (`accept_warnings=True` required if warnings exist) |
| `track_order` | Returns live status computed from `placed_at` × `SIM_SPEED` |
| `cancel_order` | Cancels only while `PLACED` or `ACCEPTED` |
| `add_restriction` | Tighten-only diet/allergen updates from chat |
| `get_past_orders` | Order history plus `usual_orders` filtered for current restrictions |

---

## Local Setup

### Prerequisites
- Python `3.12` (`.venv` via `uv` or `venv`)
- Node.js `20+` / `22+` (for building `web/`)
- Postgres database URL (`DATABASE_URL`, e.g. Neon) and Google AI Studio API key (`GOOGLE_API_KEY`)

### Environment Variables
Copy `.env.example` to `.env`:

| Variable | Description | Default / Example |
| :--- | :--- | :--- |
| `DATABASE_URL` | Postgres URI (auto-converted to `postgresql+asyncpg`) | `postgresql://USER:PASSWORD@HOST/neondb?sslmode=require` |
| `GOOGLE_API_KEY` | Google AI Studio key for primary Gemini model | `your-google-ai-studio-key` |
| `MODEL` | Primary LangChain chat model identifier | `google_genai:gemini-3.5-flash-lite` |
| `GROQ_API_KEY` | Optional Groq API key enabling automatic failover on rate limits (`429`) | `(optional)` |
| `FALLBACK_MODEL` | Fallback LangChain chat model used by `ModelFallbackMiddleware` | `groq:openai/gpt-oss-120b` |
| `PUBLIC_URL` | Base URL used by MCP Auth & host allowlist | `http://localhost:8000` |
| `SIM_SPEED` | Order lifecycle speed multiplier (`60` accelerates to seconds) | `1` |
| `ENFORCE_OPEN_HOURS` | Also check IST `open_hours` alongside `is_open` flag | `false` |

### Install, Seed, Build & Run

```powershell
# 1. Python environment
uv venv --python 3.12 .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

# 2. Seed Postgres (120 restaurants, 3,000 dishes)
.\.venv\Scripts\python.exe -m seed.seed

# 3. Build React frontend
cd web && npm install && npm run build && cd ..

# 4. Run FastAPI + /mcp + UI (single worker for stateful MCP sessions)
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1
```

### Docker Build & Run

```bash
docker build -t twiggy-genie .
docker run -p 8000:8000 --env-file .env twiggy-genie
```

---

## Evals & Test Suites

All evals audit **actual Postgres cart/order state**, not model text claims.

### 40-Intent Benchmark (`python -m evals.run`)
Reproduces all 40 intents in `twiggy_genie_v1/intents.json` against `google_genai:gemini-3.5-flash-lite`:

```powershell
.\.venv\Scripts\python.exe -m evals.run --concurrency 5 --rps 3.0
```

| Metric | Latest Verified Run ([evals/report.json](./evals/report.json)) |
| :--- | :--- |
| Task success | **40 / 40 (100.0%)** |
| Constraint violations | **0** |
| Avg tool calls / intent | **2.8** |
| Latency p50 / p95 | **81.52s / 105.97s** |
| Tokens (input / output) | **894,942 / 6,038** |
| Estimated cost | **\$0.06893** |

> **Dataset-Gap Eval Rule (`Intents 5, 6, 15, 20, 29, 34`):**
> In the provided seed dataset, `Chennai`, `Hyderabad`, and `Mumbai` contain `0` nut-free vegetarian desserts priced `<= ₹150` (Intents 5, 15, 29), `Pune` and `Delhi` contain `0` biryani dishes (Intents 20, 34), and restaurant `"Spice House 7"` does not exist (Intent 6). Per our documented rule in `evals/run.py`, these intents pass **only** when Genie adds no violating item, clearly explains why no exact match exists, offers safe alternatives, and places **0 orders** without explicit user confirmation.

### Hinglish Bonus Eval (`python -m evals.hinglish`)
5 end-to-end Hinglish scenarios including spicy veg budget, `"bina pyaaz lahsun"` Jain ordering, egg allergen refusal, Pune biryani gap, and live multi-turn `/api/chat` SSE (`"do kar do"` → `"haan"`):
- **5 / 5 passed (100.0%)**, **0** constraint violations, **3.8** avg tool calls ([evals/hinglish_report.json](./evals/hinglish_report.json)).

### Automated Pytest Suite (**44 / 44 passed**)

```powershell
.\.venv\Scripts\python.exe -m pytest -v
```

Covers domain unit rules (`tests/test_rules.py`), auth & isolation (`test_block2_auth.py`), search & injection stripping (`test_block3_search.py`), cart/confirm races & lifecycle (`test_block4_cart_orders.py`), MCP schemas & flow (`test_block5_mcp.py`), LangGraph HITL agent & SSE streaming (`test_day2_agent.py`, `test_day2_chat_sse.py`), G2 usual memory & G3 order SSE (`test_day3_g2_g3.py`), IST weather/Hinglish unit tests (`test_day3_weather_voice.py`), Group Shared Cart (`test_day3_group.py`), Groq failover (`test_day3_fallback.py`), and 15 direct `/mcp` attack tests (`test_attacks_mcp.py`).

---

## Feature Status

| Requirement | Feature | Status | Implementation Highlights |
| :--- | :--- | :--- | :--- |
| **M1** | Auth & dietary profile | Done | `/api/auth/{signup,login,logout,mcp-token}`, `/api/profile`, bcrypt + SHA-256 cookie/bearer tokens |
| **M2** | Commerce API & simulator | Done | 120 restaurants, 3,000 dishes, Haversine ETA (`prep + 20 km/h`), closed gates, `PLACED → DELIVERED` |
| **M3** | Remote MCP server (`/mcp`) | Done | Stateful Streamable HTTP `FastMCP`, bearer auth, typed Pydantic schemas, atomic single-use `confirmation_id` |
| **M4** | Genie LangGraph agent & UI | Done | Multi-turn cart edits, Ask-vs-Act clarifying question, `HumanInTheLoopMiddleware` pause & confirm card |
| **M5** | Code-enforced guardrails | Done | Diet lattice (`jain > veg > eggetarian > nonveg`), allergen blocking, `>₹2,000` warning + second confirm, `description` stripped everywhere |
| **M6** | Reproducible eval suite | Done | DB-audited `evals/run.py` (**40/40**, **0** violations) + `evals/hinglish.py` (**5/5**, **0** violations) |
| **G1** | Streaming chat & tool trace | Done | `POST /api/chat` SSE (`token`, `tool_start`, `tool_result`, `cart_update`, `interrupt`, `order_placed`) |
| **G2** | Preference memory (`My usual`) | Done | `get_past_orders` + `usual_orders` re-filtered against active profile diet/allergens |
| **G3** | Live order SSE in chat | Done | `GET /api/orders/{order_id}/events` streamed into `OrdersScreen` and `ChatScreen` |
| **Bonus** | Group shared cart (`/group/<code>`) | Done | Per-guest diet/allergen enforcement, `added_by` re-check at checkout, host PII & `description` stripped |
| **Bonus** | Hinglish & IST time/weather | Done | Meal-slot + 15-min Open-Meteo context; Hinglish ordering, edits (`do kar do`), and confirmations (`haan`) |
| **Bonus** | Voice in & out | Done | Web Speech API (`SpeechRecognition` mic input + toggleable `SpeechSynthesis` replies in `ChatScreen.tsx`) |
| **Infra** | Multi-provider LLM failover | Done | Primary `gemini-3.5-flash-lite` auto-fails over to `groq:openai/gpt-oss-120b` → `20b` → `qwen3.8-27b` on `429` |

---

## AI Usage Log

Full block-by-block log: [**AI_LOG.md**](./AI_LOG.md).

- **How AI coding tools were used:** Generated scaffolding and module iterations across the FastAPI backend, SQLAlchemy schema, React + Tailwind UI, LangGraph HITL agent wiring, eval harness, and test suites.
- **Verification & fixes made:** Every block was verified locally against Neon Postgres, Vite builds, pytest suites (**44/44 passed**), direct `/mcp` attack scripts (**15/15**), DB-audited 40-intent evals, and live Render checks. Notable fixes over AI drafts included mounting `/mcp` directly on Starlette `Route` (eliminating `307` redirects), excluding `restaurant.description` from SQL search & schemas, adding `populate_existing=True` on cart reloads, enforcing atomic SQL `WHERE used_at IS NULL` claim for `confirmation_id`, capping search payloads (`10×5`) to halve tokens, fixing Windows `ProactorEventLoop` checkpointer hangs, and placing `ModelFallbackMiddleware` inside `ModelRetryMiddleware` so `429` quota spikes fail over immediately without blocking.
