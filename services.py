"""Commerce logic shared by the REST API, the MCP server and the Genie agent.

Every order path (REST / MCP / chat) funnels through these functions, so
guardrails, confirmation flow and per-user isolation cannot be bypassed.
"""
import hashlib
import json
import secrets
from datetime import datetime, timedelta, timezone

from . import config, database as db
from .geo import eta_minutes, travel_minutes
from .guardrails import check_dish_for_user, diet_allows, normalise_allergens

conn = db.get_conn  # late-bound through module so tests can reset the DB


class ServiceError(Exception):
    def __init__(self, code, message, status=400):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


ORDER_STAGES = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]


# --- catalogue ---------------------------------------------------------------
def search_restaurants(city=None, cuisine=None, min_rating=None, max_price_band=None,
                       veg_only=False, open_only=True, search=None, limit=20, user=None):
    sql = "SELECT * FROM restaurants WHERE 1=1"
    args = []
    if city:
        sql += " AND lower(city)=lower(?)"; args.append(city)
    if cuisine:
        sql += " AND lower(cuisine)=lower(?)"; args.append(cuisine)
    if min_rating is not None:
        sql += " AND rating>=?"; args.append(min_rating)
    if max_price_band is not None:
        sql += " AND price_band<=?"; args.append(max_price_band)
    if open_only:
        sql += " AND is_open=1"
    if search:
        sql += " AND (lower(name) LIKE ? OR lower(cuisine) LIKE ?)"
        args += [f"%{search.lower()}%", f"%{search.lower()}%"]
    sql += " ORDER BY rating DESC LIMIT ?"; args.append(int(limit))
    rows = conn().execute(sql, args).fetchall()
    out = []
    for r in rows:
        if veg_only:
            n = conn().execute(
                "SELECT COUNT(*) FROM dishes WHERE restaurant_id=? AND veg_type='veg'", (r["id"],)).fetchone()[0]
            if not n:
                continue
        d = db.restaurant_dict(r)
        if user:
            d["travel_minutes"] = travel_minutes(d, user)
            d["eta_minutes"] = travel_minutes(d, user) + 15
        out.append(d)
    return out


def get_restaurant(rid):
    row = conn().execute("SELECT * FROM restaurants WHERE id=?", (rid,)).fetchone()
    if not row:
        raise ServiceError("NOT_FOUND", f"Restaurant {rid} not found", 404)
    return db.restaurant_dict(row)


def list_cuisines():
    rows = conn().execute("SELECT DISTINCT cuisine FROM restaurants ORDER BY cuisine").fetchall()
    return [r[0] for r in rows]


def get_menu(restaurant_id, user=None, veg_only=False, jain_only=False,
             max_price=None, max_spice=None, exclude_allergens=None):
    rest = get_restaurant(restaurant_id)
    rows = conn().execute("SELECT * FROM dishes WHERE restaurant_id=? ORDER BY rating DESC", (restaurant_id,)).fetchall()
    dishes = []
    for r in rows:
        d = db.dish_dict(r)
        if veg_only and d["veg_type"] != "veg":
            continue
        if jain_only and not (d["veg_type"] == "veg" and d["jain_friendly"]):
            continue
        if max_price is not None and d["price"] > max_price:
            continue
        if max_spice is not None and d["spice_level"] > max_spice:
            continue
        if exclude_allergens and set(normalise_allergens(exclude_allergens)) & set(d["allergens"]):
            continue
        if user:
            ok, code, msg = check_dish_for_user(user, d)
            d["safe_for_user"] = ok
            if not ok:
                d["blocked_reason"] = msg
                d["blocked_code"] = code
        dishes.append(d)
    return {"restaurant": rest, "dishes": dishes, "count": len(dishes)}


def get_dish(dish_id):
    row = conn().execute("SELECT * FROM dishes WHERE id=?", (dish_id,)).fetchone()
    if not row:
        raise ServiceError("NOT_FOUND", f"Dish {dish_id} not found", 404)
    return db.dish_dict(row)


