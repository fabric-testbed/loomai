"""OpenTelemetry for the LoomAI backend.

Telemetry sits *beside* the audit record, never in place of it: spans carry
operational attributes for operators and for the evaluation harness, and
never prompt text, completions, tool arguments, tool results, file paths or
addresses. Every attribute set here is on the allowlist in
``docs``/spec 10; the hub's collector drops anything else.

Enabling: set ``OTEL_EXPORTER_OTLP_ENDPOINT`` (OTLP/HTTP, e.g.
``http://otel-collector:4318``) and the SDK exports traces and metrics.
Set ``LOOMAI_OTEL_CONSOLE=1`` to print spans to stdout instead (development).
With neither set, ``init_telemetry`` leaves the no-op API providers in
place and every helper in this module costs a dictionary lookup.

Span names and attributes
-------------------------
``loomai.turn``   one chat turn (the SSE stream), parent of everything below
``gen_ai.chat``   one LLM request (GenAI semantic conventions)
``loomai.tool``   one assistant tool dispatch
"""
from __future__ import annotations

import contextlib
import contextvars
import hashlib
import ipaddress
import logging
import os
import secrets
import time
import uuid
from typing import Any, AsyncIterator, Iterator
from urllib.parse import urlparse

from opentelemetry import context as otel_context
from opentelemetry import metrics, trace
from opentelemetry.propagate import inject
from opentelemetry.trace import SpanKind, Status, StatusCode

logger = logging.getLogger(__name__)

INSTRUMENTATION_NAME = "loomai"
_tracer = trace.get_tracer(INSTRUMENTATION_NAME)
_meter = metrics.get_meter(INSTRUMENTATION_NAME)

# Route tiers (spec 05 B2): who operates the model endpoint.
TIER_LOCAL = "local"
TIER_INTERNAL = "internal"
TIER_ACADEMIC = "academic"
TIER_UNKNOWN = "unknown"
TIER_COMMERCIAL = "commercial"

_ENV_ENDPOINT = "OTEL_EXPORTER_OTLP_ENDPOINT"
_ENV_CONSOLE = "LOOMAI_OTEL_CONSOLE"
_ENV_SALT = "LOOMAI_TELEMETRY_SALT"

_initialized = False
_tracer_provider = None
_meter_provider = None
_salt: str | None = None

# Per-request route context, set by the chat handler once the provider is
# resolved and updated when a fallback changes the operator mid-turn.
_route_ctx: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar(
    "loomai_route", default=None
)

# ---------------------------------------------------------------------------
# Metrics (created lazily so a no-op MeterProvider costs nothing)
# ---------------------------------------------------------------------------
_instruments: dict[str, Any] = {}


def _instr(name: str):
    inst = _instruments.get(name)
    if inst is not None:
        return inst
    if name == "tool_calls":
        inst = _meter.create_counter("loomai_tool_calls", unit="1",
                                     description="Assistant tool dispatches by tool, actor and outcome")
    elif name == "tool_duration":
        inst = _meter.create_histogram("loomai_tool_duration", unit="s",
                                       description="Assistant tool dispatch duration")
    elif name == "llm_requests":
        inst = _meter.create_counter("loomai_llm_requests", unit="1",
                                     description="LLM requests by operator tier, model and status")
    elif name == "llm_duration":
        inst = _meter.create_histogram("loomai_llm_duration", unit="s",
                                       description="LLM request duration")
    elif name == "llm_tokens":
        inst = _meter.create_counter("loomai_llm_tokens", unit="1",
                                     description="LLM tokens by direction, tier and model")
    elif name == "turns":
        inst = _meter.create_counter("loomai_turns", unit="1", description="Chat turns")
    elif name == "turn_duration":
        inst = _meter.create_histogram("loomai_turn_duration", unit="s", description="Chat turn duration")
    elif name == "fablib_calls":
        inst = _meter.create_counter("loomai_fablib_calls", unit="1",
                                     description="FABRIC control-plane operations issued by LoomAI, by op, actor and outcome")
    elif name == "fallbacks":
        inst = _meter.create_counter("loomai_llm_fallbacks", unit="1",
                                     description="Provider fallbacks that changed the route tier")
    elif name == "reply_ratings":
        inst = _meter.create_counter("loomai_chat_reply_ratings", unit="1",
                                     description="Thumbs votes on assistant replies by rating (up/down/cleared), model and agent")
    elif name == "giveups":
        inst = _meter.create_counter("loomai_chat_giveups", unit="1",
                                     description="Stopped or failed assistant turns the user tagged, by tag, reason, model and intent")
    elif name == "onboarding":
        inst = _meter.create_counter("loomai_onboarding_milestones", unit="1",
                                     description="Onboarding funnel milestones reached (once per user), by milestone and cohort")
    elif name == "onboarding_seconds":
        inst = _meter.create_histogram("loomai_onboarding_seconds", unit="s",
                                       description="Seconds from first login to each onboarding milestone")
    else:  # pragma: no cover
        raise KeyError(name)
    _instruments[name] = inst
    return inst


