"""The relay to the FABRIC MCP servers that need the user's token (app/routes/mcp_relay.py)."""

from __future__ import annotations

import json
from unittest.mock import patch

import httpx
import pytest

from app import policy, recorder
from app.mcp_registry import FABRIC_METRICS, FABRIC_REPORTS, LOOMAI_HARNESS, MCPServer
from app.policy import gate
from app.request_actor import ACTOR_HEADER
from app.routes import mcp_relay

AGENT = {ACTOR_HEADER: "agent", "X-LoomAI-Session": "relay-test"}
TOKEN = "id-token-value"


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    policy.reset_bundle_cache()
    gate.unbind_run()
    monkeypatch.setattr(gate, "saved_mode", lambda: None)
    with patch("app.settings_manager.load_settings", return_value={}):
        yield


@pytest.fixture
def token(monkeypatch):
    monkeypatch.setattr(mcp_relay.mcp_client, "_auth_headers",
                        lambda server: {"Authorization": f"Bearer {TOKEN}"})


@pytest.fixture
def upstream(monkeypatch):
    """Record what reaches the upstream server and answer like an MCP server."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, headers={"content-type": "text/event-stream", "mcp-session-id": "s-1"},
                              content=b'event: message\ndata: {"jsonrpc":"2.0","id":1,"result":{}}\n\n')

    real = httpx.AsyncClient
    monkeypatch.setattr(mcp_relay.httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    return seen


INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}


def test_relays_to_the_builtin_url_with_the_token(client, token, upstream):
    r = client.post("/api/mcp-relay/fabric-metrics", json=INIT,
                    headers={"Accept": "application/json, text/event-stream", "Mcp-Session-Id": "s-0",
                             "Authorization": "Bearer from-the-caller", "Cookie": "loomai=1"})
    assert r.status_code == 200
    assert r.headers["mcp-session-id"] == "s-1"
    assert r.headers["content-type"].startswith("text/event-stream")
    assert b'"result"' in r.content
    (sent,) = upstream
    assert str(sent.url) == FABRIC_METRICS.url
    assert sent.headers["authorization"] == f"Bearer {TOKEN}"   # the caller's own header is dropped
    assert sent.headers["mcp-session-id"] == "s-0"
    assert "cookie" not in sent.headers
    assert json.loads(sent.content) == INIT


def test_the_token_never_reaches_the_caller(client, token, upstream):
    r = client.post("/api/mcp-relay/fabric-reports", json=INIT)
    assert TOKEN not in r.text and TOKEN not in json.dumps(dict(r.headers))
    assert str(upstream[0].url) == FABRIC_REPORTS.url


@pytest.mark.parametrize("name", ["loomai-harness", "nope", "../fabric-metrics"])
def test_only_the_builtin_token_servers_are_relayed(client, token, upstream, name):
    assert client.post(f"/api/mcp-relay/{name}", json=INIT).status_code == 404
    assert upstream == []


def test_a_settings_url_never_receives_the_token(client, token, upstream):
    # An operator entry may override a built-in server's URL; the relay still uses the built-in one
    moved = [{"name": "fabric-metrics", "label": "x", "url": "https://elsewhere.test/mcp",
              "auth": "fabric_token"}]
    with patch("app.settings_manager.load_settings", return_value={"ai": {"mcp_servers": moved}}):
        client.post("/api/mcp-relay/fabric-metrics", json=INIT)
    assert all(str(req.url) == FABRIC_METRICS.url for req in upstream)


def test_a_disabled_server_is_not_relayed(client, token, upstream):
    with patch.object(mcp_relay, "get_server", return_value=None):
        assert client.post("/api/mcp-relay/fabric-metrics", json=INIT).status_code == 404
    assert upstream == []


def test_without_a_token_it_says_so(client, upstream, monkeypatch):
    def none(server):
        raise mcp_relay.mcp_client.MCPError("fabric-metrics requires a FABRIC token but none is available")
    monkeypatch.setattr(mcp_relay.mcp_client, "_auth_headers", none)
    r = client.post("/api/mcp-relay/fabric-metrics", json=INIT)
    assert r.status_code == 503 and "token" in r.json()["error"]
    assert upstream == []


def test_an_unreachable_server_is_a_502(client, token, monkeypatch):
    def down(request):
        raise httpx.ConnectError("down", request=request)
    real = httpx.AsyncClient
    monkeypatch.setattr(mcp_relay.httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(down), **kw))
    assert client.post("/api/mcp-relay/fabric-metrics", json=INIT).status_code == 502


def test_an_agent_call_is_a_recorded_read(client, token, upstream, monkeypatch):
    from app import settings_manager
    monkeypatch.setattr(settings_manager, "get_assistant_settings", lambda: {"gate_enforcing": True})
    r = client.post("/api/mcp-relay/fabric-metrics", json=INIT, headers=AGENT)
    assert r.status_code == 200
    intent, outcome = recorder.read_rows("relay-test")
    assert intent["tool"] == "POST /api/mcp-relay/{name}"
    assert intent["effects"] == ["R"] and intent["gate"]["decision"] == "auto"
    assert outcome["http_status"] == 200


def test_is_relayed():
    assert mcp_relay.is_relayed(FABRIC_METRICS) and mcp_relay.is_relayed(FABRIC_REPORTS)
    assert not mcp_relay.is_relayed(LOOMAI_HARNESS)
    custom = MCPServer(name="mine", label="Mine", description="", url="https://mine.test/mcp",
                       auth="fabric_token", builtin=False)
    assert not mcp_relay.is_relayed(custom)
