"""Each tool call's explanation (app/tool_steps.py) and the mode switches (app/routes/policy.py)."""

from __future__ import annotations

import json

from app import tool_steps
from app.request_actor import ACTOR_HEADER


def test_every_mounted_tool_takes_an_optional_reason():
    from app.routes.ai_chat import TOOL_SCHEMAS

    for schema in TOOL_SCHEMAS:
        params = schema.get("function", schema)["parameters"]
        assert params["properties"]["reason"]["type"] == "string"
        assert "reason" not in params.get("required", [])


def test_reason_is_split_out_and_tidied():
    args, reason = tool_steps.split_reason({"slice_name": "s", "reason": "  RENC has\n free cores  "})
    assert args == {"slice_name": "s"}
    assert reason == "RENC has free cores"
    assert tool_steps.split_reason({"reason": 5}) == ({}, "")
    assert tool_steps.split_reason("not a dict") == ({}, "")
    assert len(tool_steps.split_reason({"reason": "x" * 1000})[1]) == tool_steps.REASON_MAX


async def test_execute_tool_never_passes_reason_to_the_tool(monkeypatch):
    from app.routes import ai_chat

    seen = {}

    async def fake(name, arguments, request=None):
        seen.update(arguments)
        return "{}"

    monkeypatch.setattr(ai_chat, "_execute_tool", fake)
    await ai_chat.execute_tool("list_slices", {"reason": "look first"})
    assert "reason" not in seen


def test_scope_says_where_a_call_acts():
    assert tool_steps.scope("list_slices", ["R"]) == "read"
    assert tool_steps.scope("add_node", ["W1"]) == "draft"
    assert tool_steps.scope("write_file", ["W1", "W2"]) == "local"
    assert tool_steps.scope("submit_slice", ["S"]) == "fabric"
    assert tool_steps.scope("delete_slice", ["W2"]) == "fabric"
    assert tool_steps.scope("ssh_execute", ["X"]) == "fabric"
    assert tool_steps.scope("create_chameleon_lease", ["S"]) == "chameleon"
    assert tool_steps.scope("push_sphere_model", ["W1"]) == "sphere"
    assert tool_steps.scope("web_search", ["E", "R"]) == "external"
    assert tool_steps.scope("create_tunnel", ["E"]) == "external"
    assert tool_steps.scope("anything", []) == "read"


def test_scope_covers_every_declared_chat_tool():
    from app import policy

    for name, declaration in policy.bundle().tools["chat"].items():
        assert tool_steps.scope(name, list(declaration.effects)) in tool_steps.SCOPE_LABELS


def test_code_is_the_fablib_for_the_step():
    assert tool_steps.code("add_node", {"slice_name": "exp", "node_name": "vm1", "site": "RENC", "cores": 2}) == (
        'slice = fablib.get_slice(name="exp")\nslice.add_node(name="vm1", site="RENC", cores=2)')
    assert tool_steps.code("submit_slice", {"slice_name": "exp", "lease_hours": 24}) == (
        'slice = fablib.get_slice(name="exp")\nslice.submit(lease_in_hours=24, wait=False)')
    assert tool_steps.code("ssh_execute", {"slice_name": "exp", "node_name": "vm1", "command": 'echo "hi"'}) == (
        'slice = fablib.get_slice(name="exp")\nstdout, stderr = slice.get_node(name="vm1").execute("echo \\"hi\\"")')
    assert tool_steps.code("renew_slice", {"slice_name": "exp", "days": 2}).endswith("slice.renew(days=2.0)")
    assert tool_steps.code("web_search", {"query": "x"}) == ""


def test_result_status():
    assert tool_steps.result_status('{"slices": []}') == "ok"
    assert tool_steps.result_status("plain text") == "ok"
    assert tool_steps.result_status(json.dumps({"error": "Slice not found"})) == "failed"
    assert tool_steps.result_status(json.dumps({"error": "Tool x timed out after 300s"})) == "timeout"
    assert tool_steps.result_status(json.dumps({"error": "DESTRUCTIVE_ACTION_BLOCKED"})) == "not_run"
    assert tool_steps.result_status(json.dumps({"error": "DUPLICATE_SLICE_GUARD"})) == "not_run"
    assert tool_steps.result_status(json.dumps({"error": "x", "error_code": "TOOL_NOT_DECLARED"})) == "not_run"


def test_call_event_carries_the_explanation():
    event = tool_steps.call_event("delete_slice", {"slice_name": "old"}, {"effects": ["W2"], "decision": "ask"},
                                  reason="you asked to clean up")
    assert event["scope"] == "fabric"
    assert event["reason"] == "you asked to clean up"
    assert event["code"].endswith("slice.delete()")
    assert event["arguments"] == {"slice_name": "old"}


def test_mode_reports_the_explain_switch_and_the_offer(client):
    body = client.get("/api/policy/mode").json()
    assert (body["explain_steps"], body["explain_steps_locked"], body["guide_offered"]) == (False, False, False)

    body = client.put("/api/policy/mode", json={"explain_steps": True, "guide_offered": True}).json()
    assert (body["mode"], body["explain_steps"], body["guide_offered"]) == ("ask", True, True)

    body = client.put("/api/policy/mode", json={"mode": "guide", "explain_steps": False}).json()
    assert body["explain_steps"] is True and body["explain_steps_locked"] is True


def test_handle_it_is_unavailable_until_projects_set_limits(client):
    body = client.get("/api/policy/mode").json()
    handle = next(m for m in body["modes"] if m["id"] == "handle")
    assert handle["available"] is False and "project" in handle["unavailable_reason"]
    response = client.put("/api/policy/mode", json={"mode": "handle"})
    assert response.status_code == 409
    assert client.get("/api/policy/mode").json()["mode"] == "ask"


def test_an_agent_cannot_turn_the_switch(client):
    response = client.put("/api/policy/mode", json={"explain_steps": True}, headers={ACTOR_HEADER: "agent"})
    assert response.status_code == 403
