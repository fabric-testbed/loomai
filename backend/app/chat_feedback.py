"""Reply ratings and give-up tags for the LoomAI assistant, stored locally.

Two signals the chat panel collects about assistant turns:

* **Reply ratings**: thumbs up (1), thumbs down (-1) or cleared (0) on one
  assistant message, with an optional comment. A vote can be changed or
  cleared, so ratings are *upserted by message id*: the stored record is the
  user's current opinion, not a history of clicks.
* **Give-up tags**: when the user stops a streaming reply, or a turn ends in
  an error, a small row asks why: wrong_direction / too_slow / error / other.

Storage is the user's own container, under ``{STORAGE_DIR}/.loomai/``:
``chat_ratings.jsonl`` (one snapshot per change, folded by message id on read,
compacted when mostly superseded) and ``chat_giveups.jsonl`` (append-only,
trimmed to the newest MAX_GIVEUPS). The comment is kept here regardless of the
conversation-capture opt-in because nothing here leaves the pod. What does
leave is decided elsewhere: app.telemetry counts (never text) and
app.langfuse_capture (metadata always, comment only with the opt-in).

The chat stream registers each turn's metadata (model, agent, detected intent,
Langfuse trace id) under the browser's request id with ``remember_turn``, so a
give-up reported after the user pressed Stop can be attributed without the
browser ever having seen the trace id or the intent.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
from collections import OrderedDict
from datetime import datetime, timezone
from typing import Any

logger = logging.getLogger(__name__)

RATINGS = frozenset({1, -1, 0})
GIVEUP_TAGS = frozenset({"wrong_direction", "too_slow", "error", "other"})
GIVEUP_REASONS = frozenset({"stop", "error"})

COMMENT_MAX = 4000
MAX_RATINGS = 2000
MAX_GIVEUPS = 1000
_TURN_META_MAX = 256

_MESSAGE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,80}$")
_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,100}$")
_TRACE_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_AGENT_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_INTENT_RE = re.compile(r"^[a-z0-9_]{1,64}$")
_MODEL_UNSAFE = re.compile(r"[^A-Za-z0-9._:/@+-]")

_lock = threading.Lock()
_turns: "OrderedDict[str, dict[str, Any]]" = OrderedDict()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


# --- label hygiene (also used for OTel attributes) ----------------------------


def model_label(model: str | None) -> str:
    """A model id safe as a metric label: known characters only, bounded length."""
    text = _MODEL_UNSAFE.sub("_", str(model or "").strip())[:120]
    return text or "unknown"


def agent_label(agent: str | None) -> str:
    """Built-in agent slugs pass through; anything else (a user-written agent
    name could be anything) collapses to ``custom``. No agent is ``default``."""
    text = str(agent or "").strip().lower()
    if not text:
        return "default"
    return text if _AGENT_RE.match(text) else "custom"


def intent_label(intent: str | None) -> str:
    text = str(intent or "").strip()
    return text if _INTENT_RE.match(text) else ("none" if not text else "other")


def is_message_id(value: str | None) -> bool:
    return bool(value) and bool(_MESSAGE_ID_RE.match(value or ""))


# --- turn metadata registry (in memory, bounded) ------------------------------


def remember_turn(request_id: str | None, *, model: str = "", agent: str = "", intent: str = "",
                  trace_id: str | None = None, conversation_id: str = "") -> None:
    """Called by the chat stream once per turn. Never raises."""
    if not request_id or not _REQUEST_ID_RE.match(str(request_id)):
        return
    meta = {
        "model": model_label(model), "agent": agent_label(agent), "intent": intent_label(intent),
        "trace_id": trace_id if trace_id and _TRACE_ID_RE.match(trace_id) else None,
        "conversation_id": str(conversation_id or "")[:200],
    }
    with _lock:
        _turns.pop(request_id, None)
        _turns[request_id] = meta
        while len(_turns) > _TURN_META_MAX:
            _turns.popitem(last=False)


def turn_meta(request_id: str | None) -> dict[str, Any] | None:
    if not request_id:
        return None
    with _lock:
        meta = _turns.get(str(request_id))
        return dict(meta) if meta else None


# --- storage helpers ------------------------------------------------------------


def _dir() -> str:
    from app.settings_manager import get_storage_dir
    return os.path.join(get_storage_dir(), ".loomai")


def _ratings_path() -> str:
    return os.path.join(_dir(), "chat_ratings.jsonl")


def _giveups_path() -> str:
    return os.path.join(_dir(), "chat_giveups.jsonl")


def _read_lines(path: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if not os.path.isfile(path):
        return out
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                continue  # a torn final line loses one update, not the file
            if isinstance(rec, dict):
                out.append(rec)
    return out


def _append_line(path: str, rec: dict[str, Any]) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, separators=(",", ":")) + "\n")


def _rewrite(path: str, records: list[dict[str, Any]]) -> None:
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        for rec in records:
            f.write(json.dumps(rec, separators=(",", ":")) + "\n")
    os.replace(tmp, path)


def _load_ratings() -> "OrderedDict[str, dict[str, Any]]":
    ratings: "OrderedDict[str, dict[str, Any]]" = OrderedDict()
    for rec in _read_lines(_ratings_path()):
        mid = rec.get("message_id")
        if mid:
            ratings.pop(mid, None)  # re-insert so order tracks last update
            ratings[mid] = rec
    return ratings


def _maybe_compact_ratings() -> None:
    path = _ratings_path()
    try:
        with open(path, encoding="utf-8") as f:
            lines = sum(1 for _ in f)
    except OSError:
        return
    if lines < 200:
        return
    ratings = _load_ratings()
    if lines < 2 * len(ratings) and len(ratings) <= MAX_RATINGS:
        return
    _rewrite(path, list(ratings.values())[-MAX_RATINGS:])


# --- ratings ----------------------------------------------------------------------


def rate(message_id: str, value: int, *, comment: str | None = None, model: str = "", agent: str = "",
         conversation_id: str = "", trace_id: str | None = None) -> tuple[dict[str, Any], int]:
    """Upsert the rating for one assistant message. Returns (record, previous value).

    ``comment=None`` keeps any stored comment (a vote change does not erase what
    the user wrote); an empty string clears it. Clearing the vote (0) keeps the
    record so a later re-vote is a change, not a first vote.
    """
    if not is_message_id(message_id):
        raise ValueError("message_id must be 8-80 characters of [A-Za-z0-9_-]")
    if value not in RATINGS:
        raise ValueError("rating must be 1, -1 or 0")
    with _lock:
        prev = _load_ratings().get(message_id)
        previous = int(prev.get("rating") or 0) if prev else 0
        rec: dict[str, Any] = dict(prev) if prev else {"message_id": message_id, "created_at": _now()}
        rec["rating"] = int(value)
        rec["updated_at"] = _now()
        if model:
            rec["model"] = model_label(model)
        if agent or "agent" not in rec:
            rec["agent"] = agent_label(agent)
        if conversation_id:
            rec["conversation_id"] = str(conversation_id)[:200]
        if trace_id and _TRACE_ID_RE.match(trace_id):
            rec["trace_id"] = trace_id
        if comment is not None:
            text = comment.strip()
            rec["comment"] = text[:COMMENT_MAX] if text else None
        rec.setdefault("model", "unknown")
        rec.setdefault("comment", None)
        _append_line(_ratings_path(), rec)
        _maybe_compact_ratings()
    logger.info("chat reply rated: rating=%s previous=%s has_comment=%s", value, previous, bool(rec.get("comment")))
    return rec, previous


def get_rating(message_id: str) -> dict[str, Any] | None:
    with _lock:
        return _load_ratings().get(message_id)


def rating_counts() -> dict[str, int]:
    """Current opinions: how many messages are rated up, down (cleared ones excluded)."""
    with _lock:
        ratings = _load_ratings()
    up = sum(1 for r in ratings.values() if r.get("rating") == 1)
    down = sum(1 for r in ratings.values() if r.get("rating") == -1)
    return {"up": up, "down": down}


# --- give-ups -----------------------------------------------------------------------


def record_giveup(tag: str, reason: str, *, request_id: str | None = None, model: str = "",
                  agent: str = "", conversation_id: str = "") -> dict[str, Any]:
    """Store one give-up tag. Model/agent/intent come from the turn registry when
    the request id is known, falling back to what the browser sent."""
    if tag not in GIVEUP_TAGS:
        raise ValueError(f"tag must be one of {sorted(GIVEUP_TAGS)}")
    if reason not in GIVEUP_REASONS:
        raise ValueError(f"reason must be one of {sorted(GIVEUP_REASONS)}")
    meta = turn_meta(request_id) or {}
    rec = {
        "at": _now(),
        "tag": tag,
        "reason": reason,
        "model": meta.get("model") or model_label(model),
        "agent": meta.get("agent") or agent_label(agent),
        "intent": meta.get("intent") or "unknown",
        "trace_id": meta.get("trace_id"),
        "conversation_id": meta.get("conversation_id") or str(conversation_id or "")[:200],
    }
    path = _giveups_path()
    with _lock:
        _append_line(path, rec)
        try:
            records = _read_lines(path)
            if len(records) > MAX_GIVEUPS + 200:
                _rewrite(path, records[-MAX_GIVEUPS:])
        except OSError:
            pass
    logger.info("chat give-up: tag=%s reason=%s intent=%s", tag, reason, rec["intent"])
    return rec


def list_giveups() -> list[dict[str, Any]]:
    with _lock:
        return _read_lines(_giveups_path())
