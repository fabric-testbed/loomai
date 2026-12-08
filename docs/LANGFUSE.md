# Assistant conversation capture (Langfuse)

LoomAI can send assistant turns to a **self-hosted** Langfuse so the team can
see where the assistant struggles and what to add to skills and the RAG
corpus. This path is separate from OpenTelemetry (`docs/OBSERVABILITY.md`),
which never carries content.

## What is captured

| | Without opt-in (default) | With opt-in |
|---|---|---|
| Model, route tier, agent, intent, outcome, duration | yes | yes |
| Tool names, ok/failed, duration, result size | yes | yes |
| One step per model call: purpose (`chat`, `model-fallback`, `nrp-fallback`, `answer-retry`), HTTP status, duration, provider retries, input/output tokens, finish reason, names of the tools it asked for | yes | yes |
| Automatic re-asks of the model (`retry:answer`, `retry:draft-submit` tags) with the reason category only (e.g. "missing benchmark-visible host(s)") | yes | yes |
| Tool argument names, and values of non-identifying settings (`SAFE_ARG_KEYS`: site, cores, ram, disk, image, lease hours, ...) | no | yes, redacted |
| RAG sources (type:path, section) and scores, `rag:none` / `rag:weak` tags | yes | yes |
| Token estimate | yes | yes |
| Thumbs up/down (changeable; clearing a vote removes the score) | yes | yes, plus redacted comment |
| Give-up tag on a stopped or failed turn (`wrong_direction` / `too_slow` / `error` / `other`), with reason (`stop` / `error`), detected intent slug and model | yes | yes (there is no text to add) |
| "Did the assistant help?" outcome for a failed slice (`fixed` / `partly` / `no_help` / `fixed_myself` / `did_not_try`), with the failure category slug (e.g. `insufficient_resources`), source and turn count, on the episode's latest turn | yes | yes, plus redacted comment |
| User's message and the final answer | **no** | yes, redacted: keys, tokens, JWTs, private keys, IP and e-mail addresses removed; capped at 8000 chars |
| Tool results, other argument values (slice/node names, paths, commands, scripts, file content), prompt/completion text of intermediate model calls, retrieved snippet text, SSH output | never | never |
| Slice name or id of a feedback episode, dismissals of the feedback prompt | never | never |
| Rating comment when the user has not opted in (kept only in the user's workspace, `.loomai/chat_ratings.jsonl`) | never | n/a |

The opt-in is per user: **Configure → LLMs → Help Improve LoomAI** (`ai.improvement.capture_conversations`, default off).

LoomAI also asks the question once, with the same wording, at the end of the
**Discover LoomAI** onboarding tour (which starts once per browser session after
sign-in while `ui.show_tour_on_login` is on). If the tour is skipped or turned
off, the same prompt shows as a card on the landing page. Its two answers are
**Share to help improve LoomAI** (sets the opt-in) and **No thanks** (leaves it
off); either one sets `ai.improvement.capture_conversations_answered` and
`ai.improvement.capture_conversations_decided_at` (ISO-8601 UTC, updated on
every later change too, either way) and the prompt stops showing. Users who
had already opted in count as answered, and changing the opt-in in Configure
also counts as an answer. Nothing turns the opt-in on without that explicit
click. The wording lives in one place,
`frontend/src/components/ConsentPrompt.tsx`, shared by Configure and the prompt.

Consent changes only through `PUT /api/settings/onboarding`, which writes only
these keys; the Configure checkbox saves through it at once. `PUT
/api/settings` (the full-settings save) **drops** the
`ai.improvement.capture_conversations*` keys, so a settings form loaded
before the user answered cannot flip the answer back when it is saved later.
`GET /api/settings/onboarding` returns `capture_conversations_decided_at` and
`capture_configured`.

**No collector, no question.** When this deployment has no Langfuse
(neither relay nor direct mode is configured), `capture_configured` is
`false`: the onboarding consent modal and landing card are not shown, and
Configure → LLMs → Help Improve LoomAI says that nothing is being collected in
this deployment. Thumbs and give-up tags still work; they are stored only in
the user's workspace and counted (no text) in OpenTelemetry.
Session ids are salted hashes; no usernames or e-mail addresses are sent.

## Modes

**Relay (hosted hub).** A Langfuse secret key can read every trace in the
project and every hub user has a shell in their own container, so user pods
never hold Langfuse keys. Pods send spans, unauthenticated, to a dedicated
receiver on the in-cluster OpenTelemetry Collector (port 4319), which adds the
credentials and forwards to Langfuse. Thumbs feedback becomes a
`user-feedback` observation in the turn's trace (thumbs-down is level
`WARNING`), because pods cannot call the Langfuse score API without keys. A
changed vote adds a newer observation (`metadata.feedback` = `up`, `down` or
`cleared`); the latest one is the current vote. A give-up tag becomes a
`user-giveup` event (level `WARNING`, metadata `tag`, `reason`, `intent`,
`model`).
A feedback-episode outcome likewise becomes an `ai-help-outcome` event
(`no_help` is level `WARNING`).

```yaml
observability:
  enabled: true
  langfuse:
    enabled: true
    host: https://langfuse.example.org
    existingSecret: loomai-langfuse     # keys: public_key, secret_key
```

```bash
kubectl -n loomai create secret generic loomai-langfuse \
  --from-literal=public_key=pk-lf-... --from-literal=secret_key=sk-lf-...
```

The chart then loads `files/otel-collector-langfuse.yaml` into the collector,
exposes port 4319 on its Service, gives user pods only
`LANGFUSE_OTLP_ENDPOINT=http://<release>-otel-collector:4319/v1/traces`, and
opens that port in the singleuser NetworkPolicy. The Langfuse pipeline shares
no receiver, processor chain or exporter with the content-free telemetry
pipelines.

