"""The policy bundle (app/policy) as the interface and the harness see it.

``/api/policy/effects``: the harness MCP server is a separate, stdlib-only
process and cannot read the bundle itself, so it asks here which of its tools
are declared. No content: tool names and effect classes only.

``/api/policy/mode`` and ``/api/protection``: the mode bar (the mode, the
"Explain every step" switch, the one-time Guide me offer) and the protection
view in the chat panel (WARP spec 02 §3, 04 §3.2). Every row is built by code
from the component that enforces it; a status the backend cannot confirm is
"unknown".
"""

from __future__ import annotations

import logging
import time

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app import policy
from app.policy import gate
from app.request_actor import is_agent_request

logger = logging.getLogger(__name__)

router = APIRouter(tags=["policy"])


@router.get("/api/policy/effects")
async def get_declared_effects(surface: str = "harness") -> dict:
    """The tools declared for one surface, with their effect classes.

    When the bundle did not load, ``ok`` is false and ``tools`` is empty: the
    caller must then offer no tools.
    """
    if surface not in policy.SURFACES:
        raise HTTPException(status_code=400, detail=f"surface must be one of: {', '.join(policy.SURFACES)}")
    current = policy.bundle()
    return {
        "ok": current.load_error is None,
        "hash": current.hash,
        "version": current.version,
        "surface": surface,
        "tools": {
            name: {"effects": list(declaration.effects)}
            for name, declaration in current.tools.get(surface, {}).items()
        },
    }


# How the interface names each mode (WARP DESIGN.md §6). The bundle owns which
# modes exist and what level each maps to; this only labels them.
MODE_LABELS = {"guide": "Guide me", "ask": "Ask me", "handle": "Handle it"}

IN_FORCE, NOT_IN_FORCE, ADVISORY, UNKNOWN = "in_force", "not_in_force", "advisory", "unknown"

# Handle it runs inside a limit the project sets (spec 02 §3: the L3 envelope).
# No project limit exists yet (spec 07 defers envelopes to phase 2), so the
# mode cannot be chosen and the selector says why.
UNAVAILABLE_MODES = {
    "handle": "Needs a limit set by your project (what may run unasked), which LoomAI does not have yet.",
}


def _assistant_settings() -> dict:
    from app import settings_manager

    return settings_manager.get_assistant_settings() or {}


def _model_tier(model: str | None) -> str | None:
    """The capability tier of the selected model, or None when it is unknown.

    None gets the lowest model ceiling, the same rule the gate applies.
    """
    if not model:
        return None
    try:
        from app.chat_context import get_model_profile

        bare = model.split(":")[-1] if ":" in model else model
        return str(get_model_profile(bare).get("tier") or "") or None
    except Exception:
        logger.debug("Could not profile model for the mode bar", exc_info=True)
        return None


def _mode_status(model: str | None) -> dict:
    current = policy.bundle()
    levels = current.levels
    if current.load_error is not None or levels is None:
        return {"ok": False, "enforcing": gate.enforcing(), "modes": [], "default_mode": None}
    tier = _model_tier(model)
    explained = gate.explain_level(gate.saved_mode(), levels, model_tier=tier)
    modes = []
    for name, level in levels.modes.items():
        effective = gate.explain_level(name, levels, model_tier=tier)
        modes.append({
            "id": name,
            "label": MODE_LABELS.get(name, name),
            "level": level,
            "effective_level": effective["level"],
            "capped_by": effective["capped_by"],
            "available": name not in UNAVAILABLE_MODES,
            "unavailable_reason": UNAVAILABLE_MODES.get(name, ""),
        })
    assistant = _assistant_settings()
    # Guide me always explains every step (spec 02 §3); elsewhere it is the user's switch.
    explain = explained["mode"] == "guide" or bool(assistant.get("explain_steps", False))
    return {
        "ok": True,
        "enforcing": gate.enforcing(),
        "explain_steps": explain,
        "explain_steps_locked": explained["mode"] == "guide",
        "guide_offered": bool(assistant.get("guide_offered", False)),
        "default_mode": levels.default_mode,
        "label": MODE_LABELS.get(explained["mode"], explained["mode"]),
        **explained,
        "modes": modes,
    }


@router.get("/api/policy/mode")
async def get_mode(model: str | None = None) -> dict:
    """The saved mode, the level it gives with the selected model, and why."""
    return _mode_status(model)


