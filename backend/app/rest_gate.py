"""The gate and the audit record on the REST routes, for agent-marked requests.

WARP phase 1 (secure-agents spec 04 §2): coding agents reach FABRIC through
the backend's REST routes, from the harness MCP server, the ``loomai`` CLI or
curl, with ``X-LoomAI-Actor: agent``. Every such request goes through
:func:`gate`, a dependency on every route:

- The route's effects come from the ``rest`` section of the policy bundle,
  keyed ``"METHOD /full/path/{template}"``. An undeclared GET counts as R; an
  undeclared route with any other method is a deny.
- The request is recorded in the audit record (``app.recorder``) under the
  agent's session (``X-LoomAI-Session``, else ``agent-rest``): an intent row
  before the route runs and an outcome row after (HTTP status, size and hash
  of the response, never its body), or one row when the gate stopped it.
  Rows are anchored like chat rows, and a change does not run unless its
  intent row is recorded and anchored.
- When the gate enforces (``ai.assistant.gate_enforcing``): a deny answers
  403 ``GATE_DENIED``; a call the gate asks about answers **202** with a
  pending approval bound to exactly this method, path, query and body. Once
  the user approves it, the agent re-sends the same request with
  ``X-LoomAI-Approval: <id>``, and it runs once.

Requests the browser makes (no agent marker) are not gated or recorded here.
The marker is self-declared: an agent that leaves it out is not stopped.
Making this binding needs the credential boundary (spec 05 A2.6).
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import uuid
from typing import Any, Optional

from fastapi import Request
from starlette.requests import HTTPConnection
from fastapi.responses import JSONResponse

from app import approvals, policy, recorder, record_anchor
from app.policy import gate as _gate
from app.request_actor import is_agent_request

logger = logging.getLogger(__name__)

SURFACE = "rest"
SESSION_HEADER = "x-loomai-session"
APPROVAL_HEADER = "x-loomai-approval"
DEFAULT_SESSION = "agent-rest"
READ_METHODS = ("GET", "HEAD", "OPTIONS")
_STATE_KEY = "loomai_rest_audit"
#: Routes the gate leaves alone: health, and the approval routes the agent polls
_EXEMPT = re.compile(r"^/api/(health|approvals)(/|$)")
_BODY_KEPT = 64 * 1024     # larger bodies are bound by hash only
#: Largest non-form body an agent request may send; it is read whole to bind the approval
MAX_AGENT_BODY = 16 * 1024 * 1024
#: Uploaded files are hashed in pieces of this size, never read whole
_CHUNK = 1024 * 1024


class GateResponse(Exception):
    """Answer the request now with this status and body, without running the route."""

    def __init__(self, status: int, body: dict):
        super().__init__(body.get("error_code") or body.get("status") or str(status))
        self.status = status
        self.body = body


async def gate_response_handler(request: Request, exc: GateResponse) -> JSONResponse:
    return JSONResponse(status_code=exc.status, content=exc.body)


def route_template(request: Request) -> str:
    """The full path template of the matched route, e.g. ``/api/slices/{slice_name}``.

    The route object knows only its own part (an included router's prefix is
    not in it), so the prefix is taken from the request path.
    """
    path = request.scope.get("path", "") or ""
    route = request.scope.get("route")
    own = getattr(route, "path_format", None) or getattr(route, "path", None)
    if not own:
        return path
    try:
        filled = own.format(**{k: str(v) for k, v in request.path_params.items()})
    except (KeyError, IndexError, ValueError):
        return path
    if path.endswith(filled):
        return path[: len(path) - len(filled)] + own
    return path


def _declaration(key: str, method: str) -> Optional[policy.ToolEffects]:
    declared = policy.effects_for(key, SURFACE)
    if declared is not None:
        return declared
    if method in READ_METHODS:
        return policy.ToolEffects(name=key, surface=SURFACE, effects=(policy.READ,))
    return None


def _sha(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


async def _arguments(request: Request) -> dict[str, Any]:
    """What an approval of this request is bound to, exactly.

    ``_request`` holds the request as it will reach the route: the path
    parameters, every query value in order, and the SHA-256 of the raw body,
    or for a form each field's value and each file's content hash. The
    approval's call hash covers it, so any change to what the route receives
    needs a new approval. The other keys are a flat view (JSON body keys, then
    query, then path parameters) used only to show the resource the approval
    names (``resource_id_args``); never to decide whether two requests match.
    """
    flat: dict[str, Any] = {}
    exact: dict[str, Any] = {
        "path_params": {k: str(v) for k, v in request.path_params.items()},
        "query": [[k, v] for k, v in request.query_params.multi_items()],
    }
    content_type = request.headers.get("content-type", "").lower()
    if content_type.startswith(("multipart/form-data", "application/x-www-form-urlencoded")):
        # FastAPI has parsed the form already (cached); a file is bound by its content hash
        form = await request.form()
        fields = []
        for name, value in form.multi_items():
            if hasattr(value, "filename") and hasattr(value, "read"):
                # Starlette spools uploads to a temporary file; hash it in pieces
                digest = hashlib.sha256()
                while True:
                    piece = await value.read(_CHUNK)
                    if not piece:
                        break
                    digest.update(piece)
                await value.seek(0)
                fields.append([name, {"file": value.filename, "sha256": "sha256:" + digest.hexdigest()}])
                flat[name] = value.filename
            else:
                fields.append([name, str(value)])
                flat[name] = str(value)
        exact["form"] = fields
    else:
        # Already bounded by RestAuditMiddleware, before FastAPI read it
        body = await request.body()
        exact["body_sha256"] = _sha(body)
        if body and len(body) <= _BODY_KEPT:
            try:
                parsed = json.loads(body)
            except (ValueError, UnicodeDecodeError):
                parsed = None
            if isinstance(parsed, dict):
                flat.update(parsed)
    flat.update({k: v for k, v in request.query_params.items()})
    flat.update(exact["path_params"])
    return json.loads(json.dumps({**flat, "_request": exact}, default=str))


def _session(request: Request) -> str:
    return request.headers.get(SESSION_HEADER, "").strip() or DEFAULT_SESSION


def _refuse(session: str, record: dict, status: int, body: dict, row_status: str,
            approval_id: Optional[str] = None) -> GateResponse:
    try:
        recorder.refused(session, record, json.dumps(body), row_status, approval_id=approval_id)
    except recorder.RecordError:
        logger.warning("Could not record the refusal of %s", record.get("tool"), exc_info=True)
    return GateResponse(status, body)


def _boundary_enforces(decision, declaration) -> bool:
    """With the credential boundary on, enforce what would undo it, whatever ``gate_enforcing`` says.

    A command (effect X) runs as the backend's user with its token (a weave
    script, a boot config), and an undeclared or denied route is unknown
    ground; either would hand an agent the authority the boundary keeps from
    it unless a person approved that exact call (WARP spec 05 A2.6).
    """
    from app.agent_boundary import boundary_on

    if not boundary_on():
        return False
    if decision.decision == _gate.DENY:
        return True
    return declaration is not None and policy.COMMAND in set(declaration.effects)


async def gate(conn: HTTPConnection) -> None:
    """Dependency on every route: gate and record an agent-marked request.

    Typed ``HTTPConnection`` so it resolves on WebSocket routes too (a
    ``Request`` parameter fails there and breaks every socket); WebSockets are
    not gated here: each terminal socket checks the caller itself.
    """
    if conn.scope.get("type") != "http":
        return
    request: Request = conn  # type: ignore[assignment]
    if not is_agent_request():
        return
    path = request.scope.get("path", "") or ""
    if not path.startswith("/api/") or _EXEMPT.match(path):
        return
    method = request.method.upper()
    key = f"{method} {route_template(request)}"
    session = _session(request)
    arguments = await _arguments(request)
    approval_id = request.headers.get(APPROVAL_HEADER, "").strip() or None

    declaration = _declaration(key, method)
    if declaration is None:
        decision = _gate.Decision(_gate.DENY, _gate.RULE_UNDECLARED)
    else:
        decision = _gate.decide(key, SURFACE, declaration=declaration)
    enforcing = _gate.enforcing() or _boundary_enforces(decision, declaration)
    op_id = str(uuid.uuid4())
    record = recorder.call_fields(op_id=op_id, trace_id=None, tool=key, arguments=arguments,
                                  decision=decision, approval_id=approval_id, enforcing=enforcing,
                                  surface=SURFACE)
    record["surface"] = SURFACE

    if decision.decision == _gate.DENY and (enforcing or approval_id):
        raise _refuse(session, record, 403, {
            "error": f"Not run: the gate refused {key} for an agent (rule {decision.rule}).",
            "error_code": "GATE_DENIED", "rule": decision.rule,
        }, "not_run")

    if approval_id:
        # Only the agent session that asked may spend the approval
        used = approvals.consume(key, arguments, surface=SURFACE, approval_id=approval_id, conversation_id=session)
        if used is None:
            raise _refuse(session, record, 403, {
                "error": f"Not run: approval {approval_id} does not cover this exact request from this "
                         f"session, or it is not approved, expired or already used.",
                "error_code": "APPROVAL_NOT_VALID",
            }, "not_run")
    elif enforcing and decision.decision == _gate.ASK:
        try:
            pending = approvals.request(key, arguments, level=decision.level, rule=decision.rule,
                                        surface=SURFACE, actor="agent", conversation_id=session,
                                        shown={"method": method, "path": path})
        except approvals.ApprovalError as exc:
            raise _refuse(session, record, 403, {"error": f"Not run: {exc}", "error_code": "GATE_DENIED",
                                                 "rule": decision.rule}, "not_run")
        raise _refuse(session, record, 202, {
            "status": "approval_required",
            "approval_required": True,
            "approval_id": pending.approval_id,
            "poll": f"/api/approvals/{pending.approval_id}",
            "tool": key,
            "effects": list(pending.effects),
            "asks": list(decision.asks),
            "resource_id": pending.resource_id,
            "expires": pending.expires,
            "message": ("Waiting for the user to approve this request in LoomAI. Poll the approval; once it "
                        "is approved, send exactly the same request again with the header "
                        f"X-LoomAI-Approval: {pending.approval_id}. Do not try another way."),
        }, "waiting", approval_id=pending.approval_id)

    changes = bool(set(declaration.effects if declaration else ()) - {policy.READ})
    try:
        intent_row = recorder.intent(session, record)
        if not await record_anchor.flush_async(session, required=intent_row) and changes:
            unanchored = {"error": f"Not run: LoomAI could not send the audit record for {key} to its anchor.",
                          "error_code": "ANCHOR_UNAVAILABLE"}
            recorder.outcome(session, record, json.dumps(unanchored), "not_run")
            raise GateResponse(503, unanchored)
    except recorder.RecordError:
        if changes:
            logger.error("Refused %s for an agent: its intent could not be recorded", key, exc_info=True)
            raise GateResponse(503, {"error": f"Not run: LoomAI could not write the audit record for {key}.",
                                     "error_code": "RECORD_UNAVAILABLE"})
        logger.warning("Running read %s for an agent without an audit record", key, exc_info=True)
        return
    setattr(request.state, _STATE_KEY, (session, record))


def _body_limit_refusal(scope) -> Optional[tuple[int, dict]]:
    """For an agent request to /api/ whose non-form body could be too large to read whole.

    FastAPI reads a JSON body before any dependency runs, so the limit is
    applied here, from the headers, before the app is called. Only multipart
    uploads are exempt: Starlette spools their files to disk and caps every
    other part. A urlencoded form is parsed in memory, so it is limited too.
    """
    if not is_agent_request():
        return None
    path = scope.get("path", "") or ""
    if not path.startswith("/api/") or _EXEMPT.match(path):
        return None
    headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers") or []}
    content_type = headers.get("content-type", "").lower()
    if content_type.startswith("multipart/form-data"):
        # Starlette spools multipart files to disk and caps each other field (max_part_size)
        return None
    length = headers.get("content-length")
    if length is None:
        if headers.get("transfer-encoding"):
            return 411, {"error": "An agent request with a body must send Content-Length.",
                         "error_code": "LENGTH_REQUIRED"}
        return None
    try:
        too_large = int(length) > MAX_AGENT_BODY
    except ValueError:
        return 400, {"error": "Invalid Content-Length.", "error_code": "BAD_REQUEST"}
    if too_large:
        return 413, {"error": f"An agent request body may be at most {MAX_AGENT_BODY} bytes; "
                              f"upload large files as multipart/form-data.",
                     "error_code": "BODY_TOO_LARGE"}
    return None


class RestAuditMiddleware:
    """Bounds an agent request's body before it is read, and writes the outcome row of a gated
    agent request: HTTP status, response size and hash."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        refusal = _body_limit_refusal(scope)
        if refusal is not None:
            # Answered before the app (and FastAPI's body parsing) runs, so the body is never read
            status_code, body = refusal
            await JSONResponse(status_code=status_code, content=body)(scope, receive, send)
            return
        # One state dict shared with the route, which stores the pending outcome in it
        scope.setdefault("state", {})
        digest = hashlib.sha256()
        size = 0
        status = 0

        async def capture(message):
            nonlocal size, status
            if message.get("type") == "http.response.start":
                status = int(message.get("status") or 0)
            elif message.get("type") == "http.response.body":
                chunk = message.get("body") or b""
                digest.update(chunk)
                size += len(chunk)
            await send(message)

        failed = False
        try:
            await self.app(scope, receive, capture)
        except BaseException:
            failed = True
            raise
        finally:
            audit = (scope.get("state") or {}).get(_STATE_KEY)
            if audit:
                session, record = audit
                row_status = "failed" if failed or not 200 <= status < 300 else "ok"
                try:
                    recorder.append(session, {**record, "phase": "outcome", "http_status": status,
                                              "result": {"status": row_status,
                                                         "raw_hash": "sha256:" + digest.hexdigest(),
                                                         "bytes": size}})
                    await record_anchor.flush_async(session)
                except recorder.RecordError:
                    logger.warning("Could not record the outcome of %s", record.get("tool"), exc_info=True)
