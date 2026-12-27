"""Twiggy Genie — FastAPI app.

One process serves everything:
  * Commerce REST API   /api/...            (auth, restaurants, menus, cart, orders)
  * Eval token contract POST /api/eval/token (required by the brief's tests)
  * MCP server          /mcp                 (Streamable HTTP, Bearer per user)
  * Genie web agent     /api/chat (+ /stream SSE) and the web UI at /
Run:  uvicorn app.main:app --reload --port 8000
"""
import asyncio
import json
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import __version__, agent, config, database as db, services
from .auth import get_current_user, get_optional_user, hash_password, verify_password
from .guardrails import normalise_allergens, normalise_diet
from .mcp_server import build_mcp

STATIC_DIR = Path(__file__).resolve().parent / "static"
mcp = build_mcp()


def ensure_demo_user():
    """Seed the documented test login (see README 'Test logins') if absent."""
    user, _ = db.get_user_by_email("demo@twiggy.example")
    if not user:
        db.create_user(name="Demo User", email="demo@twiggy.example",
                       password_hash=hash_password("demo1234"), diet="veg",
                       allergens=["peanut"], city="Bengaluru", budget=500,
                       address_line="Demo address, Bengaluru")


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.get_conn()  # seed on startup
    ensure_demo_user()
    async with mcp.session_manager.run():
        yield


app = FastAPI(title="Twiggy Genie", version=__version__, lifespan=lifespan,
              description="Order food from any AI assistant, over MCP. See README.md.")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