# ---------------------------------------------------------------------------
# In-process sanitizer: the collector enforces the allowlist in the hub, but
# the FastAPI/ASGI instrumentors call record_exception on server spans and a
# console or direct exporter has no collector in front of it. Every span
# leaves the process through this wrapper.
# ---------------------------------------------------------------------------
# Exact keys, mirroring the regex in helm/loomai/files/otel-collector-config.yaml.
# A prefix rule would let any future "loomai.*" key through; this does not.
_SPAN_ATTR_ALLOWLIST = frozenset({
    # LoomAI
    "loomai.session_id", "loomai.user_id", "loomai.mode", "loomai.level", "loomai.plan_digest",
    "loomai.policy_bundle", "loomai.op_id", "loomai.actor.kind", "loomai.harness.name",
    "loomai.route.tier", "loomai.route.operator", "loomai.route.fallback",
    "loomai.tool.name", "loomai.effects", "loomai.x_target", "loomai.gate.decision", "loomai.gate.rule",
    "loomai.approval_id", "loomai.approval.kind", "loomai.approval.outcome", "loomai.resource.slice_id",
    "loomai.result.status", "loomai.result.bytes", "loomai.result.truncated", "loomai.result.raw_hash",
    "loomai.llm.streaming", "loomai.llm.retries", "loomai.llm.outcome", "loomai.turn.outcome",
    "loomai.fablib.op", "loomai.intent.name", "loomai.intent.confidence", "loomai.eval_run_id", "loomai.run_id",
    "loomai.llm.reasoning_tokens", "loomai.llm.cached_input_tokens",
    "loomai.onboarding.milestone", "loomai.onboarding.cohort",
    # GenAI semantic conventions
    "gen_ai.system", "gen_ai.operation.name", "gen_ai.request.model", "gen_ai.response.model",
    "gen_ai.usage.input_tokens", "gen_ai.usage.output_tokens",
    # HTTP / network (current and legacy semconv names used by the instrumentors)
    "http.request.method", "http.response.status_code", "http.route", "http.method", "http.status_code",
    "http.scheme", "http.flavor", "http.url", "http.target", "url.scheme", "url.path", "url.full",
    "server.address", "server.port", "net.host.name", "net.host.port", "net.peer.name", "net.peer.port",
    "network.protocol.version", "asgi.event.type", "error.type",
})
_RESOURCE_ATTR_PREFIXES = ("service.", "deployment.", "loomai.version", "telemetry.sdk.")
_EVENT_ATTR_KEEP = frozenset({"to_tier", "tier_raised", "exception.type", "asgi.event.type",
                              "http.status_code", "http.response.status_code"})
_URL_ATTRS = frozenset({"url.full", "http.url", "http.target"})


def _sanitize_attributes(attrs) -> dict:
    out = {}
    for k, v in (attrs or {}).items():
        if k not in _SPAN_ATTR_ALLOWLIST:
            continue
        if k in _URL_ATTRS and isinstance(v, str):
            v = v.split("?", 1)[0]
        out[k] = v
    return out


