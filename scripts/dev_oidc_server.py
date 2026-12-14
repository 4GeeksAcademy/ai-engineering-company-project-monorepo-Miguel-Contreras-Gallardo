"""Ephemeral OIDC/OAuth development server for MCP Playground."""

from __future__ import annotations

import base64
import os
import time
import uuid
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit

import jwt
import uvicorn
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse
from starlette.middleware.cors import CORSMiddleware

PUBLIC_ISSUER = os.environ["PUBLIC_ISSUER"].rstrip("/") + "/"
PUBLIC_ISSUER_BASE = PUBLIC_ISSUER.rstrip("/")
HOST = os.getenv("OIDC_HOST", "0.0.0.0")
PORT = int(os.getenv("OIDC_PORT", "9000"))
KEY_ID = f"trackflow-dev-{uuid.uuid4().hex}"
SUPPORTED_SCOPE = "trackflow:read trackflow:write"

_private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
_public_numbers = _private_key.public_key().public_numbers()
_clients: dict[str, list[str]] = {}

app = FastAPI(
    title="TrackFlow Development OIDC Provider",
    description="Ephemeral OAuth/OIDC provider for local MCP Playground validation.",
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["*"],
)


def _base64url(value: int) -> str:
    raw = value.to_bytes((value.bit_length() + 7) // 8, "big")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _jwks() -> dict[str, list[dict[str, str]]]:
    return {
        "keys": [
            {
                "kty": "RSA",
                "use": "sig",
                "alg": "RS256",
                "kid": KEY_ID,
                "n": _base64url(_public_numbers.n),
                "e": _base64url(_public_numbers.e),
            }
        ]
    }


def _metadata() -> dict[str, object]:
    return {
        "issuer": PUBLIC_ISSUER,
        "authorization_endpoint": f"{PUBLIC_ISSUER_BASE}/authorize",
        "token_endpoint": f"{PUBLIC_ISSUER_BASE}/token",
        "jwks_uri": f"{PUBLIC_ISSUER_BASE}/.well-known/jwks.json",
        "registration_endpoint": f"{PUBLIC_ISSUER_BASE}/register",
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code"],
        "token_endpoint_auth_methods_supported": ["none", "client_secret_post"],
        "scopes_supported": SUPPORTED_SCOPE.split(),
        "code_challenge_methods_supported": ["S256"],
    }


@app.get(
    "/.well-known/oauth-authorization-server",
    include_in_schema=False,
)
@app.get("/.well-known/openid-configuration", include_in_schema=False)
async def authorization_server_metadata() -> dict[str, object]:
    return _metadata()


@app.get("/.well-known/jwks.json", include_in_schema=False)
async def json_web_key_set() -> dict[str, list[dict[str, str]]]:
    return _jwks()


@app.post("/register", status_code=201)
async def register_client(request: Request) -> JSONResponse:
    payload = await request.json()
    redirect_uris = payload.get("redirect_uris", [])
    _clients["mcp-playground-client"] = [
        str(uri) for uri in redirect_uris
    ]
    return JSONResponse(
        {
            "client_id": "mcp-playground-client",
            "client_secret": "dev-secret",
            "redirect_uris": redirect_uris,
            "token_endpoint_auth_method": payload.get(
                "token_endpoint_auth_method",
                "none",
            ),
            "grant_types": ["authorization_code"],
            "response_types": ["code"],
        },
        status_code=201,
    )


def _authorization_redirect(
    redirect_uri: str,
    state: str | None = None,
) -> RedirectResponse:
    parsed = urlsplit(redirect_uri)
    query = parse_qs(parsed.query, keep_blank_values=True)
    query["code"] = ["dev-auth-code"]
    if state is not None:
        query["state"] = [state]
    destination = urlunsplit(
        (
            parsed.scheme,
            parsed.netloc,
            parsed.path,
            urlencode(query, doseq=True),
            parsed.fragment,
        )
    )
    return RedirectResponse(destination, status_code=302)


async def _redirect_for_code_request(
    redirect_uri: str,
    response_type: str,
    state: str | None = None,
) -> RedirectResponse | JSONResponse:
    if response_type != "code":
        return JSONResponse(
            {"error": "unsupported_response_type"},
            status_code=400,
        )
    return _authorization_redirect(redirect_uri, state)


@app.get("/", response_model=None)
async def root_authorize(
    redirect_uri: str,
    response_type: str = "code",
    state: str | None = None,
) -> RedirectResponse | JSONResponse:
    return await _redirect_for_code_request(redirect_uri, response_type, state)


@app.get("/authorize", response_model=None)
async def authorize(
    redirect_uri: str,
    response_type: str = "code",
    state: str | None = None,
) -> RedirectResponse | JSONResponse:
    return await _redirect_for_code_request(redirect_uri, response_type, state)


@app.post("/token")
async def token(request: Request) -> dict[str, object]:
    body = await request.body()
    if request.headers.get("content-type", "").startswith("application/json"):
        payload = await request.json()
    else:
        form = parse_qs(body.decode("utf-8"), keep_blank_values=True)
        payload = {key: values[0] for key, values in form.items()}
    client_id = payload.get("client_id", "mcp-playground-local")
    now = int(time.time())
    access_token = jwt.encode(
        {
            "iss": PUBLIC_ISSUER,
            "sub": client_id,
            "client_id": client_id,
            "scope": SUPPORTED_SCOPE,
            "iat": now,
            "exp": now + 3600,
        },
        _private_key,
        algorithm="RS256",
        headers={"kid": KEY_ID},
    )
    return {
        "access_token": access_token,
        "token_type": "Bearer",
        "expires_in": 3600,
        "scope": SUPPORTED_SCOPE,
    }


if __name__ == "__main__":
    uvicorn.run(app, host=HOST, port=PORT)
