"""API-key auth for write endpoints.

If API_KEY is set, POST/DELETE require header `X-API-Key` matching it
(401 otherwise). If API_KEY is unset, writes are allowed without a key
-- the local-dev default, documented in README. Reads are public.
"""
from fastapi import Header, HTTPException

from app.config import settings


async def require_api_key(x_api_key: str | None = Header(default=None)) -> None:
    if not settings.api_key:
        return
    if x_api_key is None or x_api_key != settings.api_key:
        raise HTTPException(status_code=401, detail="Invalid or missing API key")
