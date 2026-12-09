"""Redirect endpoint: GET /{code} -> 307 to the original URL.

Cache-aside: Redis first, Postgres on a miss, then populate the cache.
Clicks are logged with BackgroundTasks so the redirect never waits on
a database write.
"""
from datetime import datetime, timezone

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from app.database import get_db, get_session_factory
from app.models import Click, Link
from app.rate_limit import RateLimitExceeded, check_redirect_limit
from app.services import cache_link, get_cached_link

router = APIRouter(tags=["redirect"])


def _parse_expiry(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        expires = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    return expires


def log_click(link_id: int, referrer: str | None, user_agent: str | None) -> None:
    """Runs after the response is sent, in a fresh session."""
    db = get_session_factory()()
    try:
        db.add(Click(link_id=link_id, referrer=referrer, user_agent=user_agent))
        db.commit()
    except Exception:
        db.rollback()
    finally:
        db.close()


@router.get("/{code}")
def redirect_to_url(
    code: str,
    request: Request,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
):
    try:
        check_redirect_limit(request)
    except RateLimitExceeded as exc:
        raise HTTPException(
            status_code=429,
            detail="Rate limit exceeded",
            headers={"Retry-After": str(exc.retry_after)},
        ) from exc

    cached = get_cached_link(code)
    if cached is not None:
        expires = _parse_expiry(cached.get("expires_at"))
        if expires is not None and expires <= datetime.now(timezone.utc):
            raise HTTPException(status_code=410, detail="Link has expired")
        # The cached payload carries the link id for click logging,
        # so a cache hit needs no database query at all.
        link_id = cached.get("id")
        if link_id is not None:
            background_tasks.add_task(
                log_click,
                link_id,
                request.headers.get("referer"),
                request.headers.get("user-agent"),
            )
        return RedirectResponse(url=cached["original_url"], status_code=307)

    link = db.query(Link).filter(Link.code == code).first()
    if link is None:
        raise HTTPException(status_code=404, detail="Link not found")
    if link.expires_at is not None:
        expires = link.expires_at
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=timezone.utc)
        if expires <= datetime.now(timezone.utc):
            raise HTTPException(status_code=410, detail="Link has expired")

    cache_link(link)
    background_tasks.add_task(
        log_click,
        link.id,
        request.headers.get("referer"),
        request.headers.get("user-agent"),
    )
    return RedirectResponse(url=link.original_url, status_code=307)
