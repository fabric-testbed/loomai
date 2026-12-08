"""The hub uses one shared Kubernetes ApiClient and closes it at shutdown."""
from __future__ import annotations

import pytest

import app.spawner.kubespawner as ks


class _FakeApiClient:
    instances = 0

    def __init__(self):
        _FakeApiClient.instances += 1
        self.closed = False

    async def close(self):
        self.closed = True


class _FakeCore:
    def __init__(self, api):
        self.api = api


@pytest.fixture(autouse=True)
def _fake_client(monkeypatch):
    _FakeApiClient.instances = 0
    monkeypatch.setattr(ks.k8s_client, "ApiClient", _FakeApiClient)
    monkeypatch.setattr(ks.k8s_client, "CoreV1Api", _FakeCore)
    monkeypatch.setattr(ks, "_api_client", None)
    yield


@pytest.mark.asyncio
async def test_core_v1_api_reuses_one_client():
    a, b, c = ks.core_v1_api(), ks.core_v1_api(), ks.core_v1_api()
    assert _FakeApiClient.instances == 1
    assert a.api is b.api is c.api


@pytest.mark.asyncio
async def test_close_k8s_client_closes_and_resets():
    api = ks.core_v1_api().api
    await ks.close_k8s_client()
    assert api.closed is True and ks._api_client is None
    await ks.close_k8s_client()            # idempotent
    ks.core_v1_api()                       # a later call builds a fresh client
    assert _FakeApiClient.instances == 2


def test_no_call_site_builds_its_own_client():
    import pathlib, re
    app_dir = pathlib.Path(ks.__file__).resolve().parents[1]
    offenders = [str(p.relative_to(app_dir)) for p in app_dir.rglob("*.py")
                 if re.search(r"k8s_client\.CoreV1Api\(\)", p.read_text())]
    assert offenders == [], offenders
