"""LangChain MCP client used by the TrackFlow agent graph."""

from __future__ import annotations

import asyncio
import os
from typing import Any

import httpx
from langchain_mcp_adapters.client import MultiServerMCPClient

MCP_URL = os.getenv("TRACKFLOW_MCP_URL", "http://localhost:8001/mcp")
MCP_TOKEN = os.getenv("TRACKFLOW_MCP_TOKEN")


def _client() -> MultiServerMCPClient:
    headers = {"Authorization": f"Bearer {MCP_TOKEN}"} if MCP_TOKEN else {}
    return MultiServerMCPClient(
        {
            "trackflow": {
                "transport": "streamable_http",
                "url": MCP_URL,
                "headers": headers,
            }
        }
    )


async def _call_tool(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    tools = await _client().get_tools(server_name="trackflow")
    tool = next((candidate for candidate in tools if candidate.name == name), None)
    if tool is None:
        raise RuntimeError(f"MCP tool '{name}' is not available")
    result = await tool.ainvoke(arguments)
    if not isinstance(result, dict):
        raise RuntimeError(f"MCP tool '{name}' returned an invalid result")
    return result


def query_incidents_via_mcp(arguments: dict[str, Any]) -> dict[str, Any]:
    """Call the Incidents Manager through langchain-mcp-adapters."""
    try:
        return asyncio.run(_call_tool("search_incidents", arguments))
    except (ExceptionGroup, OSError, httpx.HTTPError):
        return {
            "status": "unavailable",
            "message": "No pude confirmar el estado de ese ticket ahora mismo.",
        }
