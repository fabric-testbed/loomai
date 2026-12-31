"""Saved LoomAI assistant conversations: list, open, rename, delete.

The chat stream saves each conversation under ``.loomai/chat_sessions/``
(``app/chat_sessions.py``) keyed by the panel's conversation id. These routes
let the panel show a conversation list, reopen a conversation that this
browser has no local copy of, and rename or delete one.
"""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app import chat_sessions, tool_steps

router = APIRouter(tags=["ai-chat"])

_RESULT_MAX = 2000  # the chat stream sends tool results to the panel at this length


def _arguments(raw: Any) -> dict:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else {}
        except (ValueError, TypeError):
            return {}
    return {}


def _call_entry(name: Any, raw_arguments: Any) -> dict[str, Any]:
    """A tool call bubble entry; the model's ``reason`` is split out as on the live stream."""
    args, reason = tool_steps.split_reason(_arguments(raw_arguments))
    entry: dict[str, Any] = {"name": str(name or ""), "arguments": args}
    if reason:
        entry["reason"] = reason
    return entry


def _result_text(raw: Any) -> str:
    text = raw if isinstance(raw, str) else json.dumps(raw, default=str)
    return text[:_RESULT_MAX]


def display_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Turn stored model messages into what the panel shows.

    One user bubble per user turn; one assistant bubble per reply, carrying the
    tool calls made on the way (with their results) and the final text. Handles
    chat-completions messages and Responses API items.
    """
    shown: list[dict[str, Any]] = []
    reply: dict[str, Any] | None = None
    by_call_id: dict[str, dict[str, Any]] = {}

    def current_reply() -> dict[str, Any]:
        nonlocal reply
        if reply is None:
            reply = {"role": "assistant", "content": "", "toolCalls": []}
            shown.append(reply)
        return reply

    for message in messages:
        if not isinstance(message, dict):
            continue
        role = message.get("role")
        kind = message.get("type")
        if role == "user":
            text = chat_sessions._message_text(message).strip()
            if text:
                shown.append({"role": "user", "content": text})
            reply = None
            continue
        if role == "assistant":
            target = current_reply()
            for call in message.get("tool_calls") or []:
                if not isinstance(call, dict):
                    continue
                fn = call.get("function") or {}
                entry = _call_entry(fn.get("name"), fn.get("arguments"))
                target["toolCalls"].append(entry)
                if call.get("id"):
                    by_call_id[str(call["id"])] = entry
            text = chat_sessions._message_text(message).strip()
            if text:
                target["content"] = f"{target['content']}\n\n{text}".strip()
            continue
        if role == "tool":
            entry = by_call_id.get(str(message.get("tool_call_id") or ""))
            if entry is not None:
                entry["result"] = _result_text(message.get("content"))
                entry["status"] = tool_steps.result_status(message.get("content"))
            continue
        if kind == "function_call":
            entry = _call_entry(message.get("name"), message.get("arguments"))
            current_reply()["toolCalls"].append(entry)
            if message.get("call_id"):
                by_call_id[str(message["call_id"])] = entry
            continue
        if kind == "function_call_output":
            entry = by_call_id.get(str(message.get("call_id") or ""))
            if entry is not None:
                entry["result"] = _result_text(message.get("output"))
                entry["status"] = tool_steps.result_status(message.get("output"))
            continue
    for item in shown:
        if item.get("toolCalls") == []:
            del item["toolCalls"]
    return [item for item in shown if item.get("content") or item.get("toolCalls")]


@router.get("/api/ai/chat/sessions")
async def list_sessions() -> dict:
    return {"sessions": chat_sessions.list_chat_sessions()}


@router.get("/api/ai/chat/sessions/{session_id}")
async def get_session(session_id: str) -> dict:
    data = chat_sessions.load_chat_session(session_id)
    if data is None:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "No saved conversation with that id."})
    meta = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
    return {
        "id": str(data.get("session_id") or session_id),
        "title": str(meta.get("title") or chat_sessions.title_from_messages(data["messages"]) or ""),
        "updated_at": str(data.get("updated_at") or ""),
        "model": str(meta.get("model") or ""),
        "messages": display_messages(data["messages"]),
    }


class Rename(BaseModel):
    title: str


@router.patch("/api/ai/chat/sessions/{session_id}")
async def rename_session(session_id: str, body: Rename) -> dict:
    data = chat_sessions.rename_chat_session(session_id, body.title)
    if data is None:
        raise HTTPException(status_code=400, detail={"code": "bad_id", "message": "That is not a valid conversation id."})
    return {"id": data["session_id"], "title": data["metadata"]["title"]}


@router.delete("/api/ai/chat/sessions/{session_id}")
async def delete_session(session_id: str) -> dict:
    chat_sessions.delete_chat_session(session_id)
    return {"deleted": session_id}
