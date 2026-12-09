"""FastAPI app factory and health endpoint."""
from contextlib import asynccontextmanager

from fastapi import FastAPI
from sqlalchemy import text

from app.config import settings
from app.database import get_engine, init_db
from app.routers import links, redirect
from app.schemas import HealthResponse
from app.services import cache


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield


def create_app() -> FastAPI:
    app = FastAPI(title=settings.app_name, lifespan=lifespan)

    @app.get("/", tags=["root"])
    def root():
        return {
            "name": "LinkForge API",
            "message": "URL shortener + analytics API. See /docs to try it.",
            "docs": "/docs",
            "health": "/health",
            "create_link": "POST /api/links",
            "example_short_link": f"{settings.base_url}/teamforge",
        }

    @app.get("/health", response_model=HealthResponse, tags=["health"])
    def health():
        db_status = "ok"
        try:
            with get_engine().connect() as conn:
                conn.execute(text("SELECT 1"))
        except Exception:
            db_status = "error"
        redis_status = "ok" if cache.redis_available else "unavailable"
        status = "ok" if db_status == "ok" else "error"
        return HealthResponse(status=status, db=db_status, redis=redis_status)

    app.include_router(links.router)
    # Redirect router last: its /{code} catch-all must not shadow /api/*.
    app.include_router(redirect.router)
    return app


app = create_app()
