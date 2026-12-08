"""app.onboarding_metrics: once-per-workspace milestones, backfill, cohort flag."""
from __future__ import annotations

import json
import os

import pytest

from app import onboarding_metrics as O
from app import telemetry


@pytest.fixture
def emitted(storage_dir, monkeypatch):
    O._reset_cache_for_tests()
    calls: list[dict] = []

    def _fake(milestone, *, cohort, user, seconds_since_first_login=None):
        calls.append({"milestone": milestone, "cohort": cohort, "user": user, "seconds": seconds_since_first_login})

    monkeypatch.setattr(telemetry, "record_onboarding_milestone", _fake)
    yield calls
    O._reset_cache_for_tests()


def test_fresh_workspace_is_new_and_records_once(emitted):
    O.initialize()
    assert O.record("first_login") == ["first_login"]
    assert O.record("first_login") == []
    assert [c["milestone"] for c in emitted] == ["first_login"]
    assert emitted[0]["cohort"] == "new"
    snap = O.snapshot()
    assert snap["preexisting_workspace"] is False and snap["milestones"]["first_login"]


def test_later_milestone_backfills_predecessors(emitted):
    O.initialize()
    assert O.record("first_stableok") == ["first_login", "first_draft", "first_submit", "first_stableok"]
    assert O.record("first_assistant_turn") == ["first_assistant_turn"]
    assert O.record("first_draft", "first_submit") == []
    secs = [c["seconds"] for c in emitted]
    assert secs[0] is None and all(s is not None and s >= 0 for s in secs[1:])


def test_preexisting_workspace_is_flagged(emitted, storage_dir):
    sessions = os.path.join(str(storage_dir), ".loomai", "chat_sessions")
    os.makedirs(sessions, exist_ok=True)
    with open(os.path.join(sessions, "old.json"), "w") as f:
        json.dump({"messages": []}, f)
    O.initialize()
    O.record("first_draft")
    assert O.snapshot()["preexisting_workspace"] is True
    assert {c["cohort"] for c in emitted} == {"preexisting"}


def test_cohort_is_decided_once_at_init(emitted, storage_dir):
    O.initialize()
    # Activity after the funnel exists does not make the user "pre-existing".
    sessions = os.path.join(str(storage_dir), ".loomai", "chat_sessions")
    os.makedirs(sessions, exist_ok=True)
    open(os.path.join(sessions, "new.json"), "w").close()
    O._reset_cache_for_tests()
    O.record("first_assistant_turn")
    assert O.snapshot()["preexisting_workspace"] is False


def test_unknown_milestones_are_ignored(emitted):
    assert O.record("first_party") == []
    assert emitted == []


def test_telemetry_carries_hashed_user_only(storage_dir, monkeypatch):
    """The real emitter: counter labels are milestone/cohort; the span holds a hash, never the raw id."""
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    exp = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exp))
    monkeypatch.setattr(telemetry, "_tracer", provider.get_tracer("t"))
    adds = []

    class _Inst:
        def add(self, v, attrs=None):
            adds.append(dict(attrs or {}))

        def record(self, v, attrs=None):
            adds.append(dict(attrs or {}))

    monkeypatch.setattr(telemetry, "_instr", lambda name: _Inst())
    monkeypatch.setenv("LOOMAI_TELEMETRY_SALT", "unit-test-salt")
    telemetry._salt = None
    telemetry.record_onboarding_milestone("first_draft", cohort="new", user="unit_user_0001",
                                          seconds_since_first_login=12.5)
    telemetry._salt = None
    assert all(set(a) == {"milestone", "cohort"} for a in adds)
    (span,) = exp.get_finished_spans()
    a = dict(span.attributes)
    assert a["loomai.onboarding.milestone"] == "first_draft"
    assert a["loomai.user_id"] != "unit_user_0001" and len(a["loomai.user_id"]) == 24
    assert set(a) <= telemetry._SPAN_ATTR_ALLOWLIST
