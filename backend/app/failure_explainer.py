"""Plain-language explanations for FABRIC failures.

The raw text FABRIC hands back when a slice fails ("Insufficient resources :
Insufficient Resources: renc-w2 cannot serve the requested sliver - ...") is
accurate and opaque. This module supplies the sentence that goes above it: what
went wrong, in the user's terms, and what to do next. The raw text is always
kept alongside, never replaced.

The rule that shapes every entry: **a cause is never returned without an
action.** Naming a problem and stopping leaves the user with information they
cannot act on. Where nothing self-service exists (a project permission, a
FABRIC-side network fault), the action says so and points at a person: the
project lead, or FABRIC support on the forum. That is still an action, and an
honest one.

Every matcher below is drawn from a failure string with real evidence behind
it: the FABRIC ControlFramework broker/orchestrator, FABlib, LoomAI's own
routes, or the troubleshooting notes in ai-tools/shared. The ``evidence`` field
on each rule records where; it is for maintainers, not shown to users.

Rules are ordered: first match wins, so specific before general. Each has a
stable ``category`` slug (feedback episodes store it for aggregation; cause
sentences get reworded, slugs must not).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterable

FORUM = "the FABRIC forum (learn.fabric-testbed.net/forums)"
_RAW_MAX = 8000
#: Categories that are a symptom of another failure in the same slice. When a
#: slice reports several errors, the explanation leads with a root cause.
CASCADE_CATEGORIES = frozenset({"cascade_failure", "dependency_failure"})

SOURCES = ("slice", "boot_config", "weave_run", "generic")


@dataclass(frozen=True)
class Rule:
    category: str
    pattern: re.Pattern[str]
    cause: str
    action: str
    evidence: str


def _rx(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern, re.I | re.S)


RULES: tuple[Rule, ...] = (
    # --- slice / sliver failures (orchestrator + broker) --------------------
    Rule(
        "cascade_failure",
        _rx(r"Closing reservation\b.{0,80}?due to\s+failure in slice"),
        "This part of the slice was shut down because another part of the same slice failed.",
        "Look at the other errors for this slice and fix the one that isn't a cascade, "
        "then delete the slice and submit it again.",
        "ControlFramework controller_ticket_review_policy.py: 'TicketReviewPolicy: Closing "
        "reservation ... due to failure in slice ...'; LoomAI DetailPanel/BottomPanel diagnoser",
    ),
    Rule(
        "dependency_failure",
        _rx(r"predecessor reservation.{0,120}?terminal state"),
        "This network or attached resource failed because a node it depends on failed first.",
        "Fix the node's failure (see its error), then delete the slice and submit it again.",
        "ControlFramework reservation_client.py: 'redeem predecessor reservation# ... is in a "
        "terminal state, failing the reservation# ...'",
    ),
    Rule(
        "component_unavailable",
        _rx(r"Component of type:?\s*([\w-]+)\s+not available"
            r"|Insufficient Capacities for component:?\s*([\w-]+)?"
            r"|No PCI devices available"),
        "The site has no free {0} for this node right now.",
        "Choose a site that has this component free (check the Resources view, or ask the "
        "assistant to find one), or remove the component, then submit again.",
        "ControlFramework network_node_inventory.py: 'Component of type: {model} not available in "
        "graph node: ...', 'Insufficient Capacities for component: ...', 'No PCI devices available "
        "in the delegation'",
    ),
    Rule(
        "no_network_path",
        _rx(r"No path available with the requested QoS|No ERO path from|No VLANs available"),
        "FABRIC couldn't find a free network path or VLAN for this connection.",
        "Try a different pair of sites or a different network type. If it keeps failing for "
        "sites that should connect, it's a FABRIC-side capacity issue: report it on " + FORUM + ".",
        "ControlFramework broker_simpler_units_policy.py: 'No path available with the requested "
        "QoS', 'No ERO path from ... found'; vlan inventory: 'No VLANs available!'",
    ),
    Rule(
        "insufficient_resources_start_time",
        _rx(r"Insufficient resources for specified start time"),
        "The site is already booked for the start time you asked for.",
        "Pick a later start time or a different site, then submit again.",
        "ControlFramework broker_simpler_units_policy.py: 'Insufficient resources for specified "
        "start time, Failing reservation: ...'",
    ),
    Rule(
        "insufficient_resources",
        _rx(r"Insufficient\s?resources|cannot serve the requested sliver|no hosts? available"
            r"|Node of type:?\s*\S+\s+not available on site"),
        "The site doesn't have a host with enough free cores, RAM or disk for this node.",
        "Choose another site with more free capacity, make the node smaller, or try again "
        "later. The Resources view shows per-host availability.",
        "ControlFramework exceptions.py ('Insufficient resources : ...') and "
        "broker_simpler_units_policy.py ('Insufficient Resources: {host} cannot serve the "
        "requested sliver'); ai-tools/shared/skills/debug.md 'InsufficientResources'",
    ),
    Rule(
        "image_not_found",
        _rx(r"could not find image\s*'?([\w.-]+)?|image\s+'?([\w.-]+)'?\s+not found|image not found"),
        "The VM image {0} isn't available at that site.",
        "Change the node's image to one the site offers (for example default_ubuntu_22), "
        "or move the node to another site, then submit again.",
        "LoomAI DetailPanel/BottomPanel diagnoser ('could not find image' / 'image not found'); "
        "ai-tools/shared/FABRIC_AI.md 'Common causes: insufficient resources, image not found'",
    ),
    Rule(
        "lease_too_long",
        _rx(r"lease duration exceeds the maximum allowed duration of\s*(\d+)"),
        "The lease you asked for is longer than FABRIC allows ({0} hours).",
        "Ask for a shorter lease, then renew the slice before it ends if you need more time.",
        "ControlFramework slices_controller.py: 'Requested lease duration exceeds the maximum "
        "allowed duration of N hours.'",
    ),
    Rule(
        "lease_in_past",
        _rx(r"lease (?:end )?time .{0,40}?is in the past|New lease time .{0,60}?in the past"),
        "The lease end time you asked for has already passed.",
        "Pick an end time in the future and try again.",
        "ControlFramework orchestrator_handler.py: 'New lease time ... is in the past!', "
        "'Requested lease end time is in the past.'",
    ),
    Rule(
        "lease_expired",
        _rx(r"cannot be redeemed: its term has expired|lease (?:has )?expired|slice (?:has )?expired"),
        "The slice's lease ran out, so FABRIC released its resources.",
        "A lease can't be extended after it ends. Clone the slice (or load its weave) and "
        "submit it again, and renew it before the new lease ends.",
        "ControlFramework broker policy: 'The request cannot be redeemed: its term has expired'; "
        "LoomAI chat_prompt.py 'Dead unexpectedly: Lease expired'",
    ),
    Rule(
        "queue_threshold",
        _rx(r"exceeded its threshold on the queue"),
        "FABRIC was too busy to process this request in time and dropped it.",
        "Submit again in a few minutes. If it happens repeatedly, report it on " + FORUM + ".",
        "ControlFramework broker_simpler_units_policy.py: 'Request has exceeded its threshold on "
        "the queue'",
    ),
    # --- auth / project ------------------------------------------------------
    Rule(
        "token_expired",
        _rx(r"\b(?:token|credential)s?\b.{0,40}?\b(?:expired|invalid)\b|\binvalid[_ ]grant\b"
            r"|Invalid token|401\s+Unauthori[sz]ed|\bunauthenticated\b"),
        "Your FABRIC login session has expired.",
        "Log in again (the Re-login button in the title bar, or the Configure view), "
        "then retry.",
        "ControlFramework orchestrator: 'Invalid token' (401); LoomAI ai_chat.py "
        "_is_token_expired_error ('401 Unauthorized: token expired'); routes/config.py 'Token "
        "expired. Please re-login.'",
    ),
    Rule(
        "project_permission",
        _rx(r"PDP Authori[sz]ation check failed|No project found in (?:the )?fabric token"
            r"|missing permissions?\s*([\w.]+)|\bnot authori[sz]ed\b|403\s+Forbidden"),
        "Your FABRIC project isn't allowed to do this.",
        "Check you are working in the right project (Configure view). If the project needs an "
        "extra permission, only your project lead can request it from FABRIC, so ask them; "
        "it isn't something you can turn on yourself.",
        "ControlFramework pdp_auth.py: 'PDP Authorization check failed - ...', 'No project found "
        "in fabric token'; orchestrator: '... not authorized - missing permissions Component.FPGA'",
    ),
    # --- waiting ------------------------------------------------------------
    Rule(
        "wait_timeout",
        _rx(r"Timeout exceeded \(\d+ sec\)"),
        "LoomAI stopped waiting before FABRIC finished, but the request may still be in progress.",
        "Refresh the slice in a few minutes and check its state before retrying, so you don't "
        "submit the same change twice.",
        "FABlib slice.py: 'Timeout exceeded (N sec) waiting for the modify request ...', "
        "'Timeout exceeded (N sec). Slice: ...'",
    ),
    # --- SSH / bastion (boot config, recipes, weave scripts) ----------------
    Rule(
        "ssh_key_encrypted",
        _rx(r"SSH key is encrypted and no passphrase"),
        "The SSH key LoomAI was given is passphrase-protected, so it can't be used unattended.",
        "In the Configure view, use an unencrypted slice key (or generate a new one), then retry.",
        "FABlib node.py: 'SSH key is encrypted and no passphrase was provided.'",
    ),
    Rule(
        "ssh_config_missing",
        _rx(r"Bastion User name is not specified|Bastion SSH Config File location not specified"
            r"|Slice private key file does not exist"),
        "LoomAI's SSH setup is incomplete: a bastion username, SSH config or slice key is missing.",
        "Open the Configure view and finish key setup (generate the bastion and slice keys), "
        "then retry.",
        "FABlib fablib.py: 'Bastion User name is not specified', 'Slice private key file does "
        "not exist'; node.py: 'Bastion SSH Config File location not specified'",
    ),
    Rule(
        "ssh_auth_failed",
        _rx(r"SSH authentication failed|Permission denied \(publickey"),
        "The node or the FABRIC bastion rejected your SSH key.",
        "Check your keys in the Configure view: bastion keys expire and need regenerating, and "
        "the slice key must be the one the slice was created with. Then retry.",
        "FABlib node.py: 'SSH authentication failed for node ...'; ai-tools/shared/skills/"
        "ssh-config.md 'Permission denied: chmod 600 on both bastion key and slice key'",
    ),
    Rule(
        "ssh_unreachable",
        _rx(r"SSH connection to node .{0,120}?failed after \d+ attempts|Cannot reach node"
            r"|has no valid management IP|ssh: connect to host .{0,80}?"
            r"(?:Connection refused|Connection timed out|No route to host)"),
        "LoomAI couldn't reach the node over SSH.",
        "If the slice only just reached StableOK, the VM may still be booting: wait 2-3 "
        "minutes and retry. Otherwise check the slice is StableOK and the node has a "
        "management IP.",
        "FABlib node.py: 'SSH connection to node ... failed after N attempts', 'Node ... has no "
        "valid management IP'; LoomAI routes/files.py 'Cannot reach node to run boot config'; "
        "ai-tools/shared/skills/debug.md 'If timeout: node may still be booting'",
    ),
    Rule(
        "apt_lock",
        _rx(r"Could not get lock|/var/lib/dpkg/lock|dpkg was interrupted"),
        "Another package install was running on the node (often the automatic updates that "
        "start at first boot).",
        "Wait a minute or two and run the boot config or recipe again.",
        "LoomAI ai_chat.py / ai-tools/shared/FABRIC_AI.md ('node2 hit an apt lock')",
    ),
    Rule(
        "disk_full",
        _rx(r"No space left on device"),
        "A disk filled up.",
        "Free space on the node (or in your LoomAI workspace if the error came from the "
        "container), or give the node a bigger disk and submit again.",
        "docs/KUBERNETES.md 'Disk full / \"No space left on device\"'",
    ),
    Rule(
        "upload_source_missing",
        _rx(r"^\s*Source not found\s*$"),
        "A file the boot config uploads isn't in your workspace any more.",
        "Edit the node's boot config to point at a file that exists, or put the file back, "
        "then run the boot config again.",
        "LoomAI routes/files.py boot-config execute: upload result detail 'Source not found'",
    ),
)

_FALLBACKS: dict[str, tuple[str, str]] = {
    "slice": (
        "FABRIC reported an error LoomAI doesn't recognise.",
        "Use “Explain this failure” to have the assistant read it. If it looks like a "
        "problem on FABRIC's side, post the error text on " + FORUM + ".",
    ),
    "boot_config": (
        "A boot config step failed on the node.",
        "The error below is what the node printed. Fix the command or file and run the boot "
        "config again, or use “Explain this failure” to have the assistant read it.",
    ),
    "weave_run": (
        "The weave script stopped with an error.",
        "The end of its log is below. Use “Explain this failure” to have the assistant "
        "read it, or open the full log from the Artifacts panel.",
    ),
    "generic": (
        "Something failed and LoomAI doesn't recognise the error.",
        "Use “Explain this failure” to have the assistant read it. If it looks like a "
        "problem on FABRIC's side, post the error text on " + FORUM + ".",
    ),
}
FALLBACK_CATEGORY = "unknown"


def _format(template: str, groups: Iterable[Any]) -> str:
    """Fill ``{0}`` with the first non-empty group, or a neutral phrase."""
    first = next((g.strip() for g in groups if isinstance(g, str) and g.strip()), "")
    if "{0}" not in template:
        return template
    if first:
        return template.replace("{0}", first)
    # No captured value: drop the placeholder gracefully.
    return (template.replace("The VM image {0}", "The VM image")
            .replace("free {0}", "free component of this type")
            .replace(" ({0} hours)", "")
            .replace("{0}", "it"))


def explain(text: str | None, source: str = "slice", *, include_raw: bool = True) -> dict[str, Any]:
    """Explain one failure. Always returns a cause *and* an action.

    ``include_raw=False`` omits the raw text, for payloads (the serialized
    slice) that already carry it next to the explanation.
    """
    raw = str(text or "")
    src = source if source in _FALLBACKS else "generic"
    result: dict[str, Any] | None = None
    for rule in RULES:
        match = rule.pattern.search(raw)
        if match is None:
            continue
        groups = match.groups()
        result = {
            "category": rule.category,
            "cause": _format(rule.cause, groups),
            "action": _format(rule.action, groups),
            "source": src,
            "matched": True,
        }
        break
    if result is None:
        cause, action = _FALLBACKS[src]
        result = {"category": FALLBACK_CATEGORY, "cause": cause, "action": action,
                  "source": src, "matched": False}
    if include_raw:
        result["raw"] = raw[:_RAW_MAX]
    return result


def explain_slice_errors(errors: Iterable[dict[str, Any]] | None) -> dict[str, Any] | None:
    """The root-cause explanation for a slice's ``error_messages``.

    Prefers a recognised, non-cascade error: a slice whose one node ran out of
    resources also reports every network closed because of it, and leading
    with "closed due to failure in slice" explains nothing.
    """
    items = [e for e in (errors or []) if isinstance(e, dict) and str(e.get("message") or "").strip()]
    if not items:
        return None
    explained = [(e, explain(e.get("message"), "slice")) for e in items]

    def _rank(pair: tuple[dict, dict]) -> int:
        exp = pair[1]
        if exp["matched"] and exp["category"] not in CASCADE_CATEGORIES:
            return 0
        if not exp["matched"]:
            return 1
        return 2

    err, best = min(explained, key=_rank)
    return {**best, "sliver": str(err.get("sliver") or "")}


def explain_log_tail(log_text: str | None, source: str = "weave_run", lines: int = 40) -> dict[str, Any]:
    """Explain a failure from the end of a script log.

    Searches the tail (newest line first, so the error closest to the exit
    wins) and keeps only the tail as ``raw``.
    """
    tail = (log_text or "").splitlines()[-max(lines, 1):]
    for line in reversed(tail):
        exp = explain(line, source)
        if exp["matched"]:
            return {**exp, "raw": "\n".join(tail)[:_RAW_MAX]}
    return explain("\n".join(tail), source)
