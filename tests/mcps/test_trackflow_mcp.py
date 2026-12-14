import asyncio
import logging
import sys
from pathlib import Path

import pytest
from mcpauth import AuthInfo
from starlette.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parents[2]))

from mcps.trackflow import client as mcp_client
from mcps.trackflow import server


@pytest.fixture()
def auth_context():
    tokens = []

    def set_scopes(scopes):
        token = server.mcp_auth._context_var.set(
            AuthInfo(
                token="test-token",
                issuer="https://issuer.example",
                subject="test-subject",
                client_id="test-client",
                scopes=scopes,
                claims={"sub": "test-subject"},
            )
        )
        tokens.append(token)

    yield set_scopes
    for token in reversed(tokens):
        server.mcp_auth._context_var.reset(token)


def test_missing_bearer_token_is_auth_error():
    with TestClient(server.app) as client:
        response = client.get("/mcp")

    assert response.status_code == 401
    assert response.json()["error_code"] == "AUTH_ERROR"


def test_write_tool_rejects_read_scope(auth_context):
    auth_context([server.READ_SCOPE])

    result = asyncio.run(
        server.create_incident(
            title="A valid title",
            description="A sufficiently detailed incident description.",
            channel="sistema",
            category="tecnologia",
            created_by="operator@example.com",
        )
    )

    assert result["error_code"] == "INSUFFICIENT_SCOPE"
    assert result["http_status"] == 403


def test_inventory_write_is_explicitly_rejected(auth_context):
    auth_context([server.READ_SCOPE])

    result = asyncio.run(server.get_stock("SKU-1", action="write"))

    assert result == {
        "error_code": "READ_ONLY_VIOLATION",
        "message": (
            "Inventory MCP tools are read-only; mutation was rejected."
        ),
        "http_status": 400,
    }


def test_create_incident_uses_real_backend_fields(
    auth_context,
    monkeypatch,
):
    auth_context([server.WRITE_SCOPE])
    captured = {}

    async def fake_request(tool, method, path, **kwargs):
        captured.update(tool=tool, method=method, path=path, kwargs=kwargs)
        return {"id": "incident-id"}

    monkeypatch.setattr(server, "_request", fake_request)

    result = asyncio.run(
        server.create_incident(
            title="Sensor failure",
            description="The warehouse sensor stopped reporting data.",
            channel="sistema",
            category="tecnologia",
            created_by="operator@example.com",
            priority="alta",
            incident_type="incidencia",
        )
    )

    assert result["status"] == "ok"
    assert captured["method"] == "POST"
    assert captured["path"] == "/api/v1/incidents"
    assert captured["kwargs"]["json"]["created_by"] == "operator@example.com"


def test_status_update_uses_lifecycle_endpoint(
    auth_context,
    monkeypatch,
):
    auth_context([server.WRITE_SCOPE])
    captured = {}

    async def fake_request(tool, method, path, **kwargs):
        captured.update(tool=tool, method=method, path=path, kwargs=kwargs)
        return {"id": "incident-id", "status": "in_progress"}

    monkeypatch.setattr(server, "_request", fake_request)

    result = asyncio.run(
        server.update_incident_status(
            incident_id="incident-id",
            status="in_progress",
            changed_by="operator@example.com",
            reason="Investigation started",
        )
    )

    assert result["status"] == "ok"
    assert captured["method"] == "PATCH"
    assert captured["path"] == "/api/v1/incidents/incident-id/status"


def test_tool_logging_contains_client_tool_and_result(
    auth_context,
    monkeypatch,
    caplog,
):
    auth_context([server.READ_SCOPE])

    async def fake_request(*args, **kwargs):
        return {"items": []}

    monkeypatch.setattr(server, "_request", fake_request)
    with caplog.at_level(logging.INFO, logger="trackflow.mcp"):
        asyncio.run(server.get_reorder_signals())

    record = next(
        record
        for record in caplog.records
        if record.message == "mcp_tool_invocation"
    )
    assert record.client == "test-subject"
    assert record.tool == "get_reorder_signals"
    assert record.result == "SUCCESS"


def test_agent_client_uses_langchain_mcp_adapter(monkeypatch):
    calls = {}

    class FakeTool:
        name = "search_incidents"

        async def ainvoke(self, arguments):
            calls["arguments"] = arguments
            return {"status": "ok", "message": "done"}

    class FakeClient:
        def __init__(self, connections):
            calls["connections"] = connections

        async def get_tools(self, *, server_name):
            calls["server_name"] = server_name
            return [FakeTool()]

    monkeypatch.setattr(mcp_client, "MultiServerMCPClient", FakeClient)

    result = mcp_client.query_incidents_via_mcp({"query": "ticket"})

    assert result["status"] == "ok"
    assert calls["server_name"] == "trackflow"
    assert calls["connections"]["trackflow"]["transport"] == "streamable_http"
