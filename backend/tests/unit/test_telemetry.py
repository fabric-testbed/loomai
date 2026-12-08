"""Unit tests for app.telemetry: spans carry only allowlisted attributes, never content."""
from __future__ import annotations

import asyncio
import json
import os

import pytest
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from app import telemetry


@pytest.fixture(scope="module")
def exporter():
    """Enable the SDK once for this module with in-memory exporters."""
    span_exporter = InMemorySpanExporter()
    reader = InMemoryMetricReader()
    assert telemetry.init_telemetry(None, span_exporter=span_exporter, metric_reader=reader) is True
    span_exporter.reader = reader  # metric tests read through the same fixture
    yield span_exporter
    span_exporter.clear()


@pytest.fixture(autouse=True)
def _clear(exporter):
    exporter.clear()
    yield
    exporter.clear()


def _spans(exporter, name=None):
    spans = exporter.get_finished_spans()
    return [s for s in spans if name is None or s.name == name]


# ---------------------------------------------------------------------------
# tiers and identity
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "model_key, url, tier, operator",
    [
        ("qwen3-coder-30b", "https://ai.fabric-testbed.net", telemetry.TIER_INTERNAL, "fabric"),
        ("nrp:llama3", "https://ellm.nrp-nautilus.io", telemetry.TIER_ACADEMIC, "nrp"),
        ("ai-renci:gpt-5.5", "https://ai-renci.fabric-testbed.net/v1", telemetry.TIER_UNKNOWN, "ai-renci"),
        ("ollama:qwen", "http://localhost:11434/v1", telemetry.TIER_LOCAL, "ollama"),
        ("ollama:qwen", "http://192.168.1.20:11434", telemetry.TIER_LOCAL, "ollama"),
        ("ollama:qwen", "http://[::1]:11434", telemetry.TIER_LOCAL, "ollama"),
        ("openai:gpt-4o", "https://api.openai.com/v1", telemetry.TIER_COMMERCIAL, "openai"),
    ],
)
def test_tier_for_route(model_key, url, tier, operator):
    assert telemetry.tier_for_route(model_key, url) == (tier, operator)


def test_hash_id_is_salted_and_stable(monkeypatch):
    monkeypatch.setenv("LOOMAI_TELEMETRY_SALT", "unit-test-salt")
    telemetry._salt = None
    a = telemetry.hash_id("kthare10")
    b = telemetry.hash_id("kthare10")
    assert a == b and a != "kthare10" and len(a) == 24
    assert telemetry.hash_id("") is None and telemetry.hash_id(None) is None
    telemetry._salt = None


# ---------------------------------------------------------------------------
# tool spans
# ---------------------------------------------------------------------------
def test_tool_span_records_metadata_not_content(exporter):
    secret_arg = "ssh -i /home/fabric/.ssh/slice_key ubuntu@10.20.4.7"
    result = json.dumps({"stdout": "TOKEN=abc123 very secret output"})
    with telemetry.tool_span("ssh_execute") as span:
        telemetry.record_tool_result(span, result)
    (span,) = _spans(exporter, "loomai.tool")
    attrs = dict(span.attributes)
    assert attrs["loomai.tool.name"] == "ssh_execute"
    assert attrs["loomai.actor.kind"] in ("user", "assistant")
    assert len(attrs["loomai.op_id"]) == 36
    assert attrs["loomai.result.status"] == "ok"
    assert attrs["loomai.result.bytes"] == len(result)
    assert len(attrs["loomai.result.raw_hash"]) == 64
    blob = json.dumps(attrs)
    assert secret_arg not in blob and "abc123" not in blob and "10.20.4.7" not in blob


def test_tool_span_marks_error_results_and_exceptions(exporter):
    with telemetry.tool_span("delete_slice") as span:
        telemetry.record_tool_result(span, json.dumps({"error": "not found"}))
    (span,) = _spans(exporter, "loomai.tool")
    assert span.attributes["loomai.result.status"] == "failed"
    exporter.clear()
    with pytest.raises(RuntimeError):
        with telemetry.tool_span("submit_slice"):
            raise RuntimeError("boom")
    (span,) = _spans(exporter, "loomai.tool")
    assert span.attributes["loomai.result.status"] == "failed"
    assert span.status.status_code.name == "ERROR"
    assert "boom" not in json.dumps(dict(span.attributes))


