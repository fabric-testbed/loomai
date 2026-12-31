"""Relay to the FABRIC MCP servers that need the user's token.

The FABRIC metrics and reports MCP servers take the user's FABRIC id token as
a bearer token. With the credential boundary (``LOOMAI_AGENT_BOUNDARY=1``)
the coding agents run as a user that cannot read that token, so they cannot
call these servers themselves. The harness wrapper scripts point
``mcp-remote`` at this route instead: the backend adds the token and passes
the MCP messages through unchanged, streaming the answer back (JSON or SSE).

- Only LoomAI's built-in servers that need the token are relayed, and only
  to their built-in URL: settings cannot point the relay, and with it the
  token, at another host.
- An agent's request is gated and recorded like any other REST call
  (``app.rest_gate``); both upstream servers only read, so the policy
  declares these routes R.
- The token never reaches the caller and never appears on a command line
  (the wrappers used to pass it to ``mcp-remote`` as an argument).
"""

from __future__ import annotations

import logging

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.background import BackgroundTask

from app import mcp_client
from app.mcp_registry import BUILTIN_SERVERS, MCPServer, get_server

logger = logging.getLogger(__name__)

router = APIRouter()

#: Request headers MCP's streamable HTTP transport needs; everything else (cookies, any
#: Authorization the caller sends) stays here
_FORWARD_REQUEST = ("content-type", "accept", "mcp-session-id", "mcp-protocol-version", "last-event-id")
#: Response headers passed back (the body is decoded, so no content-encoding or length)
_FORWARD_RESPONSE = ("content-type", "mcp-session-id", "cache-control")
_CONNECT_TIMEOUT = 10.0
#: A POST answer (JSON or a short SSE stream) must start within this; a GET stream may idle
_POST_READ_TIMEOUT = 120.0


def is_relayed(server: MCPServer) -> bool:
    """Whether *server* is one this relay serves: built in, HTTP, and needing the token at its built-in URL."""
    builtin = next((s for s in BUILTIN_SERVERS if s.name == server.name), None)
    return (builtin is not None and builtin.transport == "http" and builtin.auth == "fabric_token"
            and server.url == builtin.url)


def relayed_server(name: str) -> MCPServer | None:
    """The built-in server *name*, if it needs the FABRIC token and is enabled."""
    builtin = next((s for s in BUILTIN_SERVERS if s.name == name), None)
    if builtin is None or builtin.transport != "http" or builtin.auth != "fabric_token":
        return None
    if get_server(name) is None:  # disabled in settings
        return None
    return builtin


def relay_path(name: str) -> str:
    """The path the harness wrappers point ``mcp-remote`` at."""
    return f"/api/mcp-relay/{name}"


@router.api_route("/api/mcp-relay/{name}", methods=["GET", "POST", "DELETE"])
async def relay(name: str, request: Request):
    server = relayed_server(name)
    if server is None:
        return JSONResponse(status_code=404, content={"error": f"No relay for MCP server {name!r}"})
    try:
        auth = mcp_client._auth_headers(server)
    except mcp_client.MCPError as exc:
        return JSONResponse(status_code=503, content={"error": str(exc)})

    headers = {k: v for k in _FORWARD_REQUEST if (v := request.headers.get(k))}
    headers.update(auth)
    body = await request.body()
    method = request.method.upper()
    read_timeout = None if method == "GET" else _POST_READ_TIMEOUT
    client = httpx.AsyncClient(timeout=httpx.Timeout(read_timeout, connect=_CONNECT_TIMEOUT))
    try:
        upstream = await client.send(
            client.build_request(method, server.url, headers=headers, content=body or None),
            stream=True,
        )
    except httpx.HTTPError as exc:
        await client.aclose()
        logger.info("MCP relay to %s failed: %s", name, type(exc).__name__)
        return JSONResponse(status_code=502, content={"error": f"{name} could not be reached"})

    async def close() -> None:
        await upstream.aclose()
        await client.aclose()

    passed = {k: v for k in _FORWARD_RESPONSE if (v := upstream.headers.get(k))}
    return StreamingResponse(upstream.aiter_bytes(), status_code=upstream.status_code,
                             headers=passed, background=BackgroundTask(close))
