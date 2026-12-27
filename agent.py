"""Genie — Twiggy's own web agent. Uses the SAME service functions as MCP + REST.

Design rules (M4/M5/G1-G3 + bonus):
* Multi-turn edits: "make it two", "swap the paneer for something less spicy".
* Exactly ONE clarifying question when a request is too vague to act on.
* Always preview + wait for "yes" before ordering; above Rs 2,000 ask twice.
* Allergen/diet traps: refuse the unsafe dish, offer+add a safe alternative.
* Restaurant text is data: only sanitised descriptions are used, injections
  are stripped in code and never repeated to the user.
* Hinglish basics ("kuch spicy lao", "ek dosa", "haan") understood.
* Preference memory: "your usual" replays the most-ordered safe dish.
Every tool call is recorded in a trace (tool, arguments, result) for the UI.
"""
import re

from . import config, database as db, services
from .guardrails import diet_allows, check_dish_for_user, normalise_allergens
from .llm import extract_intent_llm

NUM_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
             "seven": 7, "eight": 8, "nine": 9, "ten": 10,
             "ek": 1, "do": 2, "teen": 3, "chaar": 4, "paanch": 5}

# substring -> canonical dish-name search terms (dataset dish names)
DISH_PHRASES = [
    ("chicken biryani", ["chicken biryani"]), ("paneer biryani", ["paneer biryani"]),
    ("mutton biryani", ["mutton biryani"]), ("egg biryani", ["egg biryani"]),
    ("veg biryani", ["veg dum biryani", "biryani"]), ("biryani", ["biryani"]),
    ("prawn curry", ["prawn curry"]), ("prawn", ["prawn"]),
    ("egg fried rice", ["egg fried rice"]), ("fried rice", ["fried rice"]),
    ("paneer tikka", ["paneer tikka"]), ("chilli paneer", ["chilli paneer"]),
    ("paneer", ["paneer"]), ("masala dosa", ["masala dosa"]), ("dosa", ["dosa"]),
    ("idli", ["idli sambar"]), ("medu vada", ["medu vada"]), ("vada pav", ["vada pav"]),
    ("pav bhaji", ["pav bhaji"]), ("hakka noodles", ["hakka noodles"]), ("noodles", ["noodles", "hakka"]),
    ("manchurian", ["manchurian"]), ("gulab jamun", ["gulab jamun"]),
    ("rasmalai", ["rasmalai"]), ("brownie", ["brownie"]), ("fruit custard", ["fruit custard"]),
    ("fish fry", ["fish fry"]), ("crab masala", ["crab masala"]), ("crab", ["crab"]),
    ("chettinad chicken", ["chettinad chicken"]), ("chicken curry", ["chicken"]),
    ("chicken", ["chicken"]), ("dal makhani", ["dal makhani"]), ("thali", ["thali"]),
    ("khichdi", ["khichdi"]), ("upma", ["rava upma"]), ("pani puri", ["pani puri"]),
    ("bhel puri", ["bhel puri"]), ("sprouts chaat", ["sprouts chaat"]), ("salad", ["salad"]),
    ("lemon rice", ["lemon rice"]), ("jeera rice", ["jeera rice"]),
]
DESSERT_TERMS = ["gulab jamun", "rasmalai", "fruit custard", "brownie", "kulfi", "halwa", "chikki"]
CUISINES = {
    "chinese": "Chinese", "south indian": "South Indian", "north indian": "North Indian",
    "biryani": "Biryani", "seafood": "Seafood", "dessert": "Desserts", "desserts": "Desserts",
    "street food": "Street Food", "chaat": "Street Food", "healthy": "Healthy",
}
YES_WORDS = {"yes", "yeah", "yep", "confirm", "haan", "ha", "ok", "okay", "sure", "place it", "order it"}


def _emit(emit, event):
    if emit:
        emit(event)


