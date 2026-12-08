"""app.langfuse_capture: consent gating, redaction, stream observation, feedback."""
from __future__ import annotations

import asyncio
import json

import pytest

from app import langfuse_capture as L


@pytest.fixture
def sent(monkeypatch):
    """Configure Langfuse via env; spans go to an in-memory exporter, scores are captured."""
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    monkeypatch.setenv("LANGFUSE_HOST", "https://langfuse.test")
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-lf-test")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-lf-test")
    exp = InMemorySpanExporter()
    monkeypatch.setattr(L, "_test_exporter", exp)
    monkeypatch.setattr(L, "_provider", None)
    scores: list[dict] = []

    async def _fake_post(cfg, body):
        scores.append(body)
        return True

    monkeypatch.setattr(L, "_post_score", _fake_post)
    exp.scores = scores
    return exp


def _by_name(exp):
    return {s.name: s for s in exp.get_finished_spans()}


def _opt_in(monkeypatch, value: bool):
    monkeypatch.setattr(L, "capture_conversations_enabled", lambda: value)


# ---------------------------------------------------------------------------
def _fake_jwt() -> str:
    """A JWT-shaped string built at runtime, so no token literal sits in the source
    (secret scanners flag even well-known example tokens)."""
    import base64
    b64 = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=")
    return ".".join([b64({"alg": "none", "typ": "JWT"}), b64({"sub": "unit-test"}), "x" * 24])


def _fake_api_key() -> str:
    return "sk-" + "Q" * 24


def test_redact_removes_secrets_and_addresses():
    jwt, key = _fake_jwt(), _fake_api_key()
    pem = "-----BEGIN OPENSSH " + "PRIVATE KEY-----\nAAAA\n-----END OPENSSH " + "PRIVATE KEY-----"
    raw = (f"token=abc123 Bearer {jwt} ssh ubuntu@10.20.4.7 and 2001:400:a100:30d0::51 "
           f"mail someone@example.org {key} {pem}")
    out = L.redact(raw)
    for leak in ("abc123", jwt[:12], "10.20.4.7", "2001:400:a100", "someone@example.org", key, "AAAA"):
        assert leak not in out, leak
    assert "[redacted:ipv4]" in out and "[redacted:email]" in out and "[redacted:private-key]" in out


def test_redact_caps_length():
    assert len(L.redact("x" * (L.MAX_TEXT + 500))) < L.MAX_TEXT + 100


