"""GET /hub/metrics: aggregate counts only, Prometheus text format, optional bearer token."""
from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import update

from app.config import settings
from app.db.models import Server, User
from app.db.session import get_db
from app.routes import metrics as M

M._real_count_user_volumes = M.count_user_volumes


def _app(db_maker) -> FastAPI:
    app = FastAPI()
    app.include_router(M.router)

    async def _override():
        async with db_maker() as db:
            yield db

    app.dependency_overrides[get_db] = _override
    return app


@pytest.fixture(autouse=True)
def _no_k8s(monkeypatch):
    """Tests never talk to a cluster; volume count is stubbed per test."""
    async def _none():
        return None
    monkeypatch.setattr(M, "count_user_volumes", _none)


@pytest.mark.asyncio
async def test_collect_counts_users_servers_and_windows(db_maker, add_user):
    await add_user("alice", state="ready")
    await add_user("bob", state="stopped")
    await add_user("carol", state="ready")
    now = datetime.utcnow()
    async with db_maker() as db:
        # alice logged in today and is active; bob 10 days ago; carol 40 days ago
        await db.execute(update(User).where(User.username == "bob").values(last_login=now - timedelta(days=10)))
        await db.execute(update(User).where(User.username == "carol").values(last_login=now - timedelta(days=40)))
        await db.execute(update(Server).where(Server.user_id == 1).values(last_activity=now - timedelta(minutes=5)))
        await db.execute(update(Server).where(Server.user_id == 3).values(last_activity=now - timedelta(hours=5)))
        await db.commit()
    async with db_maker() as db:
        stats = await M.collect(db, now=now)
    assert stats["users_total"] == 3
    assert stats["users_active"] == {"1d": 1, "7d": 1, "30d": 2}
    assert stats["servers"]["ready"] == 2 and stats["servers"]["stopped"] == 1
    assert stats["servers_active_1h"] == 1


@pytest.mark.asyncio
async def test_endpoint_renders_prometheus_text_without_identities(db_maker, add_user, monkeypatch):
    await add_user("alice", state="ready")
    monkeypatch.setattr(settings, "HUB_METRICS_TOKEN", "", raising=False)
    with TestClient(_app(db_maker)) as c:
        r = c.get("/hub/metrics")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/plain")
    body = r.text
    assert "loomai_hub_users_total 1" in body
    assert 'loomai_hub_servers{state="ready"} 1' in body
    assert 'loomai_hub_users_active{window="7d"} 1' in body
    assert "alice" not in body and "sub-" not in body


@pytest.mark.asyncio
async def test_endpoint_requires_token_when_configured(db_maker, add_user, monkeypatch):
    await add_user("alice")
    monkeypatch.setattr(settings, "HUB_METRICS_TOKEN", "s3cret", raising=False)
    with TestClient(_app(db_maker)) as c:
        assert c.get("/hub/metrics").status_code == 401
        assert c.get("/hub/metrics", headers={"Authorization": "Bearer wrong"}).status_code == 401
        ok = c.get("/hub/metrics", headers={"Authorization": "Bearer s3cret"})
    assert ok.status_code == 200 and "loomai_hub_users_total 1" in ok.text


@pytest.mark.asyncio
async def test_user_volumes_rendered_when_available(db_maker, add_user, monkeypatch):
    await add_user("alice")

    async def _121():
        return 121
    monkeypatch.setattr(M, "count_user_volumes", _121)
    monkeypatch.setattr(settings, "HUB_METRICS_TOKEN", "", raising=False)
    with TestClient(_app(db_maker)) as c:
        body = c.get("/hub/metrics").text
    assert "loomai_hub_user_volumes 121" in body
    assert "loomai_hub_users_total 1" in body


@pytest.mark.asyncio
async def test_user_volumes_omitted_when_cluster_unavailable(db_maker, add_user, monkeypatch):
    await add_user("alice")
    monkeypatch.setattr(settings, "HUB_METRICS_TOKEN", "", raising=False)
    with TestClient(_app(db_maker)) as c:
        r = c.get("/hub/metrics")
    assert r.status_code == 200 and "loomai_hub_user_volumes" not in r.text


@pytest.mark.asyncio
async def test_count_user_volumes_pages_and_caches(monkeypatch):
    import types
    import app.spawner.kubespawner as ks
    calls = []

    class _Core:
        async def list_namespaced_persistent_volume_claim(self, namespace, label_selector, limit, _continue, _request_timeout=None):
            calls.append(_continue)
            assert label_selector == "app=loomai,component=user-storage"
            assert _request_timeout is not None
            if _continue is None:
                return types.SimpleNamespace(items=[1] * 500, metadata=types.SimpleNamespace(_continue="p2"))
            return types.SimpleNamespace(items=[1] * 21, metadata=types.SimpleNamespace(_continue=None))

    async def _noop():
        return None
    monkeypatch.setattr(ks, "_ensure_k8s_client", _noop)
    monkeypatch.setattr(ks, "core_v1_api", lambda: _Core())
    real = M.__dict__.get("_real_count_user_volumes")
    M._volume_cache.update({"at": 0.0, "count": None})
    assert await real() == 521
    assert await real() == 521          # second call served from cache
    assert calls == [None, "p2"]


@pytest.mark.asyncio
async def test_count_user_volumes_times_out_instead_of_hanging(monkeypatch):
    """A hung API server must not stall /hub/metrics: give up after the timeout, keep the cached value."""
    import asyncio, time

    async def _hang():
        await asyncio.sleep(3600)

    monkeypatch.setattr(M, "_list_user_volumes", _hang)
    monkeypatch.setattr(M, "_VOLUME_LOOKUP_TIMEOUT", 0.2)
    real = M.__dict__["_real_count_user_volumes"]

    M._volume_cache.update({"at": 0.0, "count": None})
    t0 = time.monotonic()
    assert await real() is None                       # no cached value yet -> omitted
    assert time.monotonic() - t0 < 2

    M._volume_cache.update({"at": 0.0, "count": 121})  # stale cache -> served on timeout
    t0 = time.monotonic()
    assert await real() == 121
    assert time.monotonic() - t0 < 2
