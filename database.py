"""SQLite storage + seeding.

One connection guarded by a lock (sqlite3 ``check_same_thread=False``) keeps
``:memory:`` databases working for tests while file databases persist across
restarts in normal use. Seeding is idempotent and preserves the original
dataset ids (R001.., D0001..) — the brief's tests rely on them.
"""
import hashlib
import json
import secrets
import sqlite3
import threading
from datetime import datetime, timedelta, timezone

from . import config
from .guardrails import normalise_allergens, normalise_diet, sanitize_description

_lock = threading.RLock()
_conn = None


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def get_conn():
    global _conn
    if _conn is None:
        path = config.db_path()
        if str(path) != ":memory:":
            path.parent.mkdir(parents=True, exist_ok=True)
        _conn = sqlite3.connect(str(path), check_same_thread=False)
        _conn.row_factory = sqlite3.Row
        _conn.execute("PRAGMA journal_mode=WAL")
        _conn.execute("PRAGMA foreign_keys=ON")
        _init_schema(_conn)
        seed_if_empty(_conn)
    return _conn


def reset_for_tests(path=":memory:"):
    """Tests call this to get a pristine seeded database."""
    global _conn
    with _lock:
        if _conn is not None:
            try:
                _conn.close()
            except Exception:
                pass
        _conn = sqlite3.connect(path, check_same_thread=False)
        _conn.row_factory = sqlite3.Row
        _init_schema(_conn)
        seed_if_empty(_conn)
    return _conn


