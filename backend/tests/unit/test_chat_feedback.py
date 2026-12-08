"""app.chat_feedback + /api/ai/chat/feedback + /api/ai/chat/giveup.

Reply ratings are stored locally (upsert by message id), counted in OTel
without text, and forwarded to Langfuse only when configured; give-up tags
carry model + intent metadata only.
"""
from __future__ import annotations

import asyncio
import json
import os

import pytest

from app import chat_feedback as F
from app import langfuse_capture as L
from app import telemetry

MSG = "msg-0123456789abcdef"
TRACE = "cd" * 16


@pytest.fixture
def metrics(monkeypatch):
    """Capture what the routes hand to OTel instruments."""
    calls: list[tuple[str, int, dict]] = []

    class _Inst:
        def __init__(self, name):
            self.name = name

        def add(self, value, attrs=None):
            calls.append((self.name, value, dict(attrs or {})))

        def record(self, value, attrs=None):
            calls.append((self.name, value, dict(attrs or {})))

    monkeypatch.setattr(telemetry, "_instr", lambda name: _Inst(name))
    return calls


@pytest.fixture
def no_langfuse(monkeypatch):
    for k in ("LANGFUSE_HOST", "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_OTLP_ENDPOINT"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(L, "_settings", lambda: {})


@pytest.fixture
def scores(monkeypatch):
    monkeypatch.setenv("LANGFUSE_HOST", "https://langfuse.test")
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-lf-test")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-lf-test")
    monkeypatch.delenv("LANGFUSE_OTLP_ENDPOINT", raising=False)
    sent: list[dict] = []
    deleted: list[str] = []

    async def _fake_post(cfg, body):
        sent.append(body)
        return True

    async def _fake_delete(cfg, score_id):
        deleted.append(score_id)
        return True

    monkeypatch.setattr(L, "_post_score", _fake_post)
    monkeypatch.setattr(L, "_delete_score", _fake_delete)
    sent_ns = type("S", (), {})()
    sent_ns.posted, sent_ns.deleted = sent, deleted
    return sent_ns


# --- store -------------------------------------------------------------------


def test_rate_upserts_by_message_id(storage_dir):
    rec, prev = F.rate(MSG, 1, model="qwen3-coder-30b", agent="")
    assert prev == 0 and rec["rating"] == 1 and rec["agent"] == "default"
    rec, prev = F.rate(MSG, -1)
    assert prev == 1 and rec["rating"] == -1 and rec["model"] == "qwen3-coder-30b"
    rec, prev = F.rate(MSG, 0)
    assert prev == -1 and rec["rating"] == 0
    assert F.get_rating(MSG)["rating"] == 0
    assert F.rating_counts() == {"up": 0, "down": 0}
    path = F._ratings_path()
    assert path.endswith(os.path.join(".loomai", "chat_ratings.jsonl"))


def test_comment_is_kept_across_vote_changes_and_clearable(storage_dir):
    F.rate(MSG, -1, comment="  picked the wrong site  ")
    assert F.get_rating(MSG)["comment"] == "picked the wrong site"
    F.rate(MSG, 1)                       # comment=None keeps it
    assert F.get_rating(MSG)["comment"] == "picked the wrong site"
    F.rate(MSG, 1, comment="")           # explicit empty clears it
    assert F.get_rating(MSG)["comment"] is None


def test_rate_validates(storage_dir):
    with pytest.raises(ValueError):
        F.rate("short", 1)
    with pytest.raises(ValueError):
        F.rate(MSG, 2)


def test_labels_are_safe():
    assert F.agent_label("fabric-query-reporter") == "fabric-query-reporter"
    assert F.agent_label("My Secret Agent!") == "custom"
    assert F.agent_label("") == "default"
    assert F.model_label("nrp:llama 3; drop") == "nrp:llama_3__drop"
    assert F.intent_label("list_slices") == "list_slices" and F.intent_label("") == "none"
    assert F.intent_label("Not An Intent") == "other"


def test_ratings_log_compacts(storage_dir):
    for i in range(260):
        F.rate(MSG, 1 if i % 2 else -1)
    with open(F._ratings_path()) as f:
        assert sum(1 for _ in f) < 200
    assert F.get_rating(MSG)["rating"] == 1


def test_giveup_uses_turn_registry(storage_dir):
    F.remember_turn("chat-123", model="qwen3", agent="", intent="list_slices", trace_id=TRACE, conversation_id="c1")
    rec = F.record_giveup("too_slow", "stop", request_id="chat-123", model="ignored")
    assert rec["model"] == "qwen3" and rec["intent"] == "list_slices" and rec["trace_id"] == TRACE
    rec = F.record_giveup("other", "error", request_id="unknown", model="gpt x")
    assert rec["intent"] == "unknown" and rec["trace_id"] is None and rec["model"] == "gpt_x"
    assert [g["tag"] for g in F.list_giveups()] == ["too_slow", "other"]
    with pytest.raises(ValueError):
        F.record_giveup("rude", "stop")
    with pytest.raises(ValueError):
        F.record_giveup("other", "bored")


def test_turn_registry_is_bounded():
    for i in range(F._TURN_META_MAX + 10):
        F.remember_turn(f"req-{i}", model="m")
    assert F.turn_meta("req-0") is None
    assert F.turn_meta(f"req-{F._TURN_META_MAX + 9}")["model"] == "m"


# --- Langfuse --------------------------------------------------------------


