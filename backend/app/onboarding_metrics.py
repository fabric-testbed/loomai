"""Onboarding funnel: how far a new user gets, and how fast.

Five milestones, each recorded **once per workspace** and never overwritten:

    first_login           a valid FABRIC token was first seen
    first_draft           a slice draft was first created (editor, weave, assistant)
    first_submit          a slice was first submitted to FABRIC
    first_stableok        a slice was first seen in StableOK
    first_assistant_turn  the LoomAI assistant was first asked something

The first four are ordered: a submit implies a draft, a draft implies a login,
so reaching a later milestone backfills the earlier ones with the same
timestamp and a funnel never misses a step it must have passed through.
``first_assistant_turn`` implies only ``first_login``.

**Pre-existing workspaces are flagged, not counted.** The first time this
code runs in a workspace it checks for earlier activity (slice registry,
saved chat sessions, feedback files, an answered consent prompt). A user who
upgrades into this code would otherwise record every milestone within seconds
and poison the baseline; their milestones carry ``cohort=preexisting`` and
must be excluded from new-user statistics.

State lives in ``{STORAGE_DIR}/.loomai/onboarding_funnel.json`` (the user's own
container). Each newly reached milestone is emitted through app.telemetry: a
counter and a seconds-since-first-login histogram labelled by milestone and
cohort, plus one short span carrying the *hashed* user id. Never the raw id,
never names. Recording is instrumentation: every function here swallows its
own errors.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from datetime import datetime, timezone
from typing import Any

logger = logging.getLogger(__name__)

ORDERED = ("first_login", "first_draft", "first_submit", "first_stableok")
MILESTONES = ORDERED + ("first_assistant_turn",)

_lock = threading.Lock()
_cache: dict[str, Any] | None = None
_cache_path: str | None = None


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _path() -> str:
    from app.settings_manager import get_storage_dir
    return os.path.join(get_storage_dir(), ".loomai", "onboarding_funnel.json")


def _parse(ts: Any) -> datetime | None:
    if not ts:
        return None
    try:
        moment = datetime.fromisoformat(str(ts))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _has_prior_activity() -> bool:
    """Did anything happen in this workspace before the funnel existed?"""
    try:
        from app.settings_manager import get_storage_dir, load_settings
        storage = get_storage_dir()
    except Exception:
        return False
    loomai_dir = os.path.join(storage, ".loomai")
    try:
        registry = os.path.join(storage, "my_slices", "registry.json")
        if os.path.isfile(registry):
            with open(registry, encoding="utf-8") as f:
                data = json.load(f)
            if data:
                return True
    except Exception:
        pass
    sessions = os.path.join(loomai_dir, "chat_sessions")
    if os.path.isdir(sessions) and any(n.endswith(".json") for n in os.listdir(sessions)):
        return True
    for name in ("feedback_episodes.jsonl", "chat_ratings.jsonl"):
        if os.path.isfile(os.path.join(loomai_dir, name)):
            return True
    try:
        imp = ((load_settings() or {}).get("ai") or {}).get("improvement") or {}
        if imp.get("capture_conversations_answered") or imp.get("capture_conversations"):
            return True
    except Exception:
        pass
    return False


def _load() -> dict[str, Any]:
    global _cache, _cache_path
    path = _path()
    if _cache is not None and _cache_path == path:
        return _cache
    state: dict[str, Any] = {}
    try:
        with open(path, encoding="utf-8") as f:
            raw = json.load(f)
        if isinstance(raw, dict):
            state = raw
    except FileNotFoundError:
        pass
    except Exception:
        logger.debug("onboarding funnel state unreadable; starting over", exc_info=True)
    _cache, _cache_path = state, path
    return state


def _save(state: dict[str, Any]) -> None:
    global _cache, _cache_path
    path = _path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2)
    os.replace(tmp, path)
    _cache, _cache_path = state, path


def _ensure_initialized(state: dict[str, Any]) -> bool:
    """Decide the cohort the first time. Returns True if state changed."""
    if "preexisting_workspace" in state:
        return False
    state["preexisting_workspace"] = _has_prior_activity()
    state["initialized_at"] = _now().isoformat()
    state.setdefault("milestones", {})
    return True


def initialize() -> None:
    """Called at startup: fixes the cohort before the user can create anything."""
    try:
        with _lock:
            state = dict(_load())
            if _ensure_initialized(state):
                _save(state)
    except Exception:
        logger.debug("onboarding funnel init failed", exc_info=True)


def _user() -> str | None:
    try:
        from app.settings_manager import get_bastion_username
        return get_bastion_username() or None
    except Exception:
        return None


def record(*reached: str) -> list[str]:
    """Record each milestone in *reached* not yet set (plus implied ones).

    Returns the milestones newly recorded; empty is the normal case and costs
    one cached dict lookup, so it is safe on hot paths (slice list polling).
    Unknown names are ignored.
    """
    wanted = [m for m in reached if m in MILESTONES]
    if not wanted:
        return []
    try:
        with _lock:
            cached = _load()
            done = cached.get("milestones") or {}
            implied: set[str] = set()
            for m in wanted:
                implied.add(m)
                if m in ORDERED:
                    implied.update(ORDERED[: ORDERED.index(m)])
                else:
                    implied.add("first_login")
            missing = [m for m in MILESTONES if m in implied and not done.get(m)]
            if not missing:
                return []
            state = json.loads(json.dumps(cached))
            _ensure_initialized(state)
            stamp = _now().isoformat()
            milestones = state.setdefault("milestones", {})
            for m in missing:
                milestones[m] = stamp
            _save(state)
        cohort = "preexisting" if state.get("preexisting_workspace") else "new"
        base = _parse(milestones.get("first_login"))
        user = _user()
        for m in missing:
            elapsed = None
            if base is not None and m != "first_login":
                elapsed = max(0.0, (_parse(stamp) - base).total_seconds())  # type: ignore[operator]
            try:
                from app import telemetry
                telemetry.record_onboarding_milestone(m, cohort=cohort, user=user, seconds_since_first_login=elapsed)
            except Exception:
                logger.debug("onboarding telemetry failed", exc_info=True)
            logger.info("onboarding milestone: %s cohort=%s", m, cohort)
        return missing
    except Exception:
        logger.debug("onboarding milestone record failed", exc_info=True)
        return []


def snapshot() -> dict[str, Any]:
    """The funnel for this workspace (timestamps + seconds from first login)."""
    with _lock:
        state = dict(_load())
    milestones = state.get("milestones") or {}
    base = _parse(milestones.get("first_login"))
    seconds = {}
    for m in MILESTONES:
        moment = _parse(milestones.get(m))
        if base and moment and m != "first_login":
            seconds[m] = round((moment - base).total_seconds(), 3)
    return {
        "milestones": {m: milestones.get(m) for m in MILESTONES},
        "seconds_from_first_login": seconds,
        "preexisting_workspace": bool(state.get("preexisting_workspace")),
    }


def _reset_cache_for_tests() -> None:
    global _cache, _cache_path
    _cache, _cache_path = None, None
