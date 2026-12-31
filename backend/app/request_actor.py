"""Who initiated the current request: a person or an AI agent.

The slice lease cap (``fabric.slice_policy.max_lease_hours``) only applies to
agent-initiated actions, so a person working in the UI gets FABRIC's normal
lease limits while an agent that forgets a slice can't hold resources for days.

Agent surfaces mark themselves:

- LoomAI chat tools run inside :func:`agent_actor` (see ``ai_chat.execute_tool``).
- The ``loomai-harness`` MCP server always sends ``X-LoomAI-Actor: agent``.
- The ``loomai`` CLI sends the header when ``LOOMAI_ACTOR=agent`` is set, which
  the AI-tool launchers in ``ai_terminal`` do. A person's own terminal does not.

The actor also goes to FABRIC: inside a request or ``agent_actor`` block,
FABlib's Orchestrator and Credential Manager calls carry ``X-LoomAI-Actor``
(fabrictestbed >= 2.1.1 ``client_headers``), and the Orchestrator counts them by
actor in its request metrics. :func:`configure_fabric_client_headers` adds
``X-LoomAI-Version`` to every such call, so they count as LoomAI.

With ``fabric.agent_tokens.enabled`` on, an agent's Orchestrator calls also
run under an agent token the Orchestrator limits (:mod:`app.agent_tokens`).

The marker is self-declared. Where the image runs coding agents as a separate
Unix user (WARP spec 05 A2.6, :mod:`app.peer_identity`), a request
opened by that user's process is an agent's whatever its headers say, and an
agent may not open a terminal WebSocket (a shell or node session as the
backend's user would step around the boundary).
"""

from __future__ import annotations

import contextvars
import logging
import re
import uuid
from contextlib import contextmanager, nullcontext
from typing import ContextManager, Iterator

logger = logging.getLogger(__name__)

ACTOR_HEADER = "X-LoomAI-Actor"
OP_ID_HEADER = "X-LoomAI-Op-Id"
# The Orchestrator logs the op id; it accepts only short, plain ones (a UUID fits)
_OP_ID_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z._:-]{0,63}$")
ACTOR_ENV = "LOOMAI_ACTOR"
AGENT = "agent"
USER = "user"

_actor: contextvars.ContextVar[str] = contextvars.ContextVar("loomai_actor", default=USER)


def _agent_token(actor: str) -> ContextManager[None]:
    """For an agent: Orchestrator calls use an agent token when ``fabric.agent_tokens`` is on."""
    if actor != AGENT:
        return nullcontext()
    from app import agent_tokens
    return agent_tokens.orchestrator_context()


def _fabric_actor_headers(actor: str) -> ContextManager[None]:
    """Send the actor on FABRIC API calls made inside the block (fabrictestbed >= 2.1.1)."""
    try:
        from fabrictestbed.external_api.client_headers import client_headers
    except ImportError:
        return nullcontext()
    return client_headers({ACTOR_HEADER: actor})


def fabric_op_id(op_id: str | None) -> ContextManager[None]:
    """Send ``op_id`` as ``X-LoomAI-Op-Id`` on FABRIC calls made inside the block.

    The Orchestrator logs it with each request, which joins a FABRIC request to
    LoomAI's record of the operation (telemetry span, audit row). Inner blocks
    (a tool call inside a request) replace the outer id.
    """
    if not op_id:
        return nullcontext()
    try:
        from fabrictestbed.external_api.client_headers import client_headers
    except ImportError:
        return nullcontext()
    return client_headers({OP_ID_HEADER: op_id})


def request_op_id(value: bytes | str | None, actor: str) -> str | None:
    """The operation id for an HTTP request: the caller's, if plain, else a new one for agents.

    People's own UI requests get none, so routine polling does not fill the
    Orchestrator's request log.
    """
    if isinstance(value, bytes):
        value = value.decode("latin-1")
    value = (value or "").strip()
    if _OP_ID_RE.match(value):
        return value
    return str(uuid.uuid4()) if actor == AGENT else None


def configure_fabric_client_headers() -> None:
    """Mark every FABRIC API call from this process as LoomAI's, with its version.

    Only the version is sent: the user is already identified by the token, and
    the bastion username and public IP that ``tracking_headers`` sends to other
    services do not belong in FABRIC's request metrics.
    """
    try:
        from fabrictestbed.external_api.client_headers import set_client_headers
    except ImportError:
        logger.info("fabrictestbed has no client_headers (needs 2.1.1); FABRIC calls are not marked")
        return
    from app.routes.config import CURRENT_VERSION

    set_client_headers({"X-LoomAI-Version": CURRENT_VERSION})


def is_agent_request() -> bool:
    """Return True when the current request or tool call came from an AI agent."""
    return _actor.get() == AGENT


@contextmanager
def agent_actor() -> Iterator[None]:
    """Mark everything run inside the block as agent-initiated."""
    token = _actor.set(AGENT)
    try:
        with _fabric_actor_headers(AGENT), _agent_token(AGENT):
            yield
    finally:
        _actor.reset(token)


# WebSockets an agent peer may not open: each gives a shell (the container as
# the backend's user, a FABRIC node, a Chameleon instance) or attaches to one
AGENT_FORBIDDEN_WS_PREFIX = "/ws/terminal/"


def _peer_is_agent(scope) -> bool:
    try:
        from app.peer_identity import is_agent_peer
        return is_agent_peer(scope)
    except Exception:  # noqa: BLE001 - a broken lookup must not open the boundary
        logger.exception("Peer identity lookup failed; treating the request as an agent's")
        return True


class ActorMiddleware:
    """ASGI middleware that sets the actor from the ``X-LoomAI-Actor`` header or the peer's user."""

    _header = ACTOR_HEADER.lower().encode()
    _op_header = OP_ID_HEADER.lower().encode()

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] == "websocket":
            if scope.get("path", "").startswith(AGENT_FORBIDDEN_WS_PREFIX) and _peer_is_agent(scope):
                logger.warning("Refused an agent's terminal WebSocket: %s", scope.get("path"))
                await send({"type": "websocket.close", "code": 4403, "reason": "agents cannot open terminals"})
                return
            await self.app(scope, receive, send)
            return
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        value = b""
        op_value = None
        for name, raw in scope.get("headers") or []:
            if name == self._header:
                value = raw
            elif name == self._op_header:
                op_value = raw
        declared = value.strip().lower() == AGENT.encode()
        actor = AGENT if declared or _peer_is_agent(scope) else USER
        op_id = request_op_id(op_value, actor)

        async def send_with_op_id(message):
            if op_id and message.get("type") == "http.response.start":
                headers = list(message.get("headers") or [])
                headers.append((self._op_header, op_id.encode()))
                message = {**message, "headers": headers}
            await send(message)

        token = _actor.set(actor)
        try:
            with _fabric_actor_headers(actor), _agent_token(actor), fabric_op_id(op_id):
                await self.app(scope, receive, send_with_op_id)
        finally:
            _actor.reset(token)
