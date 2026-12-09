"""Database setup: SQLAlchemy 2.0 engine + session factory.

Postgres is the primary database (DATABASE_URL). SQLite is a fallback
for local development and tests when Postgres is unavailable -- the
same models and queries work on both, and Alembic manages schema
changes in production.
"""
from sqlalchemy import create_engine
from sqlalchemy.orm import declarative_base, sessionmaker
from sqlalchemy.pool import StaticPool

from app.config import settings

Base = declarative_base()

_engine = None
_SessionLocal = None


def get_engine():
    """Create (once) and return the SQLAlchemy engine for DATABASE_URL."""
    global _engine
    if _engine is not None:
        return _engine
    url = settings.database_url
    if url.startswith("sqlite"):
        # StaticPool keeps one shared connection, which is required for
        # sqlite:///:memory: to survive across sessions in tests.
        connect_args = {"check_same_thread": False}
        poolclass = StaticPool if ":memory:" in url else None
        kwargs = {"connect_args": connect_args}
        if poolclass is not None:
            kwargs["poolclass"] = poolclass
        _engine = create_engine(url, **kwargs)
    else:
        _engine = create_engine(url, pool_pre_ping=True, pool_size=10, max_overflow=20)
    return _engine


def get_session_factory():
    global _SessionLocal
    if _SessionLocal is None:
        _SessionLocal = sessionmaker(
            autocommit=False, autoflush=False, bind=get_engine()
        )
    return _SessionLocal


def get_db():
    """FastAPI dependency: yield a session, then close it."""
    db = get_session_factory()()
    try:
        yield db
    finally:
        db.close()


def init_db() -> None:
    """Create all tables (dev/test convenience; production uses Alembic)."""
    from app import models  # noqa: F401 -- register models on Base.metadata

    Base.metadata.create_all(bind=get_engine())


def reset_engine() -> None:
    """Test helper: drop the cached engine/session so env changes apply."""
    global _engine, _SessionLocal
    if _engine is not None:
        _engine.dispose()
    _engine = None
    _SessionLocal = None
