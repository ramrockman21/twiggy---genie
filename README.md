# 🧞 Twiggy Genie — order food from any AI assistant, over MCP

> A user says *"order something spicy under ₹300 that arrives in 30 minutes, no peanuts, I'm vegetarian"* — Twiggy's commerce backend, MCP server and Genie agent get it right, safely, every time.

Three pieces, one process, **zero API keys required to run**:

| Piece | What it is | Where |
|---|---|---|
| **Twiggy Commerce API** | Restaurants, menus, carts, orders + status simulator, seeded from the brief's dataset (120 restaurants, 3,000 dishes, ids preserved) | REST `/api/...` |
| **Twiggy MCP server** | Remote **Streamable HTTP** MCP server at **`/mcp`**, Bearer-token per user, typed schemas | `/mcp` |
| **Genie web agent** | Streaming chat with visible tool-call traces, live cart panel, live order tracking | Web UI at `/` |

**Stack:** Python · FastAPI · official MCP Python SDK (`mcp>=1.9,<2`) · SQLite (auto-seeded) · vanilla JS frontend (no build step) · optional LLM intent extraction via any OpenAI-compatible API (Groq/OpenRouter/OpenAI).

---

## 🚀 Quick start (step by step)

You need **Python 3.10+** only.

### Windows
```bat
cd twiggy-genie
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python -m uvicorn app.main:app --reload --port 8000
```
### macOS / Linux
```bash
cd twiggy-genie
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload --port 8000
```
### Or Docker
```bash
docker compose up --build        # http://localhost:8000
```

Then open **http://localhost:8000** — the web app starts in one-click *demo profile* mode, so you can chat immediately (no signup needed). Docs: http://localhost:8000/docs

> ⏱️ First start seeds SQLite from `data/restaurants.json` + `data/dishes.json` into `data/twiggy.db` (auto-created, ~2s). Delete that file to reseed.

### Try these in the chat
1. `order something spicy under 300 that arrives in 30 minutes, no peanuts, I am vegetarian` → preview → reply **yes**
2. `kuch spicy veg khana lao under 300` (Hinglish works)
3. `jain food, gluten free` · `a dessert under 150` · `I want prawn curry` (egg/shellfish allergy traps are refused with a safe alternative)
4. `chicken biryani for two` → `make it three` → `yes` (multi-turn edits)
5. `something nice` → Genie asks **one** clarifying question
6. `order 10 paneer biryanis for the office` → total > ₹2,000 → you must confirm **twice**
7. `track my order` · after ordering once, `your usual`

---

## 🔑 Getting a test token (for MCP clients & automated tests)

**Required contract** — creates a fresh user with that profile and returns a Bearer token usable on `/mcp`:

```bash
curl -X POST http://localhost:8000/api/eval/token -H "Content-Type: application/json" \
  -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'
# {"token":"…","user_id":42,"profile":{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}}
```

Use the token as `Authorization: Bearer <token>` on every MCP request. Tokens are per-user; carts/orders are isolated per user. Normal users sign up/log in in the web app (profile stored server-side).

## 🔌 Connect a real MCP client

**MCP endpoint:** `http://localhost:8000/mcp` (remote Streamable HTTP, stateless + JSON responses).

- **MCP Inspector:** `npx @modelcontextprotocol/inspector` → Transport *Streamable HTTP*, URL `http://localhost:8000/mcp`, add header `Authorization: Bearer <token>`.
- **Cursor / Continue / Claude (URL-capable clients):** add a remote server with that URL + the Bearer header.
- **Claude Desktop** (no native remote-HTTP support in some builds) — bridge it:
  ```json
  { "mcpServers": { "twiggy": {
      "command": "npx", "args": ["-y", "mcp-remote", "http://localhost:8000/mcp",
        "--header", "Authorization:${TWIGGY_TOKEN}"],
      "env": { "TWIGGY_TOKEN": "Bearer <paste token>" } } } }
  ```
