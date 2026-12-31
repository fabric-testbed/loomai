"""What the chat panel shows for each tool call, built by code (WARP spec 04 §3).

TACT's per-call items, minus the gate decision (``app.policy.gate``):

- ``scope``: where the call acts (read only, the LoomAI draft, files in
  LoomAI, FABRIC, Chameleon, SPHERE, outside FABRIC);
- ``code``: the FABlib a user would write for the same step, for the tools
  that have a FABlib equivalent;
- ``reason``: the model's own account of why it made the call, taken out of
  the arguments before the tool runs. It is the model's narrative and is shown
  as such; no gate reads it;
- ``status`` of the result: ok, failed, timeout or not_run.

None of this comes from the model's text except ``reason``.
"""

from __future__ import annotations

import json
from typing import Any

REASON_ARG = "reason"
REASON_SCHEMA = {
    "type": "string",
    "description": "Optional. One short sentence for the user: why this step, now.",
}
REASON_MAX = 300
INTENT_REASON = "auto-run by pattern"

# Tools that edit a LoomAI draft: nothing is sent to FABRIC until submit.
_DRAFT_TOOLS = frozenset({
    "create_slice", "add_node", "add_component", "add_network", "add_fabnet",
    "remove_node", "remove_network", "update_node", "clone_slice", "load_template",
    "create_composite_slice",
})
# Tools that change files or processes in this LoomAI workspace only.
_LOCAL_TOOLS = frozenset({
    "create_directory", "write_file", "delete_path", "save_as_template", "create_weave",
    "manage_jupyter", "stop_background_run", "run_python_script", "run_jupyter_notebook",
})

SCOPE_LABELS = {
    "read": "read only",
    "draft": "LoomAI draft",
    "local": "LoomAI files",
    "fabric": "FABRIC",
    "chameleon": "Chameleon",
    "sphere": "SPHERE",
    "external": "outside FABRIC",
}


def with_reason_argument(schemas: list[dict]) -> list[dict]:
    """Add the optional ``reason`` argument to every tool schema, in place."""
    for schema in schemas:
        fn = schema.get("function", schema)
        params = fn.setdefault("parameters", {"type": "object", "properties": {}})
        params.setdefault("properties", {}).setdefault(REASON_ARG, dict(REASON_SCHEMA))
    return schemas


def split_reason(arguments: Any) -> tuple[dict, str]:
    """The arguments without ``reason``, and the reason (empty when none given)."""
    if not isinstance(arguments, dict):
        return {}, ""
    args = dict(arguments)
    raw = args.pop(REASON_ARG, "")
    reason = " ".join(raw.split())[:REASON_MAX] if isinstance(raw, str) else ""
    return args, reason


def scope(name: str, effects: list[str] | tuple[str, ...]) -> str:
    """Where a call acts, from its name and declared effect classes."""
    classes = set(effects or ())
    if not classes or classes == {"R"}:
        return "read"
    if "chameleon" in name:
        return "chameleon"
    if "sphere" in name:
        return "sphere"
    if name in _DRAFT_TOOLS:
        return "draft"
    if name in _LOCAL_TOOLS:
        return "local"
    if classes <= {"R", "E"} or name == "create_tunnel":
        return "external"
    return "fabric"


def _lit(value: Any) -> str:
    """A Python literal for an argument value."""
    if isinstance(value, bool):
        return "True" if value else "False"
    if value is None:
        return "None"
    if isinstance(value, (int, float)):
        return repr(value)
    return json.dumps(str(value))


def _kw(args: dict, *pairs: tuple[str, str]) -> str:
    """``key=value`` for each (argument, keyword) present in ``args``."""
    return ", ".join(f"{kw}={_lit(args[arg])}" for arg, kw in pairs if args.get(arg) not in (None, ""))


def _slice(args: dict) -> str:
    return f"slice = fablib.get_slice(name={_lit(args.get('slice_name', ''))})"


