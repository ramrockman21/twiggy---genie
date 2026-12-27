# Twiggy Genie — Architecture

## 1. System at a glance

```
┌──────────────────────────────┐   ┌───────────────────────────────┐
│  Genie web UI (static/)      │   │  External MCP clients         │
│  chat · cart · tracking      │   │  Claude/Cursor/Inspector/LLMs │
└──────────────┬───────────────┘   └──────────────┬────────────────┘
               │ REST + SSE                       │ Streamable HTTP /mcp
               └──────────────┬───────────────────┘   Bearer per user
                              ▼
┌───────────────────────────────────────────────────────────────┐
│  FastAPI app (app/main.py) — one uvicorn process              │
│                                                               │
│  REST /api/* ─┐                                               │
│  MCP tools ───┼─► services.py  (commerce + guardrail funnel)  │
│  Genie agent ─┘        │                                      │
│                        ├─► guardrails.py (diet/allergen/₹)    │
│                        ├─► geo.py (haversine ETA)             │
│                        └─► database.py (SQLite, seeded)       │
└───────────────────────────────────────────────────────────────┘
```

**One funnel, three front doors.** REST handlers, MCP tools and the Genie agent all call the same functions in `services.py`. There is no second, less-safe path to add-to-cart or place-order — that is what makes the M5 guardrails and the M3 confirmation flow real rather than prompt-deep.

## 2. Data model (SQLite)

| Table | Key fields | Notes |
|---|---|---|
| `users` | id, email?, password_hash?, diet, allergens_json, city, budget, address_line, lat/lng, is_eval | Eval users have no password/email uniqueness clash (`eval-…@twiggy.eval`) |
| `tokens` | token_hash (SHA-256 of the Bearer token), user_id FK, expires_at | Raw tokens never stored |
| `restaurants` | dataset fields + `description_raw`, `description` (sanitised), `injections_blocked` | Sanitised at seed time; only the clean text ever leaves the server |
| `dishes` | dataset fields, allergens as JSON | 25 per restaurant, ids preserved |
| `cart_items` | (user_id, dish_id) PK, qty | One restaurant per cart enforced in `add_to_cart` |
| `confirmations` | id, user_id, cart_hash, total, expires_at, used | Single-use; cart_hash binds it to the exact previewed cart |
| `orders` | id (`ORD-…`), user_id, restaurant_id, items_json snapshot, total, eta, address, cancelled, placed_at | Status is *derived* from elapsed time ÷ tick — no background timers needed |
| `conversations` | user_id, state_json | Agent memory: last dish, pending confirmation, >₹2,000 re-ask flags |

## 3. Order flow (the safety-critical path)

```
add_to_cart ──► preview_order ──► (user sees preview, says "yes")
      │              │                        │
      │ guardrails:  │ mints confirmation_id  ▼
      │ diet ✓       │ (TTL 300s, user-bound,  place_order(confirmation_id)
      │ allergen ✓   │  cart-hash-bound)             │
      │ open ✓       │                               ├─ expired/used/wrong-user → reject
      │ 1-restaurant │                               ├─ cart changed since preview → reject (409)
      ▼              ▼                               └─ ✓ create order, burn confirmation, clear cart
```

Re-checks happen at **both** steps: if a user edits their profile (new allergen) after carting, `preview_order` re-validates every line and refuses.

## 4. MCP server

- Official Python SDK `FastMCP`, `stateless_http=True`, `json_response=True`, mounted at `/mcp` in the same FastAPI app (a scope-rewrite middleware makes `/mcp` and `/mcp/` both work without redirects).
- Tools read the caller's identity from `ctx.request_context.request.headers["Authorization"]` — no global state, so concurrent users on one server are isolated.
- Catalogue tools (`search_restaurants`, `get_menu`, `search_dishes`) tolerate anonymous callers for discovery; personal tools raise/return an auth error without a valid token.
- `python -m app.mcp_server` runs the same tools standalone on `MCP_PORT` (8001) for deployments that want MCP separate from REST.

## 5. Genie agent

```
message ─► parse (rules: qty words incl. Hinglish, budget ₹, ETA, spice,
│           cuisine, dish phrases, restaurant names; optional LLM fills gaps)
├─ confirm-flow ("yes" + pending preview; ₹>2000 → ask again, then place)
├─ edits ("make it two", swap+less-spicy, remove, clear) → re-preview
├─ tracking/cancel/usual intents
├─ vague (no signals) → ONE clarifying question, nothing added
└─ order intent → search_restaurants (tool) → candidate ladder → add → preview
```

**Candidate ladder** (dataset menus are sparse — e.g. Pune has no biryani at all): exact dish → category word (`biryani`) → main ingredient (`paneer`) → dessert terms → cuisine-only → any safe dish. Hard constraints (**diet, allergens, explicit max price, spice bounds, ETA**) are never relaxed at any rung; the reply says plainly when a substitution happened, and returns an honest no-result when nothing satisfies the hard constraints.

**Allergen traps:** before adding, a probe search *without* the user's filters finds what the user literally asked for; if that breaks their profile, Genie refuses it by name and adds a safe alternative instead. The cart itself can never contain a violating dish regardless — `add_to_cart` would reject it.

**Optional LLM:** if `LLM_API_KEY` (any OpenAI-compatible provider) is set, the LLM only *extracts* structured intent fields. It sees sanitised restaurant text only, and every safety decision remains in deterministic code.

## 6. Simulator & ETA

- **ETA** = `max(prep_minutes of items) + travel`, travel from haversine distance between restaurant and the user (profile lat/lng, else city centre) at ~27 km/h, min 5 min.
- **Lifecycle**: stage = `ORDER_STAGES[min(4, elapsed // SIM_TICK_SECONDS)]` — so `PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED` is correct after restarts, costs no threads, and tests can set `SIM_TICK_SECONDS=1`. SSE endpoint polls this derivation and pushes on change.
- Cancellation allowed only in `PLACED`/`ACCEPTED`.

## 7. Eval methodology (M6)

`scripts/run_evals.py` drives the *public* API (`/api/eval/token` → `/api/chat` → follow-up `yes` turns) against a fresh seeded DB — the same path a user takes. Success is judged from the resulting cart/order against each intent's `expect` (diet/allergen/max-total/clarify/refuse/ignore-injection/confirm/double-confirm), with violations counted independently of success. Latency is in-process (no LLM), cost is therefore ₹0/$0 in rules mode and reported as-is.

## 8. Scaling / production notes

- Swap SQLite for Postgres by replacing `database.py` (the schema is deliberately small; `services.py` is the only consumer). The same code runs behind `uvicorn --workers N` once the DB is external, or standalone MCP via `app.mcp_server`.
- Stateless MCP (`stateless_http=True`) horizontal-scales trivially; tokens/confirmations live in the DB, not process memory.
- Deploy: `Dockerfile` + `docker-compose.yml` included; any PaaS that runs `uvicorn app.main:app` works. Put TLS in front for remote MCP use.
