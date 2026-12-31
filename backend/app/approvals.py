"""Approval objects: a user's go-ahead for one tool call, as a backend object.

WARP phase 1, item 3 ("buttons"), first step. An approval is bound to the exact
call (a hash of the tool and its arguments), to the rulebook it was asked
under, and to a time limit. It is used once.

The chat dispatcher uses it when the gate enforces
(``app.policy.gate.enforcing()``): a call the gate asks about becomes a pending
approval, the panel shows Approve and Deny for it, and Approve runs exactly
that call (``app.routes.approvals``). The next chat turn is told how each
decided approval ended (``pending_outcomes``). The harness round-trip is not
built yet.

The rules, all fail closed:

* An approval covers one call: one changed argument byte is a different call.
* It is good for ``CALL_TTL_SECONDS`` from the request, then it has expired.
* It is good only while the policy bundle it records is the one in force.
* Only a pending approval can be approved or denied, and only an approved one
  can be consumed. Consuming is single use.
* Approving is a UI action. A request marked as coming from an agent cannot
  approve or deny (see ``app.routes.approvals``).

The store is in memory. A backend restart forgets pending approvals, so the
call is asked again; the durable record is the audit log, a later item.
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from app import policy

CALL_TTL_SECONDS = 600
MAX_KEPT = 500

PENDING, APPROVED, DENIED, EXPIRED, VOIDED, CONSUMED = (
    "pending", "approved", "denied", "expired", "voided", "consumed",
)
STATES = (PENDING, APPROVED, DENIED, EXPIRED, VOIDED, CONSUMED)
_OPEN = (PENDING, APPROVED)

UI_APPROVE = "button:approve"
UI_DENY = "button:deny"


class ApprovalError(Exception):
    """The approval does not exist or is not in a state that allows the action."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass
class Approval:
    approval_id: str
    kind: str
    tool: str
    surface: str
    arguments: dict[str, Any]
    call_hash: str
    resource_id: str | None
    effects: tuple[str, ...]
    level: str
    rule: str
    policy_bundle: str
    actor_requesting: str
    conversation_id: str
    created: float
    expires: float
    state: str = PENDING
    decided: float | None = None
    consumed: float | None = None
    ui_action: str | None = None
    shown: dict[str, Any] = field(default_factory=dict)
    result: str | None = None         # the run's result (trimmed), once run
    result_status: str | None = None  # ok | failed | timeout | not_run
    reported: bool = False            # the chat has been told how it ended
    repeat_refused: bool = False      # an identical call was already turned away once

    def to_dict(self) -> dict[str, Any]:
        return {
            "approval_id": self.approval_id,
            "kind": self.kind,
            "state": self.state,
            "tool": self.tool,
            "surface": self.surface,
            "arguments": self.arguments,
            "call_hash": self.call_hash,
            "resource_id": self.resource_id,
            "effects": list(self.effects),
            "level": self.level,
            "rule": self.rule,
            "policy_bundle": self.policy_bundle,
            "actor_requesting": self.actor_requesting,
            "conversation_id": self.conversation_id,
            "created": self.created,
            "expires": self.expires,
            "decided": self.decided,
            "consumed": self.consumed,
            "ui_action": self.ui_action,
            "shown": self.shown,
            "result": self.result,
            "result_status": self.result_status,
        }


def call_hash(tool: str, arguments: dict[str, Any] | None, surface: str = "chat") -> str:
    """``sha256:<hex>`` of the surface, the tool and its arguments in canonical JSON."""
    canonical = json.dumps(
        {"surface": surface, "tool": tool, "arguments": arguments or {}},
        sort_keys=True, separators=(",", ":"), ensure_ascii=False,
    )
    return "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def resource_id(declaration: policy.ToolEffects, arguments: dict[str, Any] | None) -> str | None:
    """The exact object an irreversible write names, from the declared arguments.

    None when the tool declares no resource arguments. A declared argument the
    call leaves out is shown as missing instead of being dropped, so two calls
    that differ only in an omitted identifier never share a resource id.
    """
    if not declaration.resource_id_args:
        return None
    arguments = arguments or {}
    parts = []
    for name in declaration.resource_id_args:
        value = arguments.get(name)
        parts.append(f"{name}=" + ("<missing>" if value in (None, "") else json.dumps(value, sort_keys=True)))
    return ";".join(parts)


_lock = threading.Lock()
_store: dict[str, Approval] = {}


def _now() -> float:
    return time.time()


def _settle(approval: Approval) -> Approval:
    """Move an open approval to expired or voided if its time or rulebook has passed."""
    if approval.state in _OPEN:
        if approval.policy_bundle != policy.bundle_hash() or not approval.policy_bundle:
            approval.state = VOIDED
        elif _now() >= approval.expires:
            approval.state = EXPIRED
    return approval


def _prune() -> None:
    if len(_store) <= MAX_KEPT:
        return
    closed = sorted((a for a in _store.values() if a.state not in _OPEN), key=lambda a: a.created)
    for approval in closed[: len(_store) - MAX_KEPT]:
        del _store[approval.approval_id]


