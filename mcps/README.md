# `mcps` folder

This folder contains **Model Context Protocol (MCP) Servers** that expose tools, resources, and context to AI models and agents.

Each subfolder inside `mcps/` must correspond to **one specific MCP server** (for example: `database-mcp`, `github-mcp`) and include its own documentation.

- **Main purpose**: to centralize the servers that bridge the gap between AI models and the company's internal systems or data sources.
- **Recommendation**: document the tools and resources exposed by each MCP server.

> _Spanish version: [README.es.md](./README.es.md)._

## TrackFlow operations MCP

`trackflow/` exposes read-only tools backed by the existing Incidents Manager
and Inventory Manager:

- `search_incidents`
- `create_incident`
- `update_incident_status`
- `get_stock`
- `get_reorder_signals`

Run it with:

```bash
# Terminal 1: the local OAuth/OIDC provider
PUBLIC_ISSUER=http://localhost:8001 uv run python scripts/dev_oidc_server.py

# Terminal 2: the MCP server
TRACKFLOW_OAUTH_PROXY_LOCAL=1 \
TRACKFLOW_MCP_RESOURCE_URL=http://localhost:8001/mcp \
uv run python -m mcps.trackflow.server
```

The MCP server publishes port `8001`. The development OIDC provider listens
on port `9000` and is proxied by the MCP server when
`TRACKFLOW_OAUTH_PROXY_LOCAL=1`; clients therefore use the public issuer
`http://localhost:8001`. Set `TRACKFLOW_OAUTH_PROXY_UPSTREAM` when the OIDC
provider runs on another host, such as `http://oidc:9000` in Docker.

To run only the MCP server against an external OAuth provider:

```bash
uv run python -m mcps.trackflow.server
```

If `uv` is not installed, use the project virtual environment directly:

```bash
# Terminal 1
PUBLIC_ISSUER=http://localhost:8001 \
.venv/bin/python scripts/dev_oidc_server.py

# Terminal 2
TRACKFLOW_OAUTH_PROXY_LOCAL=1 \
TRACKFLOW_MCP_RESOURCE_URL=http://localhost:8001/mcp \
.venv/bin/python -m mcps.trackflow.server
```

The Streamable HTTP endpoint is `/mcp`. OAuth 2.1/OIDC resource-server
behavior is provided by `mcpauth`, not FastMCP auth helpers. Configure
`TRACKFLOW_OAUTH_ISSUER`, `TRACKFLOW_OAUTH_AUTHORIZATION_ENDPOINT`,
`TRACKFLOW_OAUTH_TOKEN_ENDPOINT`, and `TRACKFLOW_OAUTH_JWKS_URI`; callers need
the `trackflow:read` scope. The agent uses `mcps.trackflow.client` to consume
the server.

Ticket writes require `trackflow:write`. `update_incident_status` always calls
the lifecycle endpoint `PATCH /api/v1/incidents/{id}/status`; it never uses the
generic incident patch endpoint. Inventory tools are read-only and reject
mutation attempts with `READ_ONLY_VIOLATION` (`400`).

Errors are explicit and distinguish:

- `AUTH_ERROR` (`401`): missing or invalid bearer token.
- `INSUFFICIENT_SCOPE` (`403`): valid token lacks the tool's required scope.
- `VALIDATION_ERROR` (`422`): the existing backend rejects input validation.
- `READ_ONLY_VIOLATION` (`400`): a write operation was requested from inventory.

Every tool invocation emits a structured `mcp_tool_invocation` log containing
the token subject/client, tool name, and `SUCCESS` or the returned error code.
