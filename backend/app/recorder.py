"""The recorder: a hash-chained audit log of every assistant tool dispatch.

WARP phase 1, "receipts" (secure-agents spec 04 §4.1). One JSONL file per
chat session, ``{settings dir}/record/{session}/audit.jsonl``:

- before a call runs, an **intent** row (``result`` null), so a call that
  crashes or hangs still left a trace;
- after it, an **outcome** row with the result's status, size and hash
  (never the result text);
- a call the gate stopped (denied, waiting for approval, not valid) gets one
  row with its decision and ``not_run`` or ``waiting``: the fact, not content.

Each row carries ``seq``, the previous row's hash (``prev``) and its own
``row_hash`` over every other field, so editing, dropping or reordering a row
breaks the chain; ``verify`` checks it. The rows join to telemetry and to the
Orchestrator by ``op_id`` (sent as ``X-LoomAI-Op-Id`` on FABRIC calls) and to
the span by ``trace_id``.

The recorder is backend code, not a tool: nothing the model calls writes to
it, and the file tools refuse paths under the record directory.

Each row's hash is sent outside the container when ``ai.record.anchor_url``
is set (``app.record_anchor``); without it, code in the container can still
rewrite the whole file and its chain. Not covered yet (spec 04 §4.1): raw
results under ``raw/``, the actor's model and route tier, and calls made by
coding agents through the REST routes. If an intent row cannot be written, a
call with effects beyond reading is not run (a missing record counts as a
failed check); reads still run.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
import time
from typing import Any, Iterable, Optional

logger = logging.getLogger(__name__)

RECORD_SUBDIR = "record"
AUDIT_FILE = "audit.jsonl"
NO_SESSION = "no-session"
ARGS_KEPT = 4000          # characters of canonical arguments kept in a row; the hash covers all
GENESIS = "sha256:" + "0" * 64

_lock = threading.Lock()
_tails: dict[str, tuple[int, str]] = {}   # path -> (last seq, last row_hash)


class RecordError(RuntimeError):
    """A row could not be written."""


# ---------------------------------------------------------------- paths

def record_root() -> str:
    from app import settings_manager
    return os.path.join(settings_manager.get_settings_dir(), RECORD_SUBDIR)


def _safe_session(session: str | None) -> str:
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", (session or "").strip())[:128].strip(".")
    return safe or NO_SESSION


def audit_path(session: str | None) -> str:
    return os.path.join(record_root(), _safe_session(session), AUDIT_FILE)


def is_protected(path: str) -> bool:
    """True when writing or deleting ``path`` would touch the record."""
    try:
        root = os.path.realpath(record_root())
        target = os.path.realpath(path)
    except Exception:
        return True
    return target == root or target.startswith(root + os.sep) or root.startswith(target + os.sep)


# ---------------------------------------------------------------- hashing

def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def _sha(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8", "ignore")).hexdigest()


def row_hash(row: dict) -> str:
    return _sha(_canonical({k: v for k, v in row.items() if k != "row_hash"}))


# ---------------------------------------------------------------- writing

def _tail(path: str) -> tuple[int, str]:
    if path in _tails:
        return _tails[path]
    seq, last = 0, GENESIS
    try:
        with open(path, "rb") as f:
            for line in f:
                line = line.strip()
                if line:
                    row = json.loads(line)
                    seq, last = int(row["seq"]), row["row_hash"]
    except FileNotFoundError:
        pass
    _tails[path] = (seq, last)
    return seq, last


def append(session: str | None, fields: dict) -> dict:
    """Append one row to the session's chain and return it. Raises RecordError."""
    path = None
    try:
        path = audit_path(session)
        with _lock:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            seq, prev = _tail(path)
            row = {"seq": seq + 1, "prev": prev, "ts": time.time(),
                   "session": _safe_session(session), **fields}
            row["row_hash"] = row_hash(row)
            with open(path, "a", encoding="utf-8") as f:
                f.write(_canonical(row) + "\n")
                f.flush()
                os.fsync(f.fileno())
            _tails[path] = (row["seq"], row["row_hash"])
            return row
    except Exception as exc:
        if path:
            _tails.pop(path, None)
        raise RecordError(f"Could not write the audit record: {type(exc).__name__}") from exc


