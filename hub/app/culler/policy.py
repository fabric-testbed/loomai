"""When a user server may be stopped.

Pure functions, so the culler and the session-status endpoint agree on the
deadline a user is shown.

Signals
- ``last_activity``: the user did something in the page (reported by the
  browser). Background polling from an open tab does not count.
- ``last_busy``: the pod was running a job (a weave run, a submit, an
  assistant job), reported by the backend. It keeps a session alive with the
  tab closed, but only up to ``busy_max`` past the last user activity, so a
  stuck or endless job cannot hold a pod forever.

Rules
- Idle: stop after ``idle_timeout`` without activity.
- Max age: a server older than ``max_age`` is stopped at the next lull of
  ``max_age_idle_grace``; it is never stopped while in use.
- Legacy: a server that has never reported activity runs an image that
  predates activity reporting. It keeps the old fixed ``legacy_timeout``
  since start, so upgrading the hub does not cut active users off early.
  Whether it has reported is an explicit flag set by the activity endpoints
  (``Server.activity_reported``), not inferred from timestamps: a page that
  loads seconds after spawn is a report like any other.
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass


@dataclass(frozen=True)
class CullPolicy:
    idle_timeout: int
    max_age: int
    max_age_idle_grace: int
    busy_max: int
    legacy_timeout: int


@dataclass(frozen=True)
class CullDeadline:
    at: datetime.datetime
    reason: str  # "idle" | "max_age" | "legacy"


def effective_activity(
    started_at: datetime.datetime | None,
    last_activity: datetime.datetime | None,
    last_busy: datetime.datetime | None,
    policy: CullPolicy,
) -> datetime.datetime | None:
    """Latest moment the server counts as in use."""
    user = last_activity or started_at
    if user is None:
        return last_busy
    if last_busy is not None and last_busy > user:
        cap = user + datetime.timedelta(seconds=policy.busy_max)
        return min(last_busy, cap)
    return user


def cull_deadline(
    started_at: datetime.datetime | None,
    last_activity: datetime.datetime | None,
    last_busy: datetime.datetime | None,
    policy: CullPolicy,
    *,
    activity_reported: bool,
) -> CullDeadline | None:
    """When the server becomes eligible to be stopped, and why.

    ``None`` when nothing is known about the server's age or activity.
    """
    if not activity_reported:
        base = last_activity or started_at
        if base is None:
            return None
        return CullDeadline(base + datetime.timedelta(seconds=policy.legacy_timeout), "legacy")

    active = effective_activity(started_at, last_activity, last_busy, policy)
    if active is None:
        return None
    best = CullDeadline(active + datetime.timedelta(seconds=policy.idle_timeout), "idle")
    if started_at is not None:
        aged = max(
            started_at + datetime.timedelta(seconds=policy.max_age),
            active + datetime.timedelta(seconds=policy.max_age_idle_grace),
        )
        if aged < best.at:
            best = CullDeadline(aged, "max_age")
    return best
