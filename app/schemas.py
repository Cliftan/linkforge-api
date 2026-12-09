"""Pydantic v2 request/response schemas."""
import re
from datetime import datetime
from urllib.parse import urlparse

from pydantic import BaseModel, Field, field_validator

_ALIAS_RE = re.compile(r"^[A-Za-z0-9_-]{3,30}$")


class LinkCreate(BaseModel):
    url: str = Field(..., description="Destination URL (http or https).")
    custom_alias: str | None = Field(
        default=None,
        description="Optional custom short code, 3-30 chars [A-Za-z0-9_-].",
    )
    expires_in_days: int | None = Field(
        default=None, ge=1, le=365, description="Optional lifetime in days."
    )

    @field_validator("url")
    @classmethod
    def validate_url(cls, value: str) -> str:
        parsed = urlparse(value.strip())
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ValueError("url must be a valid http(s) URL")
        return value.strip()

    @field_validator("custom_alias")
    @classmethod
    def validate_alias(cls, value: str | None) -> str | None:
        if value is not None and not _ALIAS_RE.match(value):
            raise ValueError(
                "custom_alias must be 3-30 characters, letters, digits, - or _"
            )
        return value


class LinkResponse(BaseModel):
    id: int
    code: str
    short_url: str
    original_url: str
    created_at: datetime
    expires_at: datetime | None
    click_count: int = 0

    model_config = {"from_attributes": True}


class ClickByDay(BaseModel):
    date: str
    clicks: int


class StatsResponse(BaseModel):
    code: str
    total_clicks: int
    clicks_by_day: list[ClickByDay]
    top_referrers: list[dict]
    top_user_agents: list[dict]


class HealthResponse(BaseModel):
    status: str
    db: str
    redis: str