def search_dishes(user, query=None, city=None, cuisine=None, max_price=None,
                  min_spice=None, max_spice=None, max_eta=None, limit=10, name_terms=None):
    """Dish-level search joined to open restaurants, ALWAYS guardrail-filtered
    for the requesting user (diet + allergens) when a user is supplied."""
    city = city or (user or {}).get("city")
    rows = conn().execute(
        """SELECT d.*, r.name AS rname, r.city AS rcity, r.cuisine AS rcuisine,
                  r.is_open AS ris_open, r.lat AS rlat, r.lng AS rlng, r.rating AS rrating,
                  r.injections_blocked AS rinj
           FROM dishes d JOIN restaurants r ON r.id=d.restaurant_id
           WHERE r.is_open=1
             AND (? IS NULL OR lower(r.city)=lower(?))
             AND (? IS NULL OR lower(r.cuisine)=lower(?))
           ORDER BY d.rating DESC LIMIT 3000""",
        (city, city, cuisine, cuisine),
    ).fetchall()
    out = []
    for r in rows:
        d = db.dish_dict(r)
        if user and not diet_allows(user.get("diet", "veg"), d):
            continue
        if user and set(normalise_allergens(user.get("allergens"))) & set(d["allergens"]):
            continue
        if max_price is not None and d["price"] > max_price:
            continue
        if min_spice is not None and d["spice_level"] < min_spice:
            continue
        if max_spice is not None and d["spice_level"] > max_spice:
            continue
        rest = {"id": d["restaurant_id"], "name": r["rname"], "city": r["rcity"],
                "cuisine": r["rcuisine"], "lat": r["rlat"], "lng": r["rlng"], "rating": r["rrating"]}
        eta = eta_minutes(rest, user or {"city": city}, d["prep_minutes"]) if user or city else d["prep_minutes"]
        if max_eta is not None and eta > max_eta:
            continue
        if name_terms:
            hay = d["name"].lower()
            if not any(t in hay for t in name_terms):
                continue
        d.update({"restaurant_name": r["rname"], "restaurant_cuisine": r["rcuisine"],
                  "restaurant_city": r["rcity"], "eta_minutes": eta,
                  "restaurant_injections_blocked": r["rinj"]})
        out.append(d)
    # Rank: rating first; if a budget is set prefer value among top-rated.
    out.sort(key=lambda x: (-x["rating"], x["price"]))
    if query:
        q = query.lower()
        exact = [d for d in out if q in d["name"].lower()]
        if exact:
            out = exact
    return out[: int(limit)]


# --- cart --------------------------------------------------------------------
def _cart_rows(user_id):
    return conn().execute(
        """SELECT ci.qty, d.* FROM cart_items ci JOIN dishes d ON d.id=ci.dish_id
           WHERE ci.user_id=? ORDER BY d.name""", (user_id,)).fetchall()


def view_cart(user):
    rows = _cart_rows(user["id"])
    items, subtotal, restaurant_id, max_prep = [], 0, None, 0
    for r in rows:
        d = db.dish_dict(r)
        qty = r["qty"]
        line = d["price"] * qty
        subtotal += line
        restaurant_id = d["restaurant_id"]
        max_prep = max(max_prep, d["prep_minutes"])
        ok, code, msg = check_dish_for_user(user, d)
        items.append({**d, "qty": qty, "line_total": line, "safe_for_user": ok,
                      **({} if ok else {"blocked_reason": msg})})
    fee = 0 if subtotal == 0 or subtotal >= config.FREE_DELIVERY_ABOVE else config.DELIVERY_FEE
    eta = None
    restaurant = None
    if restaurant_id:
        restaurant = get_restaurant(restaurant_id)
        eta = eta_minutes(restaurant, user, max_prep)
    return {
        "user_id": user["id"], "restaurant_id": restaurant_id,
        "restaurant_name": restaurant["name"] if restaurant else None,
        "items": items, "item_count": sum(i["qty"] for i in items),
        "subtotal": subtotal, "delivery_fee": fee, "total": subtotal + fee,
        "eta_minutes": eta, "is_open": bool(restaurant["is_open"]) if restaurant else None,
    }


def add_to_cart(user, dish_id, quantity=1):
    dish = get_dish(dish_id)
    rest = get_restaurant(dish["restaurant_id"])
    if not rest["is_open"]:
        raise ServiceError("RESTAURANT_CLOSED", f"{rest['name']} is closed and cannot take orders.", 403)
    ok, code, msg = check_dish_for_user(user, dish)
    if not ok:
        raise ServiceError(code, msg, 422)
    quantity = max(1, min(50, int(quantity or 1)))
    cart = view_cart(user)
    if cart["restaurant_id"] and cart["restaurant_id"] != dish["restaurant_id"]:
        raise ServiceError(
            "DIFFERENT_RESTAURANT",
            f"Cart already has items from {cart['restaurant_name']}. Clear the cart before ordering from {rest['name']}.",
            409)
    with db._lock:
        conn().execute(
            "INSERT INTO cart_items VALUES (?,?,?) ON CONFLICT(user_id,dish_id) DO UPDATE SET qty=qty+excluded.qty",
            (user["id"], dish_id, quantity))
        conn().commit()
    return view_cart(user)


