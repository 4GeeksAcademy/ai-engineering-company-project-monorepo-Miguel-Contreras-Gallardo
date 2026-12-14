# Carpeta `mcps`

Esta carpeta contiene los **Servidores Model Context Protocol (MCP)** que exponen herramientas, recursos y contexto a los modelos y agentes de IA.

Cada subcarpeta dentro de `mcps/` debe corresponder a **un servidor MCP concreto** (por ejemplo `database-mcp`, `github-mcp`) e incluir su propia documentación.

- **Propósito principal**: centralizar los servidores que actúan como puente entre los modelos de IA y los sistemas internos o fuentes de datos de la compañía.
- **Recomendación**: documenta las herramientas y recursos que expone cada servidor MCP.

## MCP de operaciones de TrackFlow

`trackflow/` expone herramientas de solo lectura respaldadas por los módulos
existentes de Incidents Manager e Inventory Manager:

- `search_incidents`
- `create_incident`
- `update_incident_status`
- `get_stock`
- `get_reorder_signals`

Inícialo con:

```bash
# Terminal 1: proveedor OAuth/OIDC local
PUBLIC_ISSUER=http://localhost:8001 uv run python scripts/dev_oidc_server.py

# Terminal 2: servidor MCP
TRACKFLOW_OAUTH_PROXY_LOCAL=1 \
TRACKFLOW_MCP_RESOURCE_URL=http://localhost:8001/mcp \
uv run python -m mcps.trackflow.server
```

El servidor MCP publica el puerto `8001`. El proveedor OIDC de desarrollo
escucha en el puerto `9000` y el MCP lo proxifica cuando
`TRACKFLOW_OAUTH_PROXY_LOCAL=1`; por eso los clientes usan como issuer público
`http://localhost:8001`. Configura `TRACKFLOW_OAUTH_PROXY_UPSTREAM` si el
proveedor OIDC está en otro host, por ejemplo `http://oidc:9000` en Docker.

Para ejecutar el MCP contra un proveedor OAuth externo:

```bash
uv run python -m mcps.trackflow.server
```

Si `uv` no está instalado, usa directamente el entorno virtual del proyecto:

```bash
# Terminal 1
PUBLIC_ISSUER=http://localhost:8001 \
.venv/bin/python scripts/dev_oidc_server.py

# Terminal 2
TRACKFLOW_OAUTH_PROXY_LOCAL=1 \
TRACKFLOW_MCP_RESOURCE_URL=http://localhost:8001/mcp \
.venv/bin/python -m mcps.trackflow.server
```

El endpoint HTTP Streamable es `/mcp`. La funcionalidad de servidor de
recursos OAuth 2.1/OIDC la proporciona `mcpauth`, no las helpers de
autenticación de FastMCP. Configura `TRACKFLOW_OAUTH_ISSUER`,
`TRACKFLOW_OAUTH_AUTHORIZATION_ENDPOINT`, `TRACKFLOW_OAUTH_TOKEN_ENDPOINT` y
`TRACKFLOW_OAUTH_JWKS_URI`; los clientes necesitan el scope
`trackflow:read`.

Las escrituras de tickets requieren `trackflow:write`. La tool
`update_incident_status` siempre usa el endpoint del ciclo de vida
`PATCH /api/v1/incidents/{id}/status`; nunca usa el PATCH genérico de
incidencias. Las tools de inventario son de solo lectura y rechazan intentos
de mutación con `READ_ONLY_VIOLATION` (`400`).

Los errores son explícitos y diferenciados:

- `AUTH_ERROR` (`401`): falta el bearer token o no es válido.
- `INSUFFICIENT_SCOPE` (`403`): el token válido no tiene el scope requerido.
- `VALIDATION_ERROR` (`422`): el backend rechaza la validación de entrada.
- `READ_ONLY_VIOLATION` (`400`): se intentó escribir mediante inventario.

Cada invocación genera un log estructurado `mcp_tool_invocation` con el
cliente/sujeto del token, el nombre de la tool y `SUCCESS` o el código de
error devuelto.
