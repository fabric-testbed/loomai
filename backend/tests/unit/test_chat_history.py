"""Saved assistant conversations: titles, the list, opening, rename and delete."""

from __future__ import annotations

from app import chat_sessions
from app.routes.chat_history import display_messages


def _turn(question: str, answer: str) -> list[dict]:
    return [{"role": "user", "content": question}, {"role": "assistant", "content": answer}]


def test_title_comes_from_the_first_user_message(client):
    chat_sessions.save_chat_session("conv-a", [{"role": "system", "content": "sys"}] + _turn(
        "  list   my\nslices please ", "Here they are."))
    assert chat_sessions.list_chat_sessions()[0]["title"] == "list my slices please"


def test_a_long_title_is_cut_to_sixty_characters(client):
    chat_sessions.save_chat_session("conv-a", _turn("x" * 200, "ok"))
    title = chat_sessions.list_chat_sessions()[0]["title"]
    assert len(title) == 60 and title.endswith("…")


def test_a_title_the_user_set_survives_later_saves(client):
    chat_sessions.save_chat_session("conv-a", _turn("first question", "a"))
    chat_sessions.rename_chat_session("conv-a", "My experiment")
    chat_sessions.save_chat_session("conv-a", _turn("first question", "a") + _turn("second", "b"),
                                    metadata={"model": "m"})
    data = chat_sessions.load_chat_session("conv-a")
    assert data["metadata"]["title"] == "My experiment"
    assert data["metadata"]["model"] == "m"
    assert data["metadata"]["created_at"]


def test_clearing_a_title_goes_back_to_the_automatic_one(client):
    chat_sessions.save_chat_session("conv-a", _turn("first question", "a"))
    chat_sessions.rename_chat_session("conv-a", "   ")
    chat_sessions.save_chat_session("conv-a", _turn("first question", "a"))
    assert chat_sessions.list_chat_sessions()[0]["title"] == "first question"


def test_renaming_a_conversation_not_saved_yet_creates_it(client):
    chat_sessions.rename_chat_session("conv-new", "Planning")
    sessions = chat_sessions.list_chat_sessions()
    assert [(s["id"], s["title"], s["message_count"]) for s in sessions] == [("conv-new", "Planning", 0)]


def test_list_is_most_recent_first_and_skips_damaged_files(client, monkeypatch):
    times = iter(["2026-12-01T00:00:00Z", "2026-12-01T00:00:00Z", "2026-12-02T00:00:00Z", "2026-12-02T00:00:00Z"])
    monkeypatch.setattr(chat_sessions, "_now", lambda: next(times))
    chat_sessions.save_chat_session("conv-old", _turn("old", "a"))
    chat_sessions.save_chat_session("conv-new", _turn("new", "b"))
    with open(chat_sessions._session_path("conv-bad"), "w") as handle:
        handle.write("{not json")
    assert [s["id"] for s in chat_sessions.list_chat_sessions()] == ["conv-new", "conv-old"]


def test_display_messages_rebuild_the_bubbles_with_tool_calls():
    stored = [
        {"role": "user", "content": "list my slices"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "c1", "type": "function", "function": {"name": "list_slices", "arguments": '{"state": "all", "reason": "to see what exists"}'}}]},
        {"role": "tool", "tool_call_id": "c1", "content": '{"slices": []}'},
        {"role": "assistant", "content": "You have no slices."},
        {"role": "user", "content": [{"type": "input_text", "text": "thanks"}]},
        {"type": "function_call", "call_id": "r1", "name": "query_sites", "arguments": "{}"},
        {"type": "function_call_output", "call_id": "r1", "output": '{"error": "Tool query_sites timed out after 300s"}'},
        {"role": "assistant", "content": [{"type": "output_text", "text": "Sites are up."}]},
    ]
    assert display_messages(stored) == [
        {"role": "user", "content": "list my slices"},
        {"role": "assistant", "content": "You have no slices.", "toolCalls": [
            {"name": "list_slices", "arguments": {"state": "all"}, "reason": "to see what exists",
             "result": '{"slices": []}', "status": "ok"}]},
        {"role": "user", "content": "thanks"},
        {"role": "assistant", "content": "Sites are up.", "toolCalls": [
            {"name": "query_sites", "arguments": {},
             "result": '{"error": "Tool query_sites timed out after 300s"}', "status": "timeout"}]},
    ]


def test_display_messages_drop_empty_replies():
    assert display_messages([{"role": "user", "content": "hi"}, {"role": "assistant", "content": ""}]) == [
        {"role": "user", "content": "hi"}]


def test_api_lists_opens_renames_and_deletes(client):
    chat_sessions.save_chat_session("conv-a", _turn("list my slices", "None."))
    listed = client.get("/api/ai/chat/sessions").json()["sessions"]
    assert [(s["id"], s["title"], s["message_count"]) for s in listed] == [("conv-a", "list my slices", 2)]

    opened = client.get("/api/ai/chat/sessions/conv-a").json()
    assert opened["title"] == "list my slices"
    assert opened["messages"] == [{"role": "user", "content": "list my slices"},
                                  {"role": "assistant", "content": "None."}]

    assert client.patch("/api/ai/chat/sessions/conv-a", json={"title": "Slices"}).json()["title"] == "Slices"
    assert client.get("/api/ai/chat/sessions").json()["sessions"][0]["title"] == "Slices"

    assert client.delete("/api/ai/chat/sessions/conv-a").status_code == 200
    assert client.get("/api/ai/chat/sessions").json()["sessions"] == []
    assert client.get("/api/ai/chat/sessions/conv-a").status_code == 404


def test_api_refuses_an_id_that_is_not_one(client):
    assert client.patch("/api/ai/chat/sessions/...", json={"title": "x"}).status_code == 400
