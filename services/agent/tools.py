"""Read-only HTTP tools for TrackFlow domain services."""

from __future__ import annotations

import os
import re
from datetime import datetime
from typing import Any

import httpx
from pydantic import BaseModel, Field

INVENTORY_BASE_URL = "TRACKFLOW_INVENTORY_BASE_URL"
DEFAULT_BASE_URL = "http://localhost:8000"
DEFAULT_TIMEOUT = 4.0
ARTICLE_UNAVAILABLE = (
    "No pude consultar el catálogo de productos ahora mismo."
)
ARTICLE_NOT_FOUND = "No encontré ese producto en el catálogo."
ARTICLE_STOCK_UNAVAILABLE = (
    "El endpoint de artículos no expone existencias; no puedo inventar el stock."
)


class ArticleToolRequest(BaseModel):
    """Typed read-only product query using the articles router contract."""

    sku: str | None = None


class ArticleRecord(BaseModel):
    """Fields returned by the real article response schema."""

    sku: str
    name: str
    description: str | None = None
    reorder_point: int
    active: bool
    created_at: datetime
    updated_at: datetime | None = None


class ArticleToolResult(BaseModel):
    """Honest result of an article lookup."""

    status: str
    message: str
    items: list[ArticleRecord] = Field(default_factory=list)
    stock: int | None = None


def _headers() -> dict[str, str]:
    token = os.getenv("TRACKFLOW_API_TOKEN")
    return {"Authorization": f"Bearer {token}"} if token else {}


def _base_url(variable: str) -> str:
    return os.getenv(variable, DEFAULT_BASE_URL).rstrip("/")


def query_articles(
    request: ArticleToolRequest,
    *,
    timeout: float = DEFAULT_TIMEOUT,
) -> ArticleToolResult:
    """Read the real articles API; article records do not contain stock.

    The current ``articles.py`` response has no stock field. The tool returns
    ``stock=None`` and says so explicitly rather than fabricating inventory.
    """

    base_url = _base_url(INVENTORY_BASE_URL)
    path = f"/api/articles/{request.sku}" if request.sku else "/api/articles/"
    try:
        with httpx.Client(timeout=timeout, headers=_headers()) as client:
            response = client.get(f"{base_url}{path}")
    except (httpx.TimeoutException, httpx.RequestError):
        return ArticleToolResult(status="unavailable", message=ARTICLE_UNAVAILABLE)

    if response.status_code == 404:
        return ArticleToolResult(status="not_found", message=ARTICLE_NOT_FOUND)
    if response.is_error:
        return ArticleToolResult(status="unavailable", message=ARTICLE_UNAVAILABLE)

    payload = response.json()
    raw_items = payload if isinstance(payload, list) else [payload]
    return ArticleToolResult(
        status="ok" if raw_items else "not_found",
        message=ARTICLE_STOCK_UNAVAILABLE,
        items=[ArticleRecord.model_validate(item) for item in raw_items],
    )
