"""A route whose pod is gone, and the FABRIC hosts the hub hands to pods.

Both seen on a k3s test hub (2026-12-22): a user pod deleted outside the hub
left its route in place, so the spawn page sent the browser round
/user/ -> hub -> login -> /user/; and pods were given
``https://beta-2.fabric-testbed.net`` where fabric_rc and FABlib expect a
bare host name.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from app.config import settings
from app.proxy import reconciler as R
from app.spawner import pod_template as T

from tests.test_pod_extra_env import _build, _env
from tests.test_route_reconciler import LIVE_ROUTES, NOT_FOUND, ROUTED, RUNNING


def _patches(pod, delete=None):
    return (
        patch.object(R, "get_routes", AsyncMock(return_value=LIVE_ROUTES)),
        patch.object(R, "add_route", AsyncMock()),
        patch.object(R, "delete_route", delete or AsyncMock()),
        patch.object(R, "get_pod_status", AsyncMock(return_value=pod)),
    )


class TestStaleRoute:
    async def test_the_spawn_path_drops_a_route_whose_pod_is_gone(self):
        delete = AsyncMock()
        a, b, c, d = _patches(NOT_FOUND, delete)
        with a, b, c, d:
            assert await R.ensure_route(ROUTED, check_pod=True) is False
        delete.assert_awaited_once_with(f"/user/{ROUTED}/")

    async def test_a_live_pod_keeps_its_route(self):
        delete = AsyncMock()
        a, b, c, d = _patches(RUNNING, delete)
        with a, b, c, d:
            assert await R.ensure_route(ROUTED, check_pod=True) is True
        assert delete.await_count == 0

    async def test_the_sweep_does_not_look_up_pods(self):
        a, b, c, d = _patches(NOT_FOUND)
        with a, b, c, d as status:
            assert await R.ensure_route(ROUTED) is True
        assert status.await_count == 0

    async def test_an_unreadable_pod_status_keeps_the_route(self):
        with patch.object(R, "get_routes", AsyncMock(return_value=LIVE_ROUTES)), \
             patch.object(R, "get_pod_status", AsyncMock(side_effect=RuntimeError("api down"))), \
             patch.object(R, "delete_route", AsyncMock()) as delete:
            assert await R.ensure_route(ROUTED, check_pod=True) is True
        assert delete.await_count == 0


@pytest.mark.parametrize("value,expected", [
    ("https://beta-2.fabric-testbed.net", "beta-2.fabric-testbed.net"),
    ("http://beta-3.fabric-testbed.net/", "beta-3.fabric-testbed.net"),
    ("cm.fabric-testbed.net", "cm.fabric-testbed.net"),
    ("", ""),
])
def test_bare_host(value, expected):
    assert T.bare_host(value) == expected


def test_pods_get_bare_host_names(monkeypatch):
    monkeypatch.setattr(settings, "FABRIC_CM_HOST", "beta-2.fabric-testbed.net")
    monkeypatch.setattr(settings, "FABRIC_ORCHESTRATOR_HOST", "beta-7.fabric-testbed.net")
    monkeypatch.setattr(settings, "FABRIC_CORE_API_HOST", "https://beta-3.fabric-testbed.net")
    env = _env(_build())
    assert env["FABRIC_CREDMGR_HOST"] == "beta-2.fabric-testbed.net"
    assert env["FABRIC_ORCHESTRATOR_HOST"] == "beta-7.fabric-testbed.net"
    assert env["FABRIC_CORE_API_HOST"] == "beta-3.fabric-testbed.net"