class ModeUpdate(BaseModel):
    mode: str | None = None
    explain_steps: bool | None = None
    # The one-time "Guide me" offer was answered, either way.
    guide_offered: bool | None = None


@router.put("/api/policy/mode")
async def put_mode(body: ModeUpdate, model: str | None = None) -> dict:
    """Save the mode, the explain switch or the offer flag. The user sets them in the LoomAI window; an agent cannot.

    A chat turn binds its level when it starts, so a change applies from the
    next turn and never raises the level of a turn in progress.
    """
    if is_agent_request():
        raise HTTPException(status_code=403, detail={
            "code": "agent_cannot_set_mode",
            "message": "The mode is set by the user in the LoomAI window, not by an agent.",
        })
    if body.mode is not None:
        levels = policy.bundle().levels
        if levels is None:
            raise HTTPException(status_code=503, detail={
                "code": "policy_not_loaded",
                "message": "The policy bundle did not load, so no mode can be chosen.",
            })
        if body.mode not in levels.modes:
            raise HTTPException(status_code=400, detail={
                "code": "unknown_mode",
                "message": f"mode must be one of: {', '.join(levels.modes)}",
            })
        if body.mode in UNAVAILABLE_MODES:
            raise HTTPException(status_code=409, detail={
                "code": "mode_unavailable",
                "message": UNAVAILABLE_MODES[body.mode],
            })
    from app import settings_manager

    settings = settings_manager.load_settings()
    assistant = settings.setdefault("ai", {}).setdefault("assistant", {})
    if body.mode is not None:
        assistant["mode"] = body.mode
    if body.explain_steps is not None:
        assistant["explain_steps"] = body.explain_steps
    if body.guide_offered is not None:
        assistant["guide_offered"] = body.guide_offered
    settings_manager.save_settings(settings)
    return _mode_status(model)


def _row(row_id: str, title: str, status: str, summary: str, details: list[str] | None = None,
         enforced_by: str = "") -> dict:
    return {"id": row_id, "title": title, "status": status, "summary": summary,
            "details": details or [], "enforced_by": enforced_by}


def _protection_rows(model: str | None) -> list[dict]:
    from app import settings_manager
    from app.chat_intent import DESTRUCTIVE_TOOLS

    current = policy.bundle()
    loaded = current.load_error is None
    rows = []

    mode = _mode_status(model)
    if mode.get("ok"):
        caps = [
            {"rulebook": "the rulebook's phase cap", "environment": f"the {c['value']} environment",
             "model": f"the {c['value']} model tier"}.get(c["kind"], c["kind"]) + f" ({c['level']})"
            for c in mode["capped_by"]
        ]
        details = [f"Lowered by {', '.join(caps)}."] if caps else []
        details.append("A change applies from the next message, never to a turn in progress.")
        rows.append(_row(
            "mode", "Mode and level",
            IN_FORCE if gate.enforcing() else NOT_IN_FORCE,
            f"{mode['label']}: level {mode['level']}"
            + ("" if gate.enforcing() else ". The gate records what it would do; it does not stop or pause calls yet."),
            details, "LoomAI gate (app/policy/gate.py)",
        ))
    else:
        rows.append(_row("mode", "Mode and level", UNKNOWN, "The level table did not load.",
                         enforced_by="LoomAI gate"))

    declared = {surface: len(current.tools.get(surface, {})) for surface in policy.SURFACES}
    rows.append(_row(
        "rules", "Rulebook",
        IN_FORCE if loaded else NOT_IN_FORCE,
        (f"Version {current.version}, {declared['chat']} assistant tools and {declared['harness']} "
         "coding-agent tools declared. A tool without a declaration does not load.")
        if loaded else "The rulebook did not load, so the assistant offers no tools.",
        [f"Bundle {current.hash[:19]}", "One layer, shipped with LoomAI. Changes need two reviewers."],
        "LoomAI backend (app/policy/effects.yaml, levels.yaml)",
    ))

    enforcing = gate.enforcing()
    if enforcing:
        rows.append(_row(
            "confirm", "Typed confirmation",
            NOT_IN_FORCE,
            "Replaced by approval buttons while the gate enforces: typed text never approves a call.",
            [], "LoomAI assistant (app/assistant_consent.py)",
        ))
    else:
        rows.append(_row(
            "confirm", "Typed confirmation",
            IN_FORCE,
            "Submitting and deleting run only after you ask for it in your own words.",
            [f"Covers: {', '.join(sorted(DESTRUCTIVE_TOOLS))}.",
             "Commands on nodes, file writes and scripts do not ask yet."],
            "LoomAI assistant (app/assistant_consent.py)",
        ))

    cap = settings_manager.get_max_slice_lease_hours()
    rows.append(_row(
        "lease_cap", "Agent lease limit",
        IN_FORCE if cap else NOT_IN_FORCE,
        f"Slices an agent submits or renews are capped at {cap} hours." if cap
        else "Off: agents can request any lease FABRIC allows.",
        ["Applies to the assistant and to coding agents that use LoomAI's tools, not to what you do yourself."],
        "LoomAI backend (fabric.slice_policy.max_lease_hours)",
    ))

    rows.extend(_agent_rows(enforcing))
    rows.append(_approvals_row(enforcing))
    rows.append(_receipts_row())
    return rows