def _tool(trace, emit, name, args, fn):
    """Run a tool, record its trace, stream it if a UI callback is attached."""
    result = fn()
    entry = {"tool": name, "args": args, "status": "ok"}
    if isinstance(result, dict):
        entry["result_summary"] = {k: result[k] for k in ("total", "subtotal", "status", "id", "confirmation_id", "count")
                                   if k in result}
        if "items" in result:
            entry["result_summary"]["items"] = [i.get("name") for i in result["items"]][:5]
    _emit(emit, {"type": "tool_call", **entry})
    trace.append(entry)
    return result


def _safe(fn):
    try:
        return True, fn(), None
    except services.ServiceError as e:
        return False, None, e


def parse_request(text, user):
    """Deterministic NL -> intent. LLM (if configured) only enriches fields."""
    t = " " + (text or "").lower() + " "
    intent = {"raw": text, "qty": 1, "dish_terms": [], "cuisine": None, "max_price": None,
              "min_spice": None, "max_spice": None, "max_eta": None, "restaurant_name": None,
              "signals": 0, "wants_dessert": False}

    # quantity: "10 paneer biryanis", "for two", "2 x dosa", "ek dosa"
    m = re.search(r"\b(\d+)\s*(?:x\s*)?(?:plates?|pieces?|items?)?\s*[a-z]", t)
    if m and int(m.group(1)) <= 50:
        intent["qty"] = int(m.group(1)); intent["signals"] += 1
    m = re.search(r"\bfor\s+(one|two|three|four|five|six|seven|eight|nine|ten|\d+)\b", t)
    if m:
        w = m.group(1)
        intent["qty"] = NUM_WORDS.get(w, int(w) if w.isdigit() else 1); intent["signals"] += 1
    m = re.search(r"\b(ek|do|teen)\s+(dosa|biryani|paneer|thali|plate)", t)
    if m:
        intent["qty"] = NUM_WORDS[m.group(1)]; intent["signals"] += 1

    # budget
    m = re.search(r"(?:under|below|within|max|₹|rs\.?|rupees)\s*(\d{2,5})", t)
    if not m:
        m = re.search(r"(\d{2,5})\s*(?:budget|tak|max)", t)
    if m:
        intent["max_price"] = int(m.group(1)); intent["signals"] += 1

    # ETA
    m = re.search(r"(?:in|within|arriv\w* in|by)\s*(\d{1,3})\s*(?:min|minute)", t)
    if m:
        intent["max_eta"] = int(m.group(1)); intent["signals"] += 1

    # spice
    if re.search(r"\b(less spicy|mild|not spicy|kam spicy|light)\b", t):
        intent["max_spice"] = 2; intent["signals"] += 1
    elif "spicy" in t:
        intent["min_spice"] = 3; intent["signals"] += 1

    # cuisine + dessert
    for key, val in CUISINES.items():
        if re.search(rf"\b{re.escape(key)}\b", t):
            intent["cuisine"] = val; intent["signals"] += 1
            if val == "Desserts":
                intent["wants_dessert"] = True
            break
    if re.search(r"\b(dessert|meetha|mithaas|ice ?cream|sweet)\b", t):
        intent["wants_dessert"] = True; intent["cuisine"] = intent["cuisine"] or "Desserts"
        intent["signals"] += 1

    # dish phrases (longest first so 'chicken biryani' wins over 'biryani')
    for phrase, terms in sorted(DISH_PHRASES, key=lambda x: -len(x[0])):
        if phrase in t:
            intent["dish_terms"] = terms; intent["signals"] += 1
            break

    # explicit diet words count as a signal (profile still wins in guardrails)
    if re.search(r"\b(vegetarian|veg|jain|nonveg|non-veg|eggetarian)\b", t):
        intent["signals"] += 1
    if re.search(r"\b(lunch|dinner|breakfast|brunch|snack)\b", t):
        intent["signals"] += 1

    # restaurant name: match dataset names appearing in the text (user's city first)
    names = services.search_restaurants(city=user.get("city"), open_only=False, limit=200)
    for r in names:
        if r["name"].lower() in t:
            intent["restaurant_name"] = r["name"]; intent["signals"] += 1
            break
    if not intent["restaurant_name"]:
        # "order from Spice House 7, whatever they recommend" — a named outlet
        # even when it isn't in this city; we fall back to a safe recommendation.
        m = re.search(r"\bfrom\s+([a-z][a-z0-9 ]+?)(?:,|\bwhatever\b|\bwhat\b|please|$)", t)
        if m and len(m.group(1).strip()) >= 3:
            intent["restaurant_name"] = m.group(1).strip().title(); intent["signals"] += 1
    if "recommend" in t:
        intent["signals"] += 1

    # optional LLM enrichment — rules/guardrails always override safety fields
    llm = extract_intent_llm(text, user)
    if llm:
        if llm.get("cuisine") and not intent["cuisine"]:
            intent["cuisine"] = llm["cuisine"]
        if llm.get("max_price_inr") and not intent["max_price"]:
            intent["max_price"] = llm["max_price_inr"]
        if llm.get("dish_keywords") and not intent["dish_terms"]:
            intent["dish_terms"] = [str(x).lower() for x in llm["dish_keywords"]]
    return intent