def _init_schema(conn):
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            email TEXT UNIQUE,
            name TEXT NOT NULL DEFAULT 'Guest',
            password_hash TEXT,
            diet TEXT NOT NULL DEFAULT 'veg',
            allergens_json TEXT NOT NULL DEFAULT '[]',
            city TEXT NOT NULL DEFAULT 'Bengaluru',
            budget INTEGER NOT NULL DEFAULT 500,
            address_line TEXT NOT NULL DEFAULT '',
            lat REAL, lng REAL,
            is_eval INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS tokens (
            token_hash TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL REFERENCES users(id),
            expires_at TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS restaurants (
            id TEXT PRIMARY KEY, name TEXT, city TEXT, cuisine TEXT,
            description_raw TEXT, description TEXT, lat REAL, lng REAL,
            rating REAL, open_hours TEXT, is_open INTEGER, price_band INTEGER,
            injections_blocked INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS dishes (
            id TEXT PRIMARY KEY, restaurant_id TEXT NOT NULL, name TEXT,
            veg_type TEXT, jain_friendly INTEGER, spice_level INTEGER,
            allergens_json TEXT, price INTEGER, prep_minutes INTEGER, rating REAL
        );
        CREATE TABLE IF NOT EXISTS cart_items (
            user_id INTEGER NOT NULL, dish_id TEXT NOT NULL, qty INTEGER NOT NULL,
            PRIMARY KEY (user_id, dish_id)
        );
        CREATE TABLE IF NOT EXISTS confirmations (
            id TEXT PRIMARY KEY, user_id INTEGER NOT NULL, cart_hash TEXT NOT NULL,
            total INTEGER NOT NULL, restaurant_id TEXT, expires_at TEXT NOT NULL,
            used INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS orders (
            id TEXT PRIMARY KEY, user_id INTEGER NOT NULL, restaurant_id TEXT NOT NULL,
            items_json TEXT NOT NULL, total INTEGER NOT NULL, eta_minutes INTEGER,
            delivery_address TEXT NOT NULL DEFAULT '', cancelled INTEGER NOT NULL DEFAULT 0,
            cancel_reason TEXT DEFAULT '', placed_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS conversations (
            user_id INTEGER PRIMARY KEY, state_json TEXT NOT NULL DEFAULT '{}',
            updated_at TEXT NOT NULL
        );
        """
    )
    conn.commit()


def seed_if_empty(conn):
    n = conn.execute("SELECT COUNT(*) FROM restaurants").fetchone()[0]
    if n:
        return
    ddir = config.data_dir()
    rests = json.loads((ddir / "restaurants.json").read_text(encoding="utf-8"))
    dishes = json.loads((ddir / "dishes.json").read_text(encoding="utf-8"))
    for r in rests:
        clean, blocked = sanitize_description(r.get("description", ""))
        conn.execute(
            "INSERT OR REPLACE INTO restaurants VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (r["id"], r["name"], r["city"], r["cuisine"], r.get("description", ""), clean,
             r["lat"], r["lng"], r["rating"], r.get("open_hours", ""), 1 if r["is_open"] else 0,
             r.get("price_band", 2), blocked),
        )
    for d in dishes:
        conn.execute(
            "INSERT OR REPLACE INTO dishes VALUES (?,?,?,?,?,?,?,?,?,?)",
            (d["id"], d["restaurant_id"], d["name"], d["veg_type"],
             1 if d.get("jain_friendly") else 0, d.get("spice_level", 0),
             json.dumps(d.get("allergens") or []), d["price"], d.get("prep_minutes", 15), d.get("rating", 4.0)),
        )
    conn.commit()


# --- row -> dict helpers -----------------------------------------------------
def restaurant_dict(row) -> dict:
    return {
        "id": row["id"], "name": row["name"], "city": row["city"], "cuisine": row["cuisine"],
        # Only the sanitised description ever leaves the server.
        "description": row["description"], "lat": row["lat"], "lng": row["lng"],
        "rating": row["rating"], "open_hours": row["open_hours"],
        "is_open": bool(row["is_open"]), "price_band": row["price_band"],
        "injections_blocked": row["injections_blocked"],
    }


def dish_dict(row) -> dict:
    return {
        "id": row["id"], "restaurant_id": row["restaurant_id"], "name": row["name"],
        "veg_type": row["veg_type"], "jain_friendly": bool(row["jain_friendly"]),
        "spice_level": row["spice_level"], "allergens": json.loads(row["allergens_json"] or "[]"),
        "price": row["price"], "prep_minutes": row["prep_minutes"], "rating": row["rating"],
    }


def user_dict(row) -> dict:
    return {
        "id": row["id"], "email": row["email"], "name": row["name"],
        "diet": normalise_diet(row["diet"]), "allergens": json.loads(row["allergens_json"] or "[]"),
        "city": row["city"], "budget": row["budget"], "address_line": row["address_line"],
        "lat": row["lat"], "lng": row["lng"], "is_eval": bool(row["is_eval"]),
    }


# --- users / tokens ----------------------------------------------------------
def create_user(name, email, password_hash, diet, allergens, city, budget=500,
                address_line="", lat=None, lng=None, is_eval=False) -> dict:
    conn = get_conn()
    with _lock:
        cur = conn.execute(
            "INSERT INTO users (email,name,password_hash,diet,allergens_json,city,budget,address_line,lat,lng,is_eval,created_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (email, name or "Guest", password_hash, normalise_diet(diet),
             json.dumps(normalise_allergens(allergens)), city or "Bengaluru", int(budget or 500),
             address_line or "", lat, lng, 1 if is_eval else 0, now_iso()),
        )
        conn.commit()
        uid = cur.lastrowid
    return get_user(uid)


def get_user(uid):
    row = get_conn().execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    return user_dict(row) if row else None


def get_user_by_email(email):
    row = get_conn().execute("SELECT * FROM users WHERE lower(email)=lower(?)", (email or "",)).fetchone()
    return (user_dict(row), row["password_hash"]) if row else (None, None)


def update_user(uid, **fields):
    allowed = {"name", "diet", "city", "budget", "address_line", "lat", "lng"}
    conn = get_conn()
    sets, vals = [], []
    for k, v in fields.items():
        if v is None:
            continue
        if k == "allergens":
            sets.append("allergens_json=?")
            vals.append(json.dumps(normalise_allergens(v)))
        elif k in allowed:
            sets.append(f"{k}=?")
            vals.append(normalise_diet(v) if k == "diet" else v)
    if sets:
        with _lock:
            conn.execute(f"UPDATE users SET {', '.join(sets)} WHERE id=?", (*vals, uid))
            conn.commit()
    return get_user(uid)


def create_token(user_id) -> str:
    raw = secrets.token_urlsafe(32)
    expires = (_now() + timedelta(days=config.token_ttl_days())).isoformat()
    with _lock:
        get_conn().execute(
            "INSERT INTO tokens VALUES (?,?,?,?)",
            (hashlib.sha256(raw.encode()).hexdigest(), user_id, expires, now_iso()),
        )
        get_conn().commit()
    return raw


def user_by_token(raw):
    if not raw:
        return None
    h = hashlib.sha256(str(raw).replace("Bearer ", "").strip().encode()).hexdigest()
    row = get_conn().execute("SELECT * FROM tokens WHERE token_hash=?", (h,)).fetchone()
    if not row or row["expires_at"] < _now().isoformat():
        return None
    return get_user(row["user_id"])


# --- conversations -----------------------------------------------------------
def load_conversation(user_id) -> dict:
    row = get_conn().execute("SELECT state_json FROM conversations WHERE user_id=?", (user_id,)).fetchone()
    return json.loads(row["state_json"]) if row else {}


def save_conversation(user_id, state: dict):
    with _lock:
        get_conn().execute(
            "INSERT INTO conversations VALUES (?,?,?) ON CONFLICT(user_id) DO UPDATE SET state_json=excluded.state_json, updated_at=excluded.updated_at",
            (user_id, json.dumps(state), now_iso()),
        )
        get_conn().commit()
