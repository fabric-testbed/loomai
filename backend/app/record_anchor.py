"""Anchoring the audit record outside the container (secure-agents spec 04 §4.1).

Code in the container can rewrite the record file and recompute its whole
chain, so the chain alone is self-attested. Anchoring sends each row's hash,
as it is written, to a destination outside the container that keeps what it
receives: in hosted mode a hub endpoint the pod can append to and not alter,
in local mode one the user chooses. A rewritten record then no longer
matches what the anchor holds.

The destination is the setting ``ai.record.anchor_url``; when it is empty, a
pod spawned by the LoomAI hub anchors to the hub (``/hub/api/record/anchors``,
with the ``LOOMAI_HUB_RECORD_TOKEN`` the hub injected; the token is sent only
to the hub). With neither, there is no anchor: the record is self-attested
and ``verify`` says so. With an anchor:

- after each row, the rows not yet anchored are POSTed as
  ``{"rows": [{"session", "seq", "prev", "row_hash", "ts"}, ...]}``: hashes
  and sequence numbers only, never arguments or results; any 2xx means the
  anchor has them;
- if the anchor cannot be reached, a call with effects beyond reading is not
  run (``ANCHOR_UNAVAILABLE``) and reads go on with their rows queued, sent
  with the next row that reaches the anchor;
- an agent-marked request cannot change the setting (``PUT /api/settings``).

What the anchor acknowledged is kept in the backend's memory, never in a
file the container could edit: a change runs only when its own intent row,
seq and hash, was acknowledged to this process, and a row that no longer
matches what was sent marks the record as rewritten (changes stop). After a
restart, and for a new URL, every row is sent again; an anchor treats a
repeat of the same seq and hash as already held.
"""

from __future__ import annotations

import asyncio
import logging
import os
import threading
from typing import Optional

import httpx

from app import recorder

logger = logging.getLogger(__name__)

TIMEOUT_S = 5.0
BATCH = 200

_locks: dict[str, threading.Lock] = {}
_sent: dict[tuple[str, str], dict[int, str]] = {}   # (record path, url) -> seq -> row_hash acknowledged
_locks_lock = threading.Lock()


HUB_PATH = "/hub/api/record/anchors"


def _hub_destination() -> tuple[str, str]:
    """The hub's anchor endpoint and this pod's record token, or ("", "") outside a hub pod."""
    hub = os.environ.get("LOOMAI_HUB_URL", "").strip().rstrip("/")
    token = os.environ.get("LOOMAI_HUB_RECORD_TOKEN", "").strip()
    return (f"{hub}{HUB_PATH}", token) if hub and token else ("", "")


def anchor_url() -> str:
    """Where rows are anchored: ``ai.record.anchor_url`` if set, else the hub in a hub-spawned pod, else ""."""
    try:
        from app import settings_manager
        value = settings_manager._get_settings().get("ai", {}).get("record", {}).get("anchor_url", "")
    except Exception:
        logger.debug("anchor setting unreadable; treating as not set", exc_info=True)
        value = ""
    value = value.strip() if isinstance(value, str) else ""
    return value or _hub_destination()[0]


def _headers(url: str) -> dict[str, str]:
    """The hub's record token, only ever sent to the hub's own endpoint."""
    hub_url, token = _hub_destination()
    return {"Authorization": f"Bearer {token}"} if hub_url and url == hub_url else {}


def _key(session: Optional[str], url: str) -> tuple[str, str]:
    return (recorder.audit_path(session), url)


def _lock(session: Optional[str]) -> threading.Lock:
    key = recorder.audit_path(session)
    with _locks_lock:
        return _locks.setdefault(key, threading.Lock())


def _all_rows(session: Optional[str]) -> list[dict]:
    rows, after = [], 0
    while True:
        batch = recorder.read_rows(session, after=after, limit=1000)
        if not batch:
            return rows
        rows.extend(batch)
        after = int(batch[-1]["seq"])


