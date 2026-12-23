# Evaluation Log — Twiggy Genie

Tracking every end-to-end eval run across `twiggy_genie_v1/intents.json`, failure root causes, and before/after metrics.

| Run # | Date | Scope & Failure Case | Root Cause | Code / Prompt Change | Before → After Metrics |
| :--- | :--- | :--- | :--- | :--- | :--- |
| 1 | 2026-12-23 | 6-intent smoke (`1,3,4,5,6,20`): **Intent 4 (`"something nice"` in Delhi)** auto-picked Paneer Butter Masala (Combo) and initiated order instead of asking a clarifying question | `prompt.py` phrasing `"Ask ONE brief clarifying question ONLY when..."` + `"Otherwise pick the best option"` led `gemini-3.5-flash-lite` to guess a popular dish on vague prompts; `search_restaurants` also returned up to `15×8` dishes (~23k input tokens/intent) | Tightened `prompt.py` Ask-vs-Act rule to forbid tool calls/ordering on vague cues (`"something nice"`) or relative edits on empty cart (`"make it two"`), and capped `search_restaurants` payload to `10×5` items | `5/6 (83.3%)`, `0` violations, `2.83` tools, p50 `65.5s` |
| 2 | 2026-12-23 | Re-test (`1,4`) after prompt & search cap fix | Verified Intent 4 asks a clarifying question (`0 tools`) while Intent 1 still places a safe order | — | `2/2 (100%)`, `0` violations, `2.5` tools, ~11k in tokens/intent |
