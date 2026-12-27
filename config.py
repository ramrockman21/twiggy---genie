"""Central configuration. Every value can be overridden by an environment variable,
which is how tests / evaluators get a fast simulator and an isolated database."""
import os
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _get(name: str, default: str) -> str:
    return os.environ.get(name, default)


def db_path() -> Path:
    raw = _get("TWIGGY_DB_PATH", "")
    if raw:
        return Path(raw)
    return PROJECT_ROOT / "data" / "twiggy.db"


def data_dir() -> Path:
    return Path(_get("TWIGGY_DATA_DIR", str(PROJECT_ROOT / "data")))


def sim_tick_seconds() -> float:
    """Seconds between order lifecycle stages (PLACED -> ... -> DELIVERED)."""
    try:
        return max(0.5, float(_get("SIM_TICK_SECONDS", "8")))
    except ValueError:
        return 8.0


def confirm_ttl_seconds() -> int:
    try:
        return max(30, int(_get("CONFIRM_TTL_SECONDS", "300")))
    except ValueError:
        return 300


def token_ttl_days() -> int:
    try:
        return int(_get("TOKEN_TTL_DAYS", "7"))
    except ValueError:
        return 7


# Optional LLM (OpenAI-compatible). Empty = built-in rule agent, which needs no key.
LLM_API_KEY = _get("LLM_API_KEY", "") or _get("GROQ_API_KEY", "") or _get("OPENAI_API_KEY", "") or _get("OPENROUTER_API_KEY", "")
LLM_BASE_URL = _get("LLM_BASE_URL", "https://api.groq.com/openai/v1")
LLM_MODEL = _get("LLM_MODEL", "llama-3.3-70b-versatile")


def agent_mode() -> str:
    return "llm-assisted" if LLM_API_KEY else "rules"


BUDGET_RECONFIRM_THRESHOLD = 2000  # M5: ask again above Rs 2,000
FREE_DELIVERY_ABOVE = 499
DELIVERY_FEE = 40
