"""app.feedback_episodes + /api/feedback/episodes + Langfuse outcome."""
from __future__ import annotations

import asyncio
import json
import os
from datetime import datetime, timedelta, timezone

import pytest

from app import feedback_episodes as E
from app import langfuse_capture as L

SLICE_ID = "3f1c2a9e-0b4d-4c3a-9f7e-1a2b3c4d5e6f"
OTHER_ID = "9a8b7c6d-5e4f-4a3b-8c2d-1e0f9a8b7c6d"
TRACE = "ab" * 16


@pytest.fixture
def clock(storage_dir, monkeypatch):
    """Isolated storage + a controllable clock."""
    state = {"now": datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc)}
    monkeypatch.setattr(E, "_now", lambda: state["now"])
    monkeypatch.delenv("LOOMAI_FEEDBACK_PROMPT_DELAY_SECONDS", raising=False)
    monkeypatch.delenv("LOOMAI_FEEDBACK_PROMPTS", raising=False)

    def advance(**kw):
        state["now"] = state["now"] + timedelta(**kw)
    state["advance"] = advance
    return state


def test_open_requires_a_slice_uuid(clock):
    with pytest.raises(ValueError):
        E.open_episode("my-slice-name")
    assert E.open_episode(f"draft-{SLICE_ID}")["slice_id"] == f"draft-{SLICE_ID}"


def test_open_is_idempotent_per_slice(clock):
    a = E.open_episode(SLICE_ID, slice_name="demo", category="insufficient_resources")
    b = E.open_episode(SLICE_ID, slice_name="demo")
    c = E.open_episode(OTHER_ID)
    assert a["id"] == b["id"] != c["id"]
    assert b["category"] == "insufficient_resources"


def test_bad_category_is_normalised(clock):
    assert E.open_episode(SLICE_ID, category="DROP TABLE; --")["category"] == "unknown"


def test_prompt_waits_for_the_delay_then_offers_one(clock):
    ep = E.open_episode(SLICE_ID, slice_name="demo")
    assert E.pending() is None
    clock["advance"](seconds=E.prompt_delay_seconds() - 1)
    assert E.pending() is None
    clock["advance"](seconds=2)
    p = E.pending()
    assert p["episode_id"] == ep["id"] and p["slice_name"] == "demo"
    assert "trace_ids" not in p and "comment" not in p


def test_a_new_turn_resets_the_delay_and_links_the_trace(clock):
    ep = E.open_episode(SLICE_ID)
    clock["advance"](seconds=E.prompt_delay_seconds() + 1)
    E.mark_asked(ep["id"], trace_id=TRACE)
    assert E.pending() is None
    stored = E.get_episode(ep["id"])
    assert stored["trace_ids"] == [TRACE] and stored["ai_turns"] == 1
    E.mark_asked(ep["id"], trace_id="not-a-trace")
    assert E.get_episode(ep["id"])["trace_ids"] == [TRACE]


def test_stale_episodes_are_never_prompted(clock):
    E.open_episode(SLICE_ID)
    clock["advance"](hours=25)
    assert E.pending() is None


def test_env_can_disable_prompts(clock, monkeypatch):
    E.open_episode(SLICE_ID)
    clock["advance"](hours=1)
    monkeypatch.setenv("LOOMAI_FEEDBACK_PROMPTS", "0")
    assert E.pending() is None


def test_one_answer_per_episode_and_comment_is_capped(clock):
    ep = E.open_episode(SLICE_ID)
    first, new = E.answer(ep["id"], "partly", "x" * 5000)
    assert new and first["answer"] == "partly" and len(first["comment"]) == E.COMMENT_MAX
    again, new2 = E.answer(ep["id"], "fixed")
    assert not new2 and again["answer"] == "partly"
    clock["advance"](hours=1)
    assert E.pending() is None
    # Answered: the next failure on the same slice opens a fresh episode.
    assert E.open_episode(SLICE_ID)["id"] != ep["id"]


def test_answer_validates(clock):
    ep = E.open_episode(SLICE_ID)
    with pytest.raises(ValueError):
        E.answer(ep["id"], "great")
    assert E.answer("nope", "fixed") == (None, False)


def test_storage_is_jsonl_and_survives_a_torn_line(clock, storage_dir):
    ep = E.open_episode(SLICE_ID)
    path = E._path()
    assert path.endswith(os.path.join(".loomai", "feedback_episodes.jsonl"))
    with open(path, "a") as f:
        f.write('{"id": "torn')
    assert E.get_episode(ep["id"])["slice_id"] == SLICE_ID
    with open(path) as f:
        assert json.loads(f.readline())["id"] == ep["id"]


