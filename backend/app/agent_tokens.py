"""Agent tokens: an agent's FABRIC calls run under a token the Orchestrator limits.

WARP phase 2, minimal agent token (secure-agents spec 05 A4). When the setting
``fabric.agent_tokens.enabled`` is on, every Orchestrator call made for an agent
(see :mod:`app.request_actor`) carries an agent token from the Credential
Manager (``POST /credmgr/tokens/create_agent``) instead of the user's token.
The Orchestrator then:

- lets the token reach only the slices in its scope: ``new`` (slices this token
  creates) and the slices LoomAI agents created earlier, and
- counts the call as ``actor="agent"`` in its request metrics, which, unlike the
  ``X-LoomAI-Actor`` header, is not self-declared.

A user's existing slices are out of an agent's reach until a per-slice grant
exists (not built yet).

The token is minted only when an Orchestrator call is actually made, through
fabrictestbed's ``orchestrator_token`` and ``create_agent_token`` (2.1.2rc1), and reused until the user's
token changes or it is about to expire; an agent token never outlives the
user's token it was minted from. With the setting on, a call that cannot get an
agent token fails: it is never sent with the user's token instead.

Each new slice id that an agent token creates is saved to
``agent_slices.json`` in the settings directory, so the next agent token,
which has a new ``jti`` and so loses ``new``'s link to it, still reaches it.
The Orchestrator accepts at most 100 entries in a scope; past that the oldest
recorded slices drop out.

Not covered: an agent that calls FABlib directly with the user's token file
(a weave script, a coding harness), as with ``request_actor``.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import threading
import time
from contextlib import contextmanager, nullcontext
from typing import ContextManager, Iterable, Iterator, List, Optional


logger = logging.getLogger(__name__)

NEW = "new"
MAX_SCOPE = 100          # Credential Manager limit on agent_scope.slices
LIFETIME_HOURS = 4       # requested; the CM caps it at the user's token expiry
RENEW_MARGIN_S = 120     # mint a fresh token when the cached one has less left
SLICES_FILE = "agent_slices.json"
COMMENT = "LoomAI agent token (WARP minimal agent token)"


class AgentTokenError(RuntimeError):
    """An agent FABRIC call could not get an agent token, so it is not made."""


_lock = threading.Lock()
_cache: dict = {}        # parent_hash, token, exp
_installed = False


# ---------------------------------------------------------------- settings

def enabled() -> bool:
    """``fabric.agent_tokens.enabled``; off unless set."""
    try:
        from app import settings_manager
        settings = settings_manager._get_settings()     # cached; save_settings refreshes it
        return bool(settings.get("fabric", {}).get("agent_tokens", {}).get("enabled", False))
    except Exception:
        logger.debug("agent token setting unreadable; treating as off", exc_info=True)
        return False


def _slices_path() -> str:
    from app import settings_manager
    return os.path.join(settings_manager.get_settings_dir(), SLICES_FILE)


# ---------------------------------------------------------------- agent-created slices
#
# Each record is {"id": slice id, "project": project uuid}. The Orchestrator
# lists and scopes slices per project (the token's), so pruning and the scope
# only ever look at the records of the token's project: after a project switch
# the other project's slices are left alone, not taken for dead. Records from
# before the project was kept have project None; they are never pruned and are
# put in every project's scope (the Orchestrator ignores what is not in the
# token's project).

#: Records kept in all; the scope takes the newest 99 of the token's project
MAX_RECORDED = 500


def _token_project(token: Optional[str]) -> Optional[str]:
    """The project a FABRIC token is for (its first project), read without verifying it."""
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        projects = json.loads(base64.urlsafe_b64decode(payload)).get("projects") or []
        uuid = projects[0].get("uuid") if projects else None
        return str(uuid) if uuid else None
    except Exception:
        return None


def _entries() -> List[dict]:
    try:
        with open(_slices_path()) as f:
            data = json.load(f)
    except FileNotFoundError:
        return []
    except Exception:
        logger.warning("agent slice list unreadable; agents keep only slices they create next",
                       exc_info=True)
        return []
    entries = []
    for item in data.get("slices", []):
        if isinstance(item, str) and item:
            entries.append({"id": item.lower(), "project": None})
        elif isinstance(item, dict) and item.get("id"):
            entries.append({"id": str(item["id"]).lower(), "project": item.get("project") or None})
    return entries


def _write_entries(entries: List[dict]) -> None:
    path = _slices_path()
    tmp = f"{path}.tmp"
    with open(tmp, "w") as f:
        json.dump({"slices": entries[-MAX_RECORDED:]}, f)
    os.replace(tmp, path)


def agent_slices(project: Optional[str] = None) -> List[str]:
    """Slice ids LoomAI agents created under agent tokens, oldest first.

    With ``project``, only that project's (and those recorded without a project).
    """
    return [e["id"] for e in _entries()
            if project is None or e["project"] in (project, None)]


def record_agent_slices(slice_ids: Iterable[str], project: Optional[str] = None) -> None:
    """Remember slices an agent token created, so later agent tokens keep reaching them.

    ``project`` defaults to the project of the user's current token.
    """
    new_ids = [str(s).lower() for s in slice_ids if s]
    if not new_ids:
        return
    if project is None:
        try:
            project = _token_project(_user_token())
        except Exception:
            project = None
    with _lock:
        entries = _entries()
        known = {e["id"] for e in entries}
        entries += [{"id": s, "project": project} for s in dict.fromkeys(new_ids) if s not in known]
        _write_entries(entries)


#: States in which a recorded slice is gone for good
GONE_STATES = ["Dead", "Closing"]
#: One page of the Orchestrator's slice list; with this many live slices pruning is skipped
LIST_LIMIT = 200


def prune_agent_slices(user_token: str) -> None:
    """Drop recorded slices of the token's project that are no longer live (deleted, or expired).

    One Orchestrator call under the user's token: the project's slices that are
    not Dead or Closing. A record of that project not among them is gone and
    only uses up a place in the scope. Records of other projects, and records
    without a project, are not touched: the call cannot see them. If the call
    fails, or a full page comes back (the list might be incomplete), nothing
    is dropped.
    """
    project = _token_project(user_token)
    if not project:
        return
    candidates = {e["id"] for e in _entries() if e["project"] == project}
    if not candidates:
        return
    try:
        from fabrictestbed.external_api.client_headers import orchestrator_token
        # Under the user's token, not the agent token: this runs while an agent token is being
        # minted, and an agent-token lookup here would recurse
        with orchestrator_token(user_token):
            dtos = _manager().list_slices(id_token=user_token, exclude_states=GONE_STATES,
                                          graph_format="NONE", as_self=True, limit=LIST_LIMIT,
                                          return_fmt="dto")
    except Exception:
        logger.warning("Could not check agent-created slices for removal; keeping them", exc_info=True)
        return
    if len(dtos) >= LIST_LIMIT:
        return
    live = {str(d.slice_id).lower() for d in dtos if getattr(d, "slice_id", None)}
    gone = candidates - live
    if gone:
        with _lock:
            _write_entries([e for e in _entries() if not (e["project"] == project and e["id"] in gone)])
        logger.info("Dropped %d agent-created slice(s) that are no longer live", len(gone))


# ---------------------------------------------------------------- minting

def _exp(token: str) -> float:
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        return float(json.loads(base64.urlsafe_b64decode(payload)).get("exp", 0))
    except Exception:
        return 0.0


def _manager():
    from app.fablib_manager import get_fablib
    return get_fablib().get_manager()


def _user_token() -> str:
    return _manager().ensure_valid_id_token()


def _mint(user_token: str) -> str:
    """Mint through FABlib's manager (fabrictestbed >= 2.1.2rc1 ``create_agent_token``)."""
    prune_agent_slices(user_token)
    # The token's project only (the Orchestrator scopes per project), newest 99 with "new"
    scope = [NEW] + agent_slices(_token_project(user_token))[-(MAX_SCOPE - 1):]
    try:
        token = _manager().create_agent_token(slices=scope, lifetime_hours=LIFETIME_HOURS,
                                              comment=COMMENT, id_token=user_token)["id_token"]
    except Exception as e:
        raise AgentTokenError(f"Could not get an agent token from the Credential Manager: {e}") from e
    logger.info("Minted an agent token for %d agent-created slice(s)", len(scope) - 1)
    return token


