"""Approvals API: list pending approvals, approve or deny one by button.

Approving and denying are for the person at the UI. A request that marks
itself as an agent (``X-LoomAI-Actor: agent``) is refused. The marker is
self-declared, so this stops an agent that follows the rules and not one that
forges a request; closing that needs the credential boundary (WARP phase 3).

``POST /api/approvals/{id}/approve?run=true`` is the chat panel's Approve
button: it approves and then runs exactly the approved call, as the agent's
call (the agent lease cap and agent token apply), so the model cannot change
the call between the approval and the run. It answers at once with status
``running`` and runs the call after the response, because a call can take up
to 31 minutes (a submit that waits) and a proxy would cut a request held that
long. The panel polls ``GET /api/approvals/{id}`` until ``result_status`` is
set. The result is kept on the approval and given to the model on the
conversation's next turn.
"""

from __future__ import annotations

import asyncio
import json
import logging

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request

from app import approvals, recorder
from app.request_actor import is_agent_request

logger = logging.getLogger(__name__)

router = APIRouter(tags=["approvals"])

_STATUS = {"not_found": 404, "not_pending": 409}


def _fail(exc: approvals.ApprovalError) -> HTTPException:
    return HTTPException(status_code=_STATUS.get(exc.code, 400), detail={"code": exc.code, "message": str(exc)})


def _person_only() -> None:
    if is_agent_request():
        raise HTTPException(status_code=403, detail={
            "code": "agent_cannot_decide",
            "message": "An approval is given by the user in the LoomAI window, not by an agent.",
        })


@router.get("/api/approvals")
async def list_approvals(state: str | None = None) -> dict:
    if state is not None and state not in approvals.STATES:
        raise HTTPException(status_code=400, detail=f"state must be one of: {', '.join(approvals.STATES)}")
    return {"approvals": [a.to_dict() for a in approvals.list_approvals(state)]}


@router.get("/api/approvals/{approval_id}")
async def get_approval(approval_id: str) -> dict:
    try:
        return approvals.get(approval_id).to_dict()
    except approvals.ApprovalError as exc:
        raise _fail(exc)


@router.post("/api/approvals/{approval_id}/approve")
async def approve(approval_id: str, request: Request, background: BackgroundTasks, run: bool = False) -> dict:
    _person_only()
    try:
        if run:
            # Only a chat call can be run from here; check before approving it
            if approvals.get(approval_id).surface != "chat":
                raise approvals.ApprovalError("not_runnable", "Only a chat call can be run from its approval.")
        approval = approvals.approve(approval_id)
    except approvals.ApprovalError as exc:
        raise _fail(exc)
    recorder.approval_decision(approval.conversation_id, approval_id=approval.approval_id,
                               tool=approval.tool, arguments=approval.arguments, decision="approved")
    if not run:
        return approval.to_dict()
    background.add_task(_run, approval, request)
    return {**approval.to_dict(), "status": "running"}


async def _run(approval: approvals.Approval, request: Request) -> None:
    """Run the approved call exactly as approved and keep its result on the approval.

    A result is always kept, whatever happens here (an error, a timeout, the
    task being cancelled), so the panel polling for it always gets an answer.
    """
    result = json.dumps({"error": f"Tool {approval.tool} did not finish.", "error_code": "RUN_INTERRUPTED"})
    try:
        from app.routes.ai_chat import execute_tool, tool_timeout

        timeout = tool_timeout(approval.tool, approval.arguments)
        try:
            result = await asyncio.wait_for(
                execute_tool(approval.tool, dict(approval.arguments), request=request,
                             conversation_id=approval.conversation_id, approval_id=approval.approval_id),
                timeout=timeout,
            )
        except asyncio.TimeoutError:
            result = json.dumps({"error": f"Tool {approval.tool} timed out after {timeout}s"})
        if not isinstance(result, str):
            result = json.dumps(result)
    except Exception as exc:
        logger.warning("Approved call %s failed", approval.tool, exc_info=True)
        result = json.dumps({"error": f"Tool {approval.tool} failed: {type(exc).__name__}"})
    finally:
        _keep_result(approval.approval_id, result)


def _keep_result(approval_id: str, result: str) -> None:
    from app import tool_steps

    status = tool_steps.result_status(result)
    try:
        approvals.record_result(approval_id, result, status)
    except approvals.ApprovalError:
        logger.warning("Approval %s disappeared before its result was kept", approval_id)


@router.post("/api/approvals/{approval_id}/deny")
async def deny(approval_id: str) -> dict:
    _person_only()
    try:
        approval = approvals.deny(approval_id)
    except approvals.ApprovalError as exc:
        raise _fail(exc)
    recorder.approval_decision(approval.conversation_id, approval_id=approval.approval_id,
                               tool=approval.tool, arguments=approval.arguments, decision="denied")
    return approval.to_dict()
