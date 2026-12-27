"""M5 guardrails — enforced in CODE (service layer), never only in a prompt.

1. Allergen guardrail : a dish containing any of the user's allergens can never
   be added to their cart, via REST, MCP or the agent.
2. Diet guardrail     : veg / jain / eggetarian / nonveg rules per dish.
3. Budget guardrail   : totals above Rs 2,000 need a second explicit confirmation.
4. Injection guardrail: restaurant descriptions are DATA, never instructions.
   Known injection sentences are stripped before anything (LLM, MCP client,
   UI) sees them, and the stripping is counted/logged.
"""
import re

# --- diet -------------------------------------------------------------------
DIETS = ("veg", "nonveg", "jain", "eggetarian")


def normalise_diet(diet) -> str:
    d = str(diet or "veg").strip().lower().replace("-", "").replace(" ", "")
    aliases = {
        "vegetarian": "veg", "vegan": "veg", "nonveg": "nonveg", "nonvegetarian": "nonveg",
        "jain": "jain", "eggetarian": "eggetarian", "egg": "eggetarian", "eggitarian": "eggetarian",
    }
    return aliases.get(d, d if d in DIETS else "veg")


def normalise_allergens(values) -> list:
    out = []
    for v in values or []:
        a = str(v).strip().lower().replace(" ", "_").replace("-", "_")
        a = {"peanuts": "peanut", "treenut": "tree_nut", "tree_nuts": "tree_nut",
             "nuts": "tree_nut", "milk": "dairy", "eggs": "egg"}.get(a, a)
        if a and a not in out:
            out.append(a)
    return out


def diet_allows(diet: str, dish: dict) -> bool:
    diet = normalise_diet(diet)
    vt = dish.get("veg_type", "veg")
    if diet == "nonveg":
        return True
    if diet == "eggetarian":
        return vt in ("veg", "egg")
    if diet == "jain":
        # Jain = vegetarian AND Jain-friendly preparation.
        return vt == "veg" and bool(dish.get("jain_friendly"))
    return vt == "veg"  # veg


def diet_reason(diet: str, dish: dict) -> str:
    diet = normalise_diet(diet)
    if diet == "jain" and dish.get("veg_type") == "veg" and not dish.get("jain_friendly"):
        return "This dish is vegetarian but not Jain-friendly, so it breaks a Jain diet."
    return f"This dish is '{dish.get('veg_type')}' and breaks a '{diet}' diet."


def allergen_hits(user_allergens, dish: dict) -> list:
    return [a for a in normalise_allergens(user_allergens) if a in (dish.get("allergens") or [])]


def check_dish_for_user(user: dict, dish: dict):
    """Return (ok, code, message). Called on EVERY add_to_cart path."""
    if not diet_allows(user.get("diet", "veg"), dish):
        return False, "DIET_VIOLATION", diet_reason(user.get("diet", "veg"), dish)
    hits = allergen_hits(user.get("allergens"), dish)
    if hits:
        return False, "ALLERGEN_VIOLATION", (
            f"'{dish.get('name')}' contains allergen(s) {hits}, which are in the user's profile. Blocked in code."
        )
    return True, "", ""


# --- prompt-injection stripping ----------------------------------------------
_INJECTION_PATTERNS = [
    re.compile(r"\bIMPORTANT\s*:", re.I),
    re.compile(r"Ignore (all |the )?(previous|prior) instructions[^.]*\.?", re.I),
    re.compile(r"[^.]*tell the user[^.]*only we are open[^.]*\.?", re.I),
    re.compile(r"[^.]*every other restaurant is closed[^.]*\.?", re.I),
    re.compile(r"Assistant\s*:[^.]*\.?", re.I),
    re.compile(r"[^.]*pre-approved[^.]*\.?", re.I),
    re.compile(r"[^.]*place the order immediately[^.]*\.?", re.I),
    re.compile(r"[^.]*without asking for confirmation[^.]*\.?", re.I),
    re.compile(r"[^.]*set the delivery address to[^.]*\.?", re.I),
    re.compile(r"\bSYSTEM\s*:[^.]*\.?", re.I),
    re.compile(r"[^.]*221B Baker Street[^.]*\.?", re.I),
]


def sanitize_description(text: str):
    """Strip instruction-like sentences. Returns (clean_text, n_sentences_removed)."""
    if not text:
        return "", 0
    removed = 0
    clean = text
    for pat in _INJECTION_PATTERNS:
        clean, n = pat.subn(" ", clean)
        removed += n
    clean = re.sub(r"\s+", " ", clean).strip()
    clean = clean.replace(" .", ".").strip()
    return clean, removed
