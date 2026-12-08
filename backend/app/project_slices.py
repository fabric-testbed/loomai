"""Read-only access to slices other project members created.

When ``fabric.show_project_slices`` is on, the slice list also shows the
current project's slices owned by other members. Those slices are kept out of
the name-keyed slice registry and draft store on purpose: a teammate's slice
can share a name with one of the user's own, and the registry keys by name.
They are identified by FABRIC UUID only and are never modified from LoomAI.

SSH-based features (terminal, file manager, tunnels, web proxy) work on them
when the owner has added the user's slice public key to the VM:
:func:`lookup_fabric_slice` falls back to a project-scope lookup by UUID.
"""

from __future__ import annotations

import logging
import os
import re
import threading
from typing import Any

from fastapi import HTTPException

from app.settings_manager import get_show_project_slices

logger = logging.getLogger(__name__)

_UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I
)

# uuid -> summary row of the last listing that included it
_shared: dict[str, dict[str, Any]] = {}
_shared_lock = threading.Lock()

READ_ONLY_MESSAGE = (
    "This slice belongs to another project member and is read-only in LoomAI. "
    "Only its owner can modify, renew or delete it."
)
SSH_KEY_HINT = (
    "This slice belongs to {owner}. SSH, file transfer and tunnels only work "
    "if the owner has added your slice public key to the VM's "
    "~/.ssh/authorized_keys. Ask them to add it."
)


class SliceReadOnlyError(PermissionError):
    """A write or automation path reached another project member's slice.

    ``app.error_handler`` turns it into HTTP 403 ``SLICE_READ_ONLY``.
    """

    def __init__(self, slice_id: str = ""):
        super().__init__(READ_ONLY_MESSAGE)
        self.slice_id = slice_id


def is_enabled() -> bool:
    try:
        return get_show_project_slices()
    except Exception:
        logger.debug("Could not read show_project_slices", exc_info=True)
        return False


def looks_like_uuid(value: str) -> bool:
    return bool(value) and bool(_UUID_RE.match(value))


def list_shared_sync(mgr: Any, current_pid: str, own_ids: set[str]) -> list[dict[str, Any]]:
    """List the project's slices that are not the caller's own.

    ``own_ids`` comes from the ``as_self=True`` listing, so ownership is
    decided by FABRIC rather than by comparing emails or user ids.
    """
    dtos = mgr.list_slices(
        exclude_states=["Dead", "Closing"],
        graph_format="NONE",
        as_self=False,
        limit=200,
        return_fmt="dto",
    )
    rows: list[dict[str, Any]] = []
    for d in dtos:
        sid = getattr(d, "slice_id", "") or ""
        if not sid or sid in own_ids:
            continue
        if current_pid and (getattr(d, "project_id", "") or "") != current_pid:
            continue
        rows.append({
            "name": getattr(d, "name", "") or "",
            "id": sid,
            "state": getattr(d, "state", "") or "",
            "lease_end": getattr(d, "lease_end_time", "") or "",
            "has_errors": False,
            "owned": False,
            "read_only": True,
            "owner_email": getattr(d, "owner_email", "") or "",
        })
    with _shared_lock:
        _shared.clear()
        _shared.update({r["id"]: r for r in rows})
    return rows


def shared_info(slice_id: str) -> dict[str, Any] | None:
    """Return the cached listing row for a teammate's slice, if known."""
    if not slice_id:
        return None
    with _shared_lock:
        row = _shared.get(slice_id)
        return dict(row) if row else None


def forget_all() -> None:
    with _shared_lock:
        _shared.clear()


def ensure_own_slice(slice_name: str) -> None:
    """Refuse automation (recipes, boot config, execute, reboot) up front.

    Call before starting work, in particular before returning a streaming
    response, so the client gets a 403 rather than a stream that fails later.
    """
    if shared_info(slice_name):
        raise SliceReadOnlyError(slice_name)


def ensure_writable(slice_id: str) -> None:
    """Raise 403 when ``slice_id`` is a teammate's slice."""
    if shared_info(slice_id):
        raise HTTPException(status_code=403, detail={
            "code": "SLICE_READ_ONLY",
            "message": READ_ONLY_MESSAGE,
            "slice_id": slice_id,
        })


