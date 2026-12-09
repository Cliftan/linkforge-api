"""Tests for LinkForge API: create, redirect, stats, errors, limits."""
import time

from app.rate_limit import create_limiter


def test_create(client):
    resp = client.post("/api/links", json={"url": "https://example.com/hello"})
    assert resp.status_code == 201, resp.text
    data = resp.json()
    assert len(data["code"]) == 6
    assert data["original_url"] == "https://example.com/hello"
    assert data["short_url"].endswith("/" + data["code"])
    assert data["click_count"] == 0
    assert data["expires_at"] is None


def test_create_with_expiry(client):
    resp = client.post(
        "/api/links", json={"url": "https://example.com/x", "expires_in_days": 7}
    )
    assert resp.status_code == 201
    assert resp.json()["expires_at"] is not None


def test_redirect_and_click_logging(client, make_link):
    link = make_link()
    resp = client.get(f"/{link['code']}", follow_redirects=False)
    assert resp.status_code == 307
    assert resp.headers["location"] == "https://example.com/some/page"
    # Background click logging runs before TestClient returns; poll briefly.
    stats = None
    for _ in range(20):
        stats = client.get(f"/api/links/{link['code']}/stats").json()
        if stats["total_clicks"] >= 1:
            break
        time.sleep(0.05)
    assert stats["total_clicks"] == 1

    # Second redirect hits the Redis/memory cache path.
    resp = client.get(f"/{link['code']}", follow_redirects=False)
    assert resp.status_code == 307


def test_stats(client, make_link):
    link = make_link()
    for _ in range(3):
        client.get(f"/{link['code']}", follow_redirects=False)
    stats = None
    for _ in range(20):
        stats = client.get(f"/api/links/{link['code']}/stats").json()
        if stats["total_clicks"] >= 3:
            break
        time.sleep(0.05)
    assert stats["total_clicks"] == 3
    assert len(stats["clicks_by_day"]) == 30
    today = [d for d in stats["clicks_by_day"] if d["clicks"] > 0]
    assert len(today) == 1 and today[0]["clicks"] == 3
    assert isinstance(stats["top_referrers"], list)
    assert isinstance(stats["top_user_agents"], list)


def test_custom_alias_collision(client, make_link):
    first = make_link(custom_alias="my-link")
    assert first["code"] == "my-link"
    resp = client.post(
        "/api/links",
        json={"url": "https://example.com/other", "custom_alias": "my-link"},
    )
    assert resp.status_code == 409


def test_invalid_url(client):
    for bad in ["not-a-url", "ftp://example.com/file", ""]:
        resp = client.post("/api/links", json={"url": bad})
        assert resp.status_code in (400, 422), (bad, resp.text)
    resp = client.post(
        "/api/links", json={"url": "https://example.com", "custom_alias": "bad alias!"}
    )
    assert resp.status_code in (400, 422)


def test_expired(client, make_link):
    make_link(custom_alias="old-link")
    # Expire it directly in the DB.
    from app.database import get_session_factory
    from app.models import Link

    db = get_session_factory()()
    row = db.query(Link).filter(Link.code == "old-link").first()
    from datetime import datetime, timedelta, timezone

    row.expires_at = datetime.now(timezone.utc) - timedelta(days=1)
    db.commit()
    db.close()
    # Clear the cache so the expired row is re-read from the DB.
    from app.services import cache

    cache.clear()
    resp = client.get("/old-link", follow_redirects=False)
    assert resp.status_code == 410


def test_rate_limit(client):
    create_limiter.limit = 3
    create_limiter.reset()
    try:
        for i in range(3):
            resp = client.post("/api/links", json={"url": f"https://example.com/{i}"})
            assert resp.status_code == 201, resp.text
        resp = client.post("/api/links", json={"url": "https://example.com/blocked"})
        assert resp.status_code == 429
        assert "Retry-After" in resp.headers
    finally:
        create_limiter.limit = 60
        create_limiter.reset()


def test_list_pagination(client, make_link):
    for i in range(5):
        make_link(url=f"https://example.com/page/{i}")
    resp = client.get("/api/links?limit=2&offset=0")
    assert resp.status_code == 200
    assert len(resp.json()) == 2
    resp = client.get("/api/links?limit=2&offset=2")
    assert len(resp.json()) == 2
    resp = client.get("/api/links?limit=100")
    assert len(resp.json()) == 5
    # Newest first.
    assert resp.json()[0]["original_url"] == "https://example.com/page/4"


def test_delete(client, make_link):
    make_link(custom_alias="to-delete")
    resp = client.delete("/api/links/to-delete")
    assert resp.status_code == 204
    assert client.get("/api/links/to-delete").status_code == 404
    assert client.get("/to-delete", follow_redirects=False).status_code == 404


def test_get_unknown_and_health(client):
    assert client.get("/api/links/nope").status_code == 404
    assert client.get("/nope", follow_redirects=False).status_code == 404
    health = client.get("/health")
    assert health.status_code == 200
    assert health.json()["status"] == "ok"
    assert health.json()["db"] == "ok"
    # No Redis server in tests, so redis is reported unavailable.
    assert health.json()["redis"] == "unavailable"


def test_api_key_auth(client, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "api_key", "secret123")
    resp = client.post("/api/links", json={"url": "https://example.com/secure"})
    assert resp.status_code == 401
    resp = client.post(
        "/api/links",
        json={"url": "https://example.com/secure"},
        headers={"X-API-Key": "secret123"},
    )
    assert resp.status_code == 201
    code = resp.json()["code"]
    resp = client.delete(f"/api/links/{code}")
    assert resp.status_code == 401
    resp = client.delete(f"/api/links/{code}", headers={"X-API-Key": "secret123"})
    assert resp.status_code == 204
