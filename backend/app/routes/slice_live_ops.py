"""Operations on a provisioned FABRIC slice that are not topology edits.

- Public IPs for FABNetv4Ext / FABNetv6Ext: an Ext network only gives a node
  external reachability once specific addresses have been requested with
  ``make_ip_publicly_routable()`` and the slice resubmitted. FABRIC may grant
  different addresses than requested, so the granted list is always read back
  from the slice and only granted addresses are ever configured on a VM.
- SSH key access: add or remove a public key on some or all VMs of a slice
  (FABlib ``add_public_key`` / ``remove_public_key``, a POA on each sliver).
"""

from __future__ import annotations

import ipaddress
import logging
import re
from typing import Any, List, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.fablib_executor import run_in_fablib_pool
from app.fablib_manager import get_fablib
from app.fabric_call_manager import get_call_manager
from app import ext_net_config
from app.routes import slices as _slices
from app.slice_registry import update_slice_state

logger = logging.getLogger(__name__)

router = APIRouter(tags=["slices"])

_EXT_V4_TYPES = {"FABNetv4Ext", "IPv4Ext"}
_EXT_V6_TYPES = {"FABNetv6Ext", "IPv6Ext"}
_READY_STATES = {"StableOK"}
_MAX_PUBLIC_IPS = 16

_DEVICE_RE = re.compile(r"^[A-Za-z0-9_.:-]+$")

# "<type> <base64>" with an optional trailing comment, on one line.
_PUBLIC_KEY_RE = re.compile(
    r"^(ssh-rsa|ssh-ed25519|ssh-dss|ecdsa-sha2-nistp(?:256|384|521)"
    r"|sk-ssh-ed25519@openssh\.com|sk-ecdsa-sha2-nistp256@openssh\.com)"
    r" +([A-Za-z0-9+/]+={0,3})(?: +[^\r\n]*)?$"
)


class PublicIpRequest(BaseModel):
    # Total number of public IPs the network should hold (granted ones are kept).
    count: Optional[int] = Field(default=None, ge=1, le=_MAX_PUBLIC_IPS)
    # Explicit addresses; replaces the earlier request, releasing any left out.
    addresses: List[str] = []


class PublicIpConfigureRequest(BaseModel):
    # Extra destinations to route through the Ext gateway: CIDRs or "default".
    routes: List[str] = []


class SshKeyRequest(BaseModel):
    nodes: List[str] = []  # empty = every VM in the slice
    sliver_key_name: str = ""
    email: str = ""
    public_key: str = ""
    remove: bool = False


def _ext_family(net_type: str) -> str:
    """Return "ipv4"/"ipv6" for an Ext network type, "" otherwise."""
    if net_type in _EXT_V4_TYPES:
        return "ipv4"
    if net_type in _EXT_V6_TYPES:
        return "ipv6"
    return ""


def _find_network(slice_obj: Any, net_name: str) -> Any:
    for net in _slices._slice_networks(slice_obj):
        if _slices._network_name_for_runtime(net) == net_name:
            return net
    raise HTTPException(status_code=404, detail=f"Network not found: {net_name}")


def _ext_network(slice_obj: Any, net_name: str) -> tuple[Any, str]:
    net = _find_network(slice_obj, net_name)
    net_type = _slices._network_type_for_runtime(net)
    family = _ext_family(net_type)
    if not family:
        raise HTTPException(status_code=400, detail={
            "code": "NOT_EXT_NETWORK",
            "message": (
                f"Public IPs are only available on FABNetv4Ext and FABNetv6Ext "
                f"networks; '{net_name}' is {net_type or 'unknown'}."
            ),
        })
    return net, family


def _require_ready(slice_name: str, slice_obj: Any) -> str:
    state = str(_slices._obj_call(slice_obj, "get_state", "") or "")
    if state not in _READY_STATES:
        raise HTTPException(status_code=409, detail={
            "code": "SLICE_NOT_READY",
            "message": (
                f"Slice '{slice_name}' is {state or 'not provisioned'}; "
                "this needs a slice in StableOK."
            ),
            "state": state,
        })
    return state