def request(tool: str, arguments: dict[str, Any] | None, *, level: str, rule: str,
            surface: str = "chat", actor: str = "assistant", conversation_id: str = "",
            shown: dict[str, Any] | None = None) -> Approval:
    """Create a pending approval for one call, or return the one already pending.

    Raises ``ApprovalError`` when the tool is not declared or the bundle did
    not load: there is nothing an approval could be bound to.
    """
    declaration = policy.effects_for(tool, surface)
    bundle_hash = policy.bundle_hash()
    if declaration is None or not bundle_hash:
        raise ApprovalError("not_declared", f"Tool '{tool}' has no effect declaration; it cannot be approved.")
    arguments = json.loads(json.dumps(arguments or {}))  # a private, JSON-only copy
    digest = call_hash(tool, arguments, surface)
    with _lock:
        for existing in _store.values():
            if (existing.call_hash == digest and existing.conversation_id == conversation_id
                    and _settle(existing).state == PENDING):
                return existing
        now = _now()
        approval = Approval(
            approval_id=f"apr-{uuid.uuid4()}",
            kind="call",
            tool=tool,
            surface=surface,
            arguments=arguments,
            call_hash=digest,
            resource_id=resource_id(declaration, arguments),
            effects=declaration.effects,
            level=level,
            rule=rule,
            policy_bundle=bundle_hash,
            actor_requesting=actor,
            conversation_id=conversation_id,
            created=now,
            expires=now + CALL_TTL_SECONDS,
            shown=dict(shown or {}),
        )
        _store[approval.approval_id] = approval
        _prune()
        return approval


def get(approval_id: str) -> Approval:
    with _lock:
        approval = _store.get(approval_id)
        if approval is None:
            raise ApprovalError("not_found", "No such approval.")
        return _settle(approval)


def list_approvals(state: str | None = None) -> list[Approval]:
    with _lock:
        found = [_settle(a) for a in _store.values()]
    found = [a for a in found if state is None or a.state == state]
    return sorted(found, key=lambda a: a.created, reverse=True)


def _decide(approval_id: str, new_state: str, ui_action: str) -> Approval:
    with _lock:
        approval = _store.get(approval_id)
        if approval is None:
            raise ApprovalError("not_found", "No such approval.")
        if _settle(approval).state != PENDING:
            raise ApprovalError("not_pending", f"This approval is {approval.state}; ask again for a new one.")
        approval.state = new_state
        approval.decided = _now()
        approval.ui_action = ui_action
        return approval


def approve(approval_id: str) -> Approval:
    return _decide(approval_id, APPROVED, UI_APPROVE)


def deny(approval_id: str) -> Approval:
    return _decide(approval_id, DENIED, UI_DENY)


def consume(tool: str, arguments: dict[str, Any] | None, *, surface: str = "chat",
            approval_id: str | None = None, conversation_id: str | None = None) -> Approval | None:
    """Use up the approval that covers this exact call, if there is one.

    Returns the approval, now consumed, or None. The call must match by hash,
    the approval must be approved, unexpired and made under the rulebook in
    force, and it must not have been used. ``approval_id`` narrows the search
    to one approval; it never widens what matches. ``conversation_id``, when
    given, must be the session that asked for the approval, so an approval
    left unused by one agent session (its process exited) cannot be spent by
    another.
    """
    digest = call_hash(tool, json.loads(json.dumps(arguments or {})), surface)
    with _lock:
        for approval in sorted(_store.values(), key=lambda a: a.created):
            if approval_id is not None and approval.approval_id != approval_id:
                continue
            if approval.call_hash != digest or _settle(approval).state != APPROVED:
                continue
            if conversation_id is not None and approval.conversation_id != conversation_id:
                continue
            approval.state = CONSUMED
            approval.consumed = _now()
            return approval
    return None


RESULT_KEPT = 2000


def record_result(approval_id: str, result: str, status: str) -> Approval:
    """Keep the result of running a consumed approval's call, for the panel and the next turn."""
    with _lock:
        approval = _store.get(approval_id)
        if approval is None:
            raise ApprovalError("not_found", "No such approval.")
        approval.result = (result or "")[:RESULT_KEPT]
        approval.result_status = status
        return approval


def pending_outcomes(conversation_id: str) -> list[Approval]:
    """Approvals of this conversation that were decided and not yet reported to the chat.

    Run (consumed, with its result), denied, expired or voided. Pending and
    approved-but-not-yet-run ones are left for later. Nothing is marked: the
    chat calls ``mark_reported`` once the model has actually received them, so
    a turn whose model call fails reports them again on the next turn.
    """
    if not conversation_id:
        return []
    with _lock:
        found = []
        for approval in sorted(_store.values(), key=lambda a: a.created):
            if approval.conversation_id != conversation_id or approval.reported:
                continue
            state = _settle(approval).state
            if state in _OPEN or (state == CONSUMED and approval.result_status is None):
                continue
            found.append(approval)
        return found


def mark_reported(approval_ids) -> None:
    """The model has received these outcomes: do not report them again."""
    with _lock:
        for approval_id in approval_ids:
            approval = _store.get(approval_id)
            if approval is not None:
                approval.reported = True


#: How long after an approved call ran an identical request is turned away once
RECENT_RUN_SECONDS = CALL_TTL_SECONDS


def recent_run(tool: str, arguments: dict[str, Any] | None, conversation_id: str,
               surface: str = "chat") -> Approval | None:
    """The approval under which this exact call already ran in this conversation, if recent.

    Returned once per approval: the first identical request after the run is
    turned away (the model had lost track that it ran), a second one gets a
    new approval as usual (the user may really want it again).
    """
    if not conversation_id:
        return None
    digest = call_hash(tool, json.loads(json.dumps(arguments or {})), surface)
    now = _now()
    with _lock:
        for approval in sorted(_store.values(), key=lambda a: a.consumed or 0, reverse=True):
            if (approval.call_hash == digest and approval.conversation_id == conversation_id
                    and approval.state == CONSUMED and approval.result_status is not None
                    and not approval.repeat_refused
                    and (approval.consumed or 0) >= now - RECENT_RUN_SECONDS):
                approval.repeat_refused = True
                return approval
    return None


def reset() -> None:
    """Forget every approval. For tests."""
    with _lock:
        _store.clear()