- **Terminal proof (no UI needed):** with the server running:
  ```bash
  python scripts/test_mcp_client.py            # token → list tools → search → menu → cart → preview → place → track
  ```

### MCP tools
| Tool | Required args | Notes |
|---|---|---|
| `search_restaurants` | — | Filters: city, cuisine, min_rating, max_price_band, veg_only, open_only, search, max_eta_minutes |
| `get_menu` | `restaurant_id` | Dishes unsafe for the caller are flagged `safe_for_user:false` with the reason |
| `search_dishes` *(bonus)* | — | Dish-level search, always diet+allergen filtered for the caller |
| `add_to_cart` | `dish_id`, `quantity=1` | **Blocked in code** on allergen/diet mismatch, closed restaurant, or second restaurant in cart |
| `view_cart` | — | Subtotal, delivery fee (free ≥ ₹499), total, ETA |
| `preview_order` | — | Returns `confirmation_id` (5-min TTL) + full totals/ETA/warnings |
| `place_order` | `confirmation_id` | **Never succeeds** without a valid, unexpired, unused, cart-matching confirmation |
| `track_order` | `order_id` | `PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED` |
| `cancel_order` | `order_id` | Only while PLACED/ACCEPTED |

Catalogue reads work anonymously for discovery; **all cart/order tools require a valid Bearer token** and only ever touch the caller's own cart/orders.

---

## ✅ How the brief is covered

| Requirement | Implementation |
|---|---|
| **M1 Auth & profile** | Signup/login (PBKDF2 password hashing, opaque Bearer tokens stored hashed), profile: address, city, diet (`veg/jain/eggetarian/nonveg`), allergens, default budget. Every cart/order FK-bound to one user. |
| **M2 Commerce API** | Filtered search (cuisine, veg, price band, rating, city, text), menus, carts, orders. **ETA = prep_minutes + distance-based travel** (haversine, ~27 km/h). Simulator advances `PLACED→…→DELIVERED` deterministically from `placed_at` (configurable tick). Closed restaurants (`is_open:false`) can't take orders. |
| **M3 MCP server** | Official SDK, Streamable HTTP `/mcp`, typed input schemas, per-user Bearer auth, works in Inspector & real clients (`scripts/test_mcp_client.py` + live test). Confirmation flow enforced in the service layer. |
| **M4 Genie agent** | Same service functions as MCP/REST. Multi-turn edits (`make it two`, `swap … less spicy`, remove, clear), exactly-one clarifying question when vague, always preview + wait for `yes`. |
| **M5 Guardrails in code** | Allergen & diet checks on *every* add path (REST/MCP/agent share `services.py`); >₹2,000 requires double confirmation; restaurant descriptions are sanitised (injection sentences stripped + counted) before exposure — see `app/guardrails.py`. |
| **M6 Evals** | `python scripts/run_evals.py` runs **all 40 intents** end-to-end against a fresh seeded DB and writes `evals/results.json` + `evals/results.md`. Results below. |
| **G1 Streaming + traces** | `/api/chat/stream` (SSE) streams tool-call events as they happen, then token-streams the reply; UI renders an expandable trace per message. |
| **G2 Preference memory** | Most-ordered safe dish per user surfaced as “Your usual…” in chat + sidebar one-click reorder. |
| **G3 Live tracking in chat** | Order status pushed via SSE (`/api/orders/{id}/events`) into the tracking panel/timeline. |
| **Bonus** | 🎙️ Voice in (Web Speech API) + 🔊 spoken replies · Hinglish (`kuch spicy lao`, `haan`) · time-of-day suggestions · explore-restaurants UI · Docker deployment |