def _require_submitted(slice_name: str) -> None:
    if _slices._is_draft(slice_name) and _slices._is_new_draft(slice_name):
        raise HTTPException(status_code=409, detail={
            "code": "SLICE_NOT_SUBMITTED",
            "message": (
                f"'{slice_name}' is a draft. Submit it and wait for StableOK first."
            ),
        })


def _parse_addresses(addresses: list[str], family: str) -> list[str]:
    version = 4 if family == "ipv4" else 6
    parsed: list[str] = []
    for raw in addresses:
        text = str(raw or "").strip()
        if not text:
            continue
        try:
            addr = ipaddress.ip_address(text)
        except ValueError:
            raise HTTPException(status_code=400, detail=f"Not an IP address: {text}")
        if addr.version != version:
            raise HTTPException(
                status_code=400,
                detail=f"{text} is not an IPv{version} address for this network",
            )
        if str(addr) not in parsed:
            parsed.append(str(addr))
    if len(parsed) > _MAX_PUBLIC_IPS:
        raise HTTPException(
            status_code=400,
            detail=f"At most {_MAX_PUBLIC_IPS} public IPs can be requested at once",
        )
    return parsed


def _parse_routes(routes: list[str], family: str) -> list[str]:
    """Validate extra route destinations; returns "default" or canonical CIDRs."""
    version = 4 if family == "ipv4" else 6
    parsed: list[str] = []
    for raw in routes:
        text = str(raw or "").strip()
        if not text:
            continue
        if text.lower() == "default":
            dest = "default"
        else:
            try:
                # strict: 0.0.0.0/24 is a real (tiny) network, but 8.8.8.8/24
                # is a typo; reject host bits instead of silently masking them.
                network = ipaddress.ip_network(text, strict=True)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=f"Invalid route '{text}': {exc}")
            if network.version != version:
                raise HTTPException(
                    status_code=400,
                    detail=f"Route {text} is not IPv{version}; this network is IPv{version}",
                )
            dest = "default" if network.prefixlen == 0 else str(network)
        if dest not in parsed:
            parsed.append(dest)
    return parsed


def _granted_public_ips(net: Any) -> list[str]:
    try:
        return [str(ip) for ip in (net.get_public_ips() or [])]
    except Exception:
        logger.debug("get_public_ips failed", exc_info=True)
        return []


def _subnet_candidates(net: Any, count: int) -> list[str]:
    """The *count* addresses after the gateway, as FABlib's get_available_ips.

    FABlib returns nothing for a network it does not consider instantiated
    (no post_boot_config after the modify that added it), although FABRIC
    already assigned the subnet and gateway; read those from the model.
    """
    try:
        subnet = ipaddress.ip_network(_slices._network_subnet_for_runtime(net), strict=False)
        gateway = ipaddress.ip_address(_slices._network_gateway_for_runtime(net))
    except ValueError:
        return []
    if gateway not in subnet:
        return []
    last = subnet.broadcast_address
    found: list[str] = []
    addr = gateway + 1
    while len(found) < count and addr < last:
        found.append(str(addr))
        addr += 1
    return found