def test_log_compacts(clock):
    ep = E.open_episode(SLICE_ID)
    for _ in range(250):
        E.mark_asked(ep["id"])
    with open(E._path()) as f:
        assert sum(1 for _ in f) < 200
    assert E.get_episode(ep["id"])["slice_id"] == SLICE_ID


# --- Langfuse ---------------------------------------------------------------


@pytest.fixture
def scores(monkeypatch):
    monkeypatch.setenv("LANGFUSE_HOST", "https://langfuse.test")
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-lf-test")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-lf-test")
    monkeypatch.delenv("LANGFUSE_OTLP_ENDPOINT", raising=False)
    sent: list[dict] = []

    async def _fake_post(cfg, body):
        sent.append(body)
        return True
    monkeypatch.setattr(L, "_post_score", _fake_post)
    return sent


def test_outcome_is_metadata_only_without_opt_in(scores, monkeypatch):
    monkeypatch.setattr(L, "capture_conversations_enabled", lambda: False)
    ok = asyncio.run(L.record_episode_outcome(TRACE, "no_help", category="insufficient_resources",
                                              source="slice", ai_turns=2, comment="my slice demo at 10.0.0.1"))
    assert ok
    body = scores[0]
    assert body["name"] == "ai-help-outcome" and body["value"] == "no_help" and body["dataType"] == "CATEGORICAL"
    assert body["metadata"] == {"failure_category": "insufficient_resources", "failure_source": "slice", "ai_turns": 2}
    assert "comment" not in body


def test_outcome_comment_is_redacted_with_opt_in(scores, monkeypatch):
    monkeypatch.setattr(L, "capture_conversations_enabled", lambda: True)
    asyncio.run(L.record_episode_outcome(TRACE, "fixed", comment="worked from 10.0.0.1"))
    assert "10.0.0.1" not in scores[0]["comment"] and "[redacted:ipv4]" in scores[0]["comment"]


def test_outcome_rejects_bad_trace_and_dismissal(scores):
    assert asyncio.run(L.record_episode_outcome("nope", "fixed")) is False
    assert asyncio.run(L.record_episode_outcome(TRACE, "dismissed")) is False
    assert scores == []