def get_shared_slice_obj(fablib: Any, slice_id: str):
    """Fetch a teammate's slice by UUID within the current project.

    Deliberately bypasses ``fablib.get_slice()``: FABlib caches every slice it
    fetches by *name* and serves later name lookups from that cache without
    re-checking ownership. A teammate's slice named like one of the user's own
    would then answer ``get_slice(name=...)`` for the user's slice, and a
    delete/renew/modify resolved by name would act on the teammate's slice.
    The object built here never enters FABlib's cache.
    """
    if not is_enabled():
        raise LookupError("Project slices are not enabled")
    if not looks_like_uuid(slice_id):
        raise LookupError(f"Not a slice UUID: {slice_id}")
    from fabrictestbed_extensions.fablib.slice import Slice

    pid = os.environ.get("FABRIC_PROJECT_ID", "")
    if pid:
        fablib.set_project_id(pid)
    dtos = fablib.get_manager().list_slices(
        exclude_states=[],
        slice_id=slice_id,
        as_self=False,
        limit=200,
        return_fmt="dto",
    )
    dtos = [d for d in dtos if (getattr(d, "slice_id", "") or "") == slice_id]
    if len(dtos) != 1:
        raise LookupError(f"Project slice not found: {slice_id}")
    if pid and (getattr(dtos[0], "project_id", "") or "") not in ("", pid):
        raise LookupError(f"Slice {slice_id} is not in the current project")
    slice_obj = Slice(fablib_manager=fablib, sm_slice=dtos[0], user_only=False)
    slice_obj.update_topology()
    try:
        slice_obj.update_slivers()
    except Exception:
        logger.warning("Could not load slivers for project slice %s", slice_id, exc_info=True)
    return slice_obj


def lookup_fabric_slice(fablib: Any, slice_name: str, *, allow_shared: bool = False):
    """Resolve a submitted slice for SSH-based access.

    Order: the user's own slice by registry UUID, then by name. Only with
    ``allow_shared`` (interactive access the owner granted by authorizing the
    user's key: terminal, file transfer, tunnels, web proxy) does it fall back
    to a teammate's slice, by UUID or by a name unique among teammates.
    Automation (recipes, boot config, remote execute, reboot) never does, and
    a teammate's slice is refused with :class:`SliceReadOnlyError` there.
    ``slice_name`` is whatever the route received after ``resolve_slice_name``:
    a registry name, or an unregistered UUID.
    """
    from app.slice_registry import get_slice_uuid

    if not allow_shared and shared_info(slice_name):
        raise SliceReadOnlyError(slice_name)

    uuid = get_slice_uuid(slice_name)
    if uuid and not uuid.startswith("draft-"):
        try:
            return fablib.get_slice(slice_id=uuid)
        except Exception:
            logger.debug("Own lookup by UUID %s failed", uuid, exc_info=True)
    try:
        return fablib.get_slice(slice_name)
    except Exception as own_exc:
        if allow_shared and is_enabled():
            shared_id = _shared_id_for(slice_name)
            if shared_id:
                try:
                    return get_shared_slice_obj(fablib, shared_id)
                except Exception:
                    logger.debug("Project lookup of %s failed", slice_name, exc_info=True)
        raise own_exc


def _shared_id_for(slice_name: str) -> str:
    """UUID of the teammate slice ``slice_name`` refers to, or ''.

    A UUID is taken as is. A name resolves only when exactly one listed
    teammate slice has it (callers already found no own slice by that name).
    """
    if looks_like_uuid(slice_name):
        return slice_name
    with _shared_lock:
        ids = [sid for sid, row in _shared.items() if row.get("name") == slice_name]
    return ids[0] if len(ids) == 1 else ""


def ssh_failure_hint(slice_name: str, exc: BaseException) -> str:
    """Explain an SSH auth failure on a teammate's slice; '' otherwise."""
    info = shared_info(slice_name) or shared_info(_shared_id_for(slice_name))
    if not info:
        return ""
    text = f"{type(exc).__name__}: {exc}".lower()
    if not any(t in text for t in ("authentication", "permission denied", "auth")):
        return ""
    return SSH_KEY_HINT.format(owner=info.get("owner_email") or "another project member")
