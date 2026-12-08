"""Session activity and status.

The culler stops a server that is not in use (app/culler/policy.py). Nothing
used to tell it a server *was* in use, so every server was stopped a fixed
time after it started. These endpoints are how it finds out, and how the page
learns when the server will be stopped so it can warn the user first.

- ``POST /hub/api/activity``: the browser reports that the user did something.
  Authenticated by the hub session cookie.
- ``POST /hub/api/activity/busy``: the user's pod reports a running job.
  Authenticated by the pod's activity token (injected at spawn).
- ``GET /hub/api/session``: when the caller's server will be stopped, and why.
"""

from __future__ import annotations

import datetime
import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.pod_token import username_from_pod_activity_token
from app.auth.session import get_current_user
from app.config import settings
from app.culler.policy import cull_deadline
from app.db.models import Server, User
from app.db.session import get_db

logger = logging.getLogger(__name__)
router = APIRouter()

_RUNNING_STATES = ("ready", "pending")


def _username_from_pod_token(request: Request) -> str:
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    username = username_from_pod_activity_token(token) if scheme.lower() == "bearer" and token else None
    if not username:
        raise HTTPException(status_code=401, detail="Invalid activity token")
    return username


def _require_session_user(request: Request) -> str:
    session = get_current_user(request)
    if not session or not session.get("username"):
        raise HTTPException(status_code=401, detail="Not authenticated")
    return str(session["username"])


async def _running_server(db: AsyncSession, username: str) -> Server | None:
    stmt = (
        select(Server)
        .join(User, Server.user_id == User.id)
        .where(User.username == username, Server.state.in_(_RUNNING_STATES))
    )
    return (await db.execute(stmt)).scalars().first()


def _iso(value: datetime.datetime | None) -> str | None:
    return value.isoformat() + "Z" if value else None


def session_status(server: Server | None, now: datetime.datetime) -> dict[str, Any]:
    """What the page needs to warn the user before their server is stopped.

    ``seconds_remaining`` is relative to the hub's clock, so the page can
    count down without trusting its own clock to match the hub's.
    """
    if server is None:
        return {"running": False, "cull_enabled": settings.CULL_ENABLED}
    status: dict[str, Any] = {
        "running": True,
        "state": server.state,
        "cull_enabled": settings.CULL_ENABLED,
        "started_at": _iso(server.started_at),
        "last_activity": _iso(server.last_activity),
        "last_busy": _iso(server.last_busy),
        "reports_activity": bool(server.activity_reported),
        "idle_timeout": settings.CULL_TIMEOUT,
        # A stop can come up to this long after the deadline.
        "check_interval": settings.CULL_EVERY,
        "cull_at": None,
        "cull_reason": None,
        "seconds_remaining": None,
    }
    if not settings.CULL_ENABLED:
        return status
    deadline = cull_deadline(
        server.started_at, server.last_activity, server.last_busy, settings.cull_policy,
        activity_reported=bool(server.activity_reported),
    )
    if deadline is not None:
        status["cull_at"] = _iso(deadline.at)
        status["cull_reason"] = deadline.reason
        status["seconds_remaining"] = int((deadline.at - now).total_seconds())
    return status


@router.get("/hub/api/session")
async def get_session(request: Request, db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    """When the caller's server will be stopped if nothing changes."""
    username = _require_session_user(request)
    server = await _running_server(db, username)
    return session_status(server, datetime.datetime.utcnow())


async def _mark(db: AsyncSession, username: str, **values: Any) -> Server | None:
    """Record activity on the user's running server, or return None.

    One conditional UPDATE, not read-then-write: the culler claims a server by
    moving it out of the running states, also in one statement. Whichever
    statement runs first wins outright. If the report is first, the culler's
    claim no longer matches and the server lives. If the claim is first, this
    matches nothing and the caller is told the server is not running, instead
    of being shown a fresh deadline for a server that is already going down.
    """
    server = await _running_server(db, username)
    if server is None:
        return None
    result = await db.execute(
        update(Server)
        .where(Server.id == server.id, Server.state.in_(_RUNNING_STATES))
        .values(activity_reported=True, **values)
    )
    await db.commit()
    if result.rowcount != 1:
        return None
    await db.refresh(server)
    return server


@router.post("/hub/api/activity")
async def report_activity(request: Request, db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    """The user did something in the page: their server is in use."""
    username = _require_session_user(request)
    now = datetime.datetime.utcnow()
    server = await _mark(db, username, last_activity=now)
    return session_status(server, now)


@router.post("/hub/api/activity/busy")
async def report_busy(request: Request, db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    """The pod is running a job, with or without a browser attached."""
    username = _username_from_pod_token(request)
    now = datetime.datetime.utcnow()
    server = await _mark(db, username, last_busy=now)
    if server is None:
        raise HTTPException(status_code=404, detail="No running server")
    status = session_status(server, now)
    return {k: status[k] for k in ("running", "cull_at", "cull_reason", "seconds_remaining")}
