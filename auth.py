"""Password hashing (PBKDF2-HMAC-SHA256, stdlib only) + FastAPI auth dependency."""
import hashlib
import hmac
import secrets

from fastapi import Depends, Header, HTTPException

from . import database as db

_ITERATIONS = 200_000


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, _ITERATIONS)
    return f"{salt.hex()}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        salt_hex, hash_hex = stored.split("$", 1)
        dk = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt_hex), _ITERATIONS)
        return hmac.compare_digest(dk.hex(), hash_hex)
    except Exception:
        return False


def get_current_user(authorization: str | None = Header(default=None)) -> dict:
    user = db.user_by_token(_bearer(authorization))
    if not user:
        raise HTTPException(status_code=401, detail="Missing or invalid bearer token. Log in or POST /api/eval/token.")
    return user


def get_optional_user(authorization: str | None = Header(default=None)):
    return db.user_by_token(_bearer(authorization))


def _bearer(value) -> str:
    if not value:
        return ""
    return value[7:].strip() if value.lower().startswith("bearer ") else value.strip()