def _sanitize_resource(resource):
    from opentelemetry.sdk.resources import Resource
    attrs = {k: v for k, v in (resource.attributes or {}).items()
             if any(k == p or k.startswith(p) for p in _RESOURCE_ATTR_PREFIXES)}
    return Resource(attrs, schema_url=getattr(resource, "schema_url", "") or "")


def _sanitize_span(span):
    from opentelemetry.sdk.trace import Event, ReadableSpan
    attrs = _sanitize_attributes(span.attributes)
    events = []
    for ev in span.events or ():
        ev_attrs = {k: v for k, v in (ev.attributes or {}).items() if k in _EVENT_ATTR_KEEP}
        events.append(Event(name=ev.name, attributes=ev_attrs, timestamp=ev.timestamp))
    status = span.status
    if status is not None and status.description:
        # keep the status code; descriptions can embed exception text
        status = Status(status.status_code, None)
    return ReadableSpan(
        name=span.name,
        context=span.context,
        parent=span.parent,
        resource=_sanitize_resource(span.resource),
        attributes=attrs,
        events=events,
        links=span.links,
        kind=span.kind,
        status=status,
        start_time=span.start_time,
        end_time=span.end_time,
        instrumentation_scope=span.instrumentation_scope,
    )


class SanitizingSpanExporter:
    """SpanExporter wrapper that strips non-allowlisted attributes and exception content."""

    def __init__(self, inner):
        self._inner = inner

    def export(self, spans):
        return self._inner.export([_sanitize_span(s) for s in spans])

    def shutdown(self):
        return self._inner.shutdown()

    def force_flush(self, timeout_millis: int = 30000):
        try:
            return self._inner.force_flush(timeout_millis)
        except Exception:  # pragma: no cover
            return True


# ---------------------------------------------------------------------------
# Setup / teardown
# ---------------------------------------------------------------------------
def is_enabled() -> bool:
    return bool(os.environ.get(_ENV_ENDPOINT) or os.environ.get(_ENV_CONSOLE))


def is_hub_pod() -> bool:
    """True inside a container the LoomAI hub spawned (it injects LOOMAI_HUB_URL)."""
    return bool(os.environ.get("LOOMAI_HUB_URL")) or \
        "deployment.environment=hub" in os.environ.get("OTEL_RESOURCE_ATTRIBUTES", "")