def call_fields(*, op_id: str, trace_id: str | None, tool: str, arguments: dict,
                decision: Any, approval_id: str | None, enforcing: bool, surface: str = "chat") -> dict:
    """The fields of a dispatch row that do not depend on the result."""
    from app import policy
    from app.approvals import resource_id

    canonical = _canonical(arguments or {})
    declaration = policy.effects_for(tool, surface)
    try:
        resource = resource_id(declaration, arguments or {}) if declaration else None
    except Exception:
        resource = None
    return {
        "kind": "dispatch",
        "op_id": op_id,
        "trace_id": trace_id,
        "actor": {"kind": "assistant", "harness": None, "model": None, "route_tier": None},
        "tool": tool,
        "args_canonical": canonical[:ARGS_KEPT],
        "args_truncated": len(canonical) > ARGS_KEPT,
        "args_hash": _sha(canonical),
        "effects": list(getattr(decision, "effects", ()) or ()),
        "level": getattr(decision, "level", None),
        "gate": {"decision": getattr(decision, "decision", None), "rule": getattr(decision, "rule", None),
                 "enforced": bool(enforcing), "approval_id": approval_id},
        "resources": {"resource_id": resource},
        "policy_bundle": policy.bundle_hash() or None,
    }


def result_fields(result: str | None, status: str) -> dict:
    text = result or ""
    return {"status": status, "raw_hash": _sha(text), "bytes": len(text.encode("utf-8", "ignore"))}


def intent(session: str | None, base: dict) -> dict:
    return append(session, {**base, "phase": "intent", "result": None})


def refused(session: str | None, base: dict, result: str | None, status: str,
            approval_id: str | None = None) -> dict:
    """One row for a call the gate stopped: it was not dispatched, so there is no intent row."""
    fields = {**base, "phase": "refused", "result": result_fields(result, status)}
    if approval_id and not fields["gate"].get("approval_id"):
        fields["gate"] = {**fields["gate"], "approval_id": approval_id}
    return append(session, fields)


def outcome(session: str | None, base: dict, result: str | None, status: str,
            approval_id: str | None = None) -> dict:
    fields = {**base, "phase": "outcome", "result": result_fields(result, status)}
    if approval_id and not fields["gate"].get("approval_id"):
        fields["gate"] = {**fields["gate"], "approval_id": approval_id}
    return append(session, fields)


def approval_decision(session: str | None, *, approval_id: str, tool: str, arguments: dict,
                      decision: str, actor: str = "user") -> Optional[dict]:
    """A person's Approve or Deny on a pending approval (the run itself is a dispatch row)."""
    try:
        return append(session, {
            "kind": "approval", "op_id": None, "trace_id": None,
            "actor": {"kind": actor, "harness": None, "model": None, "route_tier": None},
            "tool": tool, "args_hash": _sha(_canonical(arguments or {})),
            "gate": {"decision": decision, "approval_id": approval_id},
            "result": None,
        })
    except RecordError:
        logger.warning("Could not record the %s of approval %s", decision, approval_id, exc_info=True)
        return None


# ---------------------------------------------------------------- reading

def read_rows(session: str | None, after: int = 0, limit: int = 500) -> list[dict]:
    rows = []
    try:
        with open(audit_path(session), encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                row = json.loads(line)
                if int(row.get("seq", 0)) > after:
                    rows.append(row)
                    if len(rows) >= limit:
                        break
    except FileNotFoundError:
        return []
    return rows


def verify_rows(rows: Iterable[dict]) -> dict:
    """Check the chain: sequence, links and each row's hash."""
    prev, expected_seq, count = GENESIS, 1, 0
    for row in rows:
        count += 1
        seq = row.get("seq")
        if seq != expected_seq:
            return {"ok": False, "rows": count - 1, "bad_seq": seq, "reason": f"expected seq {expected_seq}"}
        if row.get("prev") != prev:
            return {"ok": False, "rows": count - 1, "bad_seq": seq, "reason": "prev does not match the row before"}
        if row.get("row_hash") != row_hash(row):
            return {"ok": False, "rows": count - 1, "bad_seq": seq, "reason": "row_hash does not match the row"}
        prev, expected_seq = row["row_hash"], expected_seq + 1
    return {"ok": True, "rows": count, "last_hash": prev if count else None}


def verify(session: str | None) -> dict:
    path = audit_path(session)
    try:
        with open(path, encoding="utf-8") as f:
            rows = []
            for n, line in enumerate(f, 1):
                if not line.strip():
                    continue
                try:
                    rows.append(json.loads(line))
                except json.JSONDecodeError:
                    return {"ok": False, "rows": len(rows), "bad_seq": None,
                            "reason": f"line {n} is not valid JSON"}
    except FileNotFoundError:
        from app import record_anchor
        return {"ok": True, "rows": 0, "last_hash": None, **record_anchor.status(session, 0)}
    result = verify_rows(rows)
    from app import record_anchor
    # Without an anchor (ai.record.anchor_url) the chain is self-attested
    result.update(record_anchor.status(session, len(rows)))
    return result


def sessions() -> list[str]:
    try:
        return sorted(d for d in os.listdir(record_root())
                      if os.path.isfile(os.path.join(record_root(), d, AUDIT_FILE)))
    except FileNotFoundError:
        return []


def reset_cache() -> None:
    """Forget cached chain tails. For tests."""
    with _lock:
        _tails.clear()