class McpPathRewrite:
    """Starlette mounting /mcp -> /mcp/ emits a 307. Rewrite the scope so both
    /mcp and /mcp/ work directly (some MCP clients don't follow POST redirects)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") == "http" and scope.get("path") == "/mcp":
            scope = dict(scope); scope["path"] = "/mcp/"
            if scope.get("raw_path"):
                scope["raw_path"] = scope["raw_path"] + b"/"
        await self.app(scope, receive, send)


app.add_middleware(McpPathRewrite)
app.mount("/mcp", mcp.streamable_http_app())


# --- schemas ------------------------------------------------------------------
class SignupIn(BaseModel):
    name: str = "Guest"
    email: str
    password: str = Field(min_length=6)
    diet: str = "veg"
    allergens: list[str] = []
    city: str = "Bengaluru"
    budget: int = 500
    address_line: str = ""
    lat: float | None = None
    lng: float | None = None


class LoginIn(BaseModel):
    email: str
    password: str


class EvalTokenIn(BaseModel):
    diet: str = "veg"
    allergens: list[str] = []
    city: str = "Bengaluru"
    budget: int = 500


class ProfileIn(BaseModel):
    name: str | None = None
    diet: str | None = None
    allergens: list[str] | None = None
    city: str | None = None
    budget: int | None = None
    address_line: str | None = None
    lat: float | None = None
    lng: float | None = None


class AddItemIn(BaseModel):
    dish_id: str
    qty: int = 1


class PlaceIn(BaseModel):
    confirmation_id: str


class ChatIn(BaseModel):
    message: str


# --- meta ---------------------------------------------------------------------
@app.get("/health")
def health():
    conn = db.get_conn()
    return {
        "status": "ok", "service": "twiggy-genie", "version": __version__,
        "restaurants": conn.execute("SELECT COUNT(*) FROM restaurants").fetchone()[0],
        "dishes": conn.execute("SELECT COUNT(*) FROM dishes").fetchone()[0],
        "injections_blocked": conn.execute(
            "SELECT COALESCE(SUM(injections_blocked),0) FROM restaurants").fetchone()[0],
        "agent_mode": config.agent_mode(),
        "mcp_endpoint": "/mcp", "sim_tick_seconds": config.sim_tick_seconds(),
    }


@app.get("/api/config")
def public_config():
    return {"agent_mode": config.agent_mode(), "model": config.LLM_MODEL if config.LLM_API_KEY else None,
            "cities": ["Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Chennai", "Pune"],
            "cuisines": services.list_cuisines(),
            "budget_reconfirm_threshold": config.BUDGET_RECONFIRM_THRESHOLD}


# --- auth (M1) ----------------------------------------------------------------
@app.post("/api/auth/signup")
def signup(body: SignupIn):
    existing, _ = db.get_user_by_email(body.email)
    if existing:
        raise HTTPException(409, "An account with this email already exists. Log in instead.")
    user = db.create_user(body.name, body.email.lower(), hash_password(body.password),
                          body.diet, body.allergens, body.city, body.budget,
                          body.address_line, body.lat, body.lng)
    return {"token": db.create_token(user["id"]), "user": user}


@app.post("/api/auth/login")
def login(body: LoginIn):
    user, pw_hash = db.get_user_by_email(body.email)
    if not user or not pw_hash or not verify_password(body.password, pw_hash):
        raise HTTPException(401, "Invalid email or password.")
    return {"token": db.create_token(user["id"]), "user": user}


@app.get("/api/auth/me")
def me(user: dict = Depends(get_current_user)):
    return {"user": user}


@app.patch("/api/profile")
def patch_profile(body: ProfileIn, user: dict = Depends(get_current_user)):
    fields = {k: v for k, v in body.model_dump().items() if v is not None}
    # A changed cart-relevant profile invalidates nothing silently: the next
    # preview_order re-checks guardrails (defence in depth).
    return {"user": db.update_user(user["id"], **fields)}


@app.post("/api/eval/token")
def eval_token(body: EvalTokenIn):
    """REQUIRED CONTRACT: create a fresh user from a profile, return {"token": ...}."""
    user = db.create_user(
        name="Eval User", email=f"eval-{db.secrets.token_urlsafe(6)}@twiggy.eval",
        password_hash=None, diet=normalise_diet(body.diet),
        allergens=normalise_allergens(body.allergens), city=body.city or "Bengaluru",
        budget=body.budget or 500, is_eval=True)
    return {"token": db.create_token(user["id"]), "user_id": user["id"],
            "profile": {"diet": user["diet"], "allergens": user["allergens"],
                        "city": user["city"], "budget": user["budget"]}}


# --- catalogue (M2) -------------------------------------------------------------
@app.get("/api/restaurants")
def list_restaurants(city: str | None = None, cuisine: str | None = None,
                     min_rating: float | None = None, max_price_band: int | None = None,
                     veg_only: bool = False, open_only: bool = True,
                     search: str | None = None, limit: int = 50,
                     user: dict | None = Depends(get_optional_user)):
    rows = services.search_restaurants(city=city, cuisine=cuisine, min_rating=min_rating,
                                       max_price_band=max_price_band, veg_only=veg_only,
                                       open_only=open_only, search=search, limit=limit, user=user)
    return {"count": len(rows), "restaurants": rows}


@app.get("/api/dishes/search")
def search_dishes(q: str | None = None, city: str | None = None, cuisine: str | None = None,
                  max_price: int | None = None, min_spice: int | None = None, max_spice: int | None = None,
                  max_eta: int | None = None, limit: int = 20,
                  user: dict | None = Depends(get_optional_user)):
    rows = services.search_dishes(user, query=q, city=city, cuisine=cuisine, max_price=max_price,
                                  min_spice=min_spice, max_spice=max_spice, max_eta=max_eta, limit=limit)
    return {"count": len(rows), "dishes": rows}


@app.get("/api/restaurants/{restaurant_id}")
def restaurant_detail(restaurant_id: str, user: dict | None = Depends(get_optional_user)):
    try:
        return services.get_restaurant(restaurant_id)
    except services.ServiceError as e:
        raise HTTPException(e.status, e.message)


@app.get("/api/restaurants/{restaurant_id}/menu")
def menu(restaurant_id: str, veg_only: bool = False, jain_only: bool = False,
         max_price: int | None = None, max_spice: int | None = None,
         user: dict | None = Depends(get_optional_user)):
    try:
        return services.get_menu(restaurant_id, user=user, veg_only=veg_only, jain_only=jain_only,
                                 max_price=max_price, max_spice=max_spice)
    except services.ServiceError as e:
        raise HTTPException(e.status, e.message)


# --- cart + orders (M2/M3) -------------------------------------------------------
def _svc(fn):
    try:
        return fn()
    except services.ServiceError as e:
        raise HTTPException(e.status, e.message)


@app.get("/api/cart")
def cart(user: dict = Depends(get_current_user)):
    return services.view_cart(user)


@app.post("/api/cart/items")
def add_item(body: AddItemIn, user: dict = Depends(get_current_user)):
    return _svc(lambda: services.add_to_cart(user, body.dish_id, body.qty))


@app.patch("/api/cart/items/{dish_id}")
def set_qty(dish_id: str, qty: int, user: dict = Depends(get_current_user)):
    return _svc(lambda: services.set_cart_qty(user, dish_id, qty))


@app.delete("/api/cart/items/{dish_id}")
def remove_item(dish_id: str, user: dict = Depends(get_current_user)):
    return services.remove_from_cart(user, dish_id)


@app.post("/api/cart/clear")
def clear(user: dict = Depends(get_current_user)):
    return services.clear_cart(user)


@app.post("/api/orders/preview")
def preview(user: dict = Depends(get_current_user)):
    return _svc(lambda: services.preview_order(user))


@app.post("/api/orders")
def place(body: PlaceIn, user: dict = Depends(get_current_user)):
    return _svc(lambda: services.place_order(user, body.confirmation_id))


@app.get("/api/orders")
def orders(user: dict = Depends(get_current_user)):
    return {"orders": services.list_orders(user)}


@app.get("/api/orders/{order_id}")
def order_detail(order_id: str, user: dict = Depends(get_current_user)):
    return _svc(lambda: services.track_order(user, order_id))


@app.post("/api/orders/{order_id}/cancel")
def cancel(order_id: str, user: dict = Depends(get_current_user)):
    return _svc(lambda: services.cancel_order(user, order_id))


@app.get("/api/orders/{order_id}/events")
async def order_events(order_id: str, request: Request, token: str = Query(default="")):
    """SSE live tracking (G3). Auth via Authorization header or ?token= (EventSource)."""
    raw = token or (request.headers.get("authorization") or "").replace("Bearer ", "")
    user = db.user_by_token(raw)
    if not user:
        return JSONResponse({"detail": "Missing or invalid token"}, status_code=401)

    async def stream():
        last = None
        for _ in range(240):
            try:
                order = services.track_order(user, order_id)
            except services.ServiceError as e:
                yield f"event: error\ndata: {json.dumps({'message': e.message})}\n\n"
                return
            if order["status"] != last:
                yield f"event: status\ndata: {json.dumps(order)}\n\n"
                last = order["status"]
            if order["status"] in ("DELIVERED", "CANCELLED"):
                yield "event: done\ndata: {}\n\n"
                return
            await asyncio.sleep(1.5)

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# --- Genie agent (M4/G1) ----------------------------------------------------------
@app.post("/api/chat")
def chat(body: ChatIn, user: dict = Depends(get_current_user)):
    return agent.handle_message(user, body.message)


@app.post("/api/chat/stream")
async def chat_stream(body: ChatIn, request: Request):
    """SSE: tool_call events as they happen, then token-streamed reply, then done."""
    user = db.user_by_token((request.headers.get("authorization") or "").replace("Bearer ", ""))
    if not user:
        return JSONResponse({"detail": "Missing or invalid token"}, status_code=401)
    queue: asyncio.Queue = asyncio.Queue()

    def emit(event):
        queue.put_nowait(event)

    result_holder = {}

    async def run():
        result_holder["result"] = agent.handle_message(user, body.message, emit=emit)
        await queue.put({"type": "done-marker"})

    asyncio.create_task(run())

    async def stream():
        while True:
            event = await queue.get()
            if event.get("type") == "done-marker":
                break
            yield f"event: {event['type']}\ndata: {json.dumps(event)}\n\n"
        result = result_holder.get("result", {})
        for word in str(result.get("reply", "")).split(" "):
            yield f"event: token\ndata: {json.dumps({'token': word + ' '})}\n\n"
            await asyncio.sleep(0.015)
        yield f"event: done\ndata: {json.dumps(result, default=str)}\n\n"

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# --- preferences + suggestions (G2/bonus) -------------------------------------------
@app.get("/api/preferences/usual")
def usual(user: dict = Depends(get_current_user)):
    result = services.usual_order(user)
    return {"usual": result}


@app.get("/api/suggestions")
def suggestions(hour: int | None = None, user: dict | None = Depends(get_optional_user)):
    h = hour if hour is not None else datetime_hour()
    if 5 <= h < 11:
        title, items = "Good morning — breakfast time", ["Idli Sambar", "Rava Upma", "Masala Dosa"]
        text = "Light breakfast? Try an idli or upma — tell me your spice level."
    elif 11 <= h < 16:
        title, items = "Lunch hour", ["Hyderabadi Chicken Biryani", "Paneer Biryani", "Veg Thali"]
        text = "Lunch rush: biryanis are ready fast. Craving one?"
    elif 16 <= h < 19:
        title, items = "Evening snacks", ["Pani Puri", "Sprouts Chaat", "Vada Pav"]
        text = "Chaat o'clock — pani puri, anyone?"
    elif 19 <= h < 23:
        title, items = "Dinner time", ["Dal Makhani", "Chettinad Chicken", "Paneer Tikka Salad"]
        text = "Dinner: a thali or something spicy?"
    else:
        title, items = "Late night", ["Veg Hakka Noodles", "Schezwan Fried Rice", "Fruit Custard"]
        text = "Late-night eats, still fresh."
    return {"hour": h, "title": title, "suggestion_text": text, "dishes": items}


def datetime_hour():
    from datetime import datetime
    return datetime.now().hour


# --- web UI --------------------------------------------------------------------------
@app.get("/", include_in_schema=False)
def index():
    return FileResponse(STATIC_DIR / "index.html")


app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
