# Observability (OpenTelemetry)

LoomAI's backend emits OpenTelemetry traces and metrics. Telemetry is for
operators and for the evaluation harness; it is **not** the audit record and
never carries content: no prompts, completions, tool arguments, tool results,
file paths or addresses. The hub's collector enforces an attribute allowlist,
so a code change cannot leak content into telemetry by accident.

## Enabling

The SDK is a no-op unless one of these is set in the backend's environment:

| Variable | Effect |
|---|---|
| `OTEL_EXPORTER_OTLP_ENDPOINT` | export traces and metrics over OTLP/HTTP, e.g. `http://otel-collector:4318` |
| `LOOMAI_OTEL_CONSOLE=1` | print spans to stdout (development) |
| `OTEL_SERVICE_NAME` | defaults to `loomai-backend` |
| `OTEL_RESOURCE_ATTRIBUTES` | e.g. `deployment.environment=hub` |
| `OTEL_TRACES_SAMPLER` / `OTEL_TRACES_SAMPLER_ARG` | standard SDK sampling knobs |
| `LOOMAI_TELEMETRY_SALT` | salt for hashed user/session ids; otherwise a per-installation salt is written to `{FABRIC_STORAGE_DIR}/.loomai/telemetry.salt` |

### Local development

```bash
docker compose -f docker-compose.dev.yml -f docker-compose.otel.yml up --build
```

Adds a collector (with the allowlist) and Jaeger. Traces: http://localhost:16686.
Derived and SDK metrics in Prometheus format: http://localhost:8889/metrics.

### Hub (Helm)

```yaml
observability:
  enabled: true
  collector:
    tracesBackend: http://tempo:4318   # any OTLP/HTTP receiver
```

The chart then deploys `<release>-otel-collector` (Deployment, Service,
ConfigMap from `helm/loomai/files/otel-collector-config.yaml`), injects the
`OTEL_*` variables into every singleuser backend via `SINGLEUSER_EXTRA_ENV`,
and adds an egress rule from singleuser pods to the collector in the
singleuser NetworkPolicy. Point `tracesBackend` at Tempo or Jaeger; scrape the
collector Service on port 8889 for metrics (it is annotated for Prometheus).

### Pushing to a remote Prometheus / Tempo

To send everything to a backend outside the cluster (for example a Tempo plus a
Prometheus with `--web.enable-otlp-receiver` behind a token-checking nginx):

```yaml
observability:
  enabled: true
  remote:
    endpoint: https://<host>/otlp      # collector appends /v1/traces and /v1/metrics
    existingSecret: loomai-otel-remote  # Secret with key "token"; or set remote.token inline
```

The collector then loads `files/otel-collector-remote.yaml` on top of the base
config: traces and metrics go to `otlphttp/remote` with
`Authorization: Bearer <token>`, and a `prometheus/hub` receiver scrapes the
hub's `/hub/metrics` every 60 s so the remote Prometheus also gets the
user-count gauges. The allowlist processors still apply to everything.

## What is emitted

