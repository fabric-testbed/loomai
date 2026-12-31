"""The gate's decision: auto, ask or deny for one tool call.

WARP phase 1, item 2, first step. ``decide`` reads the tool's declared effects
and the user's level and returns what the gate would do. It is a pure function
of the policy bundle and the mode: no model output reaches it.

The chat dispatcher records the decision on each call. When the setting
``ai.assistant.gate_enforcing`` is on (``enforcing()``), it also acts on it: a
deny is not run, and an ask waits for the user's Approve button
(``app.approvals``). The setting is off by default while enforcement is new.

Fail closed: an undeclared tool, a bundle that did not load, or any error
inside the decision is a deny. ``decide`` never raises.
"""

from __future__ import annotations

import contextvars
import logging
from dataclasses import dataclass

from app import policy

logger = logging.getLogger(__name__)

AUTO, ASK, DENY = "auto", "ask", "deny"



def enforcing() -> bool:
    """True when the gate stops calls: the setting ``ai.assistant.gate_enforcing``.

    Off unless set to true. While it is off the decision is only recorded, and
    the health endpoint says so, so nobody reads a recorded "ask" as an
    approval that was actually requested.
    """
    try:
        from app import settings_manager

        return settings_manager.get_assistant_settings().get("gate_enforcing") is True
    except Exception:
        logger.debug("gate_enforcing setting unreadable; treating as off", exc_info=True)
        return False

# Names the telemetry spec uses for the same three answers.
TELEMETRY_DECISION = {AUTO: "auto", ASK: "call", DENY: "denied"}

RULE_UNDECLARED = "undeclared-tool"
RULE_NO_BUNDLE = "bundle-not-loaded"
RULE_ERROR = "gate-error"


@dataclass(frozen=True)
class Decision:
    """What the gate decided for one call, and why."""

    decision: str                 # auto | ask | deny
    rule: str                     # the table cell or built-in rule that decided
    mode: str = ""                # the mode in force (after validation)
    level: str = ""               # the effective level (after the ceiling)
    effects: tuple[str, ...] = ()
    asks: tuple[str, ...] = ()    # the effect classes that need approval

    @property
    def telemetry_decision(self) -> str:
        return TELEMETRY_DECISION[self.decision]


def saved_mode() -> str | None:
    """The mode in the user's settings (``ai.assistant.mode``), or None if unset."""
    from app import settings_manager

    return settings_manager.get_assistant_settings().get("mode")


def environment() -> str:
    """Where this backend runs: ``hub`` (a container the hub spawned) or ``local``."""
    from app import telemetry

    return "hub" if telemetry.is_hub_pod() else "local"


def _lowest(levels: list[str]) -> str:
    return min(levels, key=policy.LEVELS.index)


def resolve_level(mode: object, levels: policy.LevelTable, *, model_tier: str | None = None,
                  env: str | None = None) -> tuple[str, str]:
    """Return ``(mode, effective level)``: the lowest of the mode and every ceiling.

    An unset mode is the default. A value that is not a mode is the bundle's
    ``invalid_mode``, the strictest one. The ceilings are ``max_level``, the
    environment's and the model tier's. An unknown model (``model_tier`` None)
    gets the lowest model ceiling, and an unknown environment the lowest
    environment ceiling: a missing fact never raises the level.
    """
    if mode is None or mode == "":
        mode = levels.default_mode
    elif not isinstance(mode, str) or mode not in levels.modes:
        mode = levels.invalid_mode
    candidates = [levels.modes[mode], levels.max_level]
    env = environment() if env is None else env
    candidates.append(levels.environment_ceilings.get(env) or _lowest(list(levels.environment_ceilings.values())))
    if model_tier is None:
        candidates.extend(levels.model_ceilings.values())
    elif model_tier in levels.model_ceilings:
        candidates.append(levels.model_ceilings[model_tier])
    return mode, _lowest(candidates)


