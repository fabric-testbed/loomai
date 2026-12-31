"""Coding agents run as a separate Unix user (credential boundary, WARP spec 05 A2.6).

The combined and hub images create an ``agent`` user with no sudo, sharing the
workspace with the backend's ``fabric`` user through the ``loomai`` group.
With the boundary on (``LOOMAI_AGENT_BOUNDARY=1`` and that user present):

- the root start-up script ``scripts/agent_boundary.sh`` locks the token,
  keys, settings and audit record to ``fabric`` and opens the rest of the
  workspace to the group;
- the backend starts every coding agent (AI terminals, OpenCode web, Aider
  GUI) as the agent user, with only the variables it is given
  (:func:`agent_command`): no FABRIC token, no hub secret;
- requests the agent user's processes open are agents' whatever their headers
  say (:mod:`app.peer_identity`), and may not open a terminal;
- harness configs that carry model keys are written ``0660`` (group
  ``loomai``: the two users) instead of ``0600``, so the agent can read its
  own keys, and each harness's home config is synced as the agent user into
  the agent's home.

Off by default: the image carries the user, and nothing changes until the
deployment sets the variable.
"""

from __future__ import annotations

import logging
import os
import pwd
from functools import lru_cache
from pathlib import Path

logger = logging.getLogger(__name__)

BOUNDARY_ENV = "LOOMAI_AGENT_BOUNDARY"
AGENT_USER_ENV = "LOOMAI_AGENT_USER"
DEFAULT_AGENT_USER = "agent"

# Variables an agent's process gets from the backend's own environment; every
# other one (tokens, hub secrets, the session secret) stays behind.
AGENT_BASE_ENV = ("PATH", "LANG", "LC_ALL", "TZ", "TERM", "LOOMAI_URL", "LOOMAI_BASE_PATH",
                  "FABRIC_STORAGE_DIR", "PYTHONPATH", BOUNDARY_ENV, AGENT_USER_ENV)


def agent_user() -> str:
    return os.environ.get(AGENT_USER_ENV, "").strip() or DEFAULT_AGENT_USER


def _uvicorn_trusts_proxy_headers() -> bool:
    """True when this is a uvicorn server that takes the client address from X-Forwarded-For.

    uvicorn does so by default for loopback peers, which would let an agent's
    local request claim an outside address (app.peer_identity).
    """
    import sys

    if not sys.argv or "uvicorn" not in os.path.basename(sys.argv[0]):
        return False
    return "--no-proxy-headers" not in sys.argv


class BoundaryUnavailable(RuntimeError):
    """The boundary was asked for but cannot be set up: agents must not start."""


class RefusedLink(PermissionError):
    """The backend refused to open a path through a link it must not follow (a 403, not a 500)."""


def requested() -> bool:
    return os.environ.get(BOUNDARY_ENV, "").strip() == "1"


@lru_cache(maxsize=1)
def _agent_pw():
    if not requested():
        return None
    try:
        pw = pwd.getpwnam(agent_user())
    except KeyError:
        logger.error("%s=1 but there is no %r user; coding agents will not start",
                     BOUNDARY_ENV, agent_user())
        return None
    if _uvicorn_trusts_proxy_headers():
        logger.error("%s=1 but uvicorn rewrites the client address from X-Forwarded-For; start it with "
                     "--no-proxy-headers. Coding agents will not start", BOUNDARY_ENV)
        return None
    if pw.pw_uid == 0 or pw.pw_name in ("root", "fabric"):
        logger.error("%s=1 but %r is not a separate unprivileged user; coding agents will not start",
                     BOUNDARY_ENV, agent_user())
        return None
    return pw


def agent_uid() -> int | None:
    """The agent user's uid, or None when the boundary is off."""
    pw = _agent_pw()
    return pw.pw_uid if pw else None


def agent_home() -> str | None:
    pw = _agent_pw()
    return pw.pw_dir if pw else None


def boundary_on() -> bool:
    """True when the boundary is on, whichever of the two users this process is."""
    return agent_uid() is not None


def enabled() -> bool:
    """True when this process starts coding agents as the agent user (it is not that user).

    Raises :class:`BoundaryUnavailable` when the boundary was asked for but
    the agent user is missing or unfit: starting the agent as the backend's
    user instead would fail open.
    """
    uid = agent_uid()
    if uid is None:
        if requested():
            raise BoundaryUnavailable(
                f"{BOUNDARY_ENV}=1 but the agent user {agent_user()!r} is missing or not separate; "
                "coding agents will not start")
        return False
    return os.getuid() != uid