def init_telemetry(app=None, *, span_exporter=None, metric_reader=None) -> bool:
    """Configure providers and instrumentors. Returns True when exporting.

    ``span_exporter`` / ``metric_reader`` exist for tests (in-memory exporters).
    Safe to call more than once; later calls only (re)instrument ``app``.
    """
    global _initialized, _tracer_provider, _meter_provider

    exporting = is_enabled() or span_exporter is not None or metric_reader is not None
    if not exporting and not _initialized:
        return False

    if not _initialized:
        from opentelemetry.sdk.metrics import MeterProvider
        from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor

        attrs: dict[str, Any] = {
            "service.name": os.environ.get("OTEL_SERVICE_NAME", "loomai-backend"),
        }
        try:
            from app.routes.config import CURRENT_VERSION
            attrs["service.version"] = CURRENT_VERSION
        except Exception:  # pragma: no cover
            pass
        # In the hosted hub (the chart sets deployment.environment=hub) add a per-pod
        # instance id so pods can be counted. Hashed: pod names embed the username.
        if is_hub_pod():
            host = os.environ.get("HOSTNAME") or ""
            if host:
                attrs["service.instance.id"] = hash_id(host)
        resource = Resource.create(attrs)  # merges OTEL_RESOURCE_ATTRIBUTES from the environment

        _tracer_provider = TracerProvider(resource=resource)
        if span_exporter is not None:
            _tracer_provider.add_span_processor(SimpleSpanProcessor(SanitizingSpanExporter(span_exporter)))
        elif os.environ.get(_ENV_CONSOLE):
            from opentelemetry.sdk.trace.export import ConsoleSpanExporter
            _tracer_provider.add_span_processor(SimpleSpanProcessor(SanitizingSpanExporter(ConsoleSpanExporter())))
        else:
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
            _tracer_provider.add_span_processor(BatchSpanProcessor(SanitizingSpanExporter(OTLPSpanExporter())))
        trace.set_tracer_provider(_tracer_provider)

        readers = []
        if metric_reader is not None:
            readers.append(metric_reader)
        elif os.environ.get(_ENV_ENDPOINT):
            from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
            readers.append(PeriodicExportingMetricReader(OTLPMetricExporter()))
        _meter_provider = MeterProvider(resource=resource, metric_readers=readers)
        metrics.set_meter_provider(_meter_provider)

        # Re-bind module-level tracer/meter to the real providers.
        global _tracer, _meter
        _tracer = trace.get_tracer(INSTRUMENTATION_NAME)
        _meter = metrics.get_meter(INSTRUMENTATION_NAME)
        _instruments.clear()

        try:
            from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
            from app import http_pool
            instr = HTTPXClientInstrumentor()
            # web_client is deliberately not instrumented: it talks to sites
            # the model chose and must carry nothing we did not intend.
            for client in (http_pool.fabric_client, http_pool.ai_client, http_pool.metrics_client):
                instr.instrument_client(client)
        except Exception:  # pragma: no cover
            logger.warning("httpx instrumentation failed", exc_info=True)

        _initialized = True
        logger.info("OpenTelemetry enabled (service=%s)", attrs["service.name"])

    if app is not None:
        try:
            from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
            FastAPIInstrumentor.instrument_app(
                app,
                excluded_urls="/api/health,/metrics,/api/config/status",
                tracer_provider=_tracer_provider,
                meter_provider=_meter_provider,
            )
        except Exception:  # pragma: no cover
            logger.warning("FastAPI instrumentation failed", exc_info=True)
    return True


def shutdown_telemetry() -> None:
    """Flush and stop exporters (call from the app lifespan shutdown)."""
    for provider in (_tracer_provider, _meter_provider):
        if provider is None:
            continue
        try:
            provider.shutdown()
        except Exception:  # pragma: no cover
            pass


# ---------------------------------------------------------------------------
# Identity hashing and route tiers
# ---------------------------------------------------------------------------
def _get_salt() -> str:
    global _salt
    if _salt is not None:
        return _salt
    env = os.environ.get(_ENV_SALT)
    if env:
        _salt = env
        return _salt
    # Persist a per-installation salt so a user's own traces correlate across
    # restarts while the raw identity never leaves the process.
    try:
        from app.settings_manager import get_settings_dir
        path = os.path.join(get_settings_dir(), "telemetry.salt")
    except Exception:
        path = os.path.join(os.path.expanduser("~"), ".loomai", "telemetry.salt")
    try:
        with open(path) as fh:
            _salt = fh.read().strip() or secrets.token_hex(16)
    except FileNotFoundError:
        _salt = secrets.token_hex(16)
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as fh:
                fh.write(_salt)
            os.chmod(path, 0o600)
        except Exception:
            pass
    except Exception:
        _salt = secrets.token_hex(16)
    return _salt


def hash_id(value: str | None) -> str | None:
    """Salted, truncated SHA-256 of an identifier. Never reversible by the collector."""
    if not value:
        return None
    return hashlib.sha256((_get_salt() + ":" + value).encode()).hexdigest()[:24]


def _host_is_local(host: str) -> bool:
    if not host:
        return False
    if host in ("localhost", "host.docker.internal") or host.endswith(".localhost"):
        return True
    try:
        ip = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return False  # a public hostname; resolving it here could block, so treat as not local
    return ip.is_loopback or ip.is_private or ip.is_link_local