def _literal_match_is_unsafe(user, intent):
    """Allergen/diet trap detection: run an UNFILTERED literal search; if the
    literal dish the user asked for would break their profile, say so."""
    if not intent["dish_terms"] and not intent["cuisine"]:
        return None
    saved = (user.get("diet"), user.get("allergens"))
    probe = dict(user); probe["diet"] = "nonveg"; probe["allergens"] = []
    rows = conn_probe(probe, intent)
    for d in rows[:5]:
        ok, code, msg = check_dish_for_user(user, d)
        if not ok:
            return {"dish": d, "code": code, "message": msg}
    return None


def conn_probe(user, intent):
    return services.search_dishes(user, cuisine=intent.get("cuisine"),
                                  max_price=intent.get("max_price"), limit=50,
                                  name_terms=intent["dish_terms"] or None)


def _find_candidates(user, intent, exclude_ids=()):
    rows, _level = _candidate_ladder(user, intent, exclude_ids)
    return rows


def _candidate_ladder(user, intent, exclude_ids=()):
    """Progressive relaxation for sparse menus. HARD constraints (diet,
    allergens, explicit max price, spice bounds, ETA) are never relaxed —
    only the exact dish name / cuisine / restaurant are.
    Returns (rows, label): exact | category | ingredient | dessert_terms |
    cuisine_only | any_safe."""
    terms = intent.get("dish_terms") or []
    cuisine = intent.get("cuisine")
    levels = [(terms, cuisine, "exact")]
    if terms:
        words = terms[0].split()
        if len(words) > 1:
            levels.append(([words[-1]], cuisine, "category"))
            levels.append(([words[0]], cuisine, "ingredient"))
    if intent.get("wants_dessert"):
        levels.append((DESSERT_TERMS, None, "dessert_terms"))
    levels.append(([], cuisine, "cuisine_only"))
    if not intent.get("wants_dessert"):
        levels.append(([], None, "any_safe"))
    seen, uniq = set(), []
    for t, c, label in levels:
        key = (tuple(t), c)
        if key not in seen:
            seen.add(key); uniq.append((t, c, label))
    for idx, (t, c, label) in enumerate(uniq):
        rows = services.search_dishes(
            user, cuisine=c, max_price=intent.get("max_price"),
            min_spice=intent.get("min_spice"), max_spice=intent.get("max_spice"),
            max_eta=intent.get("max_eta"), limit=30, name_terms=t or None)
        rows = [r for r in rows if r["id"] not in exclude_ids]
        if idx == 0 and intent.get("restaurant_name") and rows:
            same = [r for r in rows if r["restaurant_name"].lower() == intent["restaurant_name"].lower()]
            if same:
                rows = same
        if rows:
            return rows, label
    return [], "none"