def test_tool_span_reports_agent_actor(exporter):
    from app.request_actor import agent_actor
    with agent_actor():
        with telemetry.tool_span("list_slices"):
            pass
    (span,) = _spans(exporter, "loomai.tool")
    assert span.attributes["loomai.actor.kind"] == "assistant"


# ---------------------------------------------------------------------------
# LLM spans and route context
# ---------------------------------------------------------------------------
def test_llm_span_uses_route_context_and_usage(exporter):
    telemetry.set_route("nrp:llama3", "https://ellm.nrp-nautilus.io")
    with telemetry.llm_span(model="llama3", endpoint="https://ellm.nrp-nautilus.io/v1/chat/completions") as span:
        telemetry.record_llm_response(span, 200, {"prompt_tokens": 120, "completion_tokens": 30}, retries=1,
                                      response_model="llama3-70b")
    (span,) = _spans(exporter, "gen_ai.chat")
    a = dict(span.attributes)
    assert a["gen_ai.system"] == "nrp"
    assert a["loomai.route.tier"] == telemetry.TIER_ACADEMIC
    assert a["gen_ai.request.model"] == "llama3"
    assert a["gen_ai.response.model"] == "llama3-70b"
    assert a["gen_ai.usage.input_tokens"] == 120 and a["gen_ai.usage.output_tokens"] == 30
    assert a["loomai.llm.retries"] == 1
    assert a["server.address"] == "ellm.nrp-nautilus.io"
    assert a["loomai.llm.outcome"] == "ok"
    assert "messages" not in json.dumps(a)


def test_llm_span_error_status(exporter):
    telemetry.set_route("qwen3", "https://ai.fabric-testbed.net")
    with telemetry.llm_span(model="qwen3", endpoint="https://ai.fabric-testbed.net/v1/chat/completions") as span:
        telemetry.record_llm_response(span, 503)
    (span,) = _spans(exporter, "gen_ai.chat")
    assert span.attributes["loomai.llm.outcome"] == "error"
    assert span.status.status_code.name == "ERROR"


def test_mark_fallback_raises_tier(exporter):
    telemetry.set_route("qwen3", "https://ai.fabric-testbed.net")
    assert telemetry.current_route()["tier"] == telemetry.TIER_INTERNAL
    telemetry.mark_fallback("nrp:qwen3", "https://ellm.nrp-nautilus.io")
    route = telemetry.current_route()
    assert route["tier"] == telemetry.TIER_ACADEMIC and route["fallback"] is True
    with telemetry.llm_span(model="qwen3", endpoint="https://ellm.nrp-nautilus.io/v1/chat/completions"):
        pass
    (span,) = _spans(exporter, "gen_ai.chat")
    assert span.attributes["loomai.route.fallback"] is True


# ---------------------------------------------------------------------------
# propagation and the turn span
# ---------------------------------------------------------------------------
def test_inject_trace_headers_adds_traceparent(exporter):
    headers: dict[str, str] = {}
    with telemetry.tool_span("list_slices"):
        telemetry.inject_trace_headers(headers)
    assert "traceparent" in headers
    assert headers["traceparent"].startswith("00-")


def test_traced_turn_wraps_stream_and_hashes_ids(exporter, monkeypatch):
    monkeypatch.setenv("LOOMAI_TELEMETRY_SALT", "unit-test-salt")
    telemetry._salt = None

    async def inner():
        with telemetry.tool_span("list_slices"):
            yield "data: one\n\n"
        yield "data: [DONE]\n\n"

    async def consume():
        out = []
        async for chunk in telemetry.traced_turn(inner(), conversation_id="conv-42", model_key="nrp:llama3",
                                                 server_url="https://ellm.nrp-nautilus.io", user_id="kthare10"):
            out.append(chunk)
        return out

    chunks = asyncio.run(consume())
    assert chunks == ["data: one\n\n", "data: [DONE]\n\n"]
    turn = _spans(exporter, "loomai.turn")[0]
    tool = _spans(exporter, "loomai.tool")[0]
    a = dict(turn.attributes)
    assert a["loomai.route.tier"] == telemetry.TIER_ACADEMIC
    assert a["loomai.session_id"] == telemetry.hash_id("conv-42")
    assert a["loomai.user_id"] == telemetry.hash_id("kthare10")
    assert "conv-42" not in json.dumps(a) and "kthare10" not in json.dumps(a)
    assert a["loomai.turn.outcome"] == "ok"
    # the tool span is a child of the turn
    assert tool.parent is not None and tool.parent.span_id == turn.context.span_id
    telemetry._salt = None


