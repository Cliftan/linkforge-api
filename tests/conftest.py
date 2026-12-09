"""Test setup: SQLite in-memory DB, no Redis, no API key.

Environment must be set before importing the app, because settings
are read at import time.
"""
import os

os.environ["DATABASE_URL"] = "sqlite:///:memory:"
os.environ["REDIS_URL"] = "redis://localhost:6390/0"  # nothing listens here
os.environ["API_KEY"] = ""
os.environ["BASE_URL"] = "http://testserver"

import pytest
from fastapi.testclient import TestClient

from app.database import Base, get_engine, reset_engine
from app.main import create_app
from app.rate_limit import create_limiter, redirect_limiter
from app.services import cache


@pytest.fixture()
def client():
    reset_engine()
    cache.clear()
    create_limiter.reset()
    redirect_limiter.reset()
    Base.metadata.create_all(bind=get_engine())
    app = create_app()
    with TestClient(app) as test_client:
        yield test_client
    Base.metadata.drop_all(bind=get_engine())
    cache.clear()
    create_limiter.reset()
    redirect_limiter.reset()


@pytest.fixture()
def make_link(client):
    def _make(url="https://example.com/some/page", **kwargs):
        resp = client.post("/api/links", json={"url": url, **kwargs})
        assert resp.status_code == 201, resp.text
        return resp.json()

    return _make
