# LinkForge API

A scalable URL shortener + analytics API built with **FastAPI, PostgreSQL,
Redis, SQLAlchemy 2.0, Alembic, Docker, and GitHub Actions**.

Create a short link, get a fast cached redirect, and see where the clicks
came from — with rate limiting, API-key auth for writes, and click
analytics, all covered by tests.

![CI](https://github.com/Cliftan/linkforge-api/actions/workflows/ci.yml/badge.svg)

## API

| Method | Endpoint | Auth | Description |
| --- | --- | --- | --- |
| `GET` | `/health` | — | `{"status":"ok","db":"ok","redis":"ok"}` |
| `POST` | `/api/links` | API key* | Create a short link |
| `GET` | `/api/links` | — | List links, `?limit=20&offset=0` (max 100), newest first |
| `GET` | `/api/links/{code}` | — | Link details + total clicks |
| `GET` | `/api/links/{code}/stats` | — | Total clicks, clicks by day (30 days), top referrers / user-agents |
| `DELETE` | `/api/links/{code}` | API key* | Delete a link and its clicks |
| `GET` | `/{code}` | — | 307 redirect to the original URL (404 unknown, 410 expired) |

\* If `API_KEY` is set, writes require header `X-API-Key: <key>` (401
otherwise). If it is unset, writes are open — the local-dev default.

Create a link:

```bash
curl -X POST http://localhost:8000/api/links \
  -H 'Content-Type: application/json' \
  -d '{"url": "https://example.com/a/very/long/page", "custom_alias": "my-link", "expires_in_days": 30}'
# {"id":1,"code":"my-link","short_url":"http://localhost:8000/my-link",
#  "original_url":"https://example.com/a/very/long/page","created_at":"...","expires_at":"...","click_count":0}
```

Errors: `400/422` invalid URL or alias, `401` bad API key, `404` unknown
code, `409` alias already taken, `410` expired link, `429` rate limited
(with a `Retry-After` header).

## Quickstart

### Docker (recommended — real Postgres + Redis)

```bash
docker compose up --build
# API at http://localhost:8000, docs at http://localhost:8000/docs
```

### Local (SQLite + in-memory cache, no Docker needed)

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # optional; defaults already work locally
uvicorn app.main:app --reload
```

Local dev falls back gracefully: SQLite when Postgres is unavailable,
and an in-memory cache / rate limiter when Redis is unavailable. The
same code paths run in both modes, so tests pass without Docker.

## Environment variables

| Variable | Default | Description |
| --- | --- | --- |
| `DATABASE_URL` | `sqlite:///./linkforge.db` | Postgres URL in production, e.g. `postgresql+psycopg2://user:pass@host:5432/db` |
| `REDIS_URL` | `redis://localhost:6379/0` | Redis for cache + rate limiting |
| `BASE_URL` | `http://localhost:8000` | Public base used to build `short_url` |
| `API_KEY` | _(empty)_ | If set, required as `X-API-Key` for POST/DELETE |

## Architecture

```
Client
  |
  v
FastAPI (uvicorn) -- rate limit per IP (Redis sliding window / memory fallback)
  |                    |
  |                    +-- Redis cache (cache-aside for redirects)
  |                    |
  +-- Postgres (SQLAlchemy 2.0) -- links + clicks tables
  |
  +-- BackgroundTasks: click logging (redirect never waits on the write)
```

- `app/main.py` — app factory, `/health`, router wiring
- `app/config.py` — settings from env (`pydantic-settings`)
- `app/database.py` — engine / session factory, SQLite fallback
- `app/models.py` — `Link`, `Click`
- `app/schemas.py` — Pydantic v2 request/response models
- `app/services.py` — base62 code generation, Redis cache (+ memory fallback)
- `app/rate_limit.py` — sliding-window limiter (Redis sorted set / memory)
- `app/auth.py` — API-key dependency
- `app/routers/links.py` — CRUD + stats; `app/routers/redirect.py` — 307 redirect
- `alembic/` — migrations (0001 creates `links` + `clicks`); `alembic upgrade head` runs on container start

## Design decisions

- **Why Postgres over SQLite:** SQLite is fine for one process, but it
  serialises writes and cannot serve concurrent API traffic. Postgres
  gives real concurrent writes, proper indexes, and a migration story
  via Alembic. SQLite stays as a local/test fallback, not the target.
- **Why Redis cache-aside:** redirects are the hot path and the most
  latency-sensitive call. `GET /{code}` checks Redis first, falls back
  to Postgres on a miss, then populates the cache (TTL 1h, or until the
  link expires, whichever is sooner). The cached payload carries the
  link id, so a cache hit needs no database query at all.
- **Why Redis sliding-window rate limiting:** fixed windows let a burst
  straddle a boundary and double the effective rate. A sorted set of
  request timestamps, pruned to the window, counts exactly the last
  60s. Limits: 60 creates/min and 100 redirects/min per IP.
- **Why background click logging:** a redirect should be as fast as
  possible. The click is recorded with FastAPI `BackgroundTasks` after
  the 307 is sent, in a fresh session, so a slow write can never slow
  down (or fail) a redirect.
- **Collision handling:** codes are random 6-char base62
  (`62^6 ≈ 56B` possibilities). Generation checks the DB, retries on
  collision, and the unique index on `code` is the final guard — a
  concurrent insert race surfaces as a 409, not a duplicate.
- **Indexes:** unique index on `links.code` (lookup + uniqueness),
  index on `links.created_at` (newest-first listing), composite index
  on `clicks(link_id, clicked_at)` (stats queries).

## System design notes (for interviews)

- **Scale:** the redirect path is one cache lookup; Postgres is only
  hit on a cache miss. Click writes are async and append-only, so they
  scale independently of reads. If traffic grew, the next steps would
  be: read replicas for stats, sharding clicks by `link_id`, and a
  dedicated analytics store for the by-day aggregation instead of
  scanning clicks in Python.
- **Consistency trade-off:** the cache can be briefly stale after a
  delete (delete evicts the key; a concurrent redirect may still serve
  the cached URL for up to the TTL in the worst case). That is an
  accepted trade-off for a redirect service — correctness of the
  destination matters more than instant deletion, and expiry is checked
  on every cached hit.
- **Failure modes:** if Redis dies, the cache and limiter fall back to
  in-memory state and the API keeps serving (health reports
  `redis: unavailable`). If Postgres dies, health reports `db: error`
  and writes fail fast instead of hanging.
- **What I would add next:** Postgres-backed analytics aggregation,
  per-API-key rate limits instead of per-IP, and a short-code
  reservation to make custom aliases atomic under concurrency.

## Tests

```bash
pytest -q        # SQLite in-memory + TestClient, no Docker/Redis needed
ruff check .     # lint
```

Tests cover create, redirect + click logging, stats, custom-alias
collision (409), invalid URL/alias, expired links (410), rate limiting
(429 + `Retry-After`), list pagination, delete, health, and API-key auth.

## CI

`.github/workflows/ci.yml` runs `ruff check` and `pytest` on every push
and pull request (Python 3.12).

## Deploy

`render.yaml` is included for a later Render deploy (web service +
free Postgres). It is not deployed yet — see the repo for current status.