def test_feedback_score_is_upserted_and_cleared(scores, monkeypatch):
    monkeypatch.setattr(L, "capture_conversations_enabled", lambda: False)
    assert asyncio.run(L.record_feedback(TRACE, -1, "my slice at 10.0.0.1")) is True
    body = scores.posted[-1]
    assert body["id"] == f"user-feedback-{TRACE}" and body["value"] == -1 and "comment" not in body
    assert asyncio.run(L.record_feedback(TRACE, 0)) is True
    assert scores.deleted == [f"user-feedback-{TRACE}"]


def test_giveup_to_langfuse_is_metadata_only(scores):
    assert asyncio.run(L.record_giveup(TRACE, "wrong_direction", reason="stop", intent="list_slices", model="m")) is True
    body = scores.posted[-1]
    assert body["name"] == "user-giveup" and body["value"] == "wrong_direction"
    assert body["metadata"] == {"reason": "stop", "intent": "list_slices", "model": "m"}
    assert asyncio.run(L.record_giveup(TRACE, "rude", reason="stop")) is False
    assert asyncio.run(L.record_giveup("nope", "other", reason="stop")) is False


def test_relay_giveup_is_an_event(monkeypatch):
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    for k in ("LANGFUSE_HOST", "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("LANGFUSE_OTLP_ENDPOINT", "http://collector.test:4319/v1/traces")
    monkeypatch.setattr(L, "_settings", lambda: {})
    exp = InMemorySpanExporter()
    monkeypatch.setattr(L, "_test_exporter", exp)
    monkeypatch.setattr(L, "_provider", None)
    assert asyncio.run(L.record_giveup(TRACE, "too_slow", reason="stop", intent="", model="m")) is True
    assert asyncio.run(L.record_feedback(TRACE, 0)) is True
    L._get_provider(L.get_config()).force_flush()
    spans = {s.name: dict(s.attributes) for s in exp.get_finished_spans()}
    assert spans["user-giveup"]["langfuse.observation.metadata.tag"] == "too_slow"
    assert spans["user-giveup"]["langfuse.observation.metadata.intent"] == "unknown"
    assert spans["user-feedback"]["langfuse.observation.metadata.feedback"] == "cleared"


# --- routes ------------------------------------------------------------------


def test_feedback_route_stores_without_langfuse(client, metrics, no_langfuse):
    r = client.post("/api/ai/chat/feedback", json={"message_id": MSG, "value": -1, "model": "qwen3-coder-30b",
                                                   "agent": "", "comment": "it ignored my site choice"})
    assert r.status_code == 200
    assert r.json() == {"stored": True, "recorded": False, "rating": -1, "previous": 0, "has_comment": True}
    assert F.get_rating(MSG)["comment"] == "it ignored my site choice"
    (name, value, attrs), = [c for c in metrics if c[0] == "reply_ratings"]
    assert attrs == {"rating": "down", "model": "qwen3-coder-30b", "agent": "default"}
    assert "it ignored" not in json.dumps(metrics)


def test_feedback_route_change_clear_and_comment_only(client, metrics, no_langfuse):
    client.post("/api/ai/chat/feedback", json={"message_id": MSG, "value": 1})
    client.post("/api/ai/chat/feedback", json={"message_id": MSG, "value": -1})
    client.post("/api/ai/chat/feedback", json={"message_id": MSG, "value": -1, "comment": "too vague"})
    client.post("/api/ai/chat/feedback", json={"message_id": MSG, "value": 0})
    ratings = [c[2]["rating"] for c in metrics if c[0] == "reply_ratings"]
    assert ratings == ["up", "down", "cleared"]        # the comment-only update is not a vote
    assert F.get_rating(MSG)["rating"] == 0


def test_feedback_route_validates(client, no_langfuse):
    assert client.post("/api/ai/chat/feedback", json={"message_id": MSG, "value": 5}).status_code == 400
    assert client.post("/api/ai/chat/feedback", json={"value": 1}).status_code == 400
    assert client.post("/api/ai/chat/feedback", json={"message_id": MSG, "value": 1,
                                                      "comment": "x" * 5000}).status_code == 400


def test_feedback_route_forwards_comment_only_with_opt_in(client, metrics, scores, monkeypatch):
    monkeypatch.setattr(L, "capture_conversations_enabled", lambda: False)
    r = client.post("/api/ai/chat/feedback", json={"message_id": MSG, "trace_id": TRACE, "value": -1,
                                                   "comment": "wrong answer"})
    assert r.json()["recorded"] is True and "comment" not in scores.posted[-1]
    assert F.get_rating(MSG)["comment"] == "wrong answer"      # kept locally regardless
    monkeypatch.setattr(L, "capture_conversations_enabled", lambda: True)
    client.post("/api/ai/chat/feedback", json={"message_id": MSG, "value": -1, "comment": "wrong answer again"})
    assert scores.posted[-1]["comment"] == "wrong answer again"   # trace id remembered from the first call


def test_legacy_trace_only_feedback_still_works(client, metrics, scores, monkeypatch):
    monkeypatch.setattr(L, "capture_conversations_enabled", lambda: False)
    r = client.post("/api/ai/chat/feedback", json={"trace_id": TRACE, "value": 1})
    assert r.status_code == 200 and r.json()["recorded"] is True


def test_giveup_route(client, metrics, no_langfuse):
    F.remember_turn("chat-777", model="qwen3", intent="create_slice")
    r = client.post("/api/ai/chat/giveup", json={"tag": "wrong_direction", "reason": "stop", "request_id": "chat-777"})
    assert r.status_code == 200 and r.json() == {"stored": True, "recorded": False}
    (name, _, attrs), = [c for c in metrics if c[0] == "giveups"]
    assert attrs == {"tag": "wrong_direction", "reason": "stop", "model": "qwen3", "intent": "create_slice"}
    assert client.post("/api/ai/chat/giveup", json={"tag": "nope", "reason": "stop"}).status_code == 400