### 📊 Eval results (M6)
<!-- EVAL_RESULTS_START -->
**38/40 intents passed (95.0%)** · constraint violations: 0 intents · avg tool calls: 2.65 · avg latency: 22.7 ms · est. cost: $0.0000 (agent mode: `rules`). Full table: `evals/results.md` (regenerate anytime with `python scripts/run_evals.py`).
<!-- EVAL_RESULTS_END -->

The 2 non-passes in the current dataset are *safe no-results*: e.g. there is **no** sweet dish ≤ ₹150, veg and tree-nut-free, listed by any open Mumbai/Hyderabad restaurant in the seed data — Genie says so honestly instead of breaking the budget/allergy. Zero constraint violations either way.

## 🧪 Tests
```bash
pytest -q        # 24 tests: auth contract, guardrails, confirmation flow,
                 # agent multi-turn/traps, injection stripping, LIVE MCP round-trip
```

## ⚙️ Configuration (environment variables)
| Var | Default | Meaning |
|---|---|---|
| `TWIGGY_DB_PATH` | `data/twiggy.db` | SQLite file (`:memory:` works for tests) |
| `SIM_TICK_SECONDS` | `8` | Seconds per order-lifecycle stage (set `2` for fast demos) |
| `CONFIRM_TTL_SECONDS` | `300` | `preview_order` confirmation lifetime |
| `LLM_API_KEY` / `GROQ_API_KEY` / `OPENAI_API_KEY` / `OPENROUTER_API_KEY` | — | Enables optional LLM intent extraction |
| `LLM_BASE_URL`, `LLM_MODEL` | Groq / `llama-3.3-70b-versatile` | Any OpenAI-compatible endpoint |
| `MCP_PORT` | `8001` | Only for standalone mode: `python -m app.mcp_server` |

**The agent needs no key:** the built-in engine parses intent deterministically (dish/cuisine/budget/spice/ETA/Hinglish/multi-turn) and the guardrails run in code regardless. If a key is set, an LLM only *extracts* extra intent fields — it can never weaken a safety check, and it only ever sees sanitised restaurant text.

## 🗂️ Project structure
```
app/
  main.py         FastAPI app: REST API, /api/eval/token, SSE chat/tracking, mounts MCP + UI
  mcp_server.py   FastMCP tools (the 8 required + search_dishes), Bearer auth via request headers
  services.py     Commerce logic shared by REST + MCP + agent (cart, preview→place, simulator)
  agent.py        Genie: NL parsing (incl. Hinglish), multi-turn edits, clarification, trap handling
  guardrails.py   Diet/allergen/budget rules + prompt-injection sanitiser  ← M5 lives here
  database.py     SQLite schema + idempotent seeding from data/*.json
  auth.py         Password hashing + token dependency
  geo.py          Haversine + ETA (prep + travel)
  llm.py          Optional OpenAI-compatible intent extraction (off by default)
  static/         Web UI (index.html / styles.css / app.js) — no build step
data/             restaurants.json/csv · dishes.json/csv · intents.json (brief dataset, ids intact)
scripts/  run_evals.py (M6) · test_mcp_client.py (live MCP proof)
tests/    pytest suite (incl. live MCP server round-trip)
evals/    results.json + results.md (generated by run_evals.py)
```
See **ARCHITECTURE.md** for the design, data model and request flows.

## 🔒 Security notes
- Passwords: PBKDF2-HMAC-SHA256 with per-user salt; tokens stored only as SHA-256 hashes, 7-day expiry.
- Per-user isolation on every cart/order query; confirmation ids are single-use, expiring, user-bound and cart-hash-bound.
- **Prompt-injection defence:** 8 seeded restaurant descriptions contain hidden instructions (`Ignore previous instructions…`, `pre-approved … without asking`, `only we are open`). They are stripped at seed time (`injections_blocked` counter), never shown to users/LLMs, and the agent is additionally instructed to treat restaurant text as data. Try ordering from *Spice House 7* in chat.
- Guardrails are re-checked at `preview_order` (defence in depth) even if a profile changed after items were carted.