def agent_command(command: list[str], env: dict) -> tuple[list[str], dict]:
    """Wrap *command* to run as the agent user with only *env* and :data:`AGENT_BASE_ENV`.

    ``sudo`` resets the environment; ``--preserve-env`` lets through exactly
    the listed names, so nothing else of the backend's reaches the agent and
    nothing secret goes on argv. Temporary files go under the agent's home,
    not the shared ``/tmp``: ``TMPDIR`` is set on argv through ``env``,
    because the C library drops it from a setuid program's environment, so
    ``--preserve-env`` cannot carry it.
    """
    run_env = {k: os.environ[k] for k in AGENT_BASE_ENV if k in os.environ}
    run_env.update(env)
    run_env.pop("HOME", None)
    run_env.pop("TMPDIR", None)
    names = ",".join(sorted(k for k in run_env if k.replace("_", "").isalnum()))
    argv = ["sudo", "-n", "-H", "-u", agent_user(), f"--preserve-env={names}", "--"]
    home = agent_home()
    if home:
        argv += ["env", f"TMPDIR={os.path.join(home, 'tmp')}"]
    return argv + list(command), run_env


def secret_config_mode() -> int:
    """Mode for a generated harness config that embeds model keys.

    With the boundary on, group ``loomai`` (the backend's and the agent's
    users, nobody else) may read and write it, whoever wrote it last.
    """
    return 0o660 if boundary_on() else 0o600


def set_mode(path: Path | str, mode: int) -> None:
    """chmod, tolerating a file the other user owns.

    With the boundary on, the backend and the agent both write harness files
    in the shared workspace; only the owner may chmod, and the group ACL
    already gives the other one access.
    """
    try:
        os.chmod(path, mode)
    except PermissionError:
        if not boundary_on():
            raise
        logger.debug("Not the owner of %s; leaving its mode", path)


def agent_denied_path(resolved: str, workspace_roots: list[str], *, writable: bool = False) -> bool:
    """Whether a coding agent's request may not touch *resolved* through the backend.

    The backend reads and writes as ``fabric``, so Unix permissions do not
    stop an agent that asks it to (WARP spec 05 A2.1). Denied, on the
    resolved path (a link the agent planted resolves to its target): anything
    outside the workspace roots (``fabric``'s home, ``/etc/loomai``), every
    ``fabric_config`` folder (the hosted one, each per-user one,
    ``FABRIC_CONFIG_DIR``), ``.ssh`` and ``fabric_config.pre-multiuser``;
    and, for a write, what ``fabric`` runs: ``.ai-tools``, ``.git``,
    ``.cache``. Applies to agents whether or not the Unix boundary is on.
    """
    def under(path: str, root: str) -> bool:
        return path == root or path.startswith(root.rstrip(os.sep) + os.sep)

    roots = [os.path.realpath(r) for r in workspace_roots if r]
    if not any(under(resolved, r) for r in roots):
        return True
    protected = []
    env_cfg = os.environ.get("FABRIC_CONFIG_DIR", "").strip()
    if env_cfg:
        protected.append(os.path.realpath(env_cfg))
    for r in roots:
        protected += [os.path.join(r, "fabric_config"), os.path.join(r, "fabric_config.pre-multiuser"),
                      os.path.join(r, ".ssh")]
    if writable:
        for r in roots:
            protected += [os.path.join(r, ".ai-tools"), os.path.join(r, ".git"), os.path.join(r, ".cache")]
    if any(under(resolved, p) for p in protected):
        return True
    parts = resolved.split(os.sep)
    return "fabric_config" in parts or ".ssh" in parts


# --- The backend never follows a link the agent made -----------------------------------------
#
# The backend runs as fabric and opens files in the shared workspace all over
# (artifact metadata, logs, tools, uploads). A symbolic link the agent plants
# there would make any of those opens read or write, as fabric, whatever the
# link points at: the token, a key, .git/config. Links the backend relies on
# (the per-user my_artifacts and fabric_config links) are fabric's own, so the
# rule is simple: with the boundary on, an open() whose path passes through a
# link owned by the agent user is refused. A Python audit hook applies it to
# every open in the backend at once (builtins.open, io.open, os.open).
#
# Limit: the check runs just before the open, so an agent that swaps a file
# for a link in that instant can still win the race. Routes an agent can
# drive avoid most of it (the local-file routes refuse agents outright).

