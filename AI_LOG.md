# AI Engineering Log — Twiggy Genie

Tracking how AI coding tools were used, verified, and corrected at each build step.

| Date | Task | What AI Wrote | How I Checked It | What I Fixed |
| :--- | :--- | :--- | :--- | :--- |
| 2026-12-22 | Repo bootstrap & pinned stack setup | `.gitignore`, `.env.example`, `requirements.txt`, `AI_LOG.md`, `EVAL_LOG.md`, `README.md` | Verified dataset quirks (`46` base dish names across `230` variants, `8` prompt-injected descriptions, `350` biryani dishes only in Chennai/Hyderabad/Mumbai, `spice_level` `0–5`) and verified Python `3.12` imports (`mcp==1.30.0`, `langchain==1.7.1`, `langchain-core==1.9.6`, `langgraph==1.3.5`, `langchain-mcp-adapters==0.3.2`, `langchain-google-genai==4.6.1`, `fastapi==0.168.4`, `sqlalchemy==2.1.10`) | Isolated Python `3.12` `.venv` with `mcp==1.30.0` (`<2.0`) so `langchain-mcp-adapters==0.3.2` resolves cleanly; noted `psycopg-binary` DLL is blocked by local Windows Application Control (fine in Linux/Docker Render container) |
