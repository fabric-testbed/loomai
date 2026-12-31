"""Credential boundary: a request is an agent's because of who opened it."""

from __future__ import annotations

import ipaddress

import pytest

from app import peer_identity as pi
from app import request_actor

AGENT_UID, FABRIC_UID = 1001, 1000
POD = ipaddress.ip_address("10.42.0.7")
LO = ipaddress.ip_address("127.0.0.1")


@pytest.fixture
def table(monkeypatch):
    sockets: list = []
    monkeypatch.setattr(pi, "agent_uid", lambda: AGENT_UID)
    monkeypatch.setattr(pi, "_sockets", lambda: iter(sockets))
    monkeypatch.setattr(pi, "local_addresses", lambda: frozenset({LO, POD}))
    return sockets


def scope(client, peer=None):
    headers = [(b"x-loomai-peer", peer.encode())] if peer else []
    return {"type": "http", "client": client, "headers": headers}


def test_proc_addresses_decode():
    assert pi._proc_addr("0100007F:1F40") == (LO, 8000)
    assert pi._proc_addr("0000000000000000FFFF00000100007F:0050") == (LO, 80)
    assert pi._proc_addr("00000000000000000000000001000000:0050") == (ipaddress.ip_address("::1"), 80)


def test_a_direct_local_connection_is_judged_by_its_owner(table):
    table += [(LO, 40001, AGENT_UID), (LO, 40002, FABRIC_UID)]
    assert pi.is_agent_peer(scope(("127.0.0.1", 40001))) is True
    assert pi.is_agent_peer(scope(("127.0.0.1", 40002))) is False


def test_a_forged_peer_header_does_not_hide_an_agent(table):
    table += [(LO, 40001, AGENT_UID)]
    assert pi.is_agent_peer(scope(("127.0.0.1", 40001), peer="203.0.113.9:5555")) is True


def test_an_agent_behind_nginx_is_found(table):
    # nginx (fabric) connects to the backend; its client was the agent
    table += [(LO, 40010, FABRIC_UID), (LO, 40011, AGENT_UID)]
    assert pi.is_agent_peer(scope(("127.0.0.1", 40010), peer="127.0.0.1:40011")) is True
    # the split frontend container: the agent connected out from the pod address
    table += [(POD, 40020, AGENT_UID)]
    assert pi.is_agent_peer(scope(("172.18.0.3", 51000), peer="10.42.0.7:40020")) is True


def test_the_browser_from_outside_is_a_person(table):
    table += [(LO, 40010, FABRIC_UID)]
    assert pi.is_agent_peer(scope(("127.0.0.1", 40010), peer="203.0.113.9:5555")) is False
    assert pi.is_agent_peer(scope(("172.18.0.3", 51000), peer="198.51.100.4:443")) is False
    assert pi.is_agent_peer(scope(("198.51.100.4", 443))) is False


def test_a_forged_header_does_not_hide_an_agent_on_an_unlisted_local_address(table, monkeypatch):
    # The pod address is missing from the local list (fib_trie unreadable, or
    # the list was cached before the interface came up); the socket table
    # still shows the connection is the agent's, so a header naming an outside
    # address cannot make it a person's
    monkeypatch.setattr(pi, "local_addresses", lambda: frozenset({LO}))
    table += [(POD, 40030, AGENT_UID)]
    assert pi.is_agent_peer(scope(("10.42.0.7", 40030), peer="203.0.113.9:5555")) is True
    assert pi.is_agent_peer(scope(("10.42.0.7", 40030))) is True


def test_a_local_connection_with_no_owner_fails_closed(table):
    assert pi.is_agent_peer(scope(("127.0.0.1", 49999))) is True


def test_no_agent_user_means_no_change(monkeypatch):
    monkeypatch.setattr(pi, "agent_uid", lambda: None)
    assert pi.is_agent_peer(scope(("127.0.0.1", 40001))) is False


async def _run(middleware_scope, monkeypatch, agent: bool):
    monkeypatch.setattr(request_actor, "_peer_is_agent", lambda scope: agent)
    seen = {}

    async def app(scope, receive, send):
        seen["agent"] = request_actor.is_agent_request()
        seen["called"] = True

    sent = []

    async def send(message):
        sent.append(message)

    await request_actor.ActorMiddleware(app)(middleware_scope, None, send)
    return seen, sent


async def test_the_middleware_labels_an_agent_peer_without_the_header(monkeypatch):
    seen, _ = await _run({"type": "http", "headers": [], "client": ("127.0.0.1", 1)}, monkeypatch, agent=True)
    assert seen["agent"] is True
    seen, _ = await _run({"type": "http", "headers": [], "client": ("127.0.0.1", 1)}, monkeypatch, agent=False)
    assert seen["agent"] is False


async def test_an_agent_cannot_open_a_terminal_websocket(monkeypatch):
    ws = {"type": "websocket", "path": "/ws/terminal/container", "headers": [], "client": ("127.0.0.1", 1)}
    seen, sent = await _run(ws, monkeypatch, agent=True)
    assert "called" not in seen and sent[0]["type"] == "websocket.close" and sent[0]["code"] == 4403
    seen, _ = await _run(ws, monkeypatch, agent=False)
    assert seen["called"] is True
    seen, _ = await _run({**ws, "path": "/ws/logs"}, monkeypatch, agent=True)
    assert seen["called"] is True


async def test_a_failed_lookup_counts_as_an_agent(monkeypatch):
    def broken(scope):
        raise OSError("no /proc")

    monkeypatch.setattr(pi, "is_agent_peer", broken)
    seen = {}

    async def app(scope, receive, send):
        seen["agent"] = request_actor.is_agent_request()

    async def send(message):
        pass

    scope = {"type": "http", "headers": [], "client": ("127.0.0.1", 1)}
    await request_actor.ActorMiddleware(app)(scope, None, send)
    assert seen["agent"] is True