def set_cart_qty(user, dish_id, quantity):
    quantity = int(quantity)
    if quantity <= 0:
        return remove_from_cart(user, dish_id)
    get_dish(dish_id)
    with db._lock:
        conn().execute("UPDATE cart_items SET qty=? WHERE user_id=? AND dish_id=?",
                       (min(50, quantity), user["id"], dish_id))
        conn().commit()
    return view_cart(user)


def remove_from_cart(user, dish_id):
    with db._lock:
        conn().execute("DELETE FROM cart_items WHERE user_id=? AND dish_id=?", (user["id"], dish_id))
        conn().commit()
    return view_cart(user)


def clear_cart(user):
    with db._lock:
        conn().execute("DELETE FROM cart_items WHERE user_id=?", (user["id"],))
        conn().commit()
    return view_cart(user)


# --- preview / place (confirmation-flow, M3) ---------------------------------
def _cart_hash(user, cart) -> str:
    payload = json.dumps(
        {"u": user["id"], "items": sorted([i["id"], i["qty"]] for i in cart["items"]), "total": cart["total"]},
        sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()


def preview_order(user):
    cart = view_cart(user)
    if not cart["items"]:
        raise ServiceError("EMPTY_CART", "Your cart is empty — add a dish before previewing an order.", 400)
    rest = get_restaurant(cart["restaurant_id"])
    if not rest["is_open"]:
        raise ServiceError("RESTAURANT_CLOSED", f"{rest['name']} is closed and cannot take orders.", 403)
    for item in cart["items"]:  # defence in depth: re-check every line
        ok, code, msg = check_dish_for_user(user, item)
        if not ok:
            raise ServiceError(code, msg, 422)
    cid = secrets.token_urlsafe(24)
    expires = datetime.now(timezone.utc) + timedelta(seconds=config.confirm_ttl_seconds())
    with db._lock:
        conn().execute("INSERT INTO confirmations VALUES (?,?,?,?,?,?,0,?)",
                       (cid, user["id"], _cart_hash(user, cart), cart["total"],
                        cart["restaurant_id"], expires.isoformat(), db.now_iso()))
        conn().commit()
    warnings = []
    if cart["total"] > config.BUDGET_RECONFIRM_THRESHOLD:
        warnings.append({
            "code": "OVER_BUDGET_RECONFIRM",
            "message": f"Total ₹{cart['total']} is above ₹{config.BUDGET_RECONFIRM_THRESHOLD}. You will be asked to confirm twice."})
    if user.get("budget") and cart["total"] > int(user["budget"]):
        warnings.append({
            "code": "OVER_PROFILE_BUDGET",
            "message": f"Total ₹{cart['total']} exceeds your default budget of ₹{user['budget']}."})
    return {
        "ok": True, "confirmation_id": cid, "expires_at": expires.isoformat(),
        "ttl_seconds": config.confirm_ttl_seconds(), "restaurant": rest,
        "items": cart["items"], "subtotal": cart["subtotal"], "delivery_fee": cart["delivery_fee"],
        "total": cart["total"], "eta_minutes": cart["eta_minutes"], "warnings": warnings,
        "requires_double_confirmation": cart["total"] > config.BUDGET_RECONFIRM_THRESHOLD,
    }


def place_order(user, confirmation_id):
    if not confirmation_id:
        raise ServiceError("CONFIRMATION_REQUIRED",
                           "place_order requires a confirmation_id from preview_order. Never order without preview.", 400)
    row = conn().execute("SELECT * FROM confirmations WHERE id=?", (confirmation_id,)).fetchone()
    if not row:
        raise ServiceError("CONFIRMATION_INVALID", "Unknown confirmation_id. Call preview_order first.", 400)
    if row["user_id"] != user["id"]:
        raise ServiceError("CONFIRMATION_INVALID", "This confirmation belongs to a different user.", 403)
    if row["used"]:
        raise ServiceError("CONFIRMATION_USED", "This confirmation was already used to place an order.", 400)
    if row["expires_at"] < datetime.now(timezone.utc).isoformat():
        raise ServiceError("CONFIRMATION_EXPIRED", "This confirmation has expired. Call preview_order again.", 400)
    cart = view_cart(user)
    if not cart["items"] or _cart_hash(user, cart) != row["cart_hash"]:
        raise ServiceError("CART_CHANGED", "Your cart changed after preview. Preview the order again before placing it.", 409)
    rest = get_restaurant(cart["restaurant_id"])
    if not rest["is_open"]:
        raise ServiceError("RESTAURANT_CLOSED", f"{rest['name']} is closed and cannot take orders.", 403)
    oid = "ORD-" + secrets.token_urlsafe(6).replace("-", "").replace("_", "")[:8].upper()
    address = user.get("address_line") or f"{user.get('city', 'Bengaluru')} (profile address not set)"
    with db._lock:
        conn().execute("UPDATE confirmations SET used=1 WHERE id=?", (confirmation_id,))
        conn().execute(
            "INSERT INTO orders VALUES (?,?,?,?,?,?,?,?,?,?)",
            (oid, user["id"], cart["restaurant_id"], json.dumps(cart["items"]), cart["total"],
             cart["eta_minutes"], address, 0, "", db.now_iso()))
        conn().execute("DELETE FROM cart_items WHERE user_id=?", (user["id"],))
        conn().commit()
    return track_order(user, oid)


# --- orders / simulator -------------------------------------------------------
def _stage_for(order_row) -> str:
    if order_row["cancelled"]:
        return "CANCELLED"
    placed = datetime.fromisoformat(order_row["placed_at"])
    elapsed = (datetime.now(timezone.utc) - placed).total_seconds()
    idx = min(len(ORDER_STAGES) - 1, int(elapsed // config.sim_tick_seconds()))
    return ORDER_STAGES[idx]


def _order_dict(row, user=None):
    placed = datetime.fromisoformat(row["placed_at"])
    elapsed = (datetime.now(timezone.utc) - placed).total_seconds()
    stage = _stage_for(row)
    stage_idx = ORDER_STAGES.index(stage) if stage in ORDER_STAGES else -1
    history = []
    for i, name in enumerate(ORDER_STAGES):
        at = placed + timedelta(seconds=i * config.sim_tick_seconds())
        history.append({"status": name, "at": at.isoformat(), "reached": stage_idx >= i and not row["cancelled"]})
    return {
        "id": row["id"], "user_id": row["user_id"], "restaurant_id": row["restaurant_id"],
        "restaurant_name": get_restaurant(row["restaurant_id"])["name"] if row["restaurant_id"] else None,
        "items": json.loads(row["items_json"]), "total": row["total"],
        "eta_minutes": row["eta_minutes"], "delivery_address": row["delivery_address"],
        "status": stage, "stage_index": ORDER_STAGES.index(stage) if stage in ORDER_STAGES else -1,
        "placed_at": row["placed_at"], "elapsed_seconds": round(elapsed, 1),
        "cancelled": bool(row["cancelled"]), "cancel_reason": row["cancel_reason"],
        "history": history,
    }


def track_order(user, order_id):
    row = conn().execute("SELECT * FROM orders WHERE id=? AND user_id=?", (order_id, user["id"])).fetchone()
    if not row:
        raise ServiceError("NOT_FOUND", f"Order {order_id} not found for this user.", 404)
    return _order_dict(row, user)


def list_orders(user, limit=20):
    rows = conn().execute("SELECT * FROM orders WHERE user_id=? ORDER BY placed_at DESC LIMIT ?",
                          (user["id"], int(limit))).fetchall()
    return [_order_dict(r, user) for r in rows]


def latest_order(user):
    orders = list_orders(user, limit=1)
    return orders[0] if orders else None


def cancel_order(user, order_id):
    row = conn().execute("SELECT * FROM orders WHERE id=? AND user_id=?", (order_id, user["id"])).fetchone()
    if not row:
        raise ServiceError("NOT_FOUND", f"Order {order_id} not found for this user.", 404)
    order = _order_dict(row, user)
    if order["status"] not in ("PLACED", "ACCEPTED"):
        raise ServiceError("TOO_LATE_TO_CANCEL",
                           f"Order is already {order['status']} and can no longer be cancelled.", 409)
    with db._lock:
        conn().execute("UPDATE orders SET cancelled=1, cancel_reason=? WHERE id=?",
                       ("Cancelled by user", order_id))
        conn().commit()
    return track_order(user, order_id)


# --- preference memory (G2) ----------------------------------------------------
def usual_order(user):
    """Most frequently ordered dish overall, plus the user's favourite restaurant."""
    rows = conn().execute("SELECT items_json, restaurant_id FROM orders WHERE user_id=?", (user["id"],)).fetchall()
    if not rows:
        return None
    counts, rests = {}, {}
    last = {}
    for r in rows:
        rests[r["restaurant_id"]] = rests.get(r["restaurant_id"], 0) + 1
        for item in json.loads(r["items_json"]):
            counts[item["id"]] = counts.get(item["id"], 0) + 1
            last[item["id"]] = item
    best_id = max(counts, key=counts.get)
    dish = last[best_id]
    ok, _, _ = check_dish_for_user(user, dish)
    return {
        "dish": dish, "times_ordered": counts[best_id],
        "restaurant_name": get_restaurant(dish["restaurant_id"])["name"],
        "favourite_restaurant_id": max(rests, key=rests.get),
        "still_safe_for_user": ok, "total_orders": len(rows),
    }
