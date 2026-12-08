"""Tell the hub this pod is running a job, so it is not stopped mid-run.

In the hosted deployment the hub stops a session that is not in use. "In use"
normally means the user is doing something in the page, which the browser
reports itself. A job that keeps running after the tab is closed has no
browser to speak for it, so the backend reports it here. The hub counts a
running job only up to a limit past the last user activity (CULL_BUSY_MAX).

Does nothing outside a hub-spawned pod (no LOOMAI_HUB_URL / token).
"""

from __future__ import annotations

import asyncio
import logging
import os

import httpx

logger = logging.getLogger(__name__)

REPORT_INTERVAL_SECONDS = 300
_ACTIVE_JOB_STATES = {"queued", "running"}


def busy_reasons() -> list[str]:
    """What this pod is running right now, as short labels (empty = idle).

    Each source is best effort: a failure to read one must not hide the others
    or break the loop.
    """
    reasons: list[str] = []
    try:
        from app import run_manager
        if any(r.get("status") == "running" for r in run_manager.list_runs()):
            reasons.append("weave-run")
    except Exception:
        logger.debug("busy check: run_manager unavailable", exc_info=True)
    try:
        from app.routes import slices
        if slices._submitting:
            reasons.append("slice-submit")
    except Exception:
        logger.debug("busy check: slices unavailable", exc_info=True)
    try:
        from app import assistant_jobs
        if any(job.status in _ACTIVE_JOB_STATES for job in list(assistant_jobs._jobs.values())):
            reasons.append("assistant-job")
    except Exception:
        logger.debug("busy check: assistant_jobs unavailable", exc_info=True)
    return reasons


def _hub_endpoint() -> tuple[str, str] | None:
    hub_url = os.environ.get("LOOMAI_HUB_URL", "").strip().rstrip("/")
    token = os.environ.get("LOOMAI_HUB_ACTIVITY_TOKEN", "").strip()
    if not hub_url or not token:
        return None
    return f"{hub_url}/hub/api/activity/busy", token


async def report_once(client: httpx.AsyncClient | None = None) -> bool:
    """Report to the hub if a job is running. True when a report was accepted."""
    endpoint = _hub_endpoint()
    if endpoint is None:
        return False
    reasons = busy_reasons()
    if not reasons:
        return False
    url, token = endpoint
    own_client = client is None
    client = client or httpx.AsyncClient(timeout=10.0)
    try:
        resp = await client.post(
            url, headers={"Authorization": f"Bearer {token}"}, json={"reasons": reasons},
        )
        if resp.status_code >= 400:
            logger.warning("Hub rejected busy report: HTTP %s", resp.status_code)
            return False
        return True
    except Exception as exc:
        # The hub being briefly unreachable must never affect the job itself.
        logger.debug("Could not report activity to the hub: %s", exc)
        return False
    finally:
        if own_client:
            await client.aclose()


async def report_loop() -> None:
    if _hub_endpoint() is None:
        return
    logger.info("Hub activity reporting enabled (every %ds while a job runs)", REPORT_INTERVAL_SECONDS)
    while True:
        await asyncio.sleep(REPORT_INTERVAL_SECONDS)
        try:
            await report_once()
        except Exception:
            logger.debug("Hub activity report failed", exc_info=True)