| Span | Meaning | Key attributes |
|---|---|---|
| `loomai.turn` | one chat turn (the SSE stream) | `loomai.session_id` (hashed), `loomai.user_id` (hashed), `loomai.route.tier`, `loomai.route.operator`, `gen_ai.request.model`, `loomai.turn.outcome` |
| `gen_ai.chat` | one LLM request | `gen_ai.system`, `gen_ai.request.model`, `gen_ai.response.model`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`, `loomai.llm.reasoning_tokens` and `loomai.llm.cached_input_tokens` (only when the provider's usage block reports them), `loomai.route.tier`, `loomai.route.fallback`, `loomai.llm.retries`, `loomai.llm.outcome`, `server.address` |
| `loomai.tool` | one assistant tool dispatch | `loomai.tool.name`, `loomai.actor.kind` (user / assistant), `loomai.op_id`, `loomai.result.status`, `loomai.result.bytes`, `loomai.result.raw_hash` |
| `loomai.fablib` | one FABRIC control-plane operation (submit, delete, renew) | `loomai.fablib.op`, `loomai.actor.kind`, `loomai.resource.slice_id` (uuid only) |
| `loomai.onboarding` | an onboarding milestone reached for the first time (zero-length) | `loomai.onboarding.milestone`, `loomai.onboarding.cohort` (`new` / `preexisting`), `loomai.user_id` (hashed bastion username) |
| FastAPI server spans, httpx client spans | standard HTTP attributes; the `web_client` used for model-chosen URLs is deliberately not instrumented |

Route tiers (who operates the model endpoint): `local`, `internal` (FABRIC
gateway), `academic` (NRP), `unknown` (ai-renci), `commercial`. The tier is
derived from the resolved host, so a local Ollama entered as a custom
provider is `local`. A provider fallback mid-turn re-tiers the turn and
increments `loomai_llm_fallbacks` with `tier_raised`.

Metrics: `loomai_tool_calls`, `loomai_tool_duration`, `loomai_fablib_calls`, `loomai_llm_requests`,
`loomai_llm_duration`, `loomai_llm_tokens`, `loomai_llm_fallbacks`,
`loomai_turns`, `loomai_turn_duration`, plus span-derived request metrics from
the collector's `spanmetrics` connector.

`loomai_llm_tokens` has `direction` = `input`, `output`, and, when the
provider reports them, `reasoning` (`completion_tokens_details.reasoning_tokens`
or `output_tokens_details.reasoning_tokens`) and `cached_input`
(`prompt_tokens_details.cached_tokens` or `input_tokens_details.cached_tokens`).
The last two are subsets of output and input, so do not add them to the totals.

### Feedback and onboarding signals

All counts; no text, no names, no raw identity. Collected regardless of the
conversation-capture opt-in, because none of them carries content.

| Metric | Type | Labels | Recorded when |
|---|---|---|---|
| `loomai_chat_reply_ratings` | counter | `rating` (`up` / `down` / `cleared`), `model`, `agent` | the user rates an assistant reply, changes the rating, or clears it (a comment-only update is not counted again). The comment never reaches telemetry. |
| `loomai_chat_giveups` | counter | `tag` (`wrong_direction` / `too_slow` / `error` / `other`), `reason` (`stop` / `error`), `model`, `intent` | the user tags a reply they stopped, or a turn that ended in an error |
| `loomai_onboarding_milestones` | counter | `milestone`, `cohort` | a milestone is reached for the first time in this workspace |
| `loomai_onboarding_seconds` | histogram | `milestone`, `cohort` | the same, valued at seconds since `first_login` |

`model` is the model id with unusual characters replaced; `agent` is a
built-in agent slug, `default` for none, and `custom` for a name that is not
a plain slug; `intent` is the detected intent slug (`none` when no intent
matched). Milestones (`backend/app/onboarding_metrics.py`, state in
`.loomai/onboarding_funnel.json`): `first_login` (a valid token is first seen
by `GET /api/config`), `first_draft`, `first_submit`, `first_stableok` (first
slice list containing a StableOK slice), `first_assistant_turn`. A later
milestone backfills earlier ones. A workspace that already had activity when
this code first ran (slice registry, chat sessions, feedback files, an
answered consent prompt) is `cohort=preexisting` and must be excluded from
new-user funnel statistics. Per-user funnels join on the hashed
`loomai.user_id` of the `loomai.onboarding` span; the metrics carry no user
label.

A session-duration measure was considered and left out: conversations have
no end event (the panel keeps them indefinitely), so any duration would be
invented.

The same ratings and give-up tags are also stored in the user's own workspace
(`.loomai/chat_ratings.jsonl`, `.loomai/chat_giveups.jsonl`), including the
optional comment; see `docs/LANGFUSE.md` for what reaches Langfuse.

Outbound requests on the shared httpx clients carry W3C `traceparent` next
to the existing `X-LoomAI-*` tracking headers, so FABRIC-side services can
correlate a call with the LoomAI turn that made it.

## Counting users and requests

Three sources answer "how many people use LoomAI and how much", for different populations.

| Question | Source | Covers | Identity |
|---|---|---|---|
| Requests LoomAI makes to FABRIC services, distinct users, version spread, **including every local or standalone install** | the `X-LoomAI-User` / `X-LoomAI-Version` / `X-LoomAI-IP` headers LoomAI already sends on every outbound call (`app/tracking_headers.py`). Add `"$http_x_loomai_user" "$http_x_loomai_version"` to the nginx `log_format` at the Orchestrator, Credential Manager, UIS and Artifact Manager, then query the access logs | all installs | bastion username |
| Users and running servers on the hosted hub | `GET /hub/metrics` on the hub (Prometheus text): `loomai_hub_user_volumes` (everyone who ever started a session: one home volume per user), `loomai_hub_users_total` (users with a hub record; records are kept only since 2026-09-14, when the hub database moved onto its volume), `loomai_hub_users_active{window="1d|7d|30d"}`, `loomai_hub_servers{state}`, `loomai_hub_servers_active_1h`. Optional bearer token via `HUB_METRICS_TOKEN` / `observability.hubMetrics.token`; the hub Service is annotated for scraping when observability is enabled | hub | aggregates only |
| What people do inside LoomAI: turns, tool calls by actor, LLM requests and tokens by operator tier, FABRIC operations by user versus agent (`loomai_fablib_calls`), active users as distinct `loomai.user_id` hashes, pods as distinct `service.instance.id` (hub pods only, hashed pod name) | OpenTelemetry via the collector | hub, or any install pointed at a collector | salted hashes |

Use the first for whole-population counts, the second for hub occupancy, the third for behaviour.

## Exceptions and the in-process sanitizer

Exception messages and stack traces can carry command text, paths or
secrets, so they are never exported. LoomAI's own spans record only
`error.type` and an error status with no description. The FastAPI and ASGI
instrumentors do call `record_exception` on server spans, so every span
additionally passes through `SanitizingSpanExporter` in `app/telemetry.py`
before any exporter (OTLP, console or test): it keeps only exact-key allowlisted
span attributes (a prefix rule would let any future `loomai.*` key through),
keeps only `service.*`, `deployment.*`, `loomai.version` and `telemetry.sdk.*`
resource attributes, drops `exception.message` and `exception.stacktrace` from
events, strips query strings from URL attributes and clears status
descriptions. The collector's allowlist is the second, independent layer, and
`tests/unit/test_telemetry.py` checks that the two allowlists agree.

## Adding an attribute

1. Set it in `backend/app/telemetry.py` (or at the call site).
2. Add it to the exact-key `_SPAN_ATTR_ALLOWLIST` in `app/telemetry.py` and to the allowlist regex in
   `helm/loomai/files/otel-collector-config.yaml`; until then it is dropped.
3. Never add anything that can carry content or an address.

## Code map

- `backend/app/telemetry.py`: setup, tiers, `tool_span`, `llm_span`, `traced_turn`, propagation, `record_reply_rating`, `record_giveup`, `record_onboarding_milestone`.
- `backend/app/chat_feedback.py`: local rating / give-up store, label hygiene, turn metadata registry; routes `POST /api/ai/chat/feedback` and `POST /api/ai/chat/giveup` in `ai_chat.py`.
- `backend/app/onboarding_metrics.py`: funnel milestones; hooks in `main.py` (cohort at startup), `routes/config.py`, `routes/slices.py`, `routes/ai_chat.py`.
- `backend/app/main.py`: `init_telemetry(app)` after app creation; `shutdown_telemetry()` in the lifespan shutdown.
- `backend/app/http_pool.py`: `traceparent` injection in the tracking-header hook.
- `backend/app/routes/slices.py`: `fablib_span` around submit, delete and lease renewal.
- `hub/app/routes/metrics.py`: the hub's `/hub/metrics` endpoint.
- `backend/app/routes/ai_chat.py`: `set_route`, `mark_fallback`, spans around `_post_llm_json_with_retries`, the summarisation stream, `execute_tool`, and the chat `StreamingResponse`.
- `backend/tests/unit/test_telemetry.py`: in-memory exporter tests, including "no content in attributes".
