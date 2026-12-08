"""Consented conversation capture for improving the LoomAI assistant (Langfuse).

This is deliberately a *separate path* from app.telemetry: OpenTelemetry never
carries content, while this module records what users asked and what the
assistant answered, so the team can see where skills and RAG fall short.

What is sent, per chat turn, to a self-hosted Langfuse:
  * always (when Langfuse is configured): metadata only - model, route tier,
    agent, intent, tool names with ok/failed status and duration, RAG source
    paths with scores, turn duration, outcome, and one step per model call
    (purpose, status, duration, tokens, finish reason, names of the tools it
    asked for) including automatic answer retries and their reason category.
    No text.
  * only if the user opted in (ai.improvement.capture_conversations): the
    user's message and the final answer, both redacted (credentials, IP
    addresses, e-mail addresses removed); per tool call, the argument names
    and the values of non-identifying settings (SAFE_ARG_KEYS: site, cores,
    image, lease hours, ...).
  * never: tool results, other tool argument values (slice/node names, paths,
    commands, scripts, file content), retrieved snippet text, SSH output,
    tokens or keys.
  * thumbs up/down (changeable, clearable) from the chat panel become Langfuse
    scores on the turn; the optional comment only with the opt-in.
  * give-up tags (wrong direction / too slow / error / other on a stopped or
    failed turn): tag, reason, intent and model. Metadata only.

Two modes:
  * relay (hosted hub): LANGFUSE_OTLP_ENDPOINT points at the in-cluster
    collector's dedicated Langfuse receiver, which adds the credentials. User
    pods never hold Langfuse keys: a Langfuse secret key can read every trace
    in the project, and every hub user has a shell in their own container.
    Thumbs feedback becomes a "user-feedback" observation in the turn's trace.
  * direct (local install): LANGFUSE_HOST + LANGFUSE_PUBLIC_KEY +
    LANGFUSE_SECRET_KEY, or ai.langfuse.{host,public_key,secret_key}. Spans go
    straight to Langfuse and feedback becomes a real Langfuse score.
Relay wins when both are set. With neither, every function here is a no-op.

Transport: Langfuse v4 ingests traces only over OpenTelemetry
(POST {host}/api/public/otel/v1/traces, header x-langfuse-ingestion-version: 4)
and takes scores at POST /api/public/scores. Spans go through a *private*
TracerProvider that is never registered globally, so nothing here can reach the
content-free telemetry pipeline (app.telemetry) or vice versa. Export is batched
in the background; a slow or absent Langfuse never delays a chat turn. The
Langfuse SDK is not used for the same isolation reason.
"""
from __future__ import annotations

import asyncio
import base64
import contextvars
import json
import logging
import os
import re
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

logger = logging.getLogger(__name__)

MAX_TEXT = 8000          # characters kept per captured message/answer

# Tool arguments whose *values* are kept (opt-in only): infrastructure and
# sizing choices that say what the assistant did without identifying the user's
# slices, files or commands. Everything else keeps only its argument name.
SAFE_ARG_KEYS = frozenset({
    "site", "site_name", "cores", "ram", "disk", "image", "model", "type", "net_type", "network_type",
    "node_type", "node_count", "num_nodes", "lease_hours", "hours", "days", "duration", "duration_hours",
    "timeout", "wait", "wait_for_stableok", "wait_seconds", "poll_interval", "background", "run_post_boot",
    "configure_l2", "configure_fabnet", "verify", "ping_count", "topic", "param", "variant", "protocol",
    "port", "action", "max_results", "preview_bytes", "offset", "visibility", "include_notebooks",
    "include_node_tools", "include_data_folder", "include_notebook",
})
_LLM_PURPOSES = frozenset({"chat", "model-fallback", "nrp-fallback", "answer-retry", "summarize"})
_SEND_TIMEOUT = 10.0
_warned = False