def _agent_rows(enforcing: bool) -> list[dict]:
    """The credential boundary and how coding agents' LoomAI calls are checked."""
    from app.agent_boundary import boundary_on
    from app.harness_config import _command_approval_enabled

    boundary = boundary_on()
    rows = [_row(
        "boundary", "Credential boundary",
        IN_FORCE if boundary else NOT_IN_FORCE,
        "Coding agents run as a separate user that cannot read your FABRIC token, keys or settings."
        if boundary else
        "Off: coding agents run as you, with your FABRIC token and keys, and can run any command in the container.",
        ["Requests are identified by the user that owns the connection, not by headers the agent sends.",
         "Agents cannot open terminals or change settings."] if boundary else
        ["Turned on per deployment with LOOMAI_AGENT_BOUNDARY=1."],
        "LoomAI container (app/agent_boundary.py)" if boundary else "",
    )]

    details = []
    if enforcing:
        status = IN_FORCE
        summary = ("Their LoomAI API calls go through the gate: a call it asks about waits for your "
                   "approval in the title bar or with `loomai approvals`.")
    elif boundary:
        status = IN_FORCE
        summary = ("The gate stops their commands and undeclared calls until you approve them; "
                   "other LoomAI API calls are recorded, not stopped.")
    else:
        status = ADVISORY
        summary = "The gate records their LoomAI API calls but does not stop them."
    if not boundary:
        details.append("Without the credential boundary they can also reach FABRIC directly with your "
                       "token, bypassing the gate. Agent tokens close this (WARP phase 3).")
    details.append("Each harness asks before running a shell command." if _command_approval_enabled()
                   else "Harness command approval is off: shell commands run without asking.")
    rows.append(_row("coding_agents", "Coding agents", status, summary, details,
                     "LoomAI REST gate (app/rest_gate.py)"))
    return rows


def _approvals_row(enforcing: bool) -> dict:
    if enforcing:
        return _row(
            "approvals", "Approval by button",
            IN_FORCE,
            "A call the gate asks about waits for Approve or Deny; Approve runs that exact call once.",
            ["An approval covers one call with those arguments, is spent by the session that asked, and expires."],
            "LoomAI backend (app/approvals.py)",
        )
    return _row(
        "approvals", "Approval by button",
        NOT_IN_FORCE,
        "Off: confirmation is still typed. Buttons are used when the gate enforces "
        "(ai.assistant.gate_enforcing).",
        [], "",
    )


def _receipts_row() -> dict:
    from app import record_anchor

    anchored = bool(record_anchor.anchor_url())
    if anchored:
        return _row(
            "receipts", "Receipts",
            IN_FORCE,
            "Every assistant call and every agent API call is recorded before and after in a hash-linked "
            "log, and each row's hash is sent outside the container.",
            ["A change runs only once its own record is outside the container.",
             "Not covered: what agents do in the shell or straight to FABRIC."],
            "LoomAI recorder (app/recorder.py, app/record_anchor.py)",
        )
    return _row(
        "receipts", "Receipts",
        ADVISORY,
        "Calls are recorded in a hash-linked log, but only inside the container, so anyone who can "
        "write there could rewrite it.",
        ["Anchored outside the container in a hub pod, or with ai.record.anchor_url."],
        "LoomAI recorder (app/recorder.py)",
    )


@router.get("/api/protection")
async def get_protection(model: str | None = None) -> dict:
    """The protection view: the guardrails in place, who enforces each, and whether it is in force."""
    return {
        "checked_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "enforcing": gate.enforcing(),
        "rows": _protection_rows(model),
    }