def code(name: str, args: dict) -> str:
    """The FABlib for this step, or "" when the tool has no FABlib equivalent."""
    a = args or {}
    node = f"slice.get_node(name={_lit(a.get('node_name', ''))})"
    if name == "list_slices":
        return "fablib.list_slices()"
    if name == "get_slice":
        return f"fablib.get_slice(name={_lit(a.get('slice_name', ''))}).show()"
    if name == "query_sites":
        return "fablib.list_sites()"
    if name == "get_site_hosts":
        return f"fablib.list_hosts(filter_function=lambda h: h['site'] == {_lit(a.get('site_name', ''))})"
    if name == "list_images":
        return "fablib.get_image_names()"
    if name == "create_slice":
        return f"slice = fablib.new_slice(name={_lit(a.get('name', ''))})"
    if name == "add_node":
        kws = _kw(a, ("node_name", "name"), ("site", "site"), ("cores", "cores"), ("ram", "ram"),
                  ("disk", "disk"), ("image", "image"))
        return f"{_slice(a)}\nslice.add_node({kws})"
    if name == "add_component":
        kws = _kw(a, ("model", "model"), ("component_name", "name"))
        return f"{_slice(a)}\n{node}.add_component({kws})"
    if name == "add_fabnet":
        return f"{_slice(a)}\n{node}.add_fabnet(net_type={_lit(a.get('net_type') or 'IPv4')})"
    if name == "add_network":
        kind = str(a.get("type") or "")
        method = "add_l3network" if kind.startswith("FABNet") else "add_l2network"
        return f"{_slice(a)}\nslice.{method}(name={_lit(a.get('network_name', ''))}, interfaces=[...])"
    if name == "remove_node":
        return f"{_slice(a)}\n{node}.delete()"
    if name == "remove_network":
        return f"{_slice(a)}\nslice.get_network(name={_lit(a.get('network_name', ''))}).delete()"
    if name == "update_node":
        lines = [_slice(a), f"n = {node}"]
        if a.get("site"):
            lines.append(f"n.set_site({_lit(a['site'])})")
        cap = _kw(a, ("cores", "cores"), ("ram", "ram"), ("disk", "disk"))
        if cap:
            lines.append(f"n.set_capacities({cap})")
        if a.get("image"):
            lines.append(f"n.set_image({_lit(a['image'])})")
        return "\n".join(lines)
    if name == "submit_slice":
        lease = a.get("lease_hours")
        wait = bool(a.get("wait") or a.get("wait_for_stableok"))
        kws = ", ".join(x for x in (f"lease_in_hours={_lit(lease)}" if lease else "", f"wait={_lit(wait)}") if x)
        return f"{_slice(a)}\nslice.submit({kws})"
    if name == "delete_slice":
        return f"{_slice(a)}\nslice.delete()"
    if name == "renew_slice":
        hours = a.get("hours") or a.get("lease_hours") or (a.get("days") and int(a["days"]) * 24)
        if a.get("end_date"):
            return f"{_slice(a)}\nslice.renew(end_date={_lit(a['end_date'])})"
        return f"{_slice(a)}\nslice.renew(days={_lit(round(hours / 24, 2))})" if hours else f"{_slice(a)}\nslice.renew()"
    if name == "clone_slice":
        return f"# LoomAI copies the topology of {_lit(a.get('slice_name', ''))} into a new draft {_lit(a.get('new_name', ''))}"
    if name == "ssh_execute":
        return f"{_slice(a)}\nstdout, stderr = {node}.execute({_lit(a.get('command', ''))})"
    if name == "write_vm_file":
        return f"{_slice(a)}\n{node}.upload_file(local_file_path, {_lit(a.get('path', ''))})"
    if name == "read_vm_file":
        return f"{_slice(a)}\n{node}.download_file(local_file_path, {_lit(a.get('path', ''))})"
    return ""


# Results that mean the tool was stopped before it ran.
_NOT_RUN_ERRORS = frozenset({"DESTRUCTIVE_ACTION_BLOCKED", "DUPLICATE_SLICE_GUARD", "TOOL_NOT_DECLARED",
                             "GATE_DENIED", "APPROVAL_REQUIRED", "APPROVAL_NOT_VALID",
                             "ALREADY_RAN", "RECORD_UNAVAILABLE",
                             "ANCHOR_UNAVAILABLE"})


def result_status(result: Any) -> str:
    """ok, failed, timeout, not_run or waiting (for the user's approval), from a tool result string."""
    if not isinstance(result, str):
        return "ok"
    try:
        data = json.loads(result)
    except (ValueError, TypeError):
        return "ok"
    if isinstance(data, dict) and data.get("approval_required") is True:
        return "waiting"
    if not isinstance(data, dict) or not data.get("error"):
        return "ok"
    error = str(data.get("error"))
    if error in _NOT_RUN_ERRORS or data.get("error_code") in _NOT_RUN_ERRORS:
        return "not_run"
    if "timed out" in error.lower():
        return "timeout"
    return "failed"


def call_event(name: str, arguments: Any, gate: dict, *, reason: str = "") -> dict:
    """The ``tool_call`` SSE payload: name, arguments, gate and the explanation fields."""
    args = arguments if isinstance(arguments, dict) else {}
    return {
        "name": name,
        "arguments": args,
        "gate": gate,
        "reason": reason,
        "scope": scope(name, gate.get("effects") or []),
        "code": code(name, args),
    }