def _pick_addresses(net: Any, count: int) -> list[str]:
    """Addresses to request so the network holds *count* public IPs in total.

    Granted addresses come first, so asking for more never releases one that
    may already be configured on a VM; the rest are the next candidates in
    the subnet (FABRIC substitutes a free one for any that is taken).
    """
    # Read strictly: treating a failed read as "none granted" would build a
    # request that leaves the current addresses out and so releases them.
    granted = [str(ip) for ip in (net.get_public_ips() or [])]
    if count < len(granted):
        raise HTTPException(status_code=400, detail={
            "code": "WOULD_RELEASE_PUBLIC_IPS",
            "message": (
                f"The network already holds {len(granted)} public IPs "
                f"({', '.join(granted)}); asking for {count} would release some. "
                "To release addresses, list the ones to keep under "
                "'Specific addresses'."
            ),
        })
    chosen = list(granted)
    if len(chosen) < count:
        try:
            candidates = net.get_available_ips(count=count + len(chosen)) or []
        except Exception:
            candidates = []
        if not candidates:
            candidates = _subnet_candidates(net, count + len(chosen))
        for cand in candidates:
            if len(chosen) == count:
                break
            if str(cand) not in chosen:
                chosen.append(str(cand))
    if len(chosen) < count:
        raise HTTPException(status_code=409, detail={
            "code": "NO_SUBNET_YET",
            "message": (
                f"Network '{_slices._network_name_for_runtime(net)}' has no "
                "subnet with enough addresses yet. Wait for StableOK and retry."
            ),
        })
    return chosen


def _error_text(exc: Exception) -> str:
    try:
        return _slices._sanitize_fabric_submit_error(exc)
    except Exception:
        return str(exc)[:500]


@router.post("/slices/{slice_name}/networks/{net_name}/public-ips")
async def request_public_ips(slice_name: str, net_name: str, req: PublicIpRequest) -> dict[str, Any]:
    """Request public IPs on a FABNetv4Ext/FABNetv6Ext network of a live slice.

    Resubmits the slice as a modify and returns immediately. The addresses in
    the response are only the request: read the granted ones from the slice
    (``networks[].public_ips``) once it is back in StableOK.
    """
    name = _slices._resolve_slice_name(slice_name)
    _require_submitted(name)
    if name in _slices._draft_dirty:
        raise HTTPException(status_code=409, detail={
            "code": "SLICE_HAS_UNSAVED_EDITS",
            "message": (
                f"'{name}' has topology edits that are not submitted. Submit or "
                "discard them (Refresh) before requesting public IPs."
            ),
        })

    def _do() -> dict[str, Any]:
        slice_obj = _slices._resolve_fabric_slice_obj(name)
        _require_ready(name, slice_obj)
        net, family = _ext_network(slice_obj, net_name)
        addresses = _parse_addresses(req.addresses, family)
        try:
            if not addresses:
                addresses = _pick_addresses(net, req.count or 1)
                if addresses == _granted_public_ips(net):
                    # Already holds exactly this many: nothing to modify.
                    return {
                        "status": "unchanged",
                        "network": net_name,
                        "family": family,
                        "requested": addresses,
                    }
            # Always explicit addresses: released FABlib has no ``count=``.
            returned = net.make_ip_publicly_routable(**{family: addresses})
            requested = returned or addresses
        except HTTPException:
            raise
        except Exception as exc:
            # FABlib validation: wrong subnet, gateway/broadcast address, ...
            raise HTTPException(status_code=400, detail=str(exc)[:500])

        slice_obj.submit(wait=False, progress=False, post_boot_config=False)

        # The loaded copy now carries the request; keep it so a later topology
        # edit builds on it instead of on a copy that would drop the addresses.
        _slices._store_draft(name, slice_obj, is_new=False)
        try:
            update_slice_state(name, "Configuring", uuid=str(slice_obj.get_slice_id() or ""))
        except Exception:
            logger.debug("Could not update registry after public IP request", exc_info=True)
        return {
            "status": "submitted",
            "network": net_name,
            "family": family,
            "requested": [str(a) for a in (requested or [])],
        }

    try:
        result = await run_in_fablib_pool(_do)
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("request_public_ips failed for %s/%s", name, net_name)
        raise HTTPException(status_code=502, detail={
            "code": "PUBLIC_IP_REQUEST_FAILED",
            "message": _error_text(exc),
        })
    mgr = get_call_manager()
    mgr.invalidate("slices:list")
    mgr.invalidate_prefix(f"slice:{name}")
    return result


