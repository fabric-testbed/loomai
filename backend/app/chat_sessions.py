"""Persistent LoomAI chat-session state."""
from __future__ import annotations

import json
import os
import re
import time
from typing import Any

from app.user_context import get_user_storage

_SESSION_SUBDIR = os.path.join(".loomai", "chat_sessions")
_MAX_SESSION_MESSAGES = 240


def _safe_session_id(session_id: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9_.:-]+", "-", session_id.strip())
    safe = safe.strip(".-")
    return safe[:120]


def _sessions_dir() -> str:
    path = os.path.join(get_user_storage(), _SESSION_SUBDIR)
    os.makedirs(path, exist_ok=True)
    return path


def _session_path(session_id: str) -> str:
    safe = _safe_session_id(session_id)
    if not safe:
        raise ValueError("empty chat session id")
    return os.path.join(_sessions_dir(), f"{safe}.json")


def normalize_session_id(session_id: Any) -> str:
    if not isinstance(session_id, str):
        return ""
    return _safe_session_id(session_id)


def load_chat_session(session_id: str) -> dict[str, Any] | None:
    safe = normalize_session_id(session_id)
    if not safe:
        return None
    path = _session_path(safe)
    if not os.path.isfile(path):
        return None
    try:
        with open(path) as f:
            data = json.load(f)
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    messages = data.get("messages")
    if not isinstance(messages, list):
        return None
    return data


def _strip_system_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    stripped: list[dict[str, Any]] = []
    for message in messages:
        if not isinstance(message, dict):
            continue
        if message.get("role") == "system":
            continue
        if message.get("type") == "message" and message.get("role") == "system":
            continue
        stripped.append(message)
    return stripped[-_MAX_SESSION_MESSAGES:]


_TITLE_MAX = 60


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _message_text(message: dict[str, Any]) -> str:
    """The plain text of a message, for chat-completions and Responses shapes."""
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, dict) and isinstance(part.get("text"), str):
                parts.append(part["text"])
            elif isinstance(part, str):
                parts.append(part)
        return "\n".join(parts)
    return ""


def title_from_messages(messages: list[dict[str, Any]]) -> str:
    """A title from the first user message: one line, at most 60 characters."""
    for message in messages:
        if isinstance(message, dict) and message.get("role") == "user":
            text = " ".join(_message_text(message).split())
            if text:
                return text if len(text) <= _TITLE_MAX else text[: _TITLE_MAX - 1].rstrip() + "\u2026"
    return ""


def _write(path: str, payload: dict[str, Any]) -> None:
    tmp_path = f"{path}.tmp"
    with open(tmp_path, "w") as f:
        json.dump(payload, f, default=str)
    os.replace(tmp_path, path)


def save_chat_session(
    session_id: str,
    messages: list[dict[str, Any]],
    metadata: dict[str, Any] | None = None,
) -> None:
    """Save a conversation. The title and creation time survive every save.

    A title the user set is kept; otherwise the title comes from the first
    user message.
    """
    safe = normalize_session_id(session_id)
    if not safe:
        return
    path = _session_path(safe)
    existing = load_chat_session(safe) or {}
    old_meta = existing.get("metadata") if isinstance(existing.get("metadata"), dict) else {}
    meta = dict(metadata or {})
    stripped = _strip_system_messages(messages)
    for key in ("title", "title_set_by_user", "created_at"):
        if key in old_meta and key not in meta:
            meta[key] = old_meta[key]
    if not meta.get("title"):
        meta["title"] = title_from_messages(stripped)
    meta.setdefault("created_at", existing.get("updated_at") or _now())
    _write(path, {
        "session_id": safe,
        "updated_at": _now(),
        "metadata": meta,
        "messages": stripped,
    })


def list_chat_sessions() -> list[dict[str, Any]]:
    """Every saved conversation, most recent first: id, title, times and message count."""
    sessions = []
    for name in os.listdir(_sessions_dir()):
        if not name.endswith(".json"):
            continue
        data = load_chat_session(name[: -len(".json")])
        if data is None:
            continue
        meta = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
        messages = data["messages"]
        sessions.append({
            "id": str(data.get("session_id") or name[: -len(".json")]),
            "title": str(meta.get("title") or title_from_messages(messages) or ""),
            "created_at": str(meta.get("created_at") or data.get("updated_at") or ""),
            "updated_at": str(data.get("updated_at") or ""),
            "message_count": sum(
                1 for m in messages if isinstance(m, dict) and m.get("role") in ("user", "assistant")
            ),
        })
    sessions.sort(key=lambda s: s["updated_at"], reverse=True)
    return sessions


def rename_chat_session(session_id: str, title: str) -> dict[str, Any] | None:
    """Set a conversation's title. Creates an empty session if none is saved yet."""
    safe = normalize_session_id(session_id)
    if not safe:
        return None
    clean = " ".join(str(title).split())[:120]
    data = load_chat_session(safe) or {"session_id": safe, "messages": [], "metadata": {}}
    meta = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
    meta.setdefault("created_at", data.get("updated_at") or _now())
    meta["title"] = clean
    meta["title_set_by_user"] = bool(clean)
    data["metadata"] = meta
    data["session_id"] = safe
    data.setdefault("updated_at", _now())
    _write(_session_path(safe), data)
    return data


def delete_chat_session(session_id: str) -> None:
    safe = normalize_session_id(session_id)
    if not safe:
        return
    try:
        os.remove(_session_path(safe))
    except FileNotFoundError:
        return
