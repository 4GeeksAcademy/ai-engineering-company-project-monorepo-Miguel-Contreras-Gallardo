"""OAuth-protected MCP server for TrackFlow operational services."""

from __future__ import annotations

import logging
import os
from typing import Any
from urllib.parse import urlsplit

import httpx
from fastmcp import FastMCP
from mcpauth import AuthServerConfig, MCPAuth
from mcpauth.config import AuthServerType, AuthorizationServerMetadata
from starlette.middleware.cors import CORSMiddleware
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

logger = logging.getLogger("trackflow.mcp")


def _origin(url: str) -> str:
    parsed = urlsplit(url)
    return f"{parsed.scheme}://{parsed.netloc}"


API_BASE_URL = os.getenv("TRACKFLOW_API_BASE_URL", "http://localhost:8000").rstrip("/")
MCP_RESOURCE_URL = os.getenv(
    "TRACKFLOW_MCP_RESOURCE_URL",
    "http://localhost:8001/mcp",
)
OAUTH_PROXY_LOCAL = os.getenv("TRACKFLOW_OAUTH_PROXY_LOCAL") == "1"
MCP_PUBLIC_ORIGIN = _origin(MCP_RESOURCE_URL)
configured_issuer = os.getenv(
    "TRACKFLOW_OAUTH_ISSUER",
    "https://auth.trackflow.example",
)
OAUTH_ISSUER = (
    MCP_PUBLIC_ORIGIN if OAUTH_PROXY_LOCAL else configured_issuer
).rstrip("/") + "/"
OAUTH_ISSUER_BASE = OAUTH_ISSUER.rstrip("/")
OAUTH_AUTHORIZATION_ENDPOINT = os.getenv(
    "TRACKFLOW_OAUTH_AUTHORIZATION_ENDPOINT",
    f"{OAUTH_ISSUER_BASE}/authorize",
)
OAUTH_TOKEN_ENDPOINT = os.getenv(
    "TRACKFLOW_OAUTH_TOKEN_ENDPOINT",
    f"{OAUTH_ISSUER_BASE}/token",
)
OAUTH_REGISTRATION_ENDPOINT = os.getenv(
    "TRACKFLOW_OAUTH_REGISTRATION_ENDPOINT",
    f"{OAUTH_ISSUER_BASE}/register",
)
OAUTH_PROXY_UPSTREAM = os.getenv(
    "TRACKFLOW_OAUTH_PROXY_UPSTREAM",
    "http://127.0.0.1:9000",
).rstrip("/")
OAUTH_JWKS_URI = os.getenv(
    "TRACKFLOW_OAUTH_JWKS_URI",
    f"{OAUTH_ISSUER_BASE}/.well-known/jwks.json",
)
READ_SCOPE = "trackflow:read"
WRITE_SCOPE = "trackflow:write"


def _auth() -> MCPAuth:
    metadata = AuthorizationServerMetadata(
        issuer=OAUTH_ISSUER,
        authorization_endpoint=OAUTH_AUTHORIZATION_ENDPOINT,
        token_endpoint=OAUTH_TOKEN_ENDPOINT,
        registration_endpoint=OAUTH_REGISTRATION_ENDPOINT,
        jwks_uri=OAUTH_JWKS_URI,
        response_types_supported=["code"],
        grant_types_supported=["authorization_code"],
        token_endpoint_auth_methods_supported=["client_secret_basic"],
        code_challenge_methods_supported=["S256"],
        scope_supported=[READ_SCOPE, WRITE_SCOPE],
    )
    return MCPAuth(AuthServerConfig(metadata=metadata, type=AuthServerType.OAUTH))


mcp_auth = _auth()
mcp = FastMCP(
    name="trackflow-operations",
    instructions=(
        "Access TrackFlow's Incidents Manager and Inventory Manager through "
        "scoped tools. Inventory operations are read-only."
    ),
)


def _identity() -> str:
    info = mcp_auth.auth_info
    if info is None:
        return "anonymous"
    return info.subject or info.client_id or "unknown"


