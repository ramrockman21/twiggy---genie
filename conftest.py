import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))
os.environ.setdefault("TWIGGY_DB_PATH", ":memory:")
os.environ.setdefault("SIM_TICK_SECONDS", "1")

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import database as db  # noqa: E402
from app.main import app  # noqa: E402


@pytest.fixture(scope="module")
def client():
    db.reset_for_tests(":memory:")
    with TestClient(app) as c:
        yield c


@pytest.fixture()
def fresh_user(client):
    def make(diet="veg", allergens=None, city="Bengaluru", budget=500):
        r = client.post("/api/eval/token", json={
            "diet": diet, "allergens": allergens or [], "city": city, "budget": budget})
        assert r.status_code == 200, r.text
        token = r.json()["token"]
        return {"Authorization": f"Bearer {token}"}, token
    return make
