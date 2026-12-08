"""Prometheus metrics for the LoomAI hub: who uses the hosted service, and how much.

``GET /hub/metrics`` renders the Prometheus text exposition format straight from
the hub database on every scrape (a handful of COUNT queries), so it needs no
extra dependency and never drifts from the admin dashboard's numbers.

Only aggregates are exposed: never usernames, pod names or tokens. If
``HUB_METRICS_TOKEN`` is configured, the scraper must send
``Authorization: Bearer <token>``; otherwise reach-ability is left to the
cluster's NetworkPolicy (the hub Service is ClusterIP).
"""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import PlainTextResponse
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import __version__
from app.config import settings
from app.db.models import Server, User
from app.db.session import get_db

router = APIRouter()
logger = logging.getLogger(__name__)

# User home volumes outlive hub user records (the hub DB was not persistent before
# 2026-09-14), so the volume count is the lifetime "users who ever started LoomAI".
USER_VOLUME_SELECTOR = "app=loomai,component=user-storage"
# The count only changes when a brand-new user first spawns, and each listing
# returns the full PVC objects (~2 KB each, ~266 KB for 121 users), so cache it
# for an hour rather than re-listing on every scrape.
_VOLUME_CACHE_TTL = 3600.0
# Hard ceiling on the whole lookup: a slow or hung API server must never stall /hub/metrics.
_VOLUME_LOOKUP_TIMEOUT = 5.0
_volume_cache: dict[str, float | int | None] = {"at": 0.0, "count": None}


async def _list_user_volumes() -> int:
    from app.spawner.kubespawner import _ensure_k8s_client, core_v1_api

    await _ensure_k8s_client()
    core_v1 = core_v1_api()  # shared, process-wide client (closed at hub shutdown)
    count = 0
    cont: str | None = None
    while True:
        resp = await core_v1.list_namespaced_persistent_volume_claim(
            namespace=settings.K8S_NAMESPACE, label_selector=USER_VOLUME_SELECTOR,
            limit=500, _continue=cont, _request_timeout=_VOLUME_LOOKUP_TIMEOUT,
        )
        count += len(resp.items or [])
        cont = getattr(resp.metadata, "_continue", None)
        if not cont:
            return count


async def count_user_volumes() -> int | None:
    """Number of per-user PVCs in the hub namespace, cached 1 h; None if the API is unavailable."""
    now = time.monotonic()
    if _volume_cache["count"] is not None and now - float(_volume_cache["at"] or 0) < _VOLUME_CACHE_TTL:
        return int(_volume_cache["count"])  # type: ignore[arg-type]
    try:
        count = await asyncio.wait_for(_list_user_volumes(), timeout=_VOLUME_LOOKUP_TIMEOUT)
    except Exception as exc:  # incl. TimeoutError: metrics must never fail or hang on Kubernetes
        logger.warning("user volume count unavailable: %s", type(exc).__name__)
        return int(_volume_cache["count"]) if _volume_cache["count"] is not None else None  # type: ignore[arg-type]
    _volume_cache.update({"at": now, "count": count})
    return count

ACTIVE_WINDOWS = {"1d": 1, "7d": 7, "30d": 30}
SERVER_STATES = ("pending", "ready", "stopping", "stopped")


def _check_token(request: Request) -> None:
    token = getattr(settings, "HUB_METRICS_TOKEN", "") or ""
    if not token:
        return
    auth = request.headers.get("authorization", "")
    if auth != f"Bearer {token}":
        raise HTTPException(status_code=401, detail="metrics token required")


async def collect(db: AsyncSession, now: datetime | None = None) -> dict[str, object]:
    """Return the aggregate numbers behind the exposition (also used by tests)."""
    now = now or datetime.utcnow()
    users_total = (await db.execute(select(func.count(User.id)))).scalar_one()
    active: dict[str, int] = {}
    for label, days in ACTIVE_WINDOWS.items():
        since = now - timedelta(days=days)
        active[label] = (await db.execute(
            select(func.count(User.id)).where(User.last_login >= since)
        )).scalar_one()
    servers: dict[str, int] = {state: 0 for state in SERVER_STATES}
    rows = (await db.execute(select(Server.state, func.count(Server.id)).group_by(Server.state))).all()
    for state, count in rows:
        servers[str(state or "stopped")] = int(count)
    servers_active_1h = (await db.execute(
        select(func.count(Server.id)).where(
            Server.state == "ready", Server.last_activity >= now - timedelta(hours=1)
        )
    )).scalar_one()
    return {
        "user_volumes": await count_user_volumes(),
        "users_total": int(users_total),
        "users_active": active,
        "servers": servers,
        "servers_active_1h": int(servers_active_1h),
    }


def render(stats: dict[str, object]) -> str:
    lines = [
        "# HELP loomai_hub_info Hub build information.",
        "# TYPE loomai_hub_info gauge",
        f'loomai_hub_info{{version="{__version__}"}} 1',
        "# HELP loomai_hub_users_total Users with a hub record (records kept since 2026-09-14).",
        "# TYPE loomai_hub_users_total gauge",
        f"loomai_hub_users_total {stats['users_total']}",
        "# HELP loomai_hub_users_active Users whose last login falls inside the window.",
        "# TYPE loomai_hub_users_active gauge",
    ]
    for label, count in stats["users_active"].items():  # type: ignore[union-attr]
        lines.append(f'loomai_hub_users_active{{window="{label}"}} {count}')
    if stats.get("user_volumes") is not None:
        lines += [
            "# HELP loomai_hub_user_volumes Per-user home volumes: everyone who has ever started a LoomAI session.",
            "# TYPE loomai_hub_user_volumes gauge",
            f"loomai_hub_user_volumes {stats['user_volumes']}",
        ]
    lines += [
        "# HELP loomai_hub_servers User servers (LoomAI pods) by state.",
        "# TYPE loomai_hub_servers gauge",
    ]
    for state, count in stats["servers"].items():  # type: ignore[union-attr]
        lines.append(f'loomai_hub_servers{{state="{state}"}} {count}')
    lines += [
        "# HELP loomai_hub_servers_active_1h Ready servers with user activity reported in the last hour.",
        "# TYPE loomai_hub_servers_active_1h gauge",
        f"loomai_hub_servers_active_1h {stats['servers_active_1h']}",
    ]
    return "\n".join(lines) + "\n"


@router.get("/hub/metrics", response_class=PlainTextResponse, include_in_schema=False)
async def metrics(request: Request, db: AsyncSession = Depends(get_db)) -> PlainTextResponse:
    _check_token(request)
    stats = await collect(db)
    return PlainTextResponse(render(stats), media_type="text/plain; version=0.0.4; charset=utf-8")