# ---------------------------------------------------------------------------
# Redaction
# ---------------------------------------------------------------------------
_REDACTIONS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S), "[redacted:private-key]"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"), "[redacted:jwt]"),
    (re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{12,}"), "Bearer [redacted:token]"),
    (re.compile(r"\b(?:sk|pk|rk)-[A-Za-z0-9_-]{16,}\b"), "[redacted:api-key]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[redacted:aws-key]"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"), "[redacted:github-token]"),
    (re.compile(r"(?i)\b(password|passwd|secret|token|api[_-]?key)\s*[:=]\s*\S+"), r"\1=[redacted]"),
    (re.compile(r"\bssh-(?:rsa|ed25519|dss)\s+[A-Za-z0-9+/=]{40,}"), "[redacted:ssh-public-key]"),
    (re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"), "[redacted:email]"),
    (re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}(?:/\d{1,2})?\b"), "[redacted:ipv4]"),
    (re.compile(r"\b(?:[0-9a-fA-F]{1,4}:){2,7}[0-9a-fA-F]{0,4}(?:/\d{1,3})?\b"), "[redacted:ipv6]"),
]


def redact(text: str | None) -> str:
    """Remove credentials, keys, e-mail and IP addresses; cap the length."""
    if not text:
        return ""
    out = str(text)
    for pattern, repl in _REDACTIONS:
        out = pattern.sub(repl, out)
    if len(out) > MAX_TEXT:
        out = out[:MAX_TEXT] + f"\n[truncated {len(out) - MAX_TEXT} chars]"
    return out


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
@dataclass
class LangfuseConfig:
    host: str = ""
    public_key: str = ""
    secret_key: str = ""
    otlp_endpoint: str = ""      # relay mode: collector receiver, no credentials

    @property
    def relay(self) -> bool:
        return bool(self.otlp_endpoint)


def _settings() -> dict:
    try:
        from app.settings_manager import load_settings
        return load_settings() or {}
    except Exception:
        return {}


def get_config() -> LangfuseConfig | None:
    relay = (os.environ.get("LANGFUSE_OTLP_ENDPOINT") or "").strip()
    if relay:
        return LangfuseConfig(otlp_endpoint=relay)
    s = (_settings().get("ai") or {}).get("langfuse") or {}
    host = (os.environ.get("LANGFUSE_HOST") or s.get("host") or "").rstrip("/")
    pk = os.environ.get("LANGFUSE_PUBLIC_KEY") or s.get("public_key") or ""
    sk = os.environ.get("LANGFUSE_SECRET_KEY") or s.get("secret_key") or ""
    if not (host and pk and sk):
        return None
    return LangfuseConfig(host=host, public_key=pk, secret_key=sk)


def is_configured() -> bool:
    return get_config() is not None


def capture_conversations_enabled() -> bool:
    """The user's opt-in. Off unless they turned it on in Settings."""
    imp = (_settings().get("ai") or {}).get("improvement") or {}
    return bool(imp.get("capture_conversations", False))


# ---------------------------------------------------------------------------
# Per-turn recorder
# ---------------------------------------------------------------------------
def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


@dataclass
class TurnRecorder:
    """Collects one chat turn; ``finish()`` ships it to Langfuse."""

    conversation_id: str
    model: str
    tier: str = ""
    agent: str = ""
    user_message: str = ""
    with_content: bool = False
    trace_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    started_at: str = field(default_factory=_now)
    _t0: float = field(default_factory=time.monotonic)
    intent: str = ""
    rag_hits: list[dict[str, Any]] = field(default_factory=list)
    tools: list[dict[str, Any]] = field(default_factory=list)
    llm_calls: list[dict[str, Any]] = field(default_factory=list)
    retries: list[dict[str, Any]] = field(default_factory=list)
    _open_tools: dict[str, tuple[str, float, int, dict[str, Any] | None]] = field(default_factory=dict)

    # -- collection ---------------------------------------------------------
    def set_intent(self, name: str | None) -> None:
        self.intent = name or ""

    def set_rag_hits(self, hits: Any) -> None:
        """Keep only source identifiers and scores, never snippet text."""
        out = []
        for h in hits or []:
            chunk = getattr(h, "chunk", None)
            if chunk is not None:  # app.rag.RetrievalHit
                src = f"{getattr(chunk, 'source_type', '')}:{getattr(chunk, 'source_path', '')}"
                section = str(getattr(chunk, "section", "") or "")[:120]
                score = getattr(h, "score", None)
            elif isinstance(h, dict):
                src, section, score = h.get("source") or h.get("path") or "", str(h.get("section") or "")[:120], h.get("score")
            else:
                continue
            out.append({"source": str(src)[:200], "section": section,
                        "score": round(float(score), 4) if isinstance(score, (int, float)) else None})
        self.rag_hits = out[:10]

    def tool_started(self, call_id: str, name: str, arguments: Any = None) -> None:
        args = _safe_args(arguments) if self.with_content else None
        self._open_tools[call_id or name] = (name, time.monotonic(), time.time_ns(), args)

    def tool_finished(self, call_id: str, name: str, result_text: str | None) -> None:
        key = call_id or name
        nm, t0, start_ns, args = self._open_tools.pop(key, (name, time.monotonic(), time.time_ns(), None))
        head = (result_text or "").lstrip()[:200].lower()
        failed = head.startswith('{"error"') or head.startswith('{"status": "error"') or head.startswith('{"success": false')
        entry: dict[str, Any] = {"name": nm, "status": "failed" if failed else "ok",
                                 "duration_ms": int((time.monotonic() - t0) * 1000), "start_ns": start_ns,
                                 "end_ns": time.time_ns(), "result_bytes": len((result_text or "").encode("utf-8", "ignore"))}
        if args is not None:
            entry["args"] = args
        self.tools.append(entry)

    def llm_call(self, *, model: str | None, purpose: str, start_ns: int, end_ns: int, status_code: int | None,
                 retries: int = 0, usage: dict | None = None, finish_reason: str | None = None,
                 tool_calls: list[str] | None = None) -> None:
        """One request to the model. Metadata only: never prompt or completion text."""
        usage = usage if isinstance(usage, dict) else {}
        def _tok(*keys: str) -> int | None:
            for k in keys:
                v = usage.get(k)
                if isinstance(v, (int, float)):
                    return int(v)
            return None
        self.llm_calls.append({
            "model": str(model or self.model)[:120], "purpose": purpose if purpose in _LLM_PURPOSES else "chat",
            "start_ns": start_ns, "end_ns": end_ns, "status_code": status_code, "retries": int(retries or 0),
            "input_tokens": _tok("prompt_tokens", "input_tokens"), "output_tokens": _tok("completion_tokens", "output_tokens"),
            "reasoning_tokens": _reasoning_tokens(usage), "cached_input_tokens": _cached_input_tokens(usage),
            "finish_reason": str(finish_reason)[:40] if finish_reason else None,
            "tool_calls": [str(n)[:80] for n in (tool_calls or [])][:20],
        })

    def note_retry(self, kind: str, reasons: list[str] | None = None) -> None:
        """An automatic re-ask of the model. Keeps only the reason category (text before ':')."""
        cats = sorted({str(r).split(":", 1)[0].strip()[:80] for r in (reasons or []) if str(r).strip()})
        self.retries.append({"kind": str(kind)[:40], "reasons": cats[:10]})

    # -- shipping -------------------------------------------------------------
    def build_spans(self, final_text: str | None, outcome: str, tokens: int | None) -> list[dict[str, Any]]:
        """The turn as planned spans (root first). Pure: no I/O, easy to test."""
        try:
            from app.telemetry import current_route, hash_id
            route = current_route()
            session = hash_id(self.conversation_id) or ""
        except Exception:
            route, session = {"tier": "", "operator": ""}, ""
        end_ns = time.time_ns()
        start_ns = end_ns - int((time.monotonic() - self._t0) * 1e9)
        failures = sum(1 for t in self.tools if t["status"] == "failed")
        top = max(((h.get("score") or 0) for h in self.rag_hits), default=None) if self.rag_hits else None
        tags = ["loomai", f"outcome:{outcome}"] + ([f"intent:{self.intent}"] if self.intent else []) \
            + (["rag:none"] if not self.rag_hits else (["rag:weak"] if (top or 0) < 0.45 else [])) \
            + (["tools:failed"] if failures else []) \
            + sorted({f"retry:{r['kind']}" for r in self.retries})
        in_tok = sum(c["input_tokens"] or 0 for c in self.llm_calls)
        out_tok = sum(c["output_tokens"] or 0 for c in self.llm_calls)
        meta = {"model": self.model, "tier": self.tier, "route_tier": route.get("tier"), "operator": route.get("operator"),
                "agent": self.agent, "intent": self.intent, "outcome": outcome,
                "duration_ms": int((end_ns - start_ns) / 1e6), "tool_count": len(self.tools), "tool_failures": failures,
                "rag_top_score": top, "rag_hits": json.dumps(self.rag_hits), "content_captured": self.with_content,
                "llm_calls": len(self.llm_calls) or None, "input_tokens": in_tok or None, "output_tokens": out_tok or None,
                "retries": json.dumps(self.retries) if self.retries else None}
        root: dict[str, Any] = {"name": "chat-turn", "start_ns": start_ns, "end_ns": end_ns, "error": outcome == "error",
                                "attributes": {"langfuse.trace.name": "chat-turn", "langfuse.session.id": session,
                                               "langfuse.trace.tags": tags,
                                               **{f"langfuse.trace.metadata.{k}": v for k, v in meta.items() if v not in (None, "")}}}
        if self.with_content:
            # Langfuse v4 (events model) stores only observation-level input/output
            # and derives the trace's from the root observation; the trace-level
            # keys are kept for older servers.
            question, answer = redact(self.user_message), redact(final_text)
            root["attributes"].update({"langfuse.observation.input": question, "langfuse.observation.output": answer,
                                       "langfuse.trace.input": question, "langfuse.trace.output": answer})
        spans = [root]
        if self.llm_calls:
            for i, c in enumerate(self.llm_calls, 1):
                failed = c["status_code"] is not None and not 200 <= int(c["status_code"]) < 300
                attrs: dict[str, Any] = {
                    "langfuse.observation.type": "generation", "gen_ai.request.model": c["model"],
                    "langfuse.observation.level": "ERROR" if failed else ("WARNING" if c["purpose"] != "chat" else "DEFAULT"),
                    "langfuse.observation.metadata.purpose": c["purpose"], "langfuse.observation.metadata.call": i,
                    "langfuse.observation.metadata.tier": self.tier,
                    "langfuse.observation.metadata.provider_retries": c["retries"],
                    "langfuse.observation.metadata.duration_ms": int((c["end_ns"] - c["start_ns"]) / 1e6),
                }
                for k, v in (("http_status", c["status_code"]), ("finish_reason", c["finish_reason"]),
                             ("reasoning_tokens", c.get("reasoning_tokens")),
                             ("cached_input_tokens", c.get("cached_input_tokens")),
                             ("tool_calls", json.dumps(c["tool_calls"]) if c["tool_calls"] else None)):
                    if v is not None:
                        attrs[f"langfuse.observation.metadata.{k}"] = v
                if c["input_tokens"] is not None:
                    attrs["gen_ai.usage.input_tokens"] = c["input_tokens"]
                if c["output_tokens"] is not None:
                    attrs["gen_ai.usage.output_tokens"] = c["output_tokens"]
                spans.append({"name": f"llm:{c['purpose']}", "start_ns": c["start_ns"], "end_ns": c["end_ns"],
                              "error": failed, "attributes": attrs})
        else:   # no per-call data (e.g. a turn answered without the agent loop): one step for the turn
            gen = {"name": "llm", "start_ns": start_ns, "end_ns": end_ns, "error": outcome == "error",
                   "attributes": {"langfuse.observation.type": "generation", "gen_ai.request.model": self.model,
                                  "langfuse.observation.metadata.tier": self.tier}}
            if tokens:
                gen["attributes"]["gen_ai.usage.input_tokens"] = int(tokens)
            spans.append(gen)
        for t in self.tools:
            spans.append({"name": f"tool:{t['name']}", "start_ns": t["start_ns"], "end_ns": t["end_ns"],
                          "error": t["status"] == "failed",
                          "attributes": {"langfuse.observation.type": "tool",
                                         "langfuse.observation.level": "ERROR" if t["status"] == "failed" else "DEFAULT",
                                         "langfuse.observation.metadata.status": t["status"],
                                         "langfuse.observation.metadata.duration_ms": t["duration_ms"],
                                         "langfuse.observation.metadata.result_bytes": t["result_bytes"],
                                         **({"langfuse.observation.input": json.dumps(t["args"])} if t.get("args") else {})}})
        return spans

    def finish(self, final_text: str | None, outcome: str = "ok", tokens: int | None = None) -> None:
        """Hand the turn to the background exporter. Never raises, never blocks the stream."""
        if get_config() is None:
            return
        try:
            _emit(self.trace_id, self.build_spans(final_text, outcome, tokens))
        except Exception:
            logger.debug("langfuse: emitting turn failed", exc_info=True)


def _reasoning_tokens(usage: dict) -> int | None:
    try:
        from app.telemetry import reasoning_tokens
        return reasoning_tokens(usage)
    except Exception:
        return None


def _cached_input_tokens(usage: dict) -> int | None:
    try:
        from app.telemetry import cached_input_tokens
        return cached_input_tokens(usage)
    except Exception:
        return None


def _safe_args(arguments: Any) -> dict[str, Any] | None:
    """Argument names, plus values only for SAFE_ARG_KEYS (scalars or short scalar lists, redacted)."""
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except ValueError:
            return None
    if not isinstance(arguments, dict):
        return None
    def _val(v: Any) -> Any:
        if isinstance(v, bool) or isinstance(v, (int, float)):
            return v
        if isinstance(v, str):
            return redact(v)[:64]
        return None
    out: dict[str, Any] = {}
    for k in sorted(str(k) for k in arguments)[:40]:
        v = arguments.get(k)
        if k in SAFE_ARG_KEYS:
            if isinstance(v, list):
                vals = [x for x in (_val(i) for i in v[:10]) if x is not None]
                out[k] = vals
            else:
                sv = _val(v)
                out[k] = sv if sv is not None else "[omitted]"
        else:
            out[k] = "[omitted]"
    return out


_current: contextvars.ContextVar[TurnRecorder | None] = contextvars.ContextVar("lf_current_turn", default=None)


def record_llm_call(**kw: Any) -> None:
    """Attach one model request to the turn being captured, if any. Never raises."""
    rec = _current.get()
    if rec is None:
        return
    try:
        rec.llm_call(**kw)
    except Exception:
        logger.debug("langfuse: llm call record failed", exc_info=True)


def note_retry(kind: str, reasons: list[str] | None = None) -> None:
    rec = _current.get()
    if rec is not None:
        try:
            rec.note_retry(kind, reasons)
        except Exception:
            logger.debug("langfuse: retry note failed", exc_info=True)


def start_turn(*, conversation_id: str, model: str, tier: str, agent: str, user_message: str) -> TurnRecorder | None:
    """A recorder when Langfuse is configured, else None. Content only with the user's opt-in."""
    if not is_configured():
        return None
    return TurnRecorder(conversation_id=conversation_id or "", model=model or "", tier=tier or "", agent=agent or "",
                        user_message=user_message or "", with_content=capture_conversations_enabled())


async def record_feedback(trace_id: str, value: int, comment: str | None = None) -> bool:
    """Thumbs up (1) / down (-1) / cleared (0) on a turn. Comment only with opt-in, redacted.

    A vote can be changed or cleared, so every call describes the user's
    *current* opinion. Direct mode: a Langfuse score with a deterministic id
    (``user-feedback-<trace id>``), so a changed vote overwrites the previous
    score and a cleared one deletes it. Relay mode: a "user-feedback"
    observation in the same trace (pods hold no credentials for the score API);
    the latest observation is the current vote, thumbs-down is level WARNING so
    it is one click to filter in the Langfuse UI.
    """
    cfg = get_config()
    if cfg is None or not re.fullmatch(r"[0-9a-f]{32}", trace_id or ""):
        return False
    v = 1 if value > 0 else (-1 if value < 0 else 0)
    label = "up" if v > 0 else ("down" if v < 0 else "cleared")
    note = redact(comment)[:1000] if (comment and v != 0 and capture_conversations_enabled()) else ""
    if cfg.relay:
        now = time.time_ns()
        attrs: dict[str, Any] = {"langfuse.observation.type": "event",
                                 "langfuse.observation.level": "WARNING" if v < 0 else "DEFAULT",
                                 "langfuse.observation.metadata.value": v,
                                 "langfuse.observation.metadata.feedback": label}
        if note:
            attrs["langfuse.observation.metadata.comment"] = note
        try:
            _emit(trace_id, [{"name": "user-feedback", "start_ns": now, "end_ns": now, "error": False, "attributes": attrs}])
            return True
        except Exception:
            logger.debug("langfuse: feedback span failed", exc_info=True)
            return False
    score_id = f"user-feedback-{trace_id}"
    if v == 0:
        return await _delete_score(cfg, score_id)
    body: dict[str, Any] = {"id": score_id, "traceId": trace_id, "name": "user-feedback", "value": v,
                            "dataType": "NUMERIC", "source": "API"}
    if note:
        body["comment"] = note
    return await _post_score(cfg, body)


GIVEUP_TAGS = frozenset({"wrong_direction", "too_slow", "error", "other"})


async def record_giveup(trace_id: str, tag: str, *, reason: str, intent: str = "", model: str = "") -> bool:
    """The user stopped a turn (or it failed) and said why. Metadata only, always:
    tag, reason (stop/error), detected intent slug and model id. No text exists
    to send. Direct mode: a categorical "user-giveup" score; relay mode: a
    "user-giveup" event (level WARNING) in the turn's trace."""
    cfg = get_config()
    if cfg is None or not re.fullmatch(r"[0-9a-f]{32}", trace_id or "") or tag not in GIVEUP_TAGS:
        return False
    rsn = reason if reason in ("stop", "error") else "stop"
    meta = {"reason": rsn, "intent": intent if re.fullmatch(r"[a-z0-9_]{1,64}", intent or "") else "unknown",
            "model": str(model or "")[:120]}
    if cfg.relay:
        now = time.time_ns()
        attrs: dict[str, Any] = {"langfuse.observation.type": "event", "langfuse.observation.level": "WARNING",
                                 "langfuse.observation.metadata.tag": tag,
                                 **{f"langfuse.observation.metadata.{k}": v for k, v in meta.items()}}
        try:
            _emit(trace_id, [{"name": "user-giveup", "start_ns": now, "end_ns": now, "error": False, "attributes": attrs}])
            return True
        except Exception:
            logger.debug("langfuse: give-up span failed", exc_info=True)
            return False
    body: dict[str, Any] = {"traceId": trace_id, "name": "user-giveup", "value": tag, "dataType": "CATEGORICAL",
                            "source": "API", "metadata": meta}
    return await _post_score(cfg, body)


EPISODE_OUTCOMES = frozenset({"fixed", "partly", "no_help", "fixed_myself", "did_not_try"})


async def record_episode_outcome(trace_id: str, outcome: str, *, category: str = "unknown", source: str = "slice",
                                 ai_turns: int = 0, comment: str | None = None) -> bool:
    """"Did the assistant's help work?" for a failure episode, on its latest turn.

    Mirrors record_feedback exactly: metadata always (outcome, failure category
    slug, source, turn count), the comment only with the conversation-capture
    opt-in and redacted. Never the slice name or id. Direct mode: a categorical
    "ai-help-outcome" score. Relay mode: an "ai-help-outcome" event in the same
    trace; "no_help" is level WARNING so it filters like thumbs-down.
    """
    cfg = get_config()
    if cfg is None or not re.fullmatch(r"[0-9a-f]{32}", trace_id or "") or outcome not in EPISODE_OUTCOMES:
        return False
    note = redact(comment)[:1000] if (comment and capture_conversations_enabled()) else ""
    cat = category if re.fullmatch(r"[a-z0-9_]{1,64}", category or "") else "unknown"
    src = source if re.fullmatch(r"[a-z_]{1,32}", source or "") else "generic"
    turns = max(0, int(ai_turns or 0))
    if cfg.relay:
        now = time.time_ns()
        attrs: dict[str, Any] = {"langfuse.observation.type": "event",
                                 "langfuse.observation.level": "WARNING" if outcome == "no_help" else "DEFAULT",
                                 "langfuse.observation.metadata.outcome": outcome,
                                 "langfuse.observation.metadata.failure_category": cat,
                                 "langfuse.observation.metadata.failure_source": src,
                                 "langfuse.observation.metadata.ai_turns": turns}
        if note:
            attrs["langfuse.observation.metadata.comment"] = note
        try:
            _emit(trace_id, [{"name": "ai-help-outcome", "start_ns": now, "end_ns": now, "error": False, "attributes": attrs}])
            return True
        except Exception:
            logger.debug("langfuse: episode outcome span failed", exc_info=True)
            return False
    body: dict[str, Any] = {"traceId": trace_id, "name": "ai-help-outcome", "value": outcome, "dataType": "CATEGORICAL",
                            "source": "API", "metadata": {"failure_category": cat, "failure_source": src, "ai_turns": turns}}
    if note:
        body["comment"] = note
    return await _post_score(cfg, body)


# ---------------------------------------------------------------------------
# Transport
# ---------------------------------------------------------------------------
_http = None


def _client():
    """A plain client: no X-LoomAI-* tracking headers (they carry the bastion
    username) and not OpenTelemetry-instrumented."""
    global _http
    if _http is None:
        import httpx
        _http = httpx.AsyncClient(timeout=_SEND_TIMEOUT, limits=httpx.Limits(max_connections=4))
    return _http


async def _post_score(cfg: LangfuseConfig, body: dict[str, Any]) -> bool:
    global _warned
    try:
        resp = await _client().post(f"{cfg.host}/api/public/scores", json=body,
                                    auth=(cfg.public_key, cfg.secret_key), timeout=_SEND_TIMEOUT)
        ok = 200 <= resp.status_code < 300
        if not ok and not _warned:
            logger.warning("langfuse score returned HTTP %s", resp.status_code)
            _warned = True
        return ok
    except Exception as exc:
        if not _warned:
            logger.warning("langfuse score failed: %s", type(exc).__name__)
            _warned = True
        return False


async def _delete_score(cfg: LangfuseConfig, score_id: str) -> bool:
    """Remove a score (a cleared vote). 404 counts as done: there was nothing to clear."""
    try:
        resp = await _client().delete(f"{cfg.host}/api/public/scores/{score_id}",
                                      auth=(cfg.public_key, cfg.secret_key), timeout=_SEND_TIMEOUT)
        return 200 <= resp.status_code < 300 or resp.status_code == 404
    except Exception as exc:
        logger.debug("langfuse score delete failed: %s", type(exc).__name__)
        return False


# --- private OpenTelemetry pipeline (never registered globally) -------------
_next_trace_id: contextvars.ContextVar[int | None] = contextvars.ContextVar("lf_next_trace_id", default=None)
_provider = None
_provider_key: tuple | None = None
_test_exporter = None      # tests inject an in-memory exporter here


def _make_id_generator():
    from opentelemetry.sdk.trace.id_generator import RandomIdGenerator

    class _PinnedTraceIds(RandomIdGenerator):
        """Use the trace id the chat panel was already given, so feedback scores attach to it."""
        def generate_trace_id(self) -> int:
            pinned = _next_trace_id.get()
            return pinned if pinned else super().generate_trace_id()

    return _PinnedTraceIds()


def _get_provider(cfg: LangfuseConfig):
    global _provider, _provider_key
    key = (cfg.host, cfg.public_key, cfg.secret_key, cfg.otlp_endpoint, id(_test_exporter))
    if _provider is not None and _provider_key == key:
        return _provider
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor
    if _provider is not None:
        try:
            _provider.shutdown()
        except Exception:
            pass
    prov = TracerProvider(resource=Resource.create({"service.name": "loomai-assistant"}), id_generator=_make_id_generator())
    if _test_exporter is not None:
        prov.add_span_processor(SimpleSpanProcessor(_test_exporter))
    else:
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        if cfg.relay:   # the collector adds Authorization and the ingestion-version header
            exporter = OTLPSpanExporter(endpoint=cfg.otlp_endpoint, timeout=_SEND_TIMEOUT)
        else:
            auth = base64.b64encode(f"{cfg.public_key}:{cfg.secret_key}".encode()).decode()
            exporter = OTLPSpanExporter(endpoint=f"{cfg.host}/api/public/otel/v1/traces", timeout=_SEND_TIMEOUT,
                                        headers={"Authorization": f"Basic {auth}", "x-langfuse-ingestion-version": "4"})
        prov.add_span_processor(BatchSpanProcessor(exporter, schedule_delay_millis=2000))
    _provider, _provider_key = prov, key
    return prov


def _emit(trace_id: str, spans: list[dict[str, Any]]) -> None:
    """Create the planned spans on the private provider with their recorded timestamps."""
    from opentelemetry import trace as ot
    from opentelemetry.trace import Status, StatusCode
    cfg = get_config()
    if cfg is None or not spans:
        return
    tracer = _get_provider(cfg).get_tracer("loomai.langfuse")
    token = _next_trace_id.set(int(trace_id, 16))
    try:
        root_spec = spans[0]
        # context=Context() gives a fresh root, ignoring any active app.telemetry span
        from opentelemetry.context import Context
        root = tracer.start_span(root_spec["name"], context=Context(), start_time=root_spec["start_ns"],
                                 attributes=root_spec["attributes"])
    finally:
        _next_trace_id.reset(token)
    parent_ctx = ot.set_span_in_context(root, Context())
    for spec in spans[1:]:
        child = tracer.start_span(spec["name"], context=parent_ctx, start_time=spec["start_ns"], attributes=spec["attributes"])
        if spec.get("error"):
            child.set_status(Status(StatusCode.ERROR))
        child.end(end_time=spec["end_ns"])
    if root_spec.get("error"):
        root.set_status(Status(StatusCode.ERROR))
    root.end(end_time=root_spec["end_ns"])


def shutdown() -> None:
    """Flush pending Langfuse spans (app shutdown)."""
    if _provider is not None:
        try:
            _provider.shutdown()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Stream observer
# ---------------------------------------------------------------------------
async def capture_stream(inner, rec: TurnRecorder):
    """Pass the chat SSE stream through unchanged while recording the turn.

    Reads the events the stream already emits (content deltas, tool_call,
    tool_result, usage, error). Just before "[DONE]" it adds one event,
    ``{"capture": {"trace_id": ..., "content": bool}}``, so the chat panel can
    attach thumbs feedback to this turn. The turn is shipped when the stream
    ends, also on error or client disconnect.
    """
    import json as _json

    parts: list[str] = []
    tokens: int | None = None
    outcome = "ok"
    announced = False
    pending: dict[str, int] = {}
    token = _current.set(rec)
    try:
        async for chunk in inner:
            if isinstance(chunk, str) and chunk.startswith("data: "):
                data = chunk[6:].strip()
                if data == "[DONE]":
                    if not announced:
                        announced = True
                        yield f"data: {_json.dumps({'capture': {'trace_id': rec.trace_id, 'content': rec.with_content}})}\n\n"
                else:
                    try:
                        ev = _json.loads(data)
                    except ValueError:
                        ev = None
                    if isinstance(ev, dict):
                        if isinstance(ev.get("content"), str):
                            parts.append(ev["content"])
                        tc = ev.get("tool_call")
                        if isinstance(tc, dict) and tc.get("name"):
                            n = str(tc["name"]); pending[n] = pending.get(n, 0) + 1
                            rec.tool_started(f"{n}#{pending[n]}", n, tc.get("arguments"))
                        tr = ev.get("tool_result")
                        if isinstance(tr, dict) and tr.get("name"):
                            n = str(tr["name"]); i = pending.get(n, 0)
                            rec.tool_finished(f"{n}#{i}" if i else n, n, tr.get("result"))
                            if i:
                                pending[n] = i - 1
                        us = ev.get("usage")
                        if isinstance(us, dict) and isinstance(us.get("tokens"), (int, float)):
                            tokens = int(us["tokens"])
                        if ev.get("error"):
                            outcome = "error"
            yield chunk
    except BaseException as exc:
        outcome = "error" if isinstance(exc, Exception) else "cancelled"
        raise
    finally:
        try:
            _current.reset(token)
        except ValueError:   # closed from another context (e.g. client disconnect)
            _current.set(None)
        rec.finish("".join(parts), outcome=outcome, tokens=tokens)
