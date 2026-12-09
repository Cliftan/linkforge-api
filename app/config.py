"""Application settings, loaded from environment variables.

All settings have local-dev defaults so the API runs without Postgres
or Redis. Production (Render / Docker Compose) sets DATABASE_URL and
REDIS_URL; see .env.example.
"""
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "LinkForge API"
    # Postgres in production, e.g. postgresql+psycopg2://user:pass@host:5432/db
    # SQLite file (or sqlite:///:memory: in tests) when Postgres is unavailable.
    database_url: str = "sqlite:///./linkforge.db"
    redis_url: str = "redis://localhost:6379/0"
    # Public base URL used to build short_url values.
    base_url: str = "http://localhost:8000"
    # If set, POST/DELETE require header X-API-Key: <value>. If unset,
    # writes are unauthenticated (local dev only). See app/auth.py.
    api_key: str = ""
    # Rate limits (requests per window, per IP).
    rate_limit_create: int = 60
    rate_limit_create_window: int = 60  # seconds
    rate_limit_redirect: int = 100
    rate_limit_redirect_window: int = 60  # seconds
    cache_ttl: int = 3600  # seconds


settings = Settings()