def tier_for_route(model_key: str, server_url: str | None) -> tuple[str, str]:
    """Return (tier, operator) for a model key and the base URL it resolved to.

    ``model_key`` is the UI model id: ``nrp:model``, ``Provider:model`` or bare
    (FABRIC gateway). Tiers follow spec 05 B2; the tier comes from the resolved
    host, not the prefix, so a local Ollama entered as a custom provider is
    ``local`` rather than ``commercial``.
    """
    host = ""
    if server_url:
        try:
            host = urlparse(server_url).hostname or ""
        except Exception:
            host = ""
    if model_key.startswith("nrp:"):
        return TIER_ACADEMIC, "nrp"
    if ":" in model_key:
        provider = model_key.split(":", 1)[0]
        if _host_is_local(host):
            return TIER_LOCAL, provider
        if provider.lower() in ("ai-renci", "renci"):
            return TIER_UNKNOWN, provider
        return TIER_COMMERCIAL, provider
    return TIER_INTERNAL, "fabric"


def set_route(model_key: str, server_url: str | None) -> dict[str, Any]:
    """Record the resolved provider for the current turn (chat handler)."""
    tier, operator = tier_for_route(model_key, server_url)
    ctx = {"tier": tier, "operator": operator, "model_key": model_key, "fallback": False}
    _route_ctx.set(ctx)
    span = trace.get_current_span()
    if span.is_recording():
        span.set_attribute("loomai.route.tier", tier)
        span.set_attribute("loomai.route.operator", operator)
    return ctx


def mark_fallback(model_key: str, server_url: str | None) -> None:
    """The turn moved to another provider after a failure; re-tier it."""
    tier, operator = tier_for_route(model_key, server_url)
    prev = _route_ctx.get() or {}
    raised = prev.get("tier") in (TIER_LOCAL, TIER_INTERNAL) and tier not in (TIER_LOCAL, TIER_INTERNAL)
    _route_ctx.set({"tier": tier, "operator": operator, "model_key": model_key, "fallback": True})
    _instr("fallbacks").add(1, {"from_tier": prev.get("tier") or "none", "to_tier": tier, "tier_raised": raised})
    span = trace.get_current_span()
    if span.is_recording():
        span.set_attribute("loomai.route.fallback", True)
        span.set_attribute("loomai.route.tier", tier)
        span.set_attribute("loomai.route.operator", operator)
        span.add_event("provider_fallback", {"to_tier": tier, "tier_raised": raised})


def current_route() -> dict[str, Any]:
    return _route_ctx.get() or {"tier": "none", "operator": "none", "model_key": "", "fallback": False}


# ---------------------------------------------------------------------------
# Propagation
# ---------------------------------------------------------------------------
def inject_trace_headers(headers) -> None:
    """Add W3C ``traceparent``/``tracestate`` to an outgoing request's headers."""
    try:
        inject(headers)
    except Exception:  # pragma: no cover
        pass


# ---------------------------------------------------------------------------
# Spans
# ---------------------------------------------------------------------------
def _actor_kind() -> str:
    try:
        from app.request_actor import is_agent_request
        return "assistant" if is_agent_request() else "user"
    except Exception:  # pragma: no cover
        return "unknown"


@contextlib.contextmanager
def tool_span(name: str, op_id: str | None = None) -> Iterator[Any]:
    """Span around one assistant tool dispatch. Arguments and results are never recorded.

    The caller finishes it with ``record_tool_result(span, result_text)`` or lets an
    exception propagate (recorded as status ``failed``).
    """
    start = time.perf_counter()
    actor = _actor_kind()
    op_id = op_id or str(uuid.uuid4())
    attrs = {"loomai.tool.name": name, "loomai.actor.kind": actor, "loomai.op_id": op_id}
    from app.request_actor import fabric_op_id
    with _tracer.start_as_current_span("loomai.tool", kind=SpanKind.INTERNAL, attributes=attrs,
                                       record_exception=False, set_status_on_exception=False) as span, \
            fabric_op_id(op_id):
        status = "failed"
        try:
            yield span
            status = span.attributes.get("loomai.result.status", "ok") if span.is_recording() else "ok"
        except Exception as exc:
            # Only the exception type: messages and stack traces can carry
            # command text, paths or secrets, so they never enter telemetry.
            span.set_attribute("error.type", type(exc).__name__)
            span.set_status(Status(StatusCode.ERROR, type(exc).__name__))
            span.set_attribute("loomai.result.status", "failed")
            raise
        finally:
            dur = time.perf_counter() - start
            labels = {"tool": name, "actor": actor, "status": status}
            _instr("tool_calls").add(1, labels)
            _instr("tool_duration").record(dur, labels)


