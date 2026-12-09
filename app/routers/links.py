"""Link management API: create / list / detail / stats / delete."""
from collections import Counter
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import schemas
from app.auth import require_api_key
from app.config import settings
from app.database import get_db
from app.models import Click, Link
from app.rate_limit import RateLimitExceeded, check_create_limit
from app.services import cache, generate_unique_code, link_cache_key

router = APIRouter(prefix="/api/links", tags=["links"])


def _short_url(code: str) -> str:
    return f"{settings.base_url.rstrip('/')}/{code}"


def _to_response(link: Link, click_count: int = 0) -> schemas.LinkResponse:
    return schemas.LinkResponse(
        id=link.id,
        code=link.code,
        short_url=_short_url(link.code),
        original_url=link.original_url,
        created_at=link.created_at,
        expires_at=link.expires_at,
        click_count=click_count,
    )


def _get_link_or_404(db: Session, code: str) -> Link:
    link = db.query(Link).filter(Link.code == code).first()
    if link is None:
        raise HTTPException(status_code=404, detail="Link not found")
    return link


def _is_expired(link: Link) -> bool:
    if link.expires_at is None:
        return False
    expires = link.expires_at
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    return expires <= datetime.now(timezone.utc)


@router.post(
    "", response_model=schemas.LinkResponse, status_code=201,
    dependencies=[Depends(require_api_key)],
)
def create_link(
    payload: schemas.LinkCreate,
    request: Request,
    db: Session = Depends(get_db),
):
    try:
        check_create_limit(request)
    except RateLimitExceeded as exc:
        raise HTTPException(
            status_code=429,
            detail="Rate limit exceeded",
            headers={"Retry-After": str(exc.retry_after)},
        ) from exc

    code = payload.custom_alias
    if code is not None:
        if db.query(Link).filter(Link.code == code).first() is not None:
            raise HTTPException(status_code=409, detail="Alias already taken")
    else:
        code = generate_unique_code(db)

    expires_at = None
    if payload.expires_in_days is not None:
        expires_at = datetime.now(timezone.utc) + timedelta(
            days=payload.expires_in_days
        )

    link = Link(code=code, original_url=payload.url, expires_at=expires_at)
    db.add(link)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        # Race on a random code / alias: the unique constraint is the guard.
        raise HTTPException(status_code=409, detail="Alias already taken") from None
    db.refresh(link)
    return _to_response(link)


@router.get("", response_model=list[schemas.LinkResponse])
def list_links(
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
):
    links = (
        db.query(Link)
        .order_by(Link.created_at.desc(), Link.id.desc())
        .offset(offset)
        .limit(limit)
        .all()
    )
    # One aggregate query for click counts instead of N+1 queries.
    counts = dict(
        db.query(Click.link_id, func.count(Click.id))
        .group_by(Click.link_id)
        .all()
    )
    return [_to_response(link, counts.get(link.id, 0)) for link in links]


@router.get("/{code}", response_model=schemas.LinkResponse)
def get_link(code: str, db: Session = Depends(get_db)):
    link = _get_link_or_404(db, code)
    count = (
        db.query(func.count(Click.id))
        .filter(Click.link_id == link.id)
        .scalar()
        or 0
    )
    return _to_response(link, count)


@router.get("/{code}/stats", response_model=schemas.StatsResponse)
def get_stats(code: str, db: Session = Depends(get_db)):
    link = _get_link_or_404(db, code)
    clicks = (
        db.query(Click)
        .filter(Click.link_id == link.id)
        .order_by(Click.clicked_at.desc())
        .all()
    )
    total = len(clicks)
    since = datetime.now(timezone.utc) - timedelta(days=30)
    by_day: Counter[str] = Counter()
    referrers: Counter[str] = Counter()
    agents: Counter[str] = Counter()
    for click in clicks:
        clicked = click.clicked_at
        if clicked.tzinfo is None:
            clicked = clicked.replace(tzinfo=timezone.utc)
        if clicked >= since:
            by_day[clicked.date().isoformat()] += 1
        if click.referrer:
            referrers[click.referrer] += 1
        if click.user_agent:
            agents[click.user_agent] += 1
    # Fill the last 30 days so the chart has no gaps.
    days = [
        {
            "date": (datetime.now(timezone.utc) - timedelta(days=i)).date().isoformat(),
            "clicks": by_day.get(
                (datetime.now(timezone.utc) - timedelta(days=i)).date().isoformat(), 0
            ),
        }
        for i in range(29, -1, -1)
    ]
    return schemas.StatsResponse(
        code=code,
        total_clicks=total,
        clicks_by_day=[schemas.ClickByDay(**d) for d in days],
        top_referrers=[
            {"value": value, "clicks": count}
            for value, count in referrers.most_common(5)
        ],
        top_user_agents=[
            {"value": value, "clicks": count}
            for value, count in agents.most_common(5)
        ],
    )


@router.delete("/{code}", status_code=204, dependencies=[Depends(require_api_key)])
def delete_link(code: str, db: Session = Depends(get_db)):
    link = _get_link_or_404(db, code)
    db.delete(link)
    db.commit()
    cache.delete(link_cache_key(code))
    return None
