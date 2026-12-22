# Twiggy Genie

Order food safely from any AI assistant over MCP, or through Genie's own streaming web chat.

Built for **India AI Open · Round 2 (AI Engineer · Build)**.

## Architecture (Work in Progress)
- **Commerce Backend (`/api`)**: FastAPI + async SQLAlchemy (Neon Postgres) with backend-enforced diet, allergen, closed-restaurant, single-restaurant cart, budget/cap warning, and atomic confirmation-ID safety rules.
- **Remote MCP Server (`/mcp`)**: Streamable HTTP (`mcp==1.30.0`), bearer-token authenticated per user, exposing `search_restaurants`, `get_menu`, `add_to_cart`, `view_cart`, `preview_order`, `place_order`, `track_order`, `cancel_order`, `update_cart_item`, `add_restriction`, and `get_past_orders`.
- **Genie Web Agent**: LangChain `create_agent` on LangGraph (`HumanInTheLoopMiddleware` on `place_order`, `AsyncPostgresSaver`) + React/Vite/Tailwind UI served by FastAPI.

## Quick Local Setup
```powershell
uv venv --python 3.12 .venv
.\.venv\Scripts\Activate.ps1
uv pip install -r requirements.txt
Copy-Item .env.example .env
```

See [AI_LOG.md](./AI_LOG.md) and [EVAL_LOG.md](./EVAL_LOG.md) for engineering and evaluation tracking.