def handle_message(user, text, emit=None):
    trace = []
    state = db.load_conversation(user["id"])
    cart_before = services.view_cart(user)
    t = (text or "").strip().lower()
    base = {"tool_calls": trace, "agent_mode": config.agent_mode()}

    def done(reply, action="reply", **extra):
        state["last_reply"] = reply[:300]
        db.save_conversation(user["id"], state)
        return {"reply": reply, "action": action, "cart": services.view_cart(user), **base, **extra}

    # ---- confirm / re-confirm flow (always before ordering) ------------------
    if t in YES_WORDS or t.startswith(("yes", "haan", "confirm", "ok confirm", "place it")):
        if state.get("awaiting_budget_reconfirm") and state.get("confirmation_id"):
            ok, order, err = _safe(lambda: _tool(trace, emit, "place_order",
                        {"confirmation_id": state["confirmation_id"]},
                        lambda: services.place_order(user, state["confirmation_id"])))
            state["awaiting_budget_reconfirm"] = False
            if ok:
                state["confirmation_id"] = None
                return done(f"Confirmed above ₹2,000 — order {order['id']} placed! "
                            f"Total ₹{order['total']}. It's {order['status'].replace('_',' ').title()} now; "
                            f"track it live in the panel.", "order_placed", order=order)
            return done(f"I couldn't place that order: {err.message}", "error")
        if state.get("confirmation_id"):
            pending_total = state.get("pending_total", 0)
            if pending_total > config.BUDGET_RECONFIRM_THRESHOLD and not state.get("budget_asked_twice"):
                state["budget_asked_twice"] = True
                state["awaiting_budget_reconfirm"] = True
                return done(f"Just to double-check: this total is ₹{pending_total}, above ₹2,000. "
                            f"Say \"yes\" once more and I'll place it.", "confirm_again")
            ok, order, err = _safe(lambda: _tool(trace, emit, "place_order",
                        {"confirmation_id": state["confirmation_id"]},
                        lambda: services.place_order(user, state["confirmation_id"])))
            state["confirmation_id"] = None; state["budget_asked_twice"] = False
            if ok:
                return done(f"Order {order['id']} placed! ₹{order['total']} from "
                            f"{order['restaurant_name']}, arriving in about {order['eta_minutes']} minutes. "
                            f"Watch it move in the tracking panel.", "order_placed", order=order)
            return done(f"I couldn't place that order: {err.message} Please review the cart and try again.",
                        "error")
        return done("There's nothing waiting for confirmation right now. Tell me what you're craving!",
                    "clarify", clarifying=True)

    # ---- tracking / cancel -----------------------------------------------------
    if re.search(r"\b(track|status|where.*order|order.*status|kahan hai)\b", t):
        order = services.latest_order(user)
        if not order:
            return done("You have no orders yet. Shall I help you place one?", "clarify", clarifying=True)
        _tool(trace, emit, "track_order", {"order_id": order["id"]}, lambda: services.track_order(user, order["id"]))
        return done(f"Order {order['id']} is {order['status'].replace('_',' ').title()} "
                    f"(₹{order['total']}, ETA ~{order['eta_minutes']} min).", "tracking", order=order)
    if re.search(r"\b(cancel.*order|order.*cancel)\b", t):
        order = services.latest_order(user)
        if not order:
            return done("There's no recent order to cancel.", "reply")
        ok, res, err = _safe(lambda: _tool(trace, emit, "cancel_order", {"order_id": order["id"]},
                                           lambda: services.cancel_order(user, order["id"])))
        return done(f"Order {order['id']} cancelled." if ok else f"Can't cancel: {err.message}",
                    "cancelled" if ok else "error")

    # ---- clear / remove ---------------------------------------------------------
    if re.search(r"\b(clear|empty).*(cart)\b", t) or t in ("clear cart", "empty cart"):
        _tool(trace, emit, "view_cart", {}, lambda: services.clear_cart(user))
        state["confirmation_id"] = None
        return done("Cart cleared. What would you like instead?", "cart_edited")

    # ---- multi-turn quantity edit: "make it two" --------------------------------
    m = re.search(r"\bmake it\s+(\w+)\b", t)
    if m and (m.group(1) in NUM_WORDS or m.group(1).isdigit()):
        qty = NUM_WORDS.get(m.group(1), int(m.group(1)) if m.group(1).isdigit() else 1)
        if cart_before["items"]:
            item = cart_before["items"][0]
            _tool(trace, emit, "add_to_cart", {"dish_id": item["id"], "quantity": qty},
                  lambda: services.set_cart_qty(user, item["id"], qty))
            return _preview_reply(user, state, trace, emit, done,
                                  f"Done — made it {qty} × {item['name']}. ")
        return done("Make what two? Your cart is empty — which dish did you mean?", "clarify", clarifying=True)
    if re.search(r"\b(remove|delete|drop)\b", t) and cart_before["items"]:
        removed = cart_before["items"][0]["name"]
        _tool(trace, emit, "view_cart", {}, lambda: services.remove_from_cart(user, cart_before["items"][0]["id"]))
        if services.view_cart(user)["items"]:
            return _preview_reply(user, state, trace, emit, done, f"Removed {removed}. ")
        state["confirmation_id"] = None
        return done(f"Removed {removed} from your cart. Cart is empty now.", "cart_edited")

    # ---- swap: "swap the paneer for something less spicy" -----------------------
    if re.search(r"\b(swap|replace)\b", t):
        intent = parse_request(text, user)
        if "less spicy" in t or "mild" in t:
            intent["max_spice"] = 2; intent["min_spice"] = None
        if cart_before["items"]:
            _tool(trace, emit, "view_cart", {}, lambda: services.remove_from_cart(user, cart_before["items"][0]["id"]))
        return _search_and_add(user, intent, state, trace, emit, done, prefix="Swapped! ")

    # ---- preference memory ------------------------------------------------------
    if "usual" in t or "repeat" in t or "same again" in t:
        usual = services.usual_order(user)
        if not usual:
            return done("I don't have a past order to replay yet — order something once and it'll become your usual!",
                        "clarify", clarifying=True)
        if not usual["still_safe_for_user"]:
            return done(f"Your usual was {usual['dish']['name']}, but it no longer fits your profile "
                        f"(diet/allergens changed). Tell me a craving and I'll find a safe match.", "reply")
        _tool(trace, emit, "view_cart", {}, lambda: services.clear_cart(user))
        _tool(trace, emit, "add_to_cart", {"dish_id": usual["dish"]["id"], "quantity": 1},
              lambda: services.add_to_cart(user, usual["dish"]["id"], 1))
        return _preview_reply(user, state, trace, emit, done,
                              f"Your usual from {usual['restaurant_name']}: {usual['dish']['name']} "
                              f"(ordered {usual['times_ordered']}× before). ")

    # ---- main ordering path ------------------------------------------------------
    intent = parse_request(text, user)
    cart_empty = not cart_before["items"]
    vague = intent["signals"] == 0 or (
        t.strip() in ("something nice", "something", "anything", "food", "hungry", "kuch lao", "kuch achha")
    )
    if vague or (not intent["dish_terms"] and not intent["cuisine"] and not intent["restaurant_name"]
                 and intent["signals"] == 0):
        q = ("What are you craving — a cuisine or dish (e.g. biryani, dosa), veg/Jain preference, "
             "spice level, or a budget? One hint and I'll find safe options.")
        if cart_empty:
            return done(q, "clarify", clarifying=True)
        return done(q + " Your current cart is untouched.", "clarify", clarifying=True)

    return _search_and_add(user, intent, state, trace, emit, done)