def test_relay_mode_outcome_is_an_event(monkeypatch):
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    for k in ("LANGFUSE_HOST", "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("LANGFUSE_OTLP_ENDPOINT", "http://collector.test:4319/v1/traces")
    monkeypatch.setattr(L, "_settings", lambda: {})
    exp = InMemorySpanExporter()
    monkeypatch.setattr(L, "_test_exporter", exp)
    monkeypatch.setattr(L, "_provider", None)
    monkeypatch.setattr(L, "capture_conversations_enabled", lambda: False)
    assert asyncio.run(L.record_episode_outcome(TRACE, "no_help", comment="secret text")) is True
    L._get_provider(L.get_config()).force_flush()
    span = next(s for s in exp.get_finished_spans() if s.name == "ai-help-outcome")
    assert format(span.context.trace_id, "032x") == TRACE
    attrs = dict(span.attributes)
    assert attrs["langfuse.observation.metadata.outcome"] == "no_help"
    assert attrs["langfuse.observation.level"] == "WARNING"
    assert "langfuse.observation.metadata.comment" not in attrs


# --- routes -----------------------------------------------------------------


def test_routes_full_flow(client, scores, monkeypatch):
    monkeypatch.setenv("LOOMAI_FEEDBACK_PROMPT_DELAY_SECONDS", "0")
    monkeypatch.setattr(L, "capture_conversations_enabled", lambda: False)
    r = client.post("/api/feedback/episodes", json={"slice_id": SLICE_ID, "slice_name": "demo",
                                                    "slice_state": "StableError", "category": "insufficient_resources"})
    assert r.status_code == 200
    eid = r.json()["episode_id"]
    assert client.post(f"/api/feedback/episodes/{eid}/asked", json={"trace_id": TRACE}).json()["ai_turns"] == 1
    pending = client.get("/api/feedback/episodes/pending").json()
    assert pending["prompt"]["episode_id"] == eid and pending["prompts_enabled"] is True
    r = client.post(f"/api/feedback/episodes/{eid}/answer", json={"answer": "fixed", "comment": "thanks"})
    assert r.json() == {"episode_id": eid, "answer": "fixed", "already_answered": False, "recorded": True}
    assert scores[0]["traceId"] == TRACE and "comment" not in scores[0]
    r = client.post(f"/api/feedback/episodes/{eid}/answer", json={"answer": "no_help"})
    assert r.json()["already_answered"] is True and len(scores) == 1
    assert client.get("/api/feedback/episodes/pending").json()["prompt"] is None


def test_routes_validate(client):
    assert client.post("/api/feedback/episodes", json={"slice_id": "demo"}).status_code == 400
    assert client.post("/api/feedback/episodes/none/asked", json={}).status_code == 404
    assert client.post("/api/feedback/episodes/none/answer", json={"answer": "fixed"}).status_code == 404
    r = client.post("/api/feedback/episodes/none/answer", json={"answer": "fixed", "comment": "x" * 4001})
    assert r.status_code == 422


def test_dismissal_and_no_trace_send_nothing(client, scores):
    eid = client.post("/api/feedback/episodes", json={"slice_id": SLICE_ID}).json()["episode_id"]
    assert client.post(f"/api/feedback/episodes/{eid}/answer", json={"answer": "fixed"}).json()["recorded"] is False
    eid2 = client.post("/api/feedback/episodes", json={"slice_id": OTHER_ID}).json()["episode_id"]
    client.post(f"/api/feedback/episodes/{eid2}/asked", json={"trace_id": TRACE})
    assert client.post(f"/api/feedback/episodes/{eid2}/answer", json={"answer": "dismissed"}).json()["recorded"] is False
    assert scores == []


def test_explain_route(client):
    r = client.post("/api/failures/explain", json={"text": "Could not get lock /var/lib/dpkg/lock", "source": "boot_config"})
    assert r.json()["category"] == "apt_lock"
    r = client.post("/api/failures/explain", json={"text": "line\nInsufficient resources\ndone", "source": "weave_run"})
    assert r.json()["category"] == "insufficient_resources"
    r = client.post("/api/failures/explain", json={"text": "??", "source": "slice"})
    assert r.json()["category"] == "unknown" and r.json()["action"]


# --- prompt-fatigue budget ----------------------------------------------------


def _due_episode(clock, slice_id):
    ep = E.open_episode(slice_id, slice_name="demo")
    clock["advance"](seconds=E.prompt_delay_seconds() + 1)
    return ep


def test_one_prompt_per_browser_session(clock):
    a = _due_episode(clock, SLICE_ID)
    p = E.pending("tab-1")
    assert p["episode_id"] == a["id"]
    assert E.pending("tab-1")["episode_id"] == a["id"]     # re-served while open (polling)
    E.answer(a["id"], "fixed")
    _due_episode(clock, OTHER_ID)
    assert E.pending("tab-1") is None                       # this session already had its prompt
    assert E.pending("tab-2") is not None                   # a new session may ask


def test_two_dismissals_snooze_for_a_week(clock):
    a = _due_episode(clock, SLICE_ID)
    E.pending("s1")
    E.answer(a["id"], "dismissed")
    b = _due_episode(clock, OTHER_ID)
    assert E.pending("s2")["episode_id"] == b["id"]
    E.answer(b["id"], "dismissed")
    assert E.snoozed_until() is not None
    third = "1b2c3d4e-5f60-4718-8a9b-0c1d2e3f4a5b"
    _due_episode(clock, third)
    assert E.pending("s3") is None and E.pending() is None
    clock["advance"](days=7, seconds=1)
    E.open_episode("2c3d4e5f-6071-4829-9b0c-1d2e3f4a5b6c")
    clock["advance"](seconds=E.prompt_delay_seconds() + 1)
    assert E.snoozed_until() is None
    assert E.pending("s4") is not None


def test_a_real_answer_resets_the_dismissal_count(clock):
    a = _due_episode(clock, SLICE_ID)
    E.answer(a["id"], "dismissed")
    b = _due_episode(clock, OTHER_ID)
    E.answer(b["id"], "partly")
    c = _due_episode(clock, "1b2c3d4e-5f60-4718-8a9b-0c1d2e3f4a5b")
    E.answer(c["id"], "dismissed")
    assert E.snoozed_until() is None


def test_double_dismiss_counts_once(clock):
    a = _due_episode(clock, SLICE_ID)
    E.answer(a["id"], "dismissed")
    E.answer(a["id"], "dismissed")      # second tab / double click: no-op
    assert E.snoozed_until() is None


def test_pending_route_takes_a_session(client, monkeypatch):
    monkeypatch.setenv("LOOMAI_FEEDBACK_PROMPT_DELAY_SECONDS", "0")
    eid = client.post("/api/feedback/episodes", json={"slice_id": SLICE_ID}).json()["episode_id"]
    first = client.get("/api/feedback/episodes/pending", params={"session": "tab-a"}).json()
    assert first["prompt"]["episode_id"] == eid and first["snoozed_until"] is None
    client.post(f"/api/feedback/episodes/{eid}/answer", json={"answer": "did_not_try"})
    client.post("/api/feedback/episodes", json={"slice_id": OTHER_ID})
    assert client.get("/api/feedback/episodes/pending", params={"session": "tab-a"}).json()["prompt"] is None