def explain_level(mode: object, levels: policy.LevelTable, *, model_tier: str | None = None,
                  env: str | None = None) -> dict:
    """Why the effective level is what it is, for the interface.

    Same inputs and the same answer as ``resolve_level``, plus the ceilings
    that sit below the mode's own level, so the mode chip can say what capped
    it. Content-free: mode names, level ids and ceiling names only.
    """
    env = environment() if env is None else env
    resolved_mode, level = resolve_level(mode, levels, model_tier=model_tier, env=env)
    mode_level = levels.modes[resolved_mode]
    rank = policy.LEVELS.index
    ceilings = [("rulebook", "", levels.max_level)]
    env_ceiling = levels.environment_ceilings.get(env)
    if env_ceiling is None:
        ceilings.append(("environment", "unknown", _lowest(list(levels.environment_ceilings.values()))))
    else:
        ceilings.append(("environment", env, env_ceiling))
    if model_tier is None:
        if levels.model_ceilings:
            ceilings.append(("model", "unknown", _lowest(list(levels.model_ceilings.values()))))
    elif model_tier in levels.model_ceilings:
        ceilings.append(("model", model_tier, levels.model_ceilings[model_tier]))
    return {
        "mode": resolved_mode,
        "mode_level": mode_level,
        "level": level,
        "environment": env,
        "model_tier": model_tier,
        "capped_by": [
            {"kind": kind, "value": value, "level": ceiling}
            for kind, value, ceiling in ceilings
            if rank(ceiling) < rank(mode_level)
        ],
    }


# The level bound for the run in progress: ``(mode, level)``. A chat turn binds
# it once, when it knows its model, and every call in the turn is decided at
# that level, so a setting changed mid-turn cannot raise it.
_bound: contextvars.ContextVar[tuple[str, str] | None] = contextvars.ContextVar("loomai_gate_level", default=None)


def bind_run(model_tier: str | None, mode: object = None) -> tuple[str, str]:
    """Bind the level for this run and return ``(mode, level)``.

    Binding again in the same run can lower the level and never raise it.
    If the level cannot be worked out, the run is bound to the lowest level.
    """
    try:
        levels = policy.bundle().levels
        if levels is None:
            raise policy.PolicyError("no level table")
        resolved_mode, level = resolve_level(saved_mode() if mode is None else mode, levels,
                                             model_tier=model_tier)
        previous = _bound.get()
        if previous is not None and policy.LEVELS.index(previous[1]) <= policy.LEVELS.index(level):
            return previous
        _bound.set((resolved_mode, level))
        return resolved_mode, level
    except Exception as exc:  # fail closed
        logger.error("Could not bind the run's level; bound to the lowest: %s", type(exc).__name__)
        _bound.set(("", policy.LEVELS[0]))
        return "", policy.LEVELS[0]


def unbind_run() -> None:
    """Forget the bound level. For tests."""
    _bound.set(None)


def decide(name: str, surface: str = "chat", mode: object = None, *,
           model_tier: str | None = None, declaration: "policy.ToolEffects | None" = None) -> Decision:
    """Decide one call at the run's bound level.

    Outside a bound run the level is worked out for this call from the saved
    mode and the ceilings. ``mode`` and ``model_tier`` apply only then.
    """
    try:
        current = policy.bundle()
        if current.load_error is not None or current.levels is None:
            return Decision(DENY, RULE_NO_BUNDLE)
        # ``declaration`` is given only for an undeclared REST GET, decided as a read (app.rest_gate)
        declaration = declaration or current.get(name, surface)
        if declaration is None:
            return Decision(DENY, RULE_UNDECLARED)

        bound = _bound.get()
        if bound is not None:
            resolved_mode, level = bound
        else:
            resolved_mode, level = resolve_level(saved_mode() if mode is None else mode, current.levels,
                                                 model_tier=model_tier)
        row = current.levels.rows[level]
        asks = tuple(effect for effect in policy.EFFECT_CLASSES
                     if effect in declaration.effects and row[effect] == ASK)
        if asks:
            return Decision(ASK, f"{level}.{asks[0]}", resolved_mode, level, declaration.effects, asks)
        return Decision(AUTO, f"{level}.auto", resolved_mode, level, declaration.effects)
    except Exception as exc:  # fail closed, whatever went wrong
        logger.error("Gate decision failed for tool %r; treated as a deny: %s", name, type(exc).__name__)
        return Decision(DENY, RULE_ERROR)