@router.post("/slices/{slice_name}/networks/{net_name}/public-ips/configure")
async def configure_public_ips(
    slice_name: str, net_name: str, req: Optional[PublicIpConfigureRequest] = None,
) -> dict[str, Any]:
    """Put the granted public IPs on the VM interfaces of an Ext network.

    Each interface on the network gets one granted address (an interface that
    already holds a granted address keeps it). Optional routes are added
    through the network's gateway. The configuration is persistent
    (NetworkManager or netplan, as FABlib does it; plain ``ip`` only when
    neither is available) and never replaces a default route on another
    device (the management network): when one exists, the Ext default goes
    into a policy-routing table used only by traffic from the public address.
    See :mod:`app.ext_net_config`.
    """
    name = _slices._resolve_slice_name(slice_name)
    _require_submitted(name)

    def _do() -> dict[str, Any]:
        slice_obj = _slices._resolve_fabric_slice_obj(name)
        _require_ready(name, slice_obj)
        net, family = _ext_network(slice_obj, net_name)
        routes = _parse_routes(req.routes if req else [], family)
        granted = _granted_public_ips(net)
        if not granted:
            raise HTTPException(status_code=409, detail={
                "code": "NO_PUBLIC_IPS",
                "message": (
                    f"No public IPs are granted on '{net_name}' yet. Request them "
                    "first and wait for the slice to return to StableOK."
                ),
            })
        subnet_raw = _slices._network_subnet_for_runtime(net)
        gateway = _slices._network_gateway_for_runtime(net)
        try:
            prefixlen = ipaddress.ip_network(subnet_raw, strict=False).prefixlen
        except ValueError:
            raise HTTPException(
                status_code=409,
                detail=f"Network '{net_name}' has no usable subnet ({subnet_raw or 'none'})",
            )
        subnet_net = str(ipaddress.ip_network(subnet_raw, strict=False))

        ifaces = _slices._network_interfaces_for_runtime(net)
        # An interface already holding a granted address keeps it.
        chosen: dict[int, str] = {}
        free = list(granted)
        for idx, iface in enumerate(ifaces):
            current = _slices._iface_ip_for_runtime(iface)
            if current in free:
                chosen[idx] = current
                free.remove(current)
        for idx in range(len(ifaces)):
            if idx not in chosen and free:
                chosen[idx] = free.pop(0)

        result: dict[str, Any] = {
            "status": "ok",
            "network": net_name,
            "family": family,
            "subnet": subnet_raw,
            "gateway": gateway,
            "public_ips": granted,
            "assignments": [],
            "routes": [],
            "skipped": [],
        }
        for idx, iface in enumerate(ifaces):
            node = _slices._obj_call(iface, "get_node", None)
            node_name = _slices._node_name_for_runtime(node)
            iface_name = _slices._iface_name_for_runtime(iface)
            base = {"node": node_name, "interface": iface_name}
            if not node or not node_name:
                result["skipped"].append({**base, "reason": "not-a-vm-interface"})
                continue
            ip_addr = chosen.get(idx)
            if not ip_addr:
                result["skipped"].append({**base, "reason": "no-public-ip-left"})
                continue
            dev = _slices._iface_os_dev(iface)
            if not dev:
                result["skipped"].append({**base, "reason": "missing-os-interface"})
                continue
            if not _DEVICE_RE.match(dev):
                result["skipped"].append({**base, "reason": "unexpected-device-name"})
                continue
            route_dests = routes if gateway else []
            cmd = ext_net_config.build_script(
                family=family,
                dev=dev,
                address=ip_addr,
                prefixlen=prefixlen,
                subnet=subnet_net,
                gateway=gateway or "",
                want_default="default" in route_dests,
                extra_routes=[d for d in route_dests if d != "default"],
            )
            run = _slices._runtime_command(node, cmd, timeout=120)
            outcome = ext_net_config.parse_markers(str(run.get("stdout", "")))
            ok = bool(run.get("ok")) and outcome["ok"]
            error = ""
            if not ok:
                error = (
                    run.get("stderr", "") if not run.get("ok")
                    else (str(run.get("stderr", "")).strip()
                          or f"{ip_addr} did not come up on {dev}")
                )
            result["assignments"].append({
                **base, "device": dev, "ip": ip_addr, "prefixlen": prefixlen,
                "ok": ok, "error": error,
                "backend": outcome["backend"], "persistent": outcome["persistent"],
                **({"mgmt_restored": True} if outcome["mgmt_restored"] else {}),
                **({"warning": (
                    f"The VM's NetworkManager connection fabric-{dev} could not be "
                    "re-activated after a failed attempt; its settings are unchanged and "
                    "it is used again at the next boot. Until then the device keeps "
                    f"LoomAI's trial connection fabric-{dev}-loomai-new. To switch now: "
                    f"sudo nmcli c up fabric-{dev} && sudo nmcli c delete fabric-{dev}-loomai-new"
                )} if outcome["nm_restore_failed"] else {}),
            })
            if not ok:
                result["status"] = "partial"
            for dest in routes:
                if not gateway:
                    result["routes"].append({
                        **base, "destination": dest, "ok": False, "error": "network has no gateway",
                    })
                    result["status"] = "partial"
                    continue
                entry: dict[str, Any] = {
                    **base, "device": dev, "destination": dest, "gateway": gateway,
                    "ok": ok, "error": "" if ok else "the interface could not be configured",
                }
                if ok and dest == "default" and (outcome["no_policy_table"] or outcome["record_failed"]):
                    entry["ok"] = False
                    entry["error"] = (
                        "No unused policy routing table (1000-1999) was left on the VM"
                        if outcome["no_policy_table"] else
                        "LoomAI could not record its policy table in "
                        "/var/lib/loomai/ext-policy-tables on the VM"
                    ) + ", so the default route was not added; the management route was kept."
                    result["status"] = "partial"
                elif ok and dest == "default" and outcome["policy_routing"]:
                    entry["policy_table"] = outcome["policy_table"]
                    entry["note"] = (
                        "The VM's default route (management network) was left in place "
                        f"so SSH keeps working; traffic from {ip_addr} uses the Ext "
                        f"gateway through policy table {outcome['policy_table']}."
                    )
                result["routes"].append(entry)
        if not result["assignments"]:
            result["status"] = "error"
        return result

    try:
        return await run_in_fablib_pool(_do)
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("configure_public_ips failed for %s/%s", name, net_name)
        raise HTTPException(status_code=502, detail={
            "code": "PUBLIC_IP_CONFIGURE_FAILED",
            "message": _error_text(exc),
        })


