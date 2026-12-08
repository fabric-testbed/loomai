"""Machine API for the home-archiver CronJob.

Lists users whose home volume is eligible for archiving: no activity for the
given number of days and no running server. Authenticated with a dedicated
bearer token (``ARCHIVER_API_TOKEN``); the endpoint does not exist while the
token is unset. See docs/HOME_ARCHIVE.md.
"""

from __future__ import annotations

import datetime
import hmac
import logging

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.config import settings
from app.db.models import User
from app.db.session import get_db
from app.spawner.pvc import user_pvc_name

logger = logging.getLogger(__name__)
router = APIRouter()


def _require_archiver(request: Request) -> None:
    """Dependency: require the archiver bearer token."""
    expected = settings.ARCHIVER_API_TOKEN
    if not expected:
        raise HTTPException(status_code=404, detail="Not found")
    header = request.headers.get("Authorization", "")
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not hmac.compare_digest(token, expected):
        raise HTTPException(status_code=401, detail="Invalid archiver token")


def last_activity_of(user: User) -> datetime.datetime | None:
    """Most recent of the user's login, server activity and creation time."""
    stamps = [user.last_login, user.created_at]
    stamps += [s.last_activity for s in user.servers]
    stamps = [t for t in stamps if t is not None]
    return max(stamps) if stamps else None


@router.get("/hub/api/archive/candidates", dependencies=[Depends(_require_archiver)])
async def archive_candidates(
    # 0 allows a single-user end-to-end test (archiver --user X --idle-days 0);
    # the archiver refuses values below 365 without --user.
    days: int = Query(365, ge=0),
    db: AsyncSession = Depends(get_db),
):
    """Users idle for at least ``days`` days with no server running."""
    # Timestamps are stored as naive UTC.
    cutoff = datetime.datetime.utcnow() - datetime.timedelta(days=days)
    result = await db.execute(select(User).options(selectinload(User.servers)))

    candidates = []
    for user in result.scalars().all():
        if any(s.state != "stopped" for s in user.servers):
            continue
        last = last_activity_of(user)
        if last is None or last > cutoff:
            continue
        candidates.append({
            "username": user.username,
            "pvc_name": user_pvc_name(user.username),
            "last_activity": last.isoformat() + "Z",
        })

    logger.info("Archive candidates (idle >= %d days): %d", days, len(candidates))
    return {"candidates": candidates}
