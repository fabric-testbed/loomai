"""Background idle culler for inactive single-user pods."""

from __future__ import annotations

import asyncio
import datetime
import logging
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.config import settings
from app.culler.policy import cull_deadline
from app.db.models import Server, User
from app.proxy.chp_client import delete_route
from app.spawner.kubespawner import stop_user_pod
from app.spawner.pod_template import sanitize_username

logger = logging.getLogger(__name__)

_culler_task: asyncio.Task | None = None


def _same(column, value):
    """SQL condition: the column still holds the value we read (NULL-safe)."""
    return column.is_(None) if value is None else column == value


async def _cull_once(session_maker: async_sessionmaker) -> None:
    """Run one culling pass over all running servers."""
    now = datetime.datetime.utcnow()

    async with session_maker() as db:
        stmt = (
            select(Server, User)
            .join(User, Server.user_id == User.id)
            .where(Server.state.in_(["ready", "pending"]))
        )
        result = await db.execute(stmt)
        rows = result.all()

    policy = settings.cull_policy
    for server, user in rows:
        deadline = cull_deadline(
            server.started_at, server.last_activity, server.last_busy, policy,
            activity_reported=bool(server.activity_reported),
        )
        should_cull = deadline is not None and now >= deadline.at
        reason = ""
        if should_cull:
            overdue = (now - deadline.at).total_seconds()
            reason = {
                "idle": f"idle for more than {policy.idle_timeout}s",
                "max_age": f"older than {policy.max_age}s and idle",
                "legacy": f"no activity reporting; {policy.legacy_timeout}s since start",
            }.get(deadline.reason, deadline.reason) + f" (deadline passed {overdue:.0f}s ago)"

        if should_cull:
            logger.info(
                "Culling server for user %s (pod=%s): %s",
                user.username,
                server.pod_name,
                reason,
            )
            # Claim the server before stopping it. The rows above were read a
            # moment ago (and earlier servers in this pass may have taken a
            # while to stop); if the user or a job reported since, the claim
            # finds changed timestamps, matches nothing, and the server lives.
            # Once claimed it is no longer "ready", so a report that arrives
            # after this point is answered with "not running" instead of
            # looking like it saved a session that is already going down.
            async with session_maker() as db:
                claimed = await db.execute(
                    update(Server)
                    .where(
                        Server.id == server.id,
                        Server.state == server.state,
                        _same(Server.last_activity, server.last_activity),
                        _same(Server.last_busy, server.last_busy),
                    )
                    .values(state="stopping")
                )
                await db.commit()
            if claimed.rowcount != 1:
                logger.info(
                    "Not culling server for user %s: activity arrived since it was checked",
                    user.username,
                )
                continue

            try:
                # Stop the pod
                await stop_user_pod(user.username)

                # Remove proxy route
                safe = sanitize_username(user.username)
                try:
                    await delete_route(f"/user/{safe}/")
                except Exception:
                    logger.warning("Failed to remove proxy route for %s", user.username)

                # Update server state
                async with session_maker() as db:
                    await db.execute(
                        update(Server)
                        .where(Server.id == server.id)
                        .values(state="stopped")
                    )
                    await db.commit()

                logger.info("Successfully culled server for user %s", user.username)

            except Exception:
                logger.exception("Error culling server for user %s", user.username)
                # Release the claim so the next pass tries again; left as
                # "stopping" the server would never be looked at again.
                try:
                    async with session_maker() as db:
                        await db.execute(
                            update(Server)
                            .where(Server.id == server.id, Server.state == "stopping")
                            .values(state=server.state)
                        )
                        await db.commit()
                except Exception:
                    logger.exception("Could not release cull claim for user %s", user.username)


async def _culler_loop(session_maker: async_sessionmaker) -> None:
    """Run the culler in a loop."""
    logger.info(
        "Idle culler started (every=%ds, idle=%ds, max_age=%ds when idle %ds, busy_max=%ds)",
        settings.CULL_EVERY,
        settings.CULL_TIMEOUT,
        settings.CULL_MAX_AGE,
        settings.CULL_MAX_AGE_IDLE_GRACE,
        settings.CULL_BUSY_MAX,
    )
    while True:
        try:
            await asyncio.sleep(settings.CULL_EVERY)
            await _cull_once(session_maker)
        except asyncio.CancelledError:
            logger.info("Idle culler cancelled")
            break
        except Exception:
            logger.exception("Error in idle culler loop")


def start_culler(session_maker: async_sessionmaker) -> asyncio.Task | None:
    """Start the idle culler background task.

    Args:
        session_maker: Async session factory for DB access.

    Returns:
        The asyncio Task, or None if culling is disabled.
    """
    global _culler_task

    if not settings.CULL_ENABLED:
        logger.info("Idle culler is disabled")
        return None

    _culler_task = asyncio.create_task(_culler_loop(session_maker))
    return _culler_task


def stop_culler() -> None:
    """Cancel the culler task if running."""
    global _culler_task
    if _culler_task and not _culler_task.done():
        _culler_task.cancel()
        _culler_task = None