# --- SSH keys ---------------------------------------------------------------

def _normalize_public_key(text: str) -> str:
    """Validate a pasted public key; returns "<type> <base64>" (comment dropped)."""
    key = str(text or "").strip()
    match = _PUBLIC_KEY_RE.match(key)
    if not match:
        raise HTTPException(status_code=400, detail={
            "code": "INVALID_PUBLIC_KEY",
            "message": (
                "That is not an SSH public key. Paste the single line from the "
                ".pub file, e.g. 'ecdsa-sha2-nistp256 AAAA...'."
            ),
        })
    return f"{match.group(1)} {match.group(2)}"


def _sliver_keys(email: str = "") -> list[dict[str, Any]]:
    """Sliver keys registered in the FABRIC portal for *email* (self if empty)."""
    fablib = get_fablib()
    keys = fablib.get_manager().get_ssh_keys(email=email or None) or []
    out: list[dict[str, Any]] = []
    for item in keys:
        if not isinstance(item, dict):
            continue
        key_type = str(item.get("fabric_key_type") or "")
        if key_type and key_type != "sliver":
            continue
        out.append(item)
    return out


@router.get("/sliver-keys")
async def list_sliver_keys(email: str = "") -> dict[str, Any]:
    """List the sliver keys a user registered in the FABRIC portal.

    Used to pick a collaborator's key by name; only public data is returned.
    """
    email = email.strip()

    def _do() -> list[dict[str, Any]]:
        return [
            {
                "name": str(k.get("comment") or ""),
                "type": str(k.get("ssh_key_type") or ""),
                "fingerprint": str(k.get("fingerprint") or ""),
                "description": str(k.get("description") or ""),
                "expires_on": str(k.get("expires_on") or ""),
            }
            for k in _sliver_keys(email)
        ]

    try:
        keys = await run_in_fablib_pool(_do)
    except Exception as exc:
        raise HTTPException(status_code=502, detail={
            "code": "SLIVER_KEY_LOOKUP_FAILED",
            "message": _error_text(exc),
        })
    return {"keys": keys}


