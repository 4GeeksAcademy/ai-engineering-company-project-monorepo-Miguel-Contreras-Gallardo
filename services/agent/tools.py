"""Read-only HTTP tools for TrackFlow domain services."""

from __future__ import annotations

import os
import re
from datetime import datetime
from typing import Any
from uuid import UUID

import httpx
from pydantic import BaseModel, Field

INCIDENTS_BASE_URL = "TRACKFLOW_INCIDENTS_BASE_URL"
INVENTORY_BASE_URL = "TRACKFLOW_INVENTORY_BASE_URL"
API_TOKEN = "TRACKFLOW_API_TOKEN"
DEFAULT_BASE_URL = "http://localhost:8000"
DEFAULT_TIMEOUT = 4.0
INCIDENT_UNAVAILABLE = (
    "No pude confirmar el estado de ese ticket ahora mismo."
)
INCIDENT_NOT_FOUND = "No encontré ese ticket en el gestor de incidencias."
ARTICLE_UNAVAILABLE = (
    "No pude consultar el catálogo de productos ahora mismo."
)
ARTICLE_NOT_FOUND = "No encontré ese producto en el catálogo."
ARTICLE_STOCK_UNAVAILABLE = (
    "El endpoint de artículos no expone existencias; no puedo inventar el stock."
)


class IncidentToolRequest(BaseModel):
    """Typed read-only incident query."""

    ticket_id: UUID | None = None
    status: str | None = None
    category: str | None = None
    priority: str | None = None
    query: str | None = Field(default=None, alias="q")

    model_config = {"populate_by_name": True}


class IncidentRecord(BaseModel):
    """Fields returned by the real incident response schema."""

    id: UUID
    title: str
    description: str
    channel: str
    category: str
    priority: str
    incident_type: str
    assigned_area: str | None = None
    assigned_to: str | None = None
    status: str
    resolution: str | None = None
    created_at: datetime
    created_by: str
    updated_at: datetime


class IncidentToolResult(BaseModel):
    """Honest result of an incident lookup, including failure states."""

    status: str
    message: str
    items: list[IncidentRecord] = Field(default_factory=list)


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
    token = os.getenv(API_TOKEN)
    return {"Authorization": f"Bearer {token}"} if token else {}


def _base_url(variable: str) -> str:
    return os.getenv(variable, DEFAULT_BASE_URL).rstrip("/")


def _ticket_id(question: str) -> UUID | None:
    match = re.search(
        r"\b[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-"
        r"[89ab][0-9a-f]{3}-[0-9a-f]{12}\b",
        question,
        re.IGNORECASE,
    )
    return UUID(match.group(0)) if match else None


def query_incidents(
    request: IncidentToolRequest,
    *,
    timeout: float = DEFAULT_TIMEOUT,
) -> IncidentToolResult:
    """Query the real incidents API without mutating it.

    Authentication is optional because the current ``incidents.py`` router
    does not declare an auth dependency. ``TRACKFLOW_API_TOKEN`` is forwarded
    when configured for a deployment that adds authentication.
    """

    base_url = _base_url(INCIDENTS_BASE_URL)
    path = (
        f"/api/v1/incidents/{request.ticket_id}"
        if request.ticket_id
        else "/api/v1/incidents"
    )
    params: dict[str, Any] = {
        key: value
        for key, value in {
            "status": request.status,
            "category": request.category,
            "priority": request.priority,
            "q": request.query,
        }.items()
        if value is not None
    }
    if not request.ticket_id:
        params.update(limit=10, offset=0)

    try:
        with httpx.Client(timeout=timeout, headers=_headers()) as client:
            response = client.get(f"{base_url}{path}", params=params)
    except (httpx.TimeoutException, httpx.RequestError):
        return IncidentToolResult(
            status="unavailable",
            message=INCIDENT_UNAVAILABLE,
        )

    if response.status_code == 404:
        return IncidentToolResult(status="not_found", message=INCIDENT_NOT_FOUND)
    if response.is_error:
        return IncidentToolResult(status="unavailable", message=INCIDENT_UNAVAILABLE)

    payload = response.json()
    raw_items = payload.get("items", []) if not request.ticket_id else [payload]
    items = [IncidentRecord.model_validate(item) for item in raw_items]
    if items:
        message = (
            f"Ticket {items[0].id}: estado {items[0].status}, "
            f"categoría {items[0].category}, prioridad {items[0].priority}."
            if request.ticket_id
            else f"Encontré {len(items)} ticket(s)."
        )
    else:
        message = INCIDENT_NOT_FOUND
    return IncidentToolResult(
        status="ok" if items else "not_found",
        message=message,
        items=items,
    )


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
