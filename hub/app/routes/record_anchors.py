"""Anchors for LoomAI's audit record (WARP phase 1 receipts, secure-agents spec 04 §4.1).

A user's pod keeps a hash-chained audit record of its assistant's tool calls
(``backend/app/recorder.py``). Anything running in the pod can rewrite that
file and its whole chain, so the pod sends each row's hash here as it is
written (``backend/app/record_anchor.py``), and a rewrite no longer matches
what the hub holds.

- ``POST /hub/api/record/anchors``: the pod appends rows. Authenticated by
  the pod's record token (injected at spawn, ``LOOMAI_HUB_RECORD_TOKEN``),
  which names one user and is good for nothing else. Each row is
  ``{session, seq, prev, row_hash, ts}``: hashes and numbers, never
  arguments or results.
  - A row the hub already holds with the same hash is accepted again (the
    pod resends everything after a restart).
  - A row with a different hash for a (session, seq) the hub holds, or one
    that does not chain onto the row before it, is refused with 409 and
    logged: the pod's record was rewritten. The whole request is refused;
    nothing is stored from it.
  - There is no endpoint that updates or deletes a row.
- ``GET /hub/api/record/anchors``: the signed-in user reads their own rows
  (hub session cookie). ``GET /hub/api/admin/record/{username}``: an admin
  reads anyone's. Both are for checking a pod's record against the hub.

Known limit: the hub session cookie is scoped to the whole host, so the
user's browser also sends it to their pod, and code in the pod could use it
to read (not change) the rows.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.pod_token import username_from_pod_record_token
from app.auth.session import get_current_user
from app.db.models import RecordAnchor
from app.db.session import get_db

logger = logging.getLogger(__name__)
router = APIRouter()

GENESIS = "sha256:" + "0" * 64
MAX_ROWS = 500
_HASH = re.compile(r"^sha256:[0-9a-f]{64}$")
_SESSION = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")


class AnchorRow(BaseModel):
    session: str = Field(..., max_length=128)
    seq: int = Field(..., ge=1)
    prev: str
    row_hash: str
    ts: float | None = None


class AnchorBatch(BaseModel):
    rows: list[AnchorRow] = Field(..., max_length=MAX_ROWS)


def _username_from_record_token(request: Request) -> str:
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    username = username_from_pod_record_token(token) if scheme.lower() == "bearer" and token else None
    if not username:
        raise HTTPException(status_code=401, detail="Invalid record token")
    return username


def _invalid(row: AnchorRow) -> str | None:
    if not _SESSION.match(row.session):
        return "session"
    if not _HASH.match(row.prev) or not _HASH.match(row.row_hash):
        return "hash format"
    return None


async def _held(db: AsyncSession, username: str, session: str, seq: int) -> RecordAnchor | None:
    stmt = select(RecordAnchor).where(RecordAnchor.username == username, RecordAnchor.session == session,
                                      RecordAnchor.seq == seq)
    return (await db.execute(stmt)).scalars().first()


def _conflict(username: str, row: AnchorRow, reason: str) -> HTTPException:
    logger.warning("Record anchor conflict for %s, session %s, seq %d: %s",
                   username, row.session, row.seq, reason)
    return HTTPException(status_code=409, detail={
        "code": "record_conflict", "session": row.session, "seq": row.seq, "reason": reason,
    })


@router.post("/hub/api/record/anchors", status_code=201)
async def append_anchors(batch: AnchorBatch, request: Request,
                         db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    """Append audit-row hashes for the token's user. All or nothing."""
    username = _username_from_record_token(request)
    for row in batch.rows:
        bad = _invalid(row)
        if bad:
            raise HTTPException(status_code=422, detail={"code": "invalid_row", "field": bad, "seq": row.seq})

    added = repeated = 0
    batch_hashes: dict[tuple[str, int], str] = {}
    for row in sorted(batch.rows, key=lambda r: (r.session, r.seq)):
        held = await _held(db, username, row.session, row.seq)
        if held is not None:
            if held.row_hash != row.row_hash or held.prev != row.prev:
                await db.rollback()
                raise _conflict(username, row, "a different row is already anchored at this seq")
            repeated += 1
            batch_hashes[(row.session, row.seq)] = row.row_hash
            continue
        if row.seq == 1:
            follows = row.prev == GENESIS
        else:
            before = batch_hashes.get((row.session, row.seq - 1))
            if before is None:
                previous = await _held(db, username, row.session, row.seq - 1)
                before = previous.row_hash if previous else None
            follows = before is not None and before == row.prev
        if not follows:
            await db.rollback()
            raise _conflict(username, row, "does not follow the row before it")
        db.add(RecordAnchor(username=username, session=row.session, seq=row.seq, prev=row.prev,
                            row_hash=row.row_hash, row_ts=row.ts))
        batch_hashes[(row.session, row.seq)] = row.row_hash
        added += 1
    try:
        await db.commit()
    except IntegrityError:
        # Another request stored the same (session, seq) first; the pod resends and gets a clear answer
        await db.rollback()
        raise HTTPException(status_code=409, detail={"code": "record_race", "reason": "retry"})
    return {"added": added, "repeated": repeated}


def _rows(anchors: list[RecordAnchor]) -> list[dict[str, Any]]:
    return [{"session": a.session, "seq": a.seq, "prev": a.prev, "row_hash": a.row_hash, "ts": a.row_ts,
             "received_at": a.received_at.isoformat() + "Z" if a.received_at else None} for a in anchors]


async def _read(db: AsyncSession, username: str, session: str | None, after: int, limit: int) -> list[dict]:
    stmt = select(RecordAnchor).where(RecordAnchor.username == username)
    if session:
        stmt = stmt.where(RecordAnchor.session == session, RecordAnchor.seq > after)
    stmt = stmt.order_by(RecordAnchor.session, RecordAnchor.seq).limit(limit)
    return _rows(list((await db.execute(stmt)).scalars().all()))


@router.get("/hub/api/record/anchors")
async def my_anchors(request: Request, session: str | None = Query(None, max_length=128),
                     after: int = Query(0, ge=0), limit: int = Query(1000, ge=1, le=5000),
                     db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    user = get_current_user(request)
    if not user or not user.get("username"):
        raise HTTPException(status_code=401, detail="Not authenticated")
    return {"username": user["username"], "rows": await _read(db, str(user["username"]), session, after, limit)}


@router.get("/hub/api/admin/record/{username}")
async def user_anchors(username: str, request: Request, session: str | None = Query(None, max_length=128),
                       after: int = Query(0, ge=0), limit: int = Query(1000, ge=1, le=5000),
                       db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    user = get_current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Not authenticated")
    if not user.get("admin"):
        raise HTTPException(status_code=403, detail="Admin access required")
    return {"username": username, "rows": await _read(db, username, session, after, limit)}