@router.post("/slices/{slice_name}/ssh-keys")
async def update_slice_ssh_keys(slice_name: str, req: SshKeyRequest) -> dict[str, Any]:
    """Add (or remove) an SSH public key on some or all VMs of a slice.

    The key is either pasted (``public_key``) or a sliver key registered in the
    FABRIC portal, named by ``sliver_key_name`` and, for someone else's key,
    their ``email``.
    """
    name = _slices._resolve_slice_name(slice_name)
    _require_submitted(name)
    key_name = req.sliver_key_name.strip()
    email = req.email.strip()
    pasted = req.public_key.strip()
    if bool(key_name) == bool(pasted):
        raise HTTPException(status_code=400, detail={
            "code": "KEY_SOURCE_REQUIRED",
            "message": "Give either a portal sliver key name or a public key, not both.",
        })
    public_key = _normalize_public_key(pasted) if pasted else ""
    wanted = [n.strip() for n in req.nodes if n and n.strip()]
    operation = "remove" if req.remove else "add"

    def _do() -> dict[str, Any]:
        key = public_key
        if not key:
            found = next(
                (k for k in _sliver_keys(email) if str(k.get("comment") or "") == key_name),
                None,
            )
            if not found:
                raise HTTPException(status_code=404, detail={
                    "code": "SLIVER_KEY_NOT_FOUND",
                    "message": (
                        f"No sliver key named '{key_name}' is registered in the FABRIC "
                        f"portal for {'that user' if email else 'your account'}."
                    ),
                })
            key = f"{found.get('ssh_key_type', '')} {found.get('public_key', '')}".strip()

        slice_obj = _slices._resolve_fabric_slice_obj(name)
        nodes = {str(n.get_name()): n for n in (slice_obj.get_nodes() or [])}
        missing = [n for n in wanted if n not in nodes]
        if missing:
            raise HTTPException(status_code=404, detail=f"Node not found: {', '.join(missing)}")
        targets = wanted or list(nodes)
        if not targets:
            raise HTTPException(status_code=409, detail=f"Slice '{name}' has no VMs")

        results: list[dict[str, Any]] = []
        for node_name in targets:
            node = nodes[node_name]
            try:
                if req.remove:
                    node.remove_public_key(sliver_public_key=key)
                else:
                    node.add_public_key(sliver_public_key=key)
                results.append({"node": node_name, "ok": True, "error": ""})
            except Exception as exc:
                logger.warning("ssh key %s failed on %s/%s: %s", operation, name, node_name, exc)
                results.append({"node": node_name, "ok": False, "error": _error_text(exc)})
        ok_count = sum(1 for r in results if r["ok"])
        status = "ok" if ok_count == len(results) else ("error" if ok_count == 0 else "partial")
        return {"status": status, "operation": operation, "results": results}

    try:
        return await run_in_fablib_pool(_do)
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("update_slice_ssh_keys failed for %s", name)
        raise HTTPException(status_code=502, detail={
            "code": "SSH_KEY_UPDATE_FAILED",
            "message": _error_text(exc),
        })