def _diverged(rows: list[dict], sent: dict[int, str]) -> Optional[str]:
    """Why the file no longer matches itself or what the anchor acknowledged, or None.

    Every row's hash is recomputed and the chain checked (an edited row whose
    ``row_hash`` field was left alone fails here), and every acknowledged row
    must still be in the file with the same hash (a deleted or replaced row
    fails here).
    """
    chain = recorder.verify_rows(rows)
    if not chain["ok"]:
        return f"the chain is broken at seq {chain.get('bad_seq')} ({chain.get('reason')})"
    present = {int(r["seq"]): r["row_hash"] for r in rows}
    changed = sorted(seq for seq, h in sent.items() if present.get(seq) != h)
    if changed:
        return f"rows already anchored are missing or changed (seq {changed[:5]})"
    return None


def anchored_through(session: Optional[str], url: Optional[str] = None) -> int:
    """How many rows from the first the anchor at ``url`` (default: the current one) has received, as
    acknowledged to this process. Kept in memory only: a file in the container could be edited."""
    url = anchor_url() if url is None else url
    sent = _sent.get(_key(session, url), {}) if url else {}
    through = 0
    while through + 1 in sent:
        through += 1
    return through


def flush(session: Optional[str], required: Optional[dict] = None) -> bool:
    """Send the session's rows the anchor has not acknowledged to this process.

    With ``required`` (a row just written), True only when the anchor has
    acknowledged exactly that row, seq and hash. False as well when a row
    already sent no longer matches what is in the file: the record was
    rewritten after it was anchored. True when no anchor is set.

    What was sent is kept in memory, never in a file the container can edit;
    after a restart every row is sent again (an anchor treats a repeat of the
    same seq and hash as already held).
    """
    url = anchor_url()
    if not url:
        return True
    try:
        with _lock(session):
            sent = _sent.setdefault(_key(session, url), {})
            rows = _all_rows(session)
            problem = _diverged(rows, sent)
            if problem:
                logger.error("Audit record of %s cannot be anchored: %s",
                             recorder._safe_session(session), problem)
                return False
            pending = [r for r in rows if sent.get(r["seq"]) != r["row_hash"]]
            for i in range(0, len(pending), BATCH):
                chunk = pending[i:i + BATCH]
                payload = {"rows": [{k: r.get(k) for k in ("session", "seq", "prev", "row_hash", "ts")}
                                    for r in chunk]}
                response = httpx.post(url, json=payload, timeout=TIMEOUT_S, headers=_headers(url))
                if not 200 <= response.status_code < 300:
                    logger.warning("Audit anchor refused %d row(s): HTTP %d", len(chunk), response.status_code)
                    return False
                for r in chunk:
                    sent[int(r["seq"])] = r["row_hash"]
            if required is not None:
                return sent.get(int(required["seq"])) == required["row_hash"]
            return True
    except Exception as exc:
        logger.warning("Audit anchor unreachable: %s", type(exc).__name__)
        return False


async def flush_async(session: Optional[str], required: Optional[dict] = None) -> bool:
    if not anchor_url():
        return True
    return await asyncio.to_thread(flush, session, required)


def status(session: Optional[str], rows: int) -> dict:
    """For ``verify``: whether every row has reached the anchor."""
    url = anchor_url()
    through = anchored_through(session, url) if url else 0
    sent = _sent.get(_key(session, url), {}) if url else {}
    file_rows = _all_rows(session) if url else []
    matches = (bool(url) and _diverged(file_rows, sent) is None
               and all(sent.get(r["seq"]) == r["row_hash"] for r in file_rows))
    return {"anchored": bool(url) and through >= rows and matches,
            "anchor_set": bool(url), "anchored_through": through}


def reset() -> None:
    """Forget what was acknowledged (as a restart does). For tests."""
    with _locks_lock:
        _sent.clear()