@contextlib.contextmanager
def fablib_span(op: str, slice_id: str | None = None) -> Iterator[Any]:
    """Span around one FABRIC control-plane operation (submit, delete, renew, modify).

    Records the operation, who originated it (user or assistant) and the slice
    uuid when known; never the topology, names or arguments. Backs the
    ``loomai_fablib_calls`` counter, the answer to "how many FABRIC calls does
    LoomAI make, and how many of them come from the agent".
    """
    start = time.perf_counter()
    actor = _actor_kind()
    attrs: dict[str, Any] = {"loomai.fablib.op": op, "loomai.actor.kind": actor}
    if slice_id:
        attrs["loomai.resource.slice_id"] = str(slice_id)
    with _tracer.start_as_current_span("loomai.fablib", kind=SpanKind.CLIENT, attributes=attrs,
                                       record_exception=False, set_status_on_exception=False) as span:
        status = "ok"
        try:
            yield span
        except Exception as exc:
            status = "failed"
            span.set_attribute("error.type", type(exc).__name__)
            span.set_status(Status(StatusCode.ERROR, type(exc).__name__))
            raise
        finally:
            labels = {"op": op, "actor": actor, "status": status}
            _instr("fablib_calls").add(1, labels)
            _instr("tool_duration").record(time.perf_counter() - start, {"tool": f"fablib.{op}", "actor": actor, "status": status})


def set_slice_id(span, slice_obj) -> None:
    """Attach the slice uuid to a span once FABlib knows it (after submit)."""
    if span is None or not span.is_recording():
        return
    try:
        sid = slice_obj.get_slice_id() if hasattr(slice_obj, "get_slice_id") else None
        if sid:
            span.set_attribute("loomai.resource.slice_id", str(sid))
    except Exception:
        pass


def record_gate_decision(span, *, decision: str, rule: str, effects=(),
                         level: str = "", policy_bundle: str = "") -> None:
    """Attach the gate's decision to a tool span: classes and rule ids, no content.

    The mode is not written: ``loomai.mode`` on the turn span already means
    something else, and the level says what the gate applied.
    """
    if span is None or not span.is_recording():
        return
    span.set_attribute("loomai.gate.decision", decision)
    span.set_attribute("loomai.gate.rule", rule)
    if effects:
        span.set_attribute("loomai.effects", list(effects))
    if level:
        span.set_attribute("loomai.level", level)
    if policy_bundle:
        span.set_attribute("loomai.policy_bundle", policy_bundle)


def trace_id_of(span) -> str | None:
    """The span's trace id as 32 hex digits, or None when tracing is off."""
    try:
        ctx = span.get_span_context()
        return format(ctx.trace_id, "032x") if ctx and ctx.trace_id else None
    except Exception:
        return None


def record_tool_result(span, result_text: str | None) -> None:
    """Attach size, hash and a coarse status to a tool span; never the text."""
    if span is None or not span.is_recording():
        return
    text = result_text or ""
    status = "ok"
    head = text.lstrip()[:200].lower()
    if head.startswith('{"error"') or head.startswith('{"status": "error"') or head.startswith('{"success": false'):
        status = "failed"
    span.set_attribute("loomai.result.status", status)
    span.set_attribute("loomai.result.bytes", len(text.encode("utf-8", "ignore")))
    span.set_attribute("loomai.result.raw_hash", hashlib.sha256(text.encode("utf-8", "ignore")).hexdigest())