**Direct (local install).** A single user can point their own LoomAI at a
Langfuse they run: `LANGFUSE_HOST`, `LANGFUSE_PUBLIC_KEY`,
`LANGFUSE_SECRET_KEY` (or `ai.langfuse.*` in settings; the secret is masked by
the settings API). Spans go straight to Langfuse and feedback becomes a real
Langfuse score: `user-feedback` (numeric, thumbs; score id
`user-feedback-<trace id>`, so a changed vote overwrites it and a cleared vote
deletes it), `user-giveup` (categorical, the tag; reason, intent and model in
the metadata) and `ai-help-outcome` (categorical, feedback episodes; failure
category, source and turn count in the score metadata).

The "Did the assistant help?" prompt has a fatigue budget enforced by the
backend (`feedback_episodes.py`, `.loomai/feedback_prompt_state.json`): at
most one prompt per browser session (a per-tab id the panel sends with each
poll), and two dismissals in a row snooze all prompts for seven days.

## Transport

Langfuse v4 ingests only over OpenTelemetry (`POST /api/public/otel/v1/traces`
with `x-langfuse-ingestion-version: 4`); scores go to `POST /api/public/scores`.
Message and answer are set as `langfuse.observation.input/output` on the root
span: v4 ignores the trace-level `langfuse.trace.input/output` keys and derives
the trace's input/output from the root observation. v4 also has no
`GET /api/public/traces`; check data in the UI.
`app/langfuse_capture.py` builds each turn as spans (root `chat-turn`, an
`llm` generation, one `tool:<name>` span per tool) on a **private**
`TracerProvider` that is never registered globally, so it cannot mix with
`app.telemetry`. The root trace id is pinned to the id announced to the chat
panel, so feedback lands in the same trace. Export is batched in the
background and never delays a turn.

## Using it

In Langfuse, useful filters:

- tag `rag:none` or `rag:weak` with a thumbs-down: questions the corpus does not cover;
- tag `tools:failed`: tool calls that fail, by intent;
- tag `retry:answer`: turns where the assistant re-asked the model because the first answer was incomplete (the slow ones; see the `llm:answer-retry` step);
- observation `user-feedback` at level `WARNING`: every thumbs-down;
- score / observation `user-giveup` grouped by `tag` and `intent`: where users stop the assistant and why;
- score / observation `ai-help-outcome` grouped by `failure_category`: which FABRIC failures the assistant actually helps fix (`no_help` is level `WARNING` in relay mode);
- metadata `intent` / `model`: compare models on the same kind of question.

## Retention (90 days)

The consent text promises that captured conversations are kept for 90 days.
The self-hosted Langfuse has no EE licence, so its per-project data-retention
setting is not available; retention is enforced at the storage layer instead:

- **ClickHouse**: a row TTL of 90 days on `events_core`, `events_full`,
  `observations`, `traces`, `scores`, `dataset_run_items_rmt` and
  `blob_storage_file_log` (keyed on `start_time` / `timestamp` /
  `created_at`). Langfuse's own `observations_batch_staging` keeps its 48 h TTL.
- **S3** (SeaweedFS, bucket `langfuse`): objects older than 90 days (raw
  ingestion payloads, media, batch exports) are deleted.

Both are done by the `langfuse-retention` CronJob
(`helm/langfuse/retention-cronjob.yaml`, daily 03:17 UTC). It re-applies the
TTLs (idempotent, so a Langfuse upgrade that recreates a table cannot silently
drop them), runs `MATERIALIZE TTL` synchronously (`mutations_sync = 1`, so a failed expiry fails the job) instead of waiting for a merge, and runs
`rclone delete --min-age 90d`. It reads credentials from the chart's existing
`langfuse-bootstrap` and `langfuse-s3-auth` secrets.

```
kubectl apply -f helm/langfuse/retention-cronjob.yaml
kubectl -n langfuse create job --from=cronjob/langfuse-retention langfuse-retention-manual
```

To change the period, edit `RETENTION_DAYS` and `--min-age` together, and the
consent wording in `frontend/src/components/ConsentPrompt.tsx`.

## Code map

- `backend/app/langfuse_capture.py`: recorder, redaction, stream observer, private exporter, feedback.
- `backend/app/routes/ai_chat.py`: recorder start after intent detection, RAG hits, stream wrapper, `POST /api/ai/chat/feedback`, `GET /api/ai/chat/capture-status`.
- `backend/app/chat_feedback.py`: local rating store (upsert by message id) and give-up log; `POST /api/ai/chat/feedback`, `POST /api/ai/chat/giveup` in `ai_chat.py`; `record_feedback()` / `record_giveup()` in `langfuse_capture.py`.
- `frontend/src/components/AIChatPanel.tsx`: thumbs on every finished reply (changeable, serialized per message, optional comment), give-up row after Stop or an error; `ConfigureView.tsx`: opt-in (saved through the onboarding endpoint).
- `frontend/src/components/ConsentPrompt.tsx` (shared consent wording, onboarding prompt), `frontend/src/hooks/useOnboarding.ts` (when it shows); `GET/PUT /api/settings/onboarding` in `backend/app/routes/config.py`.
- `backend/app/feedback_episodes.py` + `backend/app/routes/failures.py`: "Did the assistant help?" episodes; `record_episode_outcome()` in `langfuse_capture.py` mirrors `record_feedback()` (comment only with opt-in, redacted, 1000 chars). `frontend/src/components/FeedbackEpisodePrompt.tsx`: the prompt.
- `helm/loomai/files/otel-collector-langfuse.yaml`: the relay pipeline.