def current_token() -> str:
    """The agent token for the user's current token, minted if needed. Raises AgentTokenError."""
    try:
        user_token = _user_token()
    except Exception as e:
        raise AgentTokenError(f"No FABRIC token to mint an agent token from: {e}") from e
    parent_hash = hashlib.sha256(user_token.encode()).hexdigest()
    with _lock:
        if (_cache.get("parent_hash") == parent_hash
                and _cache.get("exp", 0) - time.time() > RENEW_MARGIN_S):
            return _cache["token"]
    token = _mint(user_token)
    with _lock:
        _cache.update(parent_hash=parent_hash, token=token, exp=_exp(token))
    return token


# ---------------------------------------------------------------- hooks

AGENT_CACHE_PREFIX = "agent::"


def cache_key(key: str) -> str:
    """Key for LoomAI's FABRIC cache (``fabric_call_manager``) for the current request.

    With agent tokens on, an agent's FABRIC results come from the Orchestrator
    under the agent token and differ from the user's (fewer slices), so they
    are cached apart: an agent is never served what was fetched with the
    user's token, and the user never sees an agent's narrower view.
    """
    if active_for_request():
        return AGENT_CACHE_PREFIX + key
    return key


def active_for_request() -> bool:
    """True when the current request is an agent's and agent tokens are on: its FABRIC
    results then cover only the slices in the agent token's scope."""
    from app.request_actor import is_agent_request
    return is_agent_request() and enabled()


def orchestrator_context() -> ContextManager[None]:
    """For an agent request: Orchestrator calls inside the block use the agent token."""
    if not enabled():
        return nullcontext()
    try:
        from fabrictestbed.external_api.client_headers import orchestrator_token
    except ImportError:
        # The setting is on but this fabrictestbed cannot apply it: fail closed.
        return _refuse()
    return orchestrator_token(current_token)


@contextmanager
def _refuse() -> Iterator[None]:
    raise AgentTokenError("Agent tokens are on, but fabrictestbed lacks orchestrator_token (needs 2.1.2)")
    yield  # pragma: no cover


def install() -> None:
    """Record the slices created under agent tokens (wraps FabricManagerV2.create_slice once)."""
    global _installed
    if _installed:
        return
    try:
        from fabrictestbed.fabric_manager_v2 import FabricManagerV2
        from fabrictestbed.external_api.client_headers import get_orchestrator_token
    except ImportError:
        return
    original = FabricManagerV2.create_slice

    def create_slice(self, *args, **kwargs):
        slivers = original(self, *args, **kwargs)
        try:
            # Under an agent token (the cached one: it was just used for this create)
            if get_orchestrator_token() is not None:
                ids = []
                for s in slivers or []:
                    sid = s.get("slice_id") if isinstance(s, dict) else getattr(s, "slice_id", None)
                    if sid:
                        ids.append(sid)
                record_agent_slices(ids)
        except Exception:
            logger.warning("Could not record an agent-created slice; a later agent token will not "
                           "reach it", exc_info=True)
        return slivers

    create_slice.__wrapped__ = original
    FabricManagerV2.create_slice = create_slice
    _installed = True
