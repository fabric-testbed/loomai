"""Approval commands: list the calls waiting for the user, approve or deny one.

An agent's call that the gate asks about (chat, a coding agent's REST call or
the MCP server) waits as an approval until the user decides. These commands
are the terminal's version of the Approve and Deny buttons in the LoomAI
window. Each approve or deny names one approval, shows the exact call it
covers and asks before sending.

Deciding is for the person. The backend refuses ``approve`` and ``deny`` from
a request marked as an agent's (``LOOMAI_ACTOR=agent``, set in AI-tool
terminals), and so does this command before it asks. The marker is
self-declared: it stops an agent that follows the rules, not one that forges
a request (closing that is WARP phase 3, the credential boundary).
"""

from __future__ import annotations

import json
import os
import time

import click

from loomai_cli.client import CliError
from loomai_cli.output import output, output_message

STATES = ("pending", "approved", "denied", "expired", "voided", "consumed")


def _what(approval: dict) -> str:
    """The call an approval covers, in one line: the tool or the REST request."""
    shown = approval.get("shown") or {}
    if approval.get("surface") == "rest" and shown.get("method") and shown.get("path"):
        return f"{shown['method']} {shown['path']}"
    return approval.get("tool", "")


def _arguments(approval: dict) -> dict:
    """The arguments to show: the REST request's raw digest record is left out."""
    return {k: v for k, v in (approval.get("arguments") or {}).items() if k != "_request"}


def _expires_in(approval: dict) -> str:
    if approval.get("state") != "pending" or not approval.get("expires"):
        return ""
    left = int(approval["expires"] - time.time())
    return f"{max(left, 0) // 60}m{max(left, 0) % 60:02d}s"


def _describe(approval: dict) -> str:
    lines = [
        f"Approval {approval['approval_id']} ({approval.get('state')})",
        f"  From:    {approval.get('surface')} ({approval.get('conversation_id') or 'no session'})",
        f"  Call:    {_what(approval)}",
        f"  Effects: {', '.join(approval.get('effects') or []) or 'none declared'}",
    ]
    if approval.get("resource_id"):
        lines.append(f"  On:      {approval['resource_id']}")
    args = _arguments(approval)
    if args:
        lines.append("  Arguments:")
        lines.extend("    " + line for line in json.dumps(args, indent=2, sort_keys=True, default=str).splitlines())
    body = ((approval.get("arguments") or {}).get("_request") or {}).get("body_sha256")
    if body:
        lines.append(f"  Body sha256: {body}")
    return "\n".join(lines)


def _refuse_agent() -> None:
    if os.environ.get("LOOMAI_ACTOR", "").strip().lower() == "agent":
        raise CliError("An approval is given by the user, not by an agent: this terminal is an AI tool's "
                       "(LOOMAI_ACTOR=agent). Approve it in the LoomAI window or in your own terminal.")


def _pending(client, approval_id: str) -> dict:
    approval = client.get(f"/approvals/{approval_id}")
    if approval.get("state") != "pending":
        raise CliError(f"Approval {approval_id} is {approval.get('state')}; there is nothing to decide.")
    return approval


@click.group()
def approvals():
    """List agent calls waiting for your approval; approve or deny one."""


@approvals.command("list")
@click.option("--state", type=click.Choice(STATES), default="pending", show_default=True,
              help="Which approvals to list.")
@click.option("--all", "all_states", is_flag=True, help="List approvals in every state.")
@click.pass_context
def list_approvals(ctx, state, all_states):
    """List approvals (pending ones by default)."""
    params = None if all_states else {"state": state}
    data = ctx.obj["client"].get("/approvals", params=params).get("approvals", [])
    output(ctx, data,
           columns=["approval_id", "state", "surface", _what, lambda a: ", ".join(a.get("effects") or []),
                    _expires_in],
           headers=["ID", "State", "From", "Call", "Effects", "Expires in"])


@approvals.command("show")
@click.argument("approval_id")
@click.pass_context
def show_approval(ctx, approval_id):
    """Show one approval and the exact call it covers."""
    data = ctx.obj["client"].get(f"/approvals/{approval_id}")
    if ctx.obj["format"] == "table":
        click.echo(_describe(data))
    else:
        output(ctx, data)


@approvals.command("approve")
@click.argument("approval_id")
@click.pass_context
def approve(ctx, approval_id):
    """Approve one waiting call, after showing it.

    A chat call runs at once, exactly as approved. A coding agent's call is
    marked approved; the agent then sends the same request again with the
    approval and it runs once.
    """
    _refuse_agent()
    client = ctx.obj["client"]
    approval = _pending(client, approval_id)
    click.echo(_describe(approval), err=True)
    click.confirm("Approve this exact call?", abort=True, err=True)
    run = approval.get("surface") == "chat"
    data = client.post(f"/approvals/{approval_id}/approve", params={"run": "true"} if run else None)
    if ctx.obj["format"] == "table":
        output_message("Approved; the call is running." if run
                       else "Approved; the agent can now send this exact request once.")
    output(ctx, data)


@approvals.command("deny")
@click.argument("approval_id")
@click.pass_context
def deny(ctx, approval_id):
    """Deny one waiting call, after showing it. It is not run."""
    _refuse_agent()
    client = ctx.obj["client"]
    approval = _pending(client, approval_id)
    click.echo(_describe(approval), err=True)
    click.confirm("Deny this call?", abort=True, err=True)
    data = client.post(f"/approvals/{approval_id}/deny")
    if ctx.obj["format"] == "table":
        output_message("Denied; the call will not run.")
    output(ctx, data)