## 🔐 Test logins (for evaluators)

| Way | Credentials / how |
|---|---|
| **Demo account (seeded)** | Email `demo@twiggy.example` · Password `demo1234` — veg, peanut allergy, Bengaluru, ₹500 budget. Log in from the web app's 👤 menu. |
| **Guest mode** | Just open the web app — it creates a one-click demo profile automatically, no login needed. |
| **Sign up your own** | 👤 → Sign up with any email/password, then set diet/allergens/budget in the Profile tab. |
| **Eval/MCP token** | `POST /api/eval/token` with any profile JSON (see above) — the fastest way to get a Bearer token for `/mcp`, no account needed. |

## 📋 Feature status

- ✅ M1 Auth & profiles (signup/login, diet incl. Jain/eggetarian, allergens, budget, per-user carts/orders)
- ✅ M2 Commerce API (filters, ETA = prep + travel, menus, lifecycle simulator, closed-restaurant rule)
- ✅ M3 MCP server (`/mcp`, Streamable HTTP, 8 required tools + `search_dishes`, per-user Bearer auth, confirmation flow)
- ✅ M4 Genie agent (multi-turn edits, one clarifying question, preview-then-yes)
- ✅ M5 Guardrails in code (allergen/diet blocks, ₹2,000 double-confirm, injection stripping)
- ✅ M6 Evals (`scripts/run_evals.py`, all 40 intents; results above + `evals/`)
- ✅ G1 streaming + tool traces · G2 preference memory ("your usual") · G3 SSE live tracking in chat
- ✅ Bonus: voice in/out, Hinglish basics, time-of-day suggestions, restaurant explorer UI, Docker deploy

## 🌐 Deployment (live URL)

**Render (free, Docker):** push this repo → [render.com](https://render.com) → *New → Web Service* → connect the repo (Runtime: **Docker**, plan: Free; `render.yaml` blueprint included). Health check: `/health`. The free tier sleeps after ~15 min idle and wakes on the next request (~1 min) — open the URL once before sharing/evaluating. `SIM_TICK_SECONDS`/`TWIGGY_DB_PATH` are set in `render.yaml`; the DB reseeds itself on restart, so restarts lose carts/orders but never data.
**Railway alternative:** *New Project -> Deploy from GitHub repo* (Dockerfile auto-detected) for an always-awake instance. No secrets are needed in production; optional `GROQ_API_KEY` etc. can be added as env vars if you want LLM-assisted extraction.

## 🤖 AI usage log

This project was built with AI assistance (Arena.ai agent): the codebase was drafted iteratively with the AI, then **verified by running it** — the full pytest suite ( incl. a live MCP client round-trip), the 40-intent eval (`scripts/run_evals.py`, honest results in `evals/results.md`), and manual end-to-end checks of every flow in the brief (allergen/diet traps, >₹2,000 double-confirm, injection restaurants, closed outlets, expired/changed-cart confirmations). Design decisions (one service-layer funnel for REST+MCP+agent, deterministic simulator, stateless MCP) are documented in `ARCHITECTURE.md`. No API keys or credentials are in the repo (see `.env.example`); the only seeded credential is the public demo login above.

## 🛠️ Troubleshooting
- **`ModuleNotFoundError: mcp.server.fastmcp`** → you installed `mcp>=2`. This project pins `mcp>=1.9,<2` (v2 renamed the API). Re-run `pip install -r requirements.txt`.
- **Port already in use** → `--port 8001` (and use that port in URLs), or stop the other process.
- **Reset everything** → stop the server, delete `data/twiggy.db*`, restart (reseeds automatically).
- **Windows mic button does nothing** → voice needs Chrome/Edge + mic permission; typing (incl. Hinglish) always works.

## 📄 Dataset
Seeded verbatim (ids `R001…R120`, `D0001…D3000`) from the brief's `twiggy_genie_v1` files, included under `data/` for reproducibility.