def test_traced_turn_records_cancellation(exporter):
    async def inner():
        yield "data: one\n\n"
        raise asyncio.CancelledError()

    async def consume():
        async for _ in telemetry.traced_turn(inner(), conversation_id="c", model_key="qwen3", server_url=None):
            pass

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(consume())
    turn = _spans(exporter, "loomai.turn")[0]
    assert turn.attributes["loomai.turn.outcome"] == "cancelled"


def test_init_is_noop_without_endpoint(monkeypatch):
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT", raising=False)
    monkeypatch.delenv("LOOMAI_OTEL_CONSOLE", raising=False)
    assert telemetry.is_enabled() is False
    # already initialised by the module fixture: a call without exporters must not re-init or raise,
    # and reports that telemetry is active
    assert telemetry.init_telemetry(None) is True
    assert telemetry._tracer_provider is not None


# ---------------------------------------------------------------------------
# exception content never leaves the process
# ---------------------------------------------------------------------------
def _blob(span):
    parts = [json.dumps(dict(span.attributes), default=str)]
    for ev in span.events:
        parts.append(ev.name)
        parts.append(json.dumps(dict(ev.attributes or {}), default=str))
    parts.append(str(span.status.description))
    return " ".join(parts)


def test_tool_span_exception_message_is_not_exported(exporter):
    secret = "ssh -i /home/fabric/.ssh/slice_key ubuntu@10.20.4.7 failed: token=abc123"
    with pytest.raises(RuntimeError):
        with telemetry.tool_span("ssh_execute"):
            raise RuntimeError(secret)
    (span,) = _spans(exporter, "loomai.tool")
    blob = _blob(span)
    assert "abc123" not in blob and "10.20.4.7" not in blob and "slice_key" not in blob
    assert span.attributes["error.type"] == "RuntimeError"
    assert span.status.description is None


def test_llm_span_exception_message_is_not_exported(exporter):
    with pytest.raises(ValueError):
        with telemetry.llm_span(model="m", endpoint="https://ai.fabric-testbed.net/v1"):
            raise ValueError("Bearer eyJsecret-token")
    (span,) = _spans(exporter, "gen_ai.chat")
    assert "eyJsecret" not in _blob(span)