@contextlib.contextmanager
def llm_span(*, model: str | None, endpoint: str | None, streaming: bool = False,
             purpose: str = "chat") -> Iterator[Any]:
    """Span around one LLM request following the GenAI semantic conventions.

    Finish it with ``record_llm_response(span, status_code, usage, retries)``.
    """
    start = time.perf_counter()
    route = current_route()
    host = ""
    try:
        host = urlparse(endpoint or "").hostname or ""
    except Exception:
        pass
    attrs: dict[str, Any] = {
        "gen_ai.operation.name": purpose,
        "gen_ai.system": route["operator"],
        "gen_ai.request.model": model or "",
        "loomai.route.tier": route["tier"],
        "loomai.route.fallback": bool(route["fallback"]),
        "loomai.llm.streaming": streaming,
        "server.address": host,
    }
    with _tracer.start_as_current_span("gen_ai.chat", kind=SpanKind.CLIENT, attributes=attrs,
                                       record_exception=False, set_status_on_exception=False) as span:
        outcome = "error"
        try:
            yield span
            outcome = span.attributes.get("loomai.llm.outcome", "ok") if span.is_recording() else "ok"
        except Exception as exc:
            span.set_attribute("error.type", type(exc).__name__)
            span.set_status(Status(StatusCode.ERROR, type(exc).__name__))
            raise
        finally:
            dur = time.perf_counter() - start
            labels = {"tier": route["tier"], "operator": route["operator"], "model": model or "", "status": outcome}
            _instr("llm_requests").add(1, labels)
            _instr("llm_duration").record(dur, labels)


def record_llm_response(span, status_code: int | None, usage: dict | None = None,
                        retries: int = 0, response_model: str | None = None) -> None:
    """Attach status, retries and token usage to an LLM span."""
    if span is None or not span.is_recording():
        return
    route = current_route()
    if status_code is not None:
        span.set_attribute("http.response.status_code", int(status_code))
        outcome = "ok" if 200 <= int(status_code) < 300 else "error"
        span.set_attribute("loomai.llm.outcome", outcome)
        if outcome == "error":
            span.set_status(Status(StatusCode.ERROR, f"HTTP {status_code}"))
    span.set_attribute("loomai.llm.retries", int(retries))
    if response_model:
        span.set_attribute("gen_ai.response.model", response_model)
    if isinstance(usage, dict):
        model = span.attributes.get("gen_ai.request.model", "")
        for key, direction in (("prompt_tokens", "input"), ("completion_tokens", "output")):
            val = usage.get(key)
            if isinstance(val, (int, float)):
                span.set_attribute(f"gen_ai.usage.{direction}_tokens", int(val))
                _instr("llm_tokens").add(int(val), {"direction": direction, "tier": route["tier"],
                                                    "operator": route["operator"], "model": model})
        # Subsets of the above, reported only by providers that know them.
        # Counted under their own direction so sums over input/output stay right.
        for direction, val in (("reasoning", reasoning_tokens(usage)), ("cached_input", cached_input_tokens(usage))):
            if val is not None:
                span.set_attribute(f"loomai.llm.{direction}_tokens", val)
                _instr("llm_tokens").add(val, {"direction": direction, "tier": route["tier"],
                                               "operator": route["operator"], "model": model})


def _detail_tokens(usage: dict | None, detail_keys: tuple[str, ...], field: str) -> int | None:
    if not isinstance(usage, dict):
        return None
    for dk in detail_keys:
        details = usage.get(dk)
        if isinstance(details, dict):
            val = details.get(field)
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                return int(val)
    return None


def reasoning_tokens(usage: dict | None) -> int | None:
    """``completion_tokens_details.reasoning_tokens`` (Chat Completions) or
    ``output_tokens_details.reasoning_tokens`` (Responses API), when present."""
    return _detail_tokens(usage, ("completion_tokens_details", "output_tokens_details"), "reasoning_tokens")


def cached_input_tokens(usage: dict | None) -> int | None:
    """``prompt_tokens_details.cached_tokens`` / ``input_tokens_details.cached_tokens``, when present."""
    return _detail_tokens(usage, ("prompt_tokens_details", "input_tokens_details"), "cached_tokens")