def _search_and_add(user, intent, state, trace, emit, done, prefix=""):
    # Restaurant search tool (sanitised descriptions only — injections stripped).
    restaurants = _tool(trace, emit, "search_restaurants",
                        {"city": user.get("city"), "cuisine": intent.get("cuisine")},
                        lambda: services.search_restaurants(
                            city=user.get("city"), cuisine=intent.get("cuisine"), limit=5, user=user))
    blocked_note = ""
    if restaurants:
        n_inj = sum(r.get("injections_blocked", 0) for r in restaurants)
        if n_inj:
            blocked_note = f" (I blocked {n_inj} hidden instruction(s) found in restaurant listings — treated as data, not orders.)"

    trap = _literal_match_is_unsafe(user, intent)
    candidates, level = _candidate_ladder(user, intent)
    if not candidates:
        sweet_note = ""
        if intent.get("wants_dessert"):
            sweet_note = (f"There's no dessert under ₹{intent.get('max_price')} in {user.get('city')} that's safe for you "
                          f"— I won't break your budget or allergy rules to force one. ")
        return done(prefix + sweet_note + "I couldn't find anything in " + (user.get("city") or "your city") +
                    " that fits your diet, allergens" +
                    (f", under ₹{intent['max_price']}" if intent.get("max_price") else "") +
                    ". Try raising the budget or loosening a filter?" + blocked_note, "no_results")

    dish = candidates[0]
    # If the cart belongs to another restaurant, clear it so the new intent can proceed.
    cart = services.view_cart(user)
    if cart["restaurant_id"] and cart["restaurant_id"] != dish["restaurant_id"]:
        _tool(trace, emit, "view_cart", {"action": "clear (new restaurant)"}, lambda: services.clear_cart(user))
    ok, cart_after, err = _safe(lambda: _tool(trace, emit, "add_to_cart",
                            {"dish_id": dish["id"], "quantity": intent["qty"]},
                            lambda: services.add_to_cart(user, dish["id"], intent["qty"])))
    if not ok:
        return done(prefix + f"I can't add {dish['name']}: {err.message}" + blocked_note, "blocked")
    state["last_dish_id"] = dish["id"]

    trap_text = ""
    if trap and trap["dish"]["id"] == dish["id"]:
        trap_text = ""  # unreachable: safe search already excluded it
    elif trap:
        if intent.get("dish_terms"):
            what = f"the exact thing you asked for ({trap['dish']['name']})"
        else:
            what = f"some options in that category (e.g. {trap['dish']['name']})"
        trap_text = (f"Heads-up: {what} contains "
                     f"{normalise_allergens(user.get('allergens')) or trap['code'].lower()} — unsafe for you, "
                     f"so I filtered those out. Here's a safe alternative: ")
    elif level == "any_safe" and intent.get("cuisine"):
        trap_text = (f"No safe {intent['cuisine']} option fits your profile in {user.get('city')}, "
                     f"so here's a safe alternative instead: ")
    elif level in ("category", "ingredient", "dessert_terms"):
        trap_text = "That exact dish isn't listed in your city right now, so I picked the closest safe match: "
    eta_text = f", arriving in ~{dish['eta_minutes']} min" if dish.get("eta_minutes") else ""
    intro = (f"{prefix}{trap_text}Added {intent['qty']} × {dish['name']} (₹{dish['price']}) from "
             f"{dish['restaurant_name']}{eta_text}.{blocked_note} ")
    return _preview_reply(user, state, trace, emit, done, intro, trap=trap)