def _log_result(tool: str, result: dict[str, Any]) -> dict[str, Any]:
    logger.info(
        "mcp_tool_invocation",
        extra={
            "client": _identity(),
            "tool": tool,
            "result": result.get("error_code", "SUCCESS"),
        },
    )
    return result


def _error(
    tool: str,
    code: str,
    message: str,
    http_status: int,
) -> dict[str, Any]:
    return _log_result(
        tool,
        {
            "error_code": code,
            "message": message,
            "http_status": http_status,
        },
    )


def _require_scope(tool: str, scope: str) -> dict[str, Any] | None:
    info = mcp_auth.auth_info
    if info is None:
        return _error(
            tool,
            "AUTH_ERROR",
            "A valid bearer token is required.",
            401,
        )
    if scope not in info.scopes:
        return _error(
            tool,
            "INSUFFICIENT_SCOPE",
            f"The token must include the '{scope}' scope.",
            403,
        )
    return None


async def _request(
    tool: str,
    method: str,
    path: str,
    *,
    json: dict[str, Any] | None = None,
    params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    try:
        async with httpx.AsyncClient(base_url=API_BASE_URL, timeout=10.0) as client:
            response = await client.request(method, path, json=json, params=params)
            response.raise_for_status()
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 422:
            return _error(
                tool,
                "VALIDATION_ERROR",
                "The Incidents Manager rejected the request validation.",
                422,
            )
        if exc.response.status_code == 404:
            return _error(tool, "NOT_FOUND", "The requested record was not found.", 404)
        logger.exception("mcp_upstream_error", extra={"tool": tool})
        return _error(tool, "UPSTREAM_ERROR", "TrackFlow API request failed.", 502)
    except httpx.RequestError:
        logger.exception("mcp_upstream_unavailable", extra={"tool": tool})
        return _error(tool, "UPSTREAM_ERROR", "TrackFlow API is unavailable.", 502)

    return response.json()


def _success(tool: str, data: dict[str, Any], message: str) -> dict[str, Any]:
    return _log_result(tool, {"status": "ok", "message": message, "data": data})


@mcp.tool
async def search_incidents(
    ticket_id: str | None = None,
    status: str | None = None,
    category: str | None = None,
    priority: str | None = None,
    assigned_to: str | None = None,
    assigned_area: str | None = None,
    channel: str | None = None,
    created_by: str | None = None,
    query: str | None = None,
    limit: int = 10,
    offset: int = 0,
) -> dict[str, Any]:
    """Search or retrieve incidents from the existing Incidents Manager."""
    tool = "search_incidents"
    denied = _require_scope(tool, READ_SCOPE)
    if denied:
        return denied
    path = f"/api/v1/incidents/{ticket_id}" if ticket_id else "/api/v1/incidents"
    params = {
        key: value
        for key, value in {
            "status": status,
            "category": category,
            "priority": priority,
            "assigned_to": assigned_to,
            "assigned_area": assigned_area,
            "channel": channel,
            "created_by": created_by,
            "q": query,
            "limit": limit,
            "offset": offset,
        }.items()
        if value is not None
    }
    data = await _request(tool, "GET", path, params=params)
    if "error_code" in data:
        return data
    return _success(tool, data, "Incident query completed.")


@mcp.tool
async def create_incident(
    title: str,
    description: str,
    channel: str,
    category: str,
    created_by: str,
    priority: str = "normal",
    incident_type: str = "incidencia",
    channel_ref: str | None = None,
    assigned_area: str | None = None,
    assigned_to: str | None = None,
    related_entity_type: str | None = None,
    related_entity_id: str | None = None,
) -> dict[str, Any]:
    """Create a ticket through the existing Incidents Manager.

    Args:
        title: Short incident title.
        description: Detailed description, with at least 10 characters.
        channel: One of ``email``, ``whatsapp``, ``phone``,
            ``portal_interno``, ``sistema``, or ``portal_cliente``.
        category: One of ``almacen``, ``ultima_milla``,
            ``logistica_inversa``, ``cx``, ``tecnologia``, or ``comercial``.
        created_by: Email or user ID of the reporter.
        priority: One of ``critica``, ``alta``, ``normal``, or ``baja``.
        incident_type: One of ``queja``, ``incidencia``, ``solicitud``, or
            ``alerta``.
        assigned_area: Optional area: ``almacen``, ``ultima_milla``,
            ``logistica_inversa``, ``cx``, ``tecnologia``, or ``comercial``.
    """
    tool = "create_incident"
    denied = _require_scope(tool, WRITE_SCOPE)
    if denied:
        return denied
    payload = {
        key: value
        for key, value in {
            "title": title,
            "description": description,
            "channel": channel,
            "channel_ref": channel_ref,
            "category": category,
            "priority": priority,
            "incident_type": incident_type,
            "assigned_area": assigned_area,
            "assigned_to": assigned_to,
            "related_entity_type": related_entity_type,
            "related_entity_id": related_entity_id,
            "created_by": created_by,
        }.items()
        if value is not None
    }
    data = await _request(tool, "POST", "/api/v1/incidents", json=payload)
    if "error_code" in data:
        return data
    return _success(tool, data, "Incident created.")


@mcp.tool
async def update_incident_status(
    incident_id: str,
    status: str,
    changed_by: str,
    reason: str | None = None,
    resolution: str | None = None,
    resolved_by: str | None = None,
) -> dict[str, Any]:
    """Update a ticket status through the lifecycle endpoint only.

    Args:
        incident_id: UUID of the incident to update.
        status: One of ``reported``, ``triaging``, ``assigned``,
            ``in_progress``, ``resolved``, ``verified``, ``closed``,
            ``reopened``, or ``cancelled``. Use only a valid lifecycle
            transition from the current status.
        changed_by: Email or user ID of the person making the change.
        reason: Required for lifecycle transitions that require an audit
            reason.
        resolution: Resolution text, required when moving to ``resolved``.
        resolved_by: Email or user ID of the person who resolved the incident.
    """
    tool = "update_incident_status"
    denied = _require_scope(tool, WRITE_SCOPE)
    if denied:
        return denied
    payload = {
        key: value
        for key, value in {
            "status": status,
            "changed_by": changed_by,
            "reason": reason,
            "resolution": resolution,
            "resolved_by": resolved_by,
        }.items()
        if value is not None
    }
    data = await _request(
        tool,
        "PATCH",
        f"/api/v1/incidents/{incident_id}/status",
        json=payload,
    )
    if "error_code" in data:
        return data
    return _success(tool, data, "Incident status updated.")


@mcp.tool
async def get_stock(
    sku: str,
    warehouse_id: str | None = None,
    lot_code: str | None = None,
    action: str = "read",
    operation: str = "query",
) -> dict[str, Any]:
    """Read derived stock and reject every write operation explicitly."""
    tool = "get_stock"
    denied = _require_scope(tool, READ_SCOPE)
    if denied:
        return denied
    if action.lower() not in {"read", "query"} or operation.lower() not in {
        "read",
        "query",
    }:
        return _error(
            tool,
            "READ_ONLY_VIOLATION",
            "Inventory MCP tools are read-only; mutation was rejected.",
            400,
        )
    params = {
        key: value
        for key, value in {
            "sku": sku,
            "warehouse_id": warehouse_id,
            "lot_code": lot_code,
        }.items()
        if value is not None
    }
    data = await _request(tool, "GET", "/inventory/stock", params=params)
    if "error_code" in data:
        return data
    return _success(tool, data, "Stock query completed.")


@mcp.tool
async def get_reorder_signals() -> dict[str, Any]:
    """Read articles below their configured reorder point."""
    tool = "get_reorder_signals"
    denied = _require_scope(tool, READ_SCOPE)
    if denied:
        return denied
    data = await _request(tool, "GET", "/inventory/reorder")
    if "error_code" in data:
        return data
    return _success(tool, data, "Reorder query completed.")


async def _protected_resource_metadata(request):
    return JSONResponse(
        {
            "resource": MCP_RESOURCE_URL,
            "authorization_servers": [OAUTH_ISSUER],
            "scopes_supported": [READ_SCOPE, WRITE_SCOPE],
            "bearer_methods_supported": ["header"],
        }
    )


def _protected_resource_metadata_url() -> str:
    parsed = urlsplit(MCP_RESOURCE_URL)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    return f"{origin}/.well-known/oauth-protected-resource"


def _oauth_public_origin() -> str:
    return MCP_PUBLIC_ORIGIN


def _public_oauth_metadata(payload: dict[str, Any]) -> dict[str, Any]:
    origin = _oauth_public_origin()
    return {
        **payload,
        "issuer": OAUTH_ISSUER,
        "authorization_endpoint": f"{origin}/authorize",
        "token_endpoint": f"{origin}/token",
        "jwks_uri": f"{origin}/.well-known/jwks.json",
        "registration_endpoint": f"{origin}/register",
    }


async def _proxy_oauth(request):
    upstream_url = f"{OAUTH_PROXY_UPSTREAM}{request.url.path}"
    body = await request.body()
    headers = {
        key: value
        for key, value in request.headers.items()
        if key.lower() in {"content-type", "accept"}
    }
    async with httpx.AsyncClient(follow_redirects=False, timeout=10.0) as client:
        upstream = await client.request(
            request.method,
            upstream_url,
            params=request.query_params,
            content=body,
            headers=headers,
        )

    if request.url.path in {
        "/.well-known/oauth-authorization-server",
        "/.well-known/openid-configuration",
    }:
        return JSONResponse(_public_oauth_metadata(upstream.json()))

    response_headers = {
        key: value
        for key, value in upstream.headers.items()
        if key.lower() in {"content-type", "location", "cache-control"}
    }
    return Response(
        content=upstream.content,
        status_code=upstream.status_code,
        headers=response_headers,
    )


def create_app():
    """Create the Streamable HTTP app with MCP Auth bearer validation."""
    app = mcp.http_app(path="/mcp", transport="streamable-http", stateless_http=True)
    app.routes.append(
        Route(
            "/.well-known/oauth-protected-resource",
            _protected_resource_metadata,
            methods=["GET"],
        )
    )
    if OAUTH_PROXY_LOCAL:
        for path in (
            "/.well-known/oauth-authorization-server",
            "/.well-known/openid-configuration",
            "/.well-known/jwks.json",
            "/register",
            "/authorize",
            "/token",
        ):
            app.routes.append(
                Route(path, _proxy_oauth, methods=["GET", "POST"])
            )
    app.routes.append(mcp_auth.metadata_route())
    bearer_middleware = mcp_auth.bearer_auth_middleware(
        "jwt",
        required_scopes=None,
    )
    public_oauth_paths = {
        "/.well-known/oauth-authorization-server",
        "/.well-known/openid-configuration",
        "/.well-known/jwks.json",
        "/register",
        "/authorize",
        "/token",
    }

    class PublicMetadataBearerMiddleware(bearer_middleware):
        async def dispatch(self, request, call_next):
            if request.url.path.startswith("/.well-known/") or (
                OAUTH_PROXY_LOCAL and request.url.path in public_oauth_paths
            ):
                return await call_next(request)
            response = await super().dispatch(request, call_next)
            if response.status_code == 401:
                return JSONResponse(
                    {
                        "error_code": "AUTH_ERROR",
                        "message": "A valid bearer token is required.",
                        "http_status": 401,
                    },
                    status_code=401,
                    headers={
                        "WWW-Authenticate": (
                            "Bearer "
                            f'resource_metadata="{_protected_resource_metadata_url()}"'
                        ),
                    },
                )
            return response

    app.add_middleware(PublicMetadataBearerMiddleware)
    return CORSMiddleware(
        app,
        allow_origins=["*"],
        allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
        allow_headers=["*"],
        expose_headers=["WWW-Authenticate", "Mcp-Session-Id"],
    )


app = create_app()


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "mcps.trackflow.server:app",
        host=os.getenv("MCP_HOST", "127.0.0.1"),
        port=int(os.getenv("MCP_PORT", "8001")),
    )