def test_not_configured_is_a_noop(monkeypatch):
    for k in ("LANGFUSE_HOST", "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(L, "_settings", lambda: {})
    assert L.start_turn(conversation_id="c", model="m", tier="t", agent="", user_message="hi") is None
    assert asyncio.run(L.record_feedback("a" * 32, 1)) is False


def test_without_opt_in_only_metadata_is_sent(sent, monkeypatch):
    _opt_in(monkeypatch, False)
    rec = L.start_turn(conversation_id="conv-1", model="qwen3", tier="standard", agent="", user_message="my ip is 10.1.2.3")
    rec.set_intent("list_slices")
    rec.finish("here are your slices", "ok", 1200)
    root = _by_name(sent)["chat-turn"]
    a = dict(root.attributes)
    assert not {"langfuse.trace.input", "langfuse.trace.output",
                "langfuse.observation.input", "langfuse.observation.output"} & set(a)
    assert a["langfuse.trace.metadata.content_captured"] is False and a["langfuse.trace.metadata.intent"] == "list_slices"
    blob = json.dumps({s.name: dict(s.attributes) for s in sent.get_finished_spans()}, default=str)
    assert "10.1.2.3" not in blob and "here are your slices" not in blob


def test_with_opt_in_text_is_redacted(sent, monkeypatch):
    _opt_in(monkeypatch, True)
    rec = L.start_turn(conversation_id="conv-1", model="qwen3", tier="standard", agent="", user_message="ssh to 10.1.2.3 please")
    rec.finish("connected to 10.1.2.3", "ok", None)
    a = dict(_by_name(sent)["chat-turn"].attributes)
    assert a["langfuse.trace.input"] == "ssh to [redacted:ipv4] please"
    assert a["langfuse.trace.output"] == "connected to [redacted:ipv4]"
    # Langfuse v4 ignores trace-level input/output; the root observation must carry them.
    assert a["langfuse.observation.input"] == "ssh to [redacted:ipv4] please"
    assert a["langfuse.observation.output"] == "connected to [redacted:ipv4]"
    assert a["langfuse.trace.metadata.content_captured"] is True


def test_rag_hits_keep_sources_and_scores_only(sent, monkeypatch):
    _opt_in(monkeypatch, True)
    from types import SimpleNamespace as NS
    hit = NS(chunk=NS(source_type="skill", source_path="skills/create-slice.md", section="Steps", text="SECRET SNIPPET"), score=0.61)
    rec = L.start_turn(conversation_id="c", model="m", tier="t", agent="", user_message="q")
    rec.set_rag_hits([hit])
    root = rec.build_spans("a", "ok", None)[0]["attributes"]
    assert json.loads(root["langfuse.trace.metadata.rag_hits"]) == [{"source": "skill:skills/create-slice.md", "section": "Steps", "score": 0.61}]
    assert "SECRET SNIPPET" not in json.dumps(root)


def test_weak_or_missing_rag_is_tagged(sent, monkeypatch):
    _opt_in(monkeypatch, False)
    rec = L.start_turn(conversation_id="c", model="m", tier="t", agent="", user_message="q")
    assert "rag:none" in rec.build_spans("", "ok", None)[0]["attributes"]["langfuse.trace.tags"]
    rec.set_rag_hits([{"source": "x", "score": 0.32}])
    assert "rag:weak" in rec.build_spans("", "ok", None)[0]["attributes"]["langfuse.trace.tags"]


def test_capture_stream_passes_through_and_records(sent, monkeypatch):
    _opt_in(monkeypatch, True)
    rec = L.start_turn(conversation_id="c", model="m", tier="t", agent="", user_message="list my slices")

    def ev(obj):
        return "data: " + json.dumps(obj) + "\n\n"

    async def inner():
        yield ev({"tool_call": {"name": "list_slices", "arguments": {"secret": "arg-value"}}})
        yield ev({"tool_result": {"name": "list_slices", "result": json.dumps([{"name": "s1"}])}})
        yield ev({"tool_call": {"name": "ssh_execute", "arguments": {}}})
        yield ev({"tool_result": {"name": "ssh_execute", "result": json.dumps({"error": "boom"})}})
        yield ev({"content": "You have "})
        yield ev({"content": "one slice."})
        yield ev({"usage": {"tokens": 900}})
        yield "data: [DONE]\n\n"

    async def run():
        out = []
        async for c in L.capture_stream(inner(), rec):
            out.append(c)
        await asyncio.sleep(0)
        return out

    out = asyncio.run(run())
    capture_ev = [c for c in out if '"capture"' in c]
    assert len(capture_ev) == 1 and out.index(capture_ev[0]) == len(out) - 2   # right before [DONE]
    assert json.loads(capture_ev[0][6:])["capture"] == {"trace_id": rec.trace_id, "content": True}
    assert out[-1] == "data: [DONE]\n\n"
    spans = sent.get_finished_spans()
    root = [s for s in spans if s.name == "chat-turn"][0]
    assert format(root.context.trace_id, "032x") == rec.trace_id           # pinned: feedback scores attach here
    assert root.parent is None
    assert all(s.context.trace_id == root.context.trace_id for s in spans)
    a = dict(root.attributes)
    assert a["langfuse.trace.output"] == "You have one slice."
    assert a["langfuse.observation.output"] == "You have one slice."
    tools = [(s.name, dict(s.attributes)["langfuse.observation.metadata.status"]) for s in spans if s.name.startswith("tool:")]
    assert tools == [("tool:list_slices", "ok"), ("tool:ssh_execute", "failed")]
    assert a["langfuse.trace.metadata.tool_failures"] == 1 and "tools:failed" in a["langfuse.trace.tags"]
    blob = json.dumps({s.name: dict(s.attributes) for s in spans}, default=str)
    assert "arg-value" not in blob and '"s1"' not in blob                    # no tool args or results
    gen = [s for s in spans if s.name == "llm"][0]
    assert dict(gen.attributes)["gen_ai.usage.input_tokens"] == 900
    assert dict(gen.attributes)["langfuse.observation.type"] == "generation"


def test_capture_stream_records_cancellation(sent, monkeypatch):
    _opt_in(monkeypatch, False)
    rec = L.start_turn(conversation_id="c", model="m", tier="t", agent="", user_message="q")

    async def inner():
        yield f"data: {json.dumps({'content': 'partial'})}\n\n"
        raise asyncio.CancelledError()

    async def run():
        async for _ in L.capture_stream(inner(), rec):
            pass

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(run())
    a = dict(_by_name(sent)["chat-turn"].attributes)
    assert a["langfuse.trace.metadata.outcome"] == "cancelled"


def test_feedback_validates_trace_id_and_redacts_comment(sent, monkeypatch):
    _opt_in(monkeypatch, True)
    assert asyncio.run(L.record_feedback("not-a-trace", 1)) is False
    tid = "a" * 32
    assert asyncio.run(L.record_feedback(tid, -1, "wrong site, my ip 10.9.9.9")) is True
    score = sent.scores[-1]
    assert score["traceId"] == tid and score["value"] == -1 and score["name"] == "user-feedback"
    assert "10.9.9.9" not in score["comment"]


def test_feedback_comment_dropped_without_opt_in(sent, monkeypatch):
    _opt_in(monkeypatch, False)
    asyncio.run(L.record_feedback("b" * 32, 1, "great answer"))
    assert "comment" not in sent.scores[-1]


def test_dedicated_client_has_no_tracking_headers():
    L._http = None
    c = L._client()
    assert not any(h.lower().startswith("x-loomai") for h in c.headers)
    assert not c.event_hooks.get("request")


def test_private_provider_is_never_global(sent, monkeypatch):
    """Langfuse spans must not touch the global (content-free) telemetry provider, nor inherit its context."""
    from opentelemetry import trace as ot
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    global_exp = InMemorySpanExporter()
    gp = TracerProvider(); gp.add_span_processor(SimpleSpanProcessor(global_exp))
    _opt_in(monkeypatch, True)
    rec = L.start_turn(conversation_id="c", model="m", tier="t", agent="", user_message="secret question")
    with gp.get_tracer("app").start_as_current_span("loomai.turn"):     # an active app.telemetry span
        rec.finish("secret answer", "ok", None)
    assert [s.name for s in global_exp.get_finished_spans()] == ["loomai.turn"]
    root = _by_name(sent)["chat-turn"]
    assert root.parent is None                                         # not a child of the app span
    assert ot.get_tracer_provider() is not L._provider


def test_relay_mode_needs_no_credentials_and_feedback_is_a_span(monkeypatch):
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    for k in ("LANGFUSE_HOST", "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("LANGFUSE_OTLP_ENDPOINT", "http://loomai-otel-collector:4319/v1/traces")
    monkeypatch.setattr(L, "_settings", lambda: {})
    exp = InMemorySpanExporter()
    monkeypatch.setattr(L, "_test_exporter", exp)
    monkeypatch.setattr(L, "_provider", None)
    posted = []

    async def _no_score(cfg, body):
        posted.append(body)
        return True

    monkeypatch.setattr(L, "_post_score", _no_score)
    _opt_in(monkeypatch, True)
    cfg = L.get_config()
    assert cfg.relay and not cfg.secret_key and not cfg.public_key
    tid = "c" * 32
    assert asyncio.run(L.record_feedback(tid, -1, "wrong answer at 10.1.1.1")) is True
    assert posted == []                                   # no score API call from the pod
    (span,) = exp.get_finished_spans()
    a = dict(span.attributes)
    assert span.name == "user-feedback" and format(span.context.trace_id, "032x") == tid
    assert a["langfuse.observation.level"] == "WARNING" and a["langfuse.observation.metadata.value"] == -1
    assert "10.1.1.1" not in a["langfuse.observation.metadata.comment"]


def test_relay_wins_over_direct(monkeypatch):
    monkeypatch.setenv("LANGFUSE_OTLP_ENDPOINT", "http://c:4319/v1/traces")
    monkeypatch.setenv("LANGFUSE_HOST", "https://lf"); monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk"); monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk")
    cfg = L.get_config()
    assert cfg.relay and cfg.secret_key == ""


# --- per-call model steps and safe tool arguments ----------------------------
def _ev(obj):
    return "data: " + json.dumps(obj) + "\n\n"


def _run_stream(rec, inner):
    async def run():
        out = [c async for c in L.capture_stream(inner(), rec)]
        await asyncio.sleep(0)
        return out
    return asyncio.run(run())


def test_each_model_call_is_its_own_step_with_retry_reason_category(sent, monkeypatch):
    _opt_in(monkeypatch, False)
    rec = L.start_turn(conversation_id="c", model="qwen3", tier="standard", agent="", user_message="gpus?")

    async def inner():
        # The agent loop calls the model through the shared helper, which reports here.
        L.record_llm_call(model="qwen3", purpose="chat", start_ns=1, end_ns=101_000_001, status_code=200,
                          usage={"prompt_tokens": 10030, "completion_tokens": 812}, finish_reason="stop",
                          tool_calls=["get_site_hosts"])
        L.note_retry("answer", ["missing benchmark-visible host(s): gpn-w1.fabric-testbed.net, star-w3.fabric-testbed.net"])
        L.record_llm_call(model="qwen3", purpose="answer-retry", start_ns=101_000_002, end_ns=252_000_000,
                          status_code=200, usage={"prompt_tokens": 12000, "completion_tokens": 900})
        yield _ev({"content": "ok"})
        yield "data: [DONE]\n\n"

    _run_stream(rec, inner)
    spans = _by_name(sent)
    assert "llm" not in spans                                     # replaced by one step per call
    first, retry = dict(spans["llm:chat"].attributes), dict(spans["llm:answer-retry"].attributes)
    assert first["gen_ai.usage.input_tokens"] == 10030 and first["gen_ai.usage.output_tokens"] == 812
    assert json.loads(first["langfuse.observation.metadata.tool_calls"]) == ["get_site_hosts"]
    assert first["langfuse.observation.metadata.duration_ms"] == 101
    assert first["langfuse.observation.level"] == "DEFAULT" and retry["langfuse.observation.level"] == "WARNING"
    root = dict(spans["chat-turn"].attributes)
    assert "retry:answer" in root["langfuse.trace.tags"]
    assert root["langfuse.trace.metadata.llm_calls"] == 2
    assert root["langfuse.trace.metadata.input_tokens"] == 22030
    assert json.loads(root["langfuse.trace.metadata.retries"]) == [
        {"kind": "answer", "reasons": ["missing benchmark-visible host(s)"]}]
    blob = json.dumps({n: dict(s.attributes) for n, s in spans.items()}, default=str)
    assert "gpn-w1" not in blob                                   # reason detail is dropped, category kept


def test_failed_model_call_is_an_error_step(sent, monkeypatch):
    _opt_in(monkeypatch, False)
    rec = L.start_turn(conversation_id="c", model="m", tier="t", agent="", user_message="x")
    rec.llm_call(model="m", purpose="chat", start_ns=1, end_ns=2, status_code=None, retries=2)
    rec.llm_call(model="m", purpose="bogus", start_ns=3, end_ns=4, status_code=503)
    spans = rec.build_spans("", "error", None)
    gens = [s for s in spans if s["name"].startswith("llm:")]
    assert [g["name"] for g in gens] == ["llm:chat", "llm:chat"]  # unknown purpose falls back to chat
    assert gens[0]["attributes"]["langfuse.observation.metadata.provider_retries"] == 2
    assert gens[1]["error"] and gens[1]["attributes"]["langfuse.observation.level"] == "ERROR"


def test_tool_arguments_need_opt_in_and_keep_only_safe_values(sent, monkeypatch):
    args = {"site": "STAR", "cores": 4, "slice_name": "thesis-run-7", "node_name": "secret-node",
            "command": "cat ~/.ssh/id_rsa", "image": "default_ubuntu_22", "sites": ["A"],
            "type": "contact admin@example.org"}

    def inner_factory():
        async def inner():
            yield _ev({"tool_call": {"name": "get_site_hosts", "arguments": json.dumps(args)}})
            yield _ev({"tool_result": {"name": "get_site_hosts", "result": "[]"}})
            yield "data: [DONE]\n\n"
        return inner

    _opt_in(monkeypatch, False)
    _run_stream(L.start_turn(conversation_id="c", model="m", tier="t", agent="", user_message="x"), inner_factory())
    tool = dict(_by_name(sent)["tool:get_site_hosts"].attributes)
    assert "langfuse.observation.input" not in tool               # no opt-in: no argument data at all

    sent.clear()
    _opt_in(monkeypatch, True)
    _run_stream(L.start_turn(conversation_id="c", model="m", tier="t", agent="", user_message="x"), inner_factory())
    recorded = json.loads(dict(_by_name(sent)["tool:get_site_hosts"].attributes)["langfuse.observation.input"])
    assert recorded["site"] == "STAR" and recorded["cores"] == 4 and recorded["image"] == "default_ubuntu_22"
    for k in ("slice_name", "node_name", "command", "sites"):
        assert recorded[k] == "[omitted]", k                      # names kept, values dropped
    assert recorded["type"] == "contact [redacted:email]"         # safe values are still redacted
    blob = json.dumps(recorded)
    assert "thesis-run-7" not in blob and "id_rsa" not in blob and "secret-node" not in blob


def test_record_llm_call_outside_a_captured_turn_is_a_noop():
    L.record_llm_call(model="m", purpose="chat", start_ns=1, end_ns=2, status_code=200)
    L.note_retry("answer", ["x"])


def test_llm_finish_and_tool_names_reads_both_api_shapes():
    from app.routes.ai_chat import _llm_finish_and_tool_names
    chat = {"choices": [{"finish_reason": "tool_calls", "message": {"content": "secret text", "tool_calls": [
        {"function": {"name": "query_sites", "arguments": "{\"site\": \"X\"}"}}]}}]}
    assert _llm_finish_and_tool_names(chat) == ("tool_calls", ["query_sites"])
    resp = {"status": "completed", "output": [{"type": "message", "content": []},
                                              {"type": "function_call", "name": "get_slice", "arguments": "{}"}]}
    assert _llm_finish_and_tool_names(resp) == ("completed", ["get_slice"])
    assert _llm_finish_and_tool_names({}) == (None, [])


def test_shared_llm_helper_reports_each_call(monkeypatch):
    from app.routes import ai_chat

    class _Resp:
        status_code = 200
        headers = {"content-type": "application/json"}
        def json(self):
            return {"model": "qwen3", "usage": {"prompt_tokens": 5, "completion_tokens": 7},
                    "choices": [{"finish_reason": "stop", "message": {"content": "hi"}}]}

    async def _post(*a, **k):
        return _Resp()

    calls: list[dict] = []
    monkeypatch.setattr(ai_chat.ai_client, "post", _post)
    monkeypatch.setattr(ai_chat._langfuse, "record_llm_call", lambda **kw: calls.append(kw))
    asyncio.run(ai_chat._post_llm_json_with_retries("http://llm/v1/chat/completions", {}, {"model": "qwen3"},
                                                     purpose="answer-retry"))
    assert len(calls) == 1
    c = calls[0]
    assert c["purpose"] == "answer-retry" and c["status_code"] == 200 and c["finish_reason"] == "stop"
    assert c["usage"] == {"prompt_tokens": 5, "completion_tokens": 7} and c["tool_calls"] == []