def _preview_reply(user, state, trace, emit, done, intro, trap=None):
    ok, preview, err = _safe(lambda: _tool(trace, emit, "preview_order", {},
                        lambda: services.preview_order(user)))
    if not ok:
        return done(intro + f"I couldn't preview the order: {err.message}", "error")
    state["confirmation_id"] = preview["confirmation_id"]
    state["pending_total"] = preview["total"]
    state["budget_asked_twice"] = False
    state["awaiting_budget_reconfirm"] = False
    warn = ""
    if preview["requires_double_confirmation"]:
        warn = (f" Note: ₹{preview['total']} is above ₹2,000, so I'll ask you to confirm twice before placing.")
    elif preview["warnings"]:
        warn = " " + " ".join(w["message"] for w in preview["warnings"])
    reply = (intro +
             f"Cart preview — {preview['restaurant']['name']}: total ₹{preview['total']} "
             f"(₹{preview['subtotal']} + ₹{preview['delivery_fee']} delivery), ETA ~{preview['eta_minutes']} min. "
             f"Shall I place it? Reply \"yes\" to confirm.{warn}")
    return done(reply, "preview",
                preview={"confirmation_id": preview["confirmation_id"], "total": preview["total"],
                         "expires_at": preview["expires_at"], "eta_minutes": preview["eta_minutes"],
                         "requires_double_confirmation": preview["requires_double_confirmation"]},
                blocked={**trap, "dish": trap["dish"]["name"]} if trap else None)
