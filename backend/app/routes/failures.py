"""Failure explanations and "Did the assistant help?" feedback episodes.

* ``POST /api/failures/explain`` explains arbitrary failure text (boot-config
  step output, a weave log tail) with the catalog in app.failure_explainer.
  Slice and node errors already carry an ``explanation`` in the serialized
  slice, and failed weave runs in the run status, so the browser only calls
  this for text it holds itself.
* ``/api/feedback/episodes`` opens an episode when the user asks the assistant
  about a failed slice, links each assistant turn to it, serves at most one
  due question, and records the answer (see app.feedback_episodes).

Not to be confused with ``/api/ai/chat/feedback`` (thumbs on one reply).
"""

from __future__ import annotations

import logging
from typing import Literal, Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from app import failure_explainer
from app import feedback_episodes as episodes
from app import langfuse_capture as _langfuse

logger = logging.getLogger(__name__)

router = APIRouter(tags=["failures"])

Source = Literal["slice", "boot_config", "weave_run", "generic"]
EpisodeSource = Literal["slice", "boot_config", "weave_run", "chat", "generic"]
Answer = Literal["fixed", "partly", "no_help", "fixed_myself", "did_not_try", "dismissed"]


class ExplainRequest(BaseModel):
    text: str = Field(default="", max_length=65536)
    source: Source = "generic"


@router.post("/api/failures/explain")
def explain_failure(req: ExplainRequest) -> dict:
    """Plain-language cause + action for one failure text. Never cause without action."""
    if req.source == "weave_run":
        return failure_explainer.explain_log_tail(req.text, "weave_run")
    return failure_explainer.explain(req.text, req.source)


class OpenEpisodeRequest(BaseModel):
    slice_id: str = Field(..., min_length=1, max_length=64)
    slice_name: str = Field(default="", max_length=200)
    slice_state: str = Field(default="", max_length=40)
    category: Optional[str] = Field(default=None, max_length=64)
    source: EpisodeSource = "slice"


class AskedRequest(BaseModel):
    trace_id: Optional[str] = Field(default=None, max_length=64)


class AnswerRequest(BaseModel):
    answer: Answer
    comment: Optional[str] = Field(default=None, max_length=4000)


@router.post("/api/feedback/episodes")
def open_episode(req: OpenEpisodeRequest) -> dict:
    """Open (or reuse) the episode for a failed slice, keyed by slice UUID."""
    try:
        ep = episodes.open_episode(
            req.slice_id, slice_name=req.slice_name, slice_state=req.slice_state,
            category=req.category, source=req.source,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"episode_id": ep["id"], "slice_id": ep["slice_id"], "ai_turns": ep.get("ai_turns") or 0}


@router.get("/api/feedback/episodes/pending")
def pending_episode(session: Optional[str] = Query(default=None, max_length=100)) -> dict:
    """At most one due question for this browser session (per-tab id), after the
    prompt-fatigue budget: one per session, two dismissals snooze for a week.
    Polled by the browser; cheap when there is none."""
    return {
        "prompt": episodes.pending(session),
        "prompts_enabled": episodes.prompts_enabled(),
        "snoozed_until": episodes.snoozed_until(),
    }


@router.post("/api/feedback/episodes/{episode_id}/asked")
def episode_asked(episode_id: str, req: AskedRequest) -> dict:
    """Link an assistant turn (by Langfuse trace id) to the episode."""
    ep = episodes.mark_asked(episode_id, trace_id=req.trace_id)
    if ep is None:
        raise HTTPException(status_code=404, detail="No open episode")
    return {"episode_id": ep["id"], "ai_turns": ep.get("ai_turns") or 0}


@router.post("/api/feedback/episodes/{episode_id}/answer")
async def episode_answer(episode_id: str, req: AnswerRequest) -> dict:
    """Record the answer once; send the outcome to Langfuse when it applies."""
    ep, new = episodes.answer(episode_id, req.answer, req.comment)
    if ep is None:
        raise HTTPException(status_code=404, detail="Episode not found")
    recorded = bool(ep.get("langfuse_recorded"))
    traces = ep.get("trace_ids") or []
    if new and ep["answer"] in episodes.OUTCOME_ANSWERS and traces:
        try:
            recorded = await _langfuse.record_episode_outcome(
                traces[-1], ep["answer"], category=ep.get("category") or "unknown",
                source=ep.get("source") or "slice", ai_turns=int(ep.get("ai_turns") or 0),
                comment=ep.get("comment"),
            )
        except Exception:  # feedback is best effort
            logger.debug("episode outcome to Langfuse failed", exc_info=True)
            recorded = False
        if recorded:
            episodes.mark_langfuse_recorded(ep["id"])
    return {"episode_id": ep["id"], "answer": ep["answer"], "already_answered": not new, "recorded": recorded}
