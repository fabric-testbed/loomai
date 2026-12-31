"""The audit record, read only: rows and a chain check per chat session (spec 04 §7).

Nothing here writes. Rows hold the tool, a capped copy of its canonical
arguments, hashes and the gate decision; never a result's text.
"""

from __future__ import annotations

from fastapi import APIRouter, Query

from app import recorder

router = APIRouter(tags=["record"])


@router.get("/api/record")
async def list_sessions() -> dict:
    return {"sessions": recorder.sessions()}


@router.get("/api/record/{session}/audit")
async def audit(session: str, after: int = Query(0, ge=0), limit: int = Query(500, ge=1, le=5000)) -> dict:
    return {"session": session, "rows": recorder.read_rows(session, after=after, limit=limit)}


@router.get("/api/record/{session}/verify")
async def verify(session: str) -> dict:
    return {"session": session, **recorder.verify(session)}
