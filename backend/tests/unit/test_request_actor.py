"""Tests for agent/user request attribution used by the agent lease cap."""

import asyncio

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import request_actor
from app.fablib_executor import run_in_fablib_pool


def _app() -> FastAPI:
    app = FastAPI()
    app.add_middleware(request_actor.ActorMiddleware)

    @app.get("/actor")
    async def actor():
        # Read in the FABlib pool as well, where most route work runs.
        in_pool = await run_in_fablib_pool(request_actor.is_agent_request)
        return {"agent": request_actor.is_agent_request(), "in_pool": in_pool}

    return app


def test_requests_default_to_user():
    resp = TestClient(_app()).get("/actor")
    assert resp.json() == {"agent": False, "in_pool": False}


def test_agent_header_marks_request_and_reaches_fablib_pool():
    resp = TestClient(_app()).get("/actor", headers={request_actor.ACTOR_HEADER: "Agent"})
    assert resp.json() == {"agent": True, "in_pool": True}


def test_unknown_header_value_is_user():
    resp = TestClient(_app()).get("/actor", headers={request_actor.ACTOR_HEADER: "admin"})
    assert resp.json()["agent"] is False


def test_agent_actor_is_scoped_to_block():
    assert not request_actor.is_agent_request()
    with request_actor.agent_actor():
        assert request_actor.is_agent_request()
        assert asyncio.run(run_in_fablib_pool(request_actor.is_agent_request))
    assert not request_actor.is_agent_request()


def test_cap_only_returned_for_agents(monkeypatch):
    from app import settings_manager

    monkeypatch.setattr(settings_manager, "get_max_slice_lease_hours", lambda: 6)
    assert settings_manager.get_request_lease_cap_hours() is None
    with request_actor.agent_actor():
        assert settings_manager.get_request_lease_cap_hours() == 6


# ---- FABRIC client headers (fabrictestbed >= 2.1.1)

from fabrictestbed.external_api import client_headers as fabric_headers


def _fabric_app() -> FastAPI:
    app = FastAPI()
    app.add_middleware(request_actor.ActorMiddleware)

    @app.get("/fabric-headers")
    async def headers():
        # What a FABlib call would send, here and in the FABlib pool
        in_pool = await run_in_fablib_pool(fabric_headers.get_client_headers)
        return {"here": fabric_headers.get_client_headers(), "in_pool": in_pool}

    return app


def test_fabric_calls_carry_the_request_actor():
    client = TestClient(_fabric_app())
    agent = client.get("/fabric-headers", headers={request_actor.ACTOR_HEADER: "agent"}).json()
    user = client.get("/fabric-headers").json()
    assert agent["here"][request_actor.ACTOR_HEADER] == "agent"
    assert agent["in_pool"][request_actor.ACTOR_HEADER] == "agent"
    assert user["in_pool"][request_actor.ACTOR_HEADER] == "user"


def test_agent_actor_block_marks_fabric_calls():
    assert request_actor.ACTOR_HEADER not in fabric_headers.get_client_headers()
    with request_actor.agent_actor():
        assert fabric_headers.get_client_headers()[request_actor.ACTOR_HEADER] == "agent"
        in_pool = asyncio.run(run_in_fablib_pool(fabric_headers.get_client_headers))
        assert in_pool[request_actor.ACTOR_HEADER] == "agent"
    assert request_actor.ACTOR_HEADER not in fabric_headers.get_client_headers()


def test_fabric_calls_say_loomai_and_its_version_only():
    from app.routes.config import CURRENT_VERSION

    try:
        request_actor.configure_fabric_client_headers()
        sent = fabric_headers.get_client_headers()
        assert sent["X-LoomAI-Version"] == CURRENT_VERSION
        assert sent["User-Agent"].startswith("fabrictestbed/")
        # The user and IP tracking headers are not sent to FABRIC
        assert "X-LoomAI-User" not in sent and "X-LoomAI-IP" not in sent
    finally:
        fabric_headers.set_client_headers(None)


# ---- Operation id on FABRIC calls (X-LoomAI-Op-Id)

import re as _re

UUID_RE = _re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")


def test_agent_request_gets_an_op_id_on_fabric_calls_and_in_the_response():
    resp = TestClient(_fabric_app()).get("/fabric-headers", headers={request_actor.ACTOR_HEADER: "agent"})
    op = resp.headers.get(request_actor.OP_ID_HEADER)
    assert op and UUID_RE.match(op)
    assert resp.json()["in_pool"][request_actor.OP_ID_HEADER] == op


def test_users_own_requests_get_no_op_id():
    resp = TestClient(_fabric_app()).get("/fabric-headers")
    assert request_actor.OP_ID_HEADER not in resp.headers
    assert request_actor.OP_ID_HEADER not in resp.json()["in_pool"]


def test_callers_op_id_is_used_when_plain():
    client = TestClient(_fabric_app())
    resp = client.get("/fabric-headers", headers={request_actor.OP_ID_HEADER: "harness:7"})
    assert resp.headers[request_actor.OP_ID_HEADER] == "harness:7"
    assert resp.json()["in_pool"][request_actor.OP_ID_HEADER] == "harness:7"
    bad = client.get("/fabric-headers", headers={request_actor.OP_ID_HEADER: "a b;c"})
    assert request_actor.OP_ID_HEADER not in bad.headers


def test_tool_call_op_id_replaces_the_requests():
    from app import telemetry
    with request_actor.fabric_op_id("request-op"):
        with telemetry.tool_span("list_slices") as span:
            inner = fabric_headers.get_client_headers()[request_actor.OP_ID_HEADER]
            span_op = span.attributes.get("loomai.op_id") if span.is_recording() else None
        assert fabric_headers.get_client_headers()[request_actor.OP_ID_HEADER] == "request-op"
    assert inner != "request-op" and UUID_RE.match(inner)
    if span_op:
        assert inner == span_op
    assert request_actor.OP_ID_HEADER not in fabric_headers.get_client_headers()
