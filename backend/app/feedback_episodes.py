"""Feedback episodes: "Did the assistant's help work?" around real slice failures.

An **episode** opens when the user asks the LoomAI assistant about a failed
slice, either with the "Explain this failure" button or by chatting while a
failed slice is selected. Each assistant turn in that conversation is linked to
the episode by its Langfuse trace id. Some minutes after the last turn, the
browser is offered one small, dismissable question: did the help work?

  fixed / partly / no_help / fixed_myself / did_not_try  (or dismissed)

One prompt per episode: the first answer (including a dismissal) closes it.

Prompt-fatigue budget, enforced here rather than in the browser so every tab
and every reload sees the same rules (state in
``.loomai/feedback_prompt_state.json``):

* at most one prompt per browser session (the browser sends a per-tab
  session id; the same episode is re-served to that session while it is
  still open, so polling does not lose it, but no second episode is);
* two consecutive dismissals snooze every prompt for seven days; any real
  answer resets the count.
Episodes are keyed by slice **UUID** (CLAUDE.md identity policy); the slice
name is kept only as a display label for the prompt.

Storage is ``{STORAGE_DIR}/.loomai/feedback_episodes.jsonl``: one JSON
snapshot per line, appended on every change, folded by id on read (last line
wins) and compacted when the file grows. The user's own container, so the
optional comment is kept locally; what leaves it is decided by
``langfuse_capture.record_episode_outcome`` (metadata only, comment only with
the conversation-capture opt-in, exactly like thumbs feedback).
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

logger = logging.getLogger(__name__)

ANSWERS = frozenset({"fixed", "partly", "no_help", "fixed_myself", "did_not_try", "dismissed"})
#: Answers that say something about the assistant (a dismissal does not).
OUTCOME_ANSWERS = ANSWERS - {"dismissed"}
SOURCES = frozenset({"slice", "boot_config", "weave_run", "chat", "generic"})

COMMENT_MAX = 4000
MAX_TRACES = 20
MAX_EPISODES = 500
#: A question about something this old is noise: the user has moved on.
STALE_AFTER = timedelta(hours=24)
_DEFAULT_PROMPT_DELAY_SECONDS = 600

# Slice UUIDs, plus LoomAI's local draft ids ("draft-<uuid4>").
_SLICE_ID_RE = re.compile(
    r"^(?:draft-)?[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)
_TRACE_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_CATEGORY_RE = re.compile(r"^[a-z0-9_]{1,64}$")

_lock = threading.Lock()

DISMISSALS_TO_SNOOZE = 2
SNOOZE = timedelta(days=7)
_MAX_SESSIONS_KEPT = 50
_SESSION_RE = re.compile(r"^[A-Za-z0-9_-]{1,100}$")


# --- configuration / time (``_now`` is patched by tests) ---------------------


def prompt_delay_seconds() -> int:
    raw = os.environ.get("LOOMAI_FEEDBACK_PROMPT_DELAY_SECONDS", "").strip()
    if not raw:
        return _DEFAULT_PROMPT_DELAY_SECONDS
    try:
        return max(0, int(float(raw)))
    except ValueError:
        logger.warning("Ignoring bad LOOMAI_FEEDBACK_PROMPT_DELAY_SECONDS=%r", raw)
        return _DEFAULT_PROMPT_DELAY_SECONDS


def prompts_enabled() -> bool:
    """``LOOMAI_FEEDBACK_PROMPTS=0`` hides every prompt; recording continues."""
    raw = os.environ.get("LOOMAI_FEEDBACK_PROMPTS", "1").strip().lower()
    return raw not in ("0", "false", "no", "off")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse(ts: Any) -> datetime | None:
    if not ts:
        return None
    try:
        moment = datetime.fromisoformat(str(ts))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def is_slice_id(value: str | None) -> bool:
    return bool(value) and bool(_SLICE_ID_RE.match(value or ""))


# --- storage ------------------------------------------------------------------


def _path() -> str:
    from app.settings_manager import get_storage_dir
    return os.path.join(get_storage_dir(), ".loomai", "feedback_episodes.jsonl")


def _load_all() -> dict[str, dict[str, Any]]:
    """Fold the snapshot log into {id: latest snapshot}, oldest first."""
    episodes: dict[str, dict[str, Any]] = {}
    path = _path()
    if not os.path.isfile(path):
        return episodes
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                ep = json.loads(line)
            except ValueError:
                continue  # a torn final line from a crash loses one update, not the file
            if isinstance(ep, dict) and ep.get("id"):
                episodes.pop(ep["id"], None)  # re-insert so order tracks last update
                episodes[ep["id"]] = ep
    return episodes


def _append(ep: dict[str, Any]) -> None:
    path = _path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(ep, separators=(",", ":")) + "\n")
    _maybe_compact(path)


def _maybe_compact(path: str) -> None:
    """Rewrite the log as one line per episode once it is mostly superseded."""
    try:
        with open(path, encoding="utf-8") as f:
            lines = sum(1 for _ in f)
    except OSError:
        return
    if lines < 200:
        return
    episodes = _load_all()
    if lines < 2 * len(episodes) and len(episodes) <= MAX_EPISODES:
        return
    keep = list(episodes.values())[-MAX_EPISODES:]
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        for ep in keep:
            f.write(json.dumps(ep, separators=(",", ":")) + "\n")
    os.replace(tmp, path)


# --- episode lifecycle --------------------------------------------------------


def _is_open(ep: dict[str, Any], now: datetime) -> bool:
    if ep.get("answer"):
        return False
    opened = _parse(ep.get("opened_at"))
    return opened is not None and now - opened < STALE_AFTER


def _clean_category(category: str | None) -> str:
    value = (category or "").strip()
    return value if _CATEGORY_RE.match(value) else "unknown"


def open_episode(
    slice_id: str,
    *,
    slice_name: str = "",
    slice_state: str = "",
    category: str | None = None,
    source: str = "slice",
    asked: bool = True,
) -> dict[str, Any]:
    """Open (or reuse) the episode for a failed slice.

    Idempotent per slice: an unanswered, recent episode for the same slice is
    returned rather than duplicated, so clicking "Explain" twice, or chatting
    after clicking it, is one episode and one eventual question.
    """
    if not is_slice_id(slice_id):
        raise ValueError("slice_id must be a slice UUID")
    now = _now()
    stamp = now.isoformat()
    with _lock:
        existing = next(
            (ep for ep in reversed(list(_load_all().values()))
             if ep.get("slice_id") == slice_id and _is_open(ep, now)),
            None,
        )
        if existing is not None:
            ep = dict(existing)
            if slice_name:
                ep["slice_name"] = slice_name[:200]
            if slice_state:
                ep["slice_state"] = slice_state[:40]
            if category and ep.get("category") in (None, "", "unknown"):
                ep["category"] = _clean_category(category)
        else:
            ep = {
                "id": uuid.uuid4().hex,
                "slice_id": slice_id,
                "slice_name": (slice_name or "")[:200],
                "slice_state": (slice_state or "")[:40],
                "category": _clean_category(category),
                "source": source if source in SOURCES else "generic",
                "opened_at": stamp,
                "asked_at": None,
                "ai_turns": 0,
                "trace_ids": [],
                "answer": None,
                "answered_at": None,
                "comment": None,
                "langfuse_recorded": False,
            }
        if asked:
            ep["asked_at"] = stamp
        _append(ep)
        return ep


def get_episode(episode_id: str) -> dict[str, Any] | None:
    with _lock:
        return _load_all().get(episode_id)


def mark_asked(episode_id: str, *, trace_id: str | None = None) -> dict[str, Any] | None:
    """Record an assistant turn about this episode; links its Langfuse trace."""
    now = _now()
    with _lock:
        ep = _load_all().get(episode_id)
        if ep is None or not _is_open(ep, now):
            return None
        ep = dict(ep)
        ep["asked_at"] = now.isoformat()
        if trace_id and _TRACE_ID_RE.match(trace_id):
            traces = [t for t in (ep.get("trace_ids") or []) if t != trace_id]
            traces.append(trace_id)
            ep["trace_ids"] = traces[-MAX_TRACES:]
            ep["ai_turns"] = int(ep.get("ai_turns") or 0) + 1
        _append(ep)
        return ep


# --- prompt-fatigue state --------------------------------------------------------


def _state_path() -> str:
    from app.settings_manager import get_storage_dir
    return os.path.join(get_storage_dir(), ".loomai", "feedback_prompt_state.json")


def _load_state() -> dict[str, Any]:
    state: dict[str, Any] = {}
    try:
        with open(_state_path(), encoding="utf-8") as f:
            raw = json.load(f)
        if isinstance(raw, dict):
            state = raw
    except FileNotFoundError:
        pass
    except (OSError, ValueError):
        logger.debug("feedback prompt state unreadable; starting over", exc_info=True)
    if not isinstance(state.get("sessions_shown"), dict):
        state["sessions_shown"] = {}
    try:
        state["consecutive_dismissals"] = max(0, int(state.get("consecutive_dismissals") or 0))
    except (TypeError, ValueError):
        state["consecutive_dismissals"] = 0
    state.setdefault("snoozed_until", None)
    return state


def _save_state(state: dict[str, Any]) -> None:
    shown = state.get("sessions_shown") or {}
    if len(shown) > _MAX_SESSIONS_KEPT:
        # A session id is minted per tab load, so this map only grows: keep the newest.
        newest = sorted(shown.items(), key=lambda kv: str((kv[1] or {}).get("at") or ""))[-_MAX_SESSIONS_KEPT:]
        state["sessions_shown"] = dict(newest)
    path = _state_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, separators=(",", ":"))
    os.replace(tmp, path)


def snoozed_until() -> str | None:
    """ISO time prompts are snoozed until, or None when they are not."""
    with _lock:
        state = _load_state()
    until = _parse(state.get("snoozed_until"))
    return until.isoformat() if until and until > _now() else None


def _clean_session(session: str | None) -> str:
    value = (session or "").strip()
    return value if _SESSION_RE.match(value) else ""


def pending(session: str | None = None) -> dict[str, Any] | None:
    """The one question this browser session may show now, after every rule.

    Due = asked about, quiet for the prompt delay, unanswered and not stale;
    the most recently asked wins. Then the fatigue budget: nothing while
    snoozed, and one episode per browser session (re-served while it is
    open, so a poll or remount still shows it). Without a session id only the
    snooze applies (older clients)."""
    if not prompts_enabled():
        return None
    now = _now()
    delay = timedelta(seconds=prompt_delay_seconds())
    sess = _clean_session(session)
    with _lock:
        state = _load_state()
        until = _parse(state.get("snoozed_until"))
        if until is not None and until > now:
            return None
        episodes = _load_all()
        if sess and sess in state["sessions_shown"]:
            shown_id = (state["sessions_shown"][sess] or {}).get("episode_id")
            ep = episodes.get(shown_id) if shown_id else None
            return prompt_payload(ep) if ep is not None and _is_open(ep, now) else None
        due = []
        for ep in episodes.values():
            asked = _parse(ep.get("asked_at"))
            if asked is None or not _is_open(ep, now):
                continue
            if now - asked < delay:
                continue
            due.append((asked, ep))
        if not due:
            return None
        _, ep = max(due, key=lambda pair: pair[0])
        if sess:
            state["sessions_shown"][sess] = {"episode_id": ep["id"], "at": now.isoformat()}
            _save_state(state)
    return prompt_payload(ep)


def prompt_payload(ep: dict[str, Any]) -> dict[str, Any]:
    """What the browser needs to render the question (no trace ids, no comment)."""
    return {
        "episode_id": ep["id"],
        "slice_id": ep.get("slice_id", ""),
        "slice_name": ep.get("slice_name", ""),
        "category": ep.get("category", "unknown"),
        "source": ep.get("source", "slice"),
        "ai_turns": int(ep.get("ai_turns") or 0),
    }


def answer(episode_id: str, answer_value: str, comment: str | None = None) -> tuple[dict[str, Any] | None, bool]:
    """Record the user's answer. Returns (episode, newly_answered).

    One answer per episode: a second call returns the stored episode with
    ``newly_answered=False`` and changes nothing, so a double click or two tabs
    cannot record (or send to Langfuse) twice.
    """
    if answer_value not in ANSWERS:
        raise ValueError(f"answer must be one of {sorted(ANSWERS)}")
    with _lock:
        ep = _load_all().get(episode_id)
        if ep is None:
            return None, False
        if ep.get("answer"):
            return ep, False
        ep = dict(ep)
        ep["answer"] = answer_value
        ep["answered_at"] = _now().isoformat()
        text = (comment or "").strip()
        ep["comment"] = text[:COMMENT_MAX] if text else None
        _append(ep)
        state = _load_state()
        if answer_value == "dismissed":
            state["consecutive_dismissals"] = int(state["consecutive_dismissals"]) + 1
            if state["consecutive_dismissals"] >= DISMISSALS_TO_SNOOZE:
                state["snoozed_until"] = (_now() + SNOOZE).isoformat()
                state["consecutive_dismissals"] = 0
                logger.info("feedback prompts snoozed until %s", state["snoozed_until"])
        else:
            state["consecutive_dismissals"] = 0
        _save_state(state)
    logger.info(
        "feedback episode answered: category=%s answer=%s turns=%s has_comment=%s",
        ep.get("category"), answer_value, ep.get("ai_turns"), bool(ep.get("comment")),
    )
    return ep, True


def mark_langfuse_recorded(episode_id: str) -> None:
    with _lock:
        ep = _load_all().get(episode_id)
        if ep is None or ep.get("langfuse_recorded"):
            return
        ep = dict(ep)
        ep["langfuse_recorded"] = True
        _append(ep)
