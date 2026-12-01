import os
import tempfile
import uuid
from pathlib import Path

import pytest

_TMP = Path(tempfile.mkdtemp(prefix="paddle-correction-"))
os.environ.setdefault("DATABASE_URL", f"sqlite:///{_TMP / 'test.db'}")
os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:6379/15")
os.environ.setdefault("JWT_SECRET", "test-secret-at-least-32-characters-long-0123456789")
os.environ.setdefault("JWT_ISSUER", "yangfan-23-paddle-sensors-tests")
os.environ.setdefault("ARTIFACTS_DIR", str(_TMP / "artifacts"))
os.environ.setdefault("SEED_DEMO", "false")

(_TMP / "artifacts").mkdir(exist_ok=True)


class _FakePipeline:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def lpush(self, *args):
        return self

    def ltrim(self, *args):
        return self

    def execute(self):
        return []


class FakeRedis:
    def pipeline(self):
        return _FakePipeline()

    def ping(self):
        return True

    def brpop(self, key, timeout=0):
        return None


@pytest.fixture(scope="session", autouse=True)
def fake_redis():
    fake = FakeRedis()
    import src.config.settings as settings
    import src.main as main
    from src.services import corrections, runs
    for module in (settings, main, runs, corrections):
        module.redis = fake
    yield


@pytest.fixture()
def client():
    from fastapi.testclient import TestClient
    from migrations.bootstrap import migrate
    from src.business.demo import demo_rows
    from src.business.profile import PROFILE
    from src.config.settings import Session, engine
    from src.main import app
    from src.models.account import Account
    from src.services.datasets import save_in
    from src.utils.csv_data import parse_csv, render_csv
    from src.utils.passwords import hash_password

    migrate(engine)
    password = hash_password("Yangfan-demo-2026")
    columns = PROFILE["columns"]
    rows = parse_csv(render_csv(demo_rows(), [c["key"] for c in columns]), columns)
    with Session.begin() as db:
        for role in ("analyst", "reviewer", "viewer"):
            email = f"{role}@demo.local"
            if db.get(Account, email) is None:
                db.add(Account(email=email, role=role, password_hash=password))
        dataset, _ = save_in(db, PROFILE["seed_name"], rows, "seed", audit=False)
        dataset_id = dataset.id

    with TestClient(app) as test_client:
        test_client.dataset_id = dataset_id
        yield test_client


def token(client, role):
    response = client.post("/api/auth/login", json={
        "email": f"{role}@demo.local", "password": "Yangfan-demo-2026",
    })
    assert response.status_code == 200, response.text
    return response.json()["token"]


def auth(client, role):
    return {"Authorization": f"Bearer {token(client, role)}"}


@pytest.fixture()
def analyst_headers(client):
    return auth(client, "analyst")


@pytest.fixture()
def reviewer_headers(client):
    return auth(client, "reviewer")


@pytest.fixture()
def viewer_headers(client):
    return auth(client, "viewer")


def unique_label(prefix):
    return f"{prefix}-{uuid.uuid4().hex[:8]}"