def test_instrumented_fastapi_exception_is_sanitized(exporter):
    """The ASGI instrumentor records exceptions on server spans; the sanitizer strips them."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    app = FastAPI()

    @app.get("/boom")
    def boom(q: str = ""):
        raise RuntimeError("secret-path /home/fabric/.ssh/id_rsa " + q)

    telemetry.init_telemetry(app)  # instrument this app with the module providers
    with TestClient(app, raise_server_exceptions=False) as c:
        r = c.get("/boom?token=abc123")
        assert r.status_code == 500
    spans = exporter.get_finished_spans()
    assert spans, "server span expected"
    joined = " ".join(_blob(s) for s in spans)
    assert "secret-path" not in joined and "id_rsa" not in joined and "abc123" not in joined
    # exception type and status code survive
    assert "RuntimeError" in joined
    srv = [s for s in spans if s.attributes.get("http.route") == "/boom" or s.attributes.get("http.target")]
    assert srv and all("?" not in str(s.attributes.get("url.full", "")) for s in srv)


def test_sanitizer_is_an_exact_key_allowlist(exporter):
    with telemetry.tool_span("list_slices") as span:
        span.set_attribute("loomai.result.status", "ok")
        # a future key under an allowed prefix must still be dropped until it is allowlisted
        span.set_attribute("loomai.debug.arguments", "{'command': 'cat /etc/passwd'}")
        span.set_attribute("gen_ai.prompt", "system: you are ...")
        span.set_attribute("http.user_agent", "Mozilla/5.0 secret-build")
        span.set_attribute("url.full", "https://ai.fabric-testbed.net/v1/chat?api_key=abc123")
    (span,) = _spans(exporter, "loomai.tool")
    keys = set(span.attributes)
    assert "loomai.debug.arguments" not in keys and "gen_ai.prompt" not in keys and "http.user_agent" not in keys
    assert span.attributes["url.full"] == "https://ai.fabric-testbed.net/v1/chat"
    assert "passwd" not in _blob(span) and "abc123" not in _blob(span)
    assert keys <= telemetry._SPAN_ATTR_ALLOWLIST


def test_sanitizer_filters_resource_attributes(exporter):
    with telemetry.tool_span("list_slices"):
        pass
    (span,) = _spans(exporter, "loomai.tool")
    for k in span.resource.attributes:
        assert k.startswith(telemetry._RESOURCE_ATTR_PREFIXES), k
    assert "service.name" in span.resource.attributes


def test_code_and_collector_allowlists_agree():
    """Every loomai./gen_ai./error./server./network. key the code may export is accepted by the collector regex."""
    import pathlib
    import re

    import yaml

    cfg = yaml.safe_load(pathlib.Path(__file__).resolve().parents[3].joinpath(
        "helm/loomai/files/otel-collector-config.yaml").read_text())
    stmts = [st for ctx in cfg["processors"]["transform/allowlist"]["trace_statements"]
             if ctx["context"] == "span" for st in ctx["statements"] if "keep_matching_keys" in st]
    assert len(stmts) == 1
    raw = re.search(r'keep_matching_keys\(attributes, "(.*)"\)$', stmts[0]).group(1)
    pattern = re.compile(raw.replace("\\\\", "\\"))  # OTTL string escaping -> Python regex
    for key in telemetry._SPAN_ATTR_ALLOWLIST:
        if key.startswith(("loomai.", "gen_ai.", "error.", "server.", "network.")):
            assert pattern.match(key), f"{key} missing from collector allowlist"


# ---------------------------------------------------------------------------
# FABlib operation spans and the hub instance id
# ---------------------------------------------------------------------------
def test_fablib_span_records_op_actor_and_slice_id(exporter):
    class _Slice:
        def get_slice_id(self):
            return "9f2c0a1e-1111-2222-3333-444455556666"

    from app.request_actor import agent_actor
    with agent_actor():
        with telemetry.fablib_span("submit") as span:
            telemetry.set_slice_id(span, _Slice())
    (span,) = _spans(exporter, "loomai.fablib")
    a = dict(span.attributes)
    assert a["loomai.fablib.op"] == "submit"
    assert a["loomai.actor.kind"] == "assistant"
    assert a["loomai.resource.slice_id"].startswith("9f2c0a1e")
    assert set(a) <= telemetry._SPAN_ATTR_ALLOWLIST


def test_fablib_span_failure_has_no_message(exporter):
    with pytest.raises(RuntimeError):
        with telemetry.fablib_span("delete", "abc"):
            raise RuntimeError("Slice 'my-secret-experiment' not found at 10.20.4.7")
    (span,) = _spans(exporter, "loomai.fablib")
    assert span.attributes["error.type"] == "RuntimeError"
    assert "secret" not in _blob(span) and "10.20.4.7" not in _blob(span)


def test_fablib_span_propagates_through_the_fablib_pool(exporter):
    """run_in_fablib_pool copies contextvars, so actor and parent span survive the thread hop."""
    from app.fablib_executor import run_in_fablib_pool
    from app.request_actor import agent_actor

    def _do():
        with telemetry.fablib_span("renew", "sid"):
            return "ok"

    async def go():
        with agent_actor():
            with telemetry.tool_span("renew_slice"):
                return await run_in_fablib_pool(_do)

    assert asyncio.run(go()) == "ok"
    (fab,) = _spans(exporter, "loomai.fablib")
    (tool,) = _spans(exporter, "loomai.tool")
    assert fab.attributes["loomai.actor.kind"] == "assistant"
    assert fab.parent is not None and fab.parent.span_id == tool.context.span_id


def test_instance_id_only_in_hub_and_hashed(monkeypatch):
    monkeypatch.setenv("LOOMAI_TELEMETRY_SALT", "unit-test-salt")
    telemetry._salt = None
    monkeypatch.delenv("LOOMAI_HUB_URL", raising=False)
    monkeypatch.setenv("OTEL_RESOURCE_ATTRIBUTES", "deployment.environment=dev")
    assert telemetry.is_hub_pod() is False
    monkeypatch.setenv("LOOMAI_HUB_URL", "http://loomai-hub:8081")
    assert telemetry.is_hub_pod() is True
    monkeypatch.setenv("HOSTNAME", "jupyter-kthare10")
    iid = telemetry.hash_id(os.environ["HOSTNAME"])
    assert iid != "jupyter-kthare10" and "kthare10" not in iid and len(iid) == 24
    telemetry._salt = None


# ---------------------------------------------------------------------------
# reasoning / cached-input tokens and feedback instruments
# ---------------------------------------------------------------------------
def test_usage_details_are_extracted():
    chat = {"prompt_tokens": 100, "completion_tokens": 40,
            "completion_tokens_details": {"reasoning_tokens": 25},
            "prompt_tokens_details": {"cached_tokens": 64}}
    responses = {"input_tokens": 10, "output_tokens_details": {"reasoning_tokens": 3},
                 "input_tokens_details": {"cached_tokens": 0}}
    assert telemetry.reasoning_tokens(chat) == 25 and telemetry.cached_input_tokens(chat) == 64
    assert telemetry.reasoning_tokens(responses) == 3 and telemetry.cached_input_tokens(responses) == 0
    assert telemetry.reasoning_tokens({"prompt_tokens": 1}) is None
    assert telemetry.cached_input_tokens(None) is None


def test_llm_span_records_reasoning_and_cached_tokens(exporter):
    usage = {"prompt_tokens": 100, "completion_tokens": 40,
             "completion_tokens_details": {"reasoning_tokens": 25},
             "prompt_tokens_details": {"cached_tokens": 64}}
    with telemetry.llm_span(model="m", endpoint="https://ai.fabric-testbed.net/v1") as span:
        telemetry.record_llm_response(span, 200, usage)
    (span,) = _spans(exporter, "gen_ai.chat")
    a = dict(span.attributes)
    assert a["loomai.llm.reasoning_tokens"] == 25 and a["loomai.llm.cached_input_tokens"] == 64
    assert set(a) <= telemetry._SPAN_ATTR_ALLOWLIST


def test_feedback_instruments_export_counts_without_text(exporter):
    telemetry.record_reply_rating(-1, model="m", agent="default")
    telemetry.record_reply_rating(0, model="m", agent="default")
    telemetry.record_giveup(tag="too_slow", reason="stop", model="m", intent="list_slices")
    data = exporter.reader.get_metrics_data()
    points = {}
    for rm in data.resource_metrics:
        for sm in rm.scope_metrics:
            for metric in sm.metrics:
                for dp in metric.data.data_points:
                    points.setdefault(metric.name, []).append(dict(dp.attributes))
    assert {"rating": "down", "model": "m", "agent": "default"} in points["loomai_chat_reply_ratings"]
    assert {"rating": "cleared", "model": "m", "agent": "default"} in points["loomai_chat_reply_ratings"]
    assert {"tag": "too_slow", "reason": "stop", "model": "m", "intent": "list_slices"} in points["loomai_chat_giveups"]


def test_collector_keeps_new_metric_labels():
    """Every label the new feedback/onboarding instruments use survives the collector's datapoint allowlist."""
    import pathlib
    import re

    import yaml

    cfg = yaml.safe_load(pathlib.Path(__file__).resolve().parents[3].joinpath(
        "helm/loomai/files/otel-collector-config.yaml").read_text())
    stmts = [st for ctx in cfg["processors"]["transform/allowlist"]["metric_statements"]
             if ctx["context"] == "datapoint" for st in ctx["statements"] if "keep_matching_keys" in st]
    raw = re.search(r'keep_matching_keys\(attributes, "(.*)"\)$', stmts[0]).group(1)
    pattern = re.compile(raw.replace("\\\\", "\\"))
    for label in ("rating", "model", "agent", "tag", "reason", "intent", "milestone", "cohort", "direction"):
        assert pattern.match(label), label
    assert not pattern.match("comment") and not pattern.match("user_id")