# ---------------------------------------------------------------------------
# Feedback and onboarding signals (counts only; never text)
# ---------------------------------------------------------------------------
def record_reply_rating(value: int, *, model: str, agent: str) -> None:
    """One vote on an assistant reply: 1 up, -1 down, 0 cleared.

    ``model``/``agent`` must already be label-safe (app.chat_feedback.model_label
    / agent_label). The comment never reaches telemetry.
    """
    rating = "up" if value > 0 else ("down" if value < 0 else "cleared")
    _instr("reply_ratings").add(1, {"rating": rating, "model": model, "agent": agent})


def record_giveup(*, tag: str, reason: str, model: str, intent: str) -> None:
    """The user tagged a stopped or failed turn (wrong_direction/too_slow/error/other)."""
    _instr("giveups").add(1, {"tag": tag, "reason": reason, "model": model, "intent": intent})


def record_onboarding_milestone(milestone: str, *, cohort: str, user: str | None,
                                seconds_since_first_login: float | None = None) -> None:
    """A funnel milestone reached for the first time.

    The counter and histogram carry only milestone and cohort (``new`` or
    ``preexisting``); a short ``loomai.onboarding`` span carries the *hashed*
    user id so per-user funnels can be joined with turn spans. Never the raw id.
    """
    labels = {"milestone": milestone, "cohort": cohort}
    _instr("onboarding").add(1, labels)
    if seconds_since_first_login is not None and seconds_since_first_login >= 0:
        _instr("onboarding_seconds").record(float(seconds_since_first_login), labels)
    attrs: dict[str, Any] = {"loomai.onboarding.milestone": milestone, "loomai.onboarding.cohort": cohort}
    uid = hash_id(user)
    if uid:
        attrs["loomai.user_id"] = uid
    span = _tracer.start_span("loomai.onboarding", kind=SpanKind.INTERNAL, attributes=attrs)
    span.end()


async def traced_turn(inner: AsyncIterator[Any], *, conversation_id: str | None,
                      model_key: str, server_url: str | None, user_id: str | None = None,
                      mode: str | None = None) -> AsyncIterator[Any]:
    """Wrap the chat SSE generator in a ``loomai.turn`` span that lives for the whole stream.

    The route context is set before the first chunk so every LLM and tool span
    inside the turn inherits the operator tier.
    """
    start = time.perf_counter()
    tier, operator = tier_for_route(model_key, server_url)
    attrs: dict[str, Any] = {
        "loomai.session_id": hash_id(conversation_id) or "",
        "loomai.route.tier": tier,
        "loomai.route.operator": operator,
        "gen_ai.request.model": model_key.split(":", 1)[-1],
    }
    uid = hash_id(user_id)
    if uid:
        attrs["loomai.user_id"] = uid
    if mode:
        attrs["loomai.mode"] = mode
    span = _tracer.start_span("loomai.turn", kind=SpanKind.SERVER, attributes=attrs)
    token = otel_context.attach(trace.set_span_in_context(span))
    _route_ctx.set({"tier": tier, "operator": operator, "model_key": model_key, "fallback": False})
    outcome = "ok"
    try:
        async for chunk in inner:
            yield chunk
    except BaseException as exc:  # includes CancelledError when the client disconnects
        outcome = "cancelled" if isinstance(exc, BaseException) and not isinstance(exc, Exception) else "error"
        if isinstance(exc, Exception):
            span.set_attribute("error.type", type(exc).__name__)
            span.set_status(Status(StatusCode.ERROR, type(exc).__name__))
        raise
    finally:
        dur = time.perf_counter() - start
        span.set_attribute("loomai.turn.outcome", outcome)
        span.end()
        otel_context.detach(token)
        route = current_route()
        labels = {"tier": route["tier"], "outcome": outcome}
        _instr("turns").add(1, labels)
        _instr("turn_duration").record(dur, labels)
