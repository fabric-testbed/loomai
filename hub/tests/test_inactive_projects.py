"""A role outlives its project: inactive projects must not be auto-selected.

The Credential Manager refuses to issue a token for an inactive project, so a
pod configured with one starts without FABRIC credentials.
"""
from __future__ import annotations

import httpx
import pytest

from app.auth import fabric_auth
from app.auth.fabric_auth import split_inactive_projects

EXPIRED = {"uuid": "5ae95333-17bd-49aa-adbc-be756344f453", "name": "expired"}
LIVE = {"uuid": "7aea9496-8e6f-4d7c-9918-0167376191c4", "name": "live"}
OTHER = {"uuid": "6b8dd6eb-4b2b-4656-b3ee-ce61f91a12b4", "name": "other"}


@pytest.fixture
def core_api(monkeypatch):
    """Serve /core-api-metrics/projects-details/{uuid} from a dict of replies."""
    class Replies(dict):
        seen: list[tuple[str, str]]

    replies = Replies()
    seen: list[tuple[str, str]] = []
    real_client = httpx.AsyncClient

    def handler(request: httpx.Request) -> httpx.Response:
        uuid = request.url.path.rsplit("/", 1)[-1]
        seen.append((request.url.path, request.headers.get("authorization", "")))
        reply = replies[uuid]
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(
        fabric_auth.httpx, "AsyncClient",
        lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw),
    )
    monkeypatch.setattr(fabric_auth.settings, "FABRIC_CORE_API_HOST", "https://core.invalid")
    monkeypatch.setattr(fabric_auth.settings, "FABRIC_CORE_API_BEARER_TOKEN", "svc-token")
    replies.seen = seen
    return replies


def details(active) -> httpx.Response:
    return httpx.Response(200, json={"results": [{"active": active, "expires_on": "x"}], "size": 1})


async def test_inactive_project_is_dropped_and_order_is_kept(core_api):
    core_api.update({EXPIRED["uuid"]: details(False), LIVE["uuid"]: details(True), OTHER["uuid"]: details(True)})
    result, inactive = await split_inactive_projects([EXPIRED, LIVE, OTHER])
    assert [p["uuid"] for p in result] == [LIVE["uuid"], OTHER["uuid"]]
    assert inactive == [{**EXPIRED, "active": False}]
    assert all(p["active"] is True for p in result)
    assert result[0]["name"] == "live"


async def test_lookup_uses_the_service_token(core_api):
    core_api[LIVE["uuid"]] = details(True)
    await split_inactive_projects([LIVE])
    assert core_api.seen == [
        (f"/core-api-metrics/projects-details/{LIVE['uuid']}", "Bearer svc-token")]


@pytest.mark.parametrize("reply", [
    httpx.Response(500, text="boom"),
    httpx.Response(401, json={"errors": []}),
    httpx.Response(200, text="not json"),
    httpx.Response(200, json={"results": []}),
    httpx.Response(200, json={"results": [{"active": "yes"}]}),
    httpx.Response(200, json=["unexpected"]),
    httpx.ConnectError("unreachable"),
])
async def test_unknown_status_keeps_the_project_unmarked(core_api, reply):
    core_api.update({EXPIRED["uuid"]: reply, LIVE["uuid"]: details(True)})
    result, inactive = await split_inactive_projects([EXPIRED, LIVE])
    assert inactive == []
    assert [p["uuid"] for p in result] == [EXPIRED["uuid"], LIVE["uuid"]]
    assert "active" not in result[0]
    assert result[1]["active"] is True


async def test_all_inactive_leaves_nothing_to_select(core_api):
    core_api[EXPIRED["uuid"]] = details(False)
    assert await split_inactive_projects([EXPIRED]) == ([], [{**EXPIRED, "active": False}])


async def test_no_projects_makes_no_requests(core_api):
    assert await split_inactive_projects([]) == ([], [])
    assert core_api.seen == []


async def test_input_is_not_mutated(core_api):
    core_api[LIVE["uuid"]] = details(True)
    project = dict(LIVE)
    await split_inactive_projects([project])
    assert project == LIVE


async def test_inactive_is_reported_even_when_another_lookup_fails(core_api):
    """Partial Core API failure must not hide what IS known to be inactive."""
    core_api.update({EXPIRED["uuid"]: details(False), LIVE["uuid"]: httpx.Response(503),
                     OTHER["uuid"]: details(True)})
    usable, inactive = await split_inactive_projects([EXPIRED, LIVE, OTHER])
    assert [p["uuid"] for p in inactive] == [EXPIRED["uuid"]]
    assert [(p["uuid"], p.get("active")) for p in usable] == [(LIVE["uuid"], None), (OTHER["uuid"], True)]