_WATCHED_ROOTS = ("/tmp", "/var/tmp", "/dev/shm")
_hook_state = __import__("threading").local()


def _watched(path: str) -> bool:
    roots = list(_WATCHED_ROOTS)
    work = os.environ.get("FABRIC_STORAGE_DIR", "").strip() or "/home/fabric/work"
    roots += [work, os.path.realpath(work)]
    home = agent_home()
    if home:
        roots.append(home)
    return any(path == r or path.startswith(r.rstrip(os.sep) + os.sep) for r in roots)


# The only links the backend makes in the workspace: the per-user layout's
# top-level fabric_config and my_artifacts (routes/config.py)
_BACKEND_LINKS = ("fabric_config", "my_artifacts")
_PROTECTED_NAMES = ("fabric_config", ".loomai", ".ssh", ".slice-keys")


def _protected_target(real: str) -> bool:
    if real == "/etc/loomai" or real.startswith("/etc/loomai/"):
        return True
    work = os.path.realpath(os.environ.get("FABRIC_STORAGE_DIR", "").strip() or "/home/fabric/work")
    if real.startswith("/home/fabric/") and not (real == work or real.startswith(work + os.sep)):
        return True
    return any(name in real.split(os.sep) for name in _PROTECTED_NAMES)


def refused_link_in(path: str, uid: int) -> str | None:
    """The first link in *path* the backend must not follow, or None.

    Refused: a link the agent user owns; and any other link that resolves
    into a protected place (a ``fabric_config``, ``.loomai``, ``.ssh``,
    ``.slice-keys``, ``/etc/loomai``, fabric's home) unless it is one of the
    backend's own top-level links. The second rule catches a planted link
    whose owner was changed to fabric, by a restart's chown, say.

    ``lstat`` of each prefix follows the links before it and inspects the
    last component, so a link at any depth is found.
    """
    import stat

    work = os.environ.get("FABRIC_STORAGE_DIR", "").strip() or "/home/fabric/work"
    allowed = {os.path.join(work, n) for n in _BACKEND_LINKS}
    allowed |= {os.path.join(os.path.realpath(work), n) for n in _BACKEND_LINKS}
    parts = path.split(os.sep)
    for i in range(2, len(parts) + 1):
        prefix = os.sep.join(parts[:i]) or os.sep
        try:
            st = os.lstat(prefix)
        except OSError:
            return None
        if not stat.S_ISLNK(st.st_mode):
            continue
        if st.st_uid == uid:
            return prefix
        if prefix not in allowed and _protected_target(os.path.realpath(prefix)):
            return prefix
    return None


def agent_link_in(path: str, uid: int) -> str | None:
    """Kept for callers and tests: :func:`refused_link_in`."""
    return refused_link_in(path, uid)


def _audit_open(event: str, args: tuple) -> None:
    if event != "open" or getattr(_hook_state, "busy", False):
        return
    target = args[0] if args else None
    if isinstance(target, int) or target is None:
        return
    try:
        path = os.fsdecode(target)
    except TypeError:
        return
    _hook_state.busy = True
    try:
        path = os.path.normpath(path if os.path.isabs(path) else os.path.join(os.getcwd(), path))
        if not _watched(path):
            return
        uid = agent_uid()
        link = refused_link_in(path, uid) if uid is not None else None
    finally:
        _hook_state.busy = False
    if link:
        logger.warning("Refused to open %s: it goes through %s, a link the backend must not follow", path, link)
        raise RefusedLink(f"refusing to follow {link}: made by the agent or pointing at credentials")


_hook_installed = False


def install_link_guard() -> bool:
    """Install the audit hook in this process when it is the backend with the boundary on."""
    global _hook_installed
    if _hook_installed:
        return True
    try:
        if not enabled():
            return False
    except BoundaryUnavailable:
        return False
    import sys

    sys.addaudithook(_audit_open)
    _hook_installed = True
    logger.info("Credential boundary: the backend will not follow links the agent user made")
    return True
