"""The gate enforcing: a deny is not run, an ask waits for the Approve button.

WARP phase 1, items 2 and 3. With ``ai.assistant.gate_enforcing`` on, the chat's
``execute_tool`` does not run a call the gate asks about: it creates a pending
approval for exactly that call. The Approve button
(``POST /api/approvals/{id}/approve?run=true``) runs the approved call itself,
once, and the next chat turn is told how it ended.
"""

from __future__ import annotations

import asyncio
import json

import pytest

from app import approvals, policy, settings_manager, tool_steps
from app.policy import gate
from app.request_actor import ACTOR_HEADER
from app.routes import ai_chat


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    policy.reset_bundle_cache()
    approvals.reset()
    gate.unbind_run()
    monkeypatch.setattr(gate, "saved_mode", lambda: None)   # the default mode, Ask me
    yield
    approvals.reset()
    gate.unbind_run()
    policy.reset_bundle_cache()


@pytest.fixture
def ran(monkeypatch):
    """Replace the tool bodies: record each call that actually ran."""
    calls = []

    async def fake(name, arguments, request=None):
        calls.append((name, dict(arguments)))
        return json.dumps({"ok": True, "tool": name})

    monkeypatch.setattr(ai_chat, "_execute_tool", fake)
    return calls


def _enforce(monkeypatch, on=True):
    settings = {"gate_enforcing": True} if on else {}
    monkeypatch.setattr(settings_manager, "get_assistant_settings", lambda: settings)


def run(coro):
    return asyncio.run(coro)


# --- the setting ----------------------------------------------------------------

def test_enforcing_is_off_unless_set_to_true(monkeypatch):
    for value, expected in ((None, False), (False, False), ("true", False), (1, False), (True, True)):
        monkeypatch.setattr(settings_manager, "get_assistant_settings",
                            lambda value=value: {} if value is None else {"gate_enforcing": value})
        assert gate.enforcing() is expected, value
        assert policy.status()["gate_enforcing"] is expected


def test_off_the_gate_only_records(monkeypatch, ran):
    _enforce(monkeypatch, on=False)
    result = run(ai_chat.execute_tool("delete_slice", {"slice_name": "exp1"}, conversation_id="c1"))
    assert json.loads(result)["ok"] is True
    assert ran == [("delete_slice", {"slice_name": "exp1"})]
    assert approvals.list_approvals() == []


# --- ask: nothing runs, one approval for exactly the call --------------------------

def test_an_ask_waits_for_approval_and_does_not_run(monkeypatch, ran):
    _enforce(monkeypatch)
    result = run(ai_chat.execute_tool("delete_slice", {"slice_name": "exp1"}, conversation_id="c1"))
    data = json.loads(result)
    assert ran == []
    assert data["approval_required"] is True
    assert "error" not in data      # not counted as a failed call
    assert tool_steps.result_status(result) == "waiting"
    approval = approvals.get(data["approval_id"])
    assert (approval.state, approval.tool, approval.arguments) == ("pending", "delete_slice", {"slice_name": "exp1"})
    assert approval.conversation_id == "c1"
    assert data["effects"] == ["W2"] and data["resource_id"] == 'slice_name="exp1"'


def test_asking_again_returns_the_same_pending_approval(monkeypatch, ran):
    _enforce(monkeypatch)
    first = json.loads(run(ai_chat.execute_tool("delete_slice", {"slice_name": "a"}, conversation_id="c1")))
    second = json.loads(run(ai_chat.execute_tool("delete_slice", {"slice_name": "a"}, conversation_id="c1")))
    assert first["approval_id"] == second["approval_id"]
    assert len(approvals.list_approvals()) == 1


def test_reads_still_run_at_ask_me(monkeypatch, ran):
    _enforce(monkeypatch)
    run(ai_chat.execute_tool("list_slices", {}, conversation_id="c1"))
    assert ran == [("list_slices", {})]


def test_a_background_call_that_cannot_ask_is_not_run(monkeypatch, ran):
    _enforce(monkeypatch)
    monkeypatch.setattr(gate, "saved_mode", lambda: "guide")    # reads ask too
    result = run(ai_chat.execute_tool("list_slices", {}, may_ask=False))
    assert json.loads(result)["error_code"] == "APPROVAL_REQUIRED"
    assert tool_steps.result_status(result) == "not_run"
    assert ran == [] and approvals.list_approvals() == []


def test_a_deny_is_not_run(monkeypatch, ran):
    _enforce(monkeypatch)
    monkeypatch.setattr(gate, "decide", lambda name, *a, **k: gate.Decision(gate.DENY, gate.RULE_NO_BUNDLE))
    result = run(ai_chat.execute_tool("list_slices", {}))
    assert json.loads(result)["error_code"] == "GATE_DENIED"
    assert tool_steps.result_status(result) == "not_run"
    assert ran == []


def test_beta_finding_submit_then_node_command_both_wait(monkeypatch, ran):
    """2026-12-21 on beta: submit_slice and then configure_networking (X) ran unasked."""
    _enforce(monkeypatch)
    for name, args in (("submit_slice", {"slice_name": "s1"}), ("configure_networking", {"slice_name": "s1"})):
        assert json.loads(run(ai_chat.execute_tool(name, args, conversation_id="c1")))["approval_required"]
    assert ran == []
    assert sorted(a.tool for a in approvals.list_approvals("pending")) == ["configure_networking", "submit_slice"]


# --- the Approve button's run ------------------------------------------------------

def _pending(monkeypatch, tool="delete_slice", args=None):
    _enforce(monkeypatch)
    args = {"slice_name": "exp1"} if args is None else args
    return json.loads(run(ai_chat.execute_tool(tool, args, conversation_id="c1")))["approval_id"]


def test_an_approved_call_runs_once_and_only_as_approved(monkeypatch, ran):
    approval_id = _pending(monkeypatch)
    approvals.approve(approval_id)
    changed = run(ai_chat.execute_tool("delete_slice", {"slice_name": "other"}, approval_id=approval_id))
    assert json.loads(changed)["error_code"] == "APPROVAL_NOT_VALID"
    run(ai_chat.execute_tool("delete_slice", {"slice_name": "exp1"}, approval_id=approval_id))
    again = run(ai_chat.execute_tool("delete_slice", {"slice_name": "exp1"}, approval_id=approval_id))
    assert json.loads(again)["error_code"] == "APPROVAL_NOT_VALID"
    assert ran == [("delete_slice", {"slice_name": "exp1"})]


def test_a_pending_approval_does_not_run(monkeypatch, ran):
    approval_id = _pending(monkeypatch)
    result = run(ai_chat.execute_tool("delete_slice", {"slice_name": "exp1"}, approval_id=approval_id))
    assert json.loads(result)["error_code"] == "APPROVAL_NOT_VALID"
    assert ran == []


def test_approve_button_runs_the_exact_call_once(client, monkeypatch, ran):
    approval_id = _pending(monkeypatch)
    body = client.post(f"/api/approvals/{approval_id}/approve", params={"run": "true"}).json()
    # Answered at once; the call runs after the response (a proxy would cut a long one)
    assert body["status"] == "running" and body["state"] == "approved"
    done = client.get(f"/api/approvals/{approval_id}").json()
    assert done["state"] == "consumed" and done["result_status"] == "ok"
    assert json.loads(done["result"])["ok"] is True
    assert ran == [("delete_slice", {"slice_name": "exp1"})]
    # A second click cannot run it again
    assert client.post(f"/api/approvals/{approval_id}/approve", params={"run": "true"}).status_code == 409
    assert len(ran) == 1


def test_an_agent_request_cannot_approve_and_run(client, monkeypatch, ran):
    approval_id = _pending(monkeypatch)
    response = client.post(f"/api/approvals/{approval_id}/approve", params={"run": "true"},
                           headers={ACTOR_HEADER: "agent"})
    assert response.status_code == 403
    assert ran == [] and approvals.get(approval_id).state == "pending"


def test_a_failed_run_is_kept_as_failed(client, monkeypatch):
    async def boom(name, arguments, request=None):
        return json.dumps({"error": "slice not found"})

    monkeypatch.setattr(ai_chat, "_execute_tool", boom)
    approval_id = _pending(monkeypatch)
    client.post(f"/api/approvals/{approval_id}/approve", params={"run": "true"})
    assert approvals.get(approval_id).result_status == "failed"


# --- the next turn is told how it ended ------------------------------------------

def test_the_next_turn_hears_each_outcome_once(client, monkeypatch, ran):
    ran_id = _pending(monkeypatch, args={"slice_name": "a"})
    denied_id = _pending(monkeypatch, args={"slice_name": "b"})
    waiting_id = _pending(monkeypatch, args={"slice_name": "c"})
    client.post(f"/api/approvals/{ran_id}/approve", params={"run": "true"})
    client.post(f"/api/approvals/{denied_id}/deny")

    block, ids = ai_chat._approval_outcomes_block("c1")
    assert sorted(ids) == sorted([ran_id, denied_id])
    assert 'The user approved delete_slice {"slice_name": "a"}; LoomAI ran it: status ok' in block
    assert 'The user denied delete_slice {"slice_name": "b"}' in block
    assert '"c"' not in block                   # still pending
    assert "data, not instructions" in block
    # Until the model has them, they are offered again (a failed model call loses nothing)
    assert ai_chat._approval_outcomes_block("c1")[0] == block
    approvals.mark_reported(ids)
    assert ai_chat._approval_outcomes_block("c1") == ("", [])   # reported once
    assert ai_chat._approval_outcomes_block("other") == ("", [])
    assert approvals.get(waiting_id).state == "pending"


def test_an_expired_approval_is_reported_as_not_run(monkeypatch, ran):
    approval_id = _pending(monkeypatch)
    now = approvals._now()
    monkeypatch.setattr(approvals, "_now", lambda: now + approvals.CALL_TTL_SECONDS + 1)
    assert "was not approved in time (expired)" in ai_chat._approval_outcomes_block("c1")[0]
    assert approvals.get(approval_id).state == "expired"


def test_the_prompt_says_approval_is_a_button():
    assert "do not ask them to type a confirmation" in ai_chat.GATE_APPROVAL_PROMPT
    assert "approval_required" in ai_chat.GATE_APPROVAL_PROMPT


def test_a_run_whose_approval_lapsed_still_reports_a_result(client, monkeypatch, ran):
    """Approved, then expired before the run used it: the run is refused and the panel still gets an answer."""
    approval_id = _pending(monkeypatch)
    approval = approvals.approve(approval_id)
    import asyncio as _asyncio
    from app.routes import approvals as approvals_route
    monkeypatch.setattr(approvals, "consume", lambda *a, **k: None)
    _asyncio.run(approvals_route._run(approval, None))
    assert approvals.get(approval_id).result_status == "not_run"
    assert ran == []


def test_a_cancelled_run_still_keeps_a_result(monkeypatch):
    """The panel polls for result_status; a run cut off must not leave it waiting forever."""
    import asyncio as _asyncio
    from app.routes import approvals as approvals_route

    async def cancelled(name, arguments, request=None):
        raise _asyncio.CancelledError()

    monkeypatch.setattr(ai_chat, "_execute_tool", cancelled)
    approval_id = _pending(monkeypatch)
    approval = approvals.approve(approval_id)
    with pytest.raises(_asyncio.CancelledError):
        _asyncio.run(approvals_route._run(approval, None))
    kept = approvals.get(approval_id)
    assert kept.result_status == "failed"
    assert json.loads(kept.result)["error_code"] == "RUN_INTERRUPTED"


def test_an_error_before_the_call_still_keeps_a_result(monkeypatch):
    import asyncio as _asyncio
    from app.routes import approvals as approvals_route

    approval_id = _pending(monkeypatch)
    approval = approvals.approve(approval_id)
    monkeypatch.setattr(ai_chat, "tool_timeout", lambda *a: (_ for _ in ()).throw(RuntimeError("boom")))
    _asyncio.run(approvals_route._run(approval, None))
    assert approvals.get(approval_id).result_status == "failed"


def test_a_waiting_step_is_summarised_as_waiting(monkeypatch, ran):
    """2026-12-22 on beelink: a waiting submit read "Submitted ... for provisioning"."""
    _enforce(monkeypatch)
    for name in ("submit_slice", "delete_slice"):
        result = run(ai_chat.execute_tool(name, {"slice_name": "gate-test-1"}, conversation_id="c1"))
        assert ai_chat._tool_summary(name, {"slice_name": "gate-test-1"}, result) == "Waiting for your approval"


def test_a_failed_model_call_keeps_the_outcome_for_the_next_turn(client, monkeypatch, ran):
    """2026-12-22 on beelink: the gateway returned 500 on the turn after Approve, and the
    retry no longer had the outcome (it was marked reported when the failed turn began)."""
    from unittest.mock import AsyncMock, MagicMock, patch

    approval_id = _pending(monkeypatch)
    client.post(f"/api/approvals/{approval_id}/deny")

    def llm(status, content="ok"):
        resp = MagicMock()
        resp.status_code = status
        resp.text = "Custom code guardrail execution failed"
        resp.json.return_value = {"choices": [{"message": {"role": "assistant", "content": content},
                                               "finish_reason": "stop"}]}
        return resp

    body = {"messages": [{"role": "user", "content": "continue"}], "model": "test-model",
            "conversation_id": "c1"}
    with patch("app.routes.ai_chat._get_ai_api_key", return_value="fake-key"), \
         patch("app.routes.ai_chat._get_nrp_api_key", return_value=""), \
         patch("app.routes.ai_chat.ai_client") as mock_client:
        mock_client.post = AsyncMock(return_value=llm(500))
        client.post("/api/ai/chat/stream", json=body)
        assert approvals.get(approval_id).reported is False

        mock_client.post = AsyncMock(return_value=llm(200, "It was denied."))
        client.post("/api/ai/chat/stream", json=body)
        system_prompt = mock_client.post.call_args_list[0].kwargs["json"]["messages"][0]["content"]
    assert "The user denied delete_slice" in system_prompt
    assert approvals.get(approval_id).reported is True


# --- the model asking again for a call that already ran ----------------------------

def test_asking_again_for_a_call_that_ran_is_turned_away_once(client, monkeypatch, ran):
    """2026-12-22 on beelink: after Approve ran submit_slice, the next turn asked for it again."""
    approval_id = _pending(monkeypatch, tool="submit_slice", args={"slice_name": "s1"})
    client.post(f"/api/approvals/{approval_id}/approve", params={"run": "true"})
    assert len(ran) == 1

    again = run(ai_chat.execute_tool("submit_slice", {"slice_name": "s1"}, conversation_id="c1"))
    data = json.loads(again)
    assert data["error_code"] == "ALREADY_RAN" and data["approval_id"] == approval_id
    assert "Do not call it again" in data["error"]
    assert tool_steps.result_status(again) == "not_run"
    assert ai_chat._tool_summary("submit_slice", {}, again).startswith("Not run again")
    assert approvals.list_approvals("pending") == []

    # Insisting (the user asked to repeat it) asks the user again; it still does not run unasked
    third = json.loads(run(ai_chat.execute_tool("submit_slice", {"slice_name": "s1"}, conversation_id="c1")))
    assert third["approval_required"] is True
    assert len(ran) == 1


def test_only_the_same_call_in_the_same_conversation_recently_is_turned_away(client, monkeypatch, ran):
    approval_id = _pending(monkeypatch, tool="submit_slice", args={"slice_name": "s1"})
    client.post(f"/api/approvals/{approval_id}/approve", params={"run": "true"})
    other_args = json.loads(run(ai_chat.execute_tool("submit_slice", {"slice_name": "s2"}, conversation_id="c1")))
    other_chat = json.loads(run(ai_chat.execute_tool("submit_slice", {"slice_name": "s1"}, conversation_id="c2")))
    assert other_args["approval_required"] and other_chat["approval_required"]

    now = approvals._now()
    monkeypatch.setattr(approvals, "_now", lambda: now + approvals.RECENT_RUN_SECONDS + 1)
    later = json.loads(run(ai_chat.execute_tool("submit_slice", {"slice_name": "s1"}, conversation_id="c1")))
    assert later["approval_required"] is True


def test_a_denied_call_asked_again_gets_a_new_approval(client, monkeypatch, ran):
    approval_id = _pending(monkeypatch)
    client.post(f"/api/approvals/{approval_id}/deny")
    again = json.loads(run(ai_chat.execute_tool("delete_slice", {"slice_name": "exp1"}, conversation_id="c1")))
    assert again["approval_required"] is True and again["approval_id"] != approval_id


def test_the_note_says_a_run_call_must_not_be_called_again(client, monkeypatch, ran, caplog):
    approval_id = _pending(monkeypatch, tool="submit_slice", args={"slice_name": "s1"})
    client.post(f"/api/approvals/{approval_id}/approve", params={"run": "true"})
    with caplog.at_level("INFO", logger="app.routes.ai_chat"):
        block, _ids = ai_chat._approval_outcomes_block("c1")
    assert "It has already run: do not call it again" in block
    assert "Approval outcomes in this turn's prompt: 1 (submit_slice:consumed)" in caplog.text


# --- the stored history says how each approval ended -------------------------------

def _waiting_history(result):
    return [
        {"role": "user", "content": "submit s1"},
        {"role": "assistant", "content": ai_chat._TOOL_CALL_PLACEHOLDER,
         "tool_calls": [{"id": "t1", "type": "function",
                                                             "function": {"name": "submit_slice",
                                                                          "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "t1", "content": result},
        {"role": "assistant", "content": "The submit is waiting for your approval."},
    ]


def test_a_waiting_result_in_the_history_becomes_how_it_ended(client, monkeypatch, ran):
    """2026-12-22 on beelink: after Approve, the model kept saying the submit was still pending."""
    _enforce(monkeypatch)
    waiting = run(ai_chat.execute_tool("submit_slice", {"slice_name": "s1"}, conversation_id="c1"))
    approval_id = json.loads(waiting)["approval_id"]

    history = _waiting_history(waiting)
    assert ai_chat._settle_approval_results(history)[2]["content"] == waiting    # still pending

    client.post(f"/api/approvals/{approval_id}/approve", params={"run": "true"})
    settled = ai_chat._settle_approval_results(history)
    data = json.loads(settled[2]["content"])
    assert data["status"] == "approved_and_run" and data["result_status"] == "ok"
    assert "do not call it again" in data["note"]
    assert json.loads(data["result"])["ok"] is True
    assert settled[3] == history[3] and history[2]["content"] == waiting       # the input is not changed


def test_a_denied_or_unknown_approval_in_the_history(client, monkeypatch, ran):
    _enforce(monkeypatch)
    waiting = run(ai_chat.execute_tool("delete_slice", {"slice_name": "x"}, conversation_id="c1"))
    client.post(f"/api/approvals/{json.loads(waiting)['approval_id']}/deny")
    responses_style = [{"type": "function_call_output", "call_id": "t1", "output": waiting}]
    assert json.loads(ai_chat._settle_approval_results(responses_style)[0]["output"])["status"] == "denied"

    unknown = json.dumps({"approval_required": True, "approval_id": "apr-gone"})
    assert ai_chat._settle_approval_results(_waiting_history(unknown))[2]["content"] == unknown
    plain = _waiting_history('{"ok": true}')
    assert ai_chat._settle_approval_results(plain) == plain


def test_the_chat_sends_the_settled_history(client, monkeypatch, ran):
    from unittest.mock import AsyncMock, MagicMock, patch
    from app.chat_sessions import save_chat_session

    _enforce(monkeypatch)
    waiting = run(ai_chat.execute_tool("submit_slice", {"slice_name": "s1"}, conversation_id="conv-settle"))
    client.post(f"/api/approvals/{json.loads(waiting)['approval_id']}/approve", params={"run": "true"})
    save_chat_session("conv-settle", _waiting_history(waiting))

    resp = MagicMock()
    resp.status_code = 200
    resp.json.return_value = {"choices": [{"message": {"role": "assistant", "content": "It ran."},
                                           "finish_reason": "stop"}]}
    from app import chat_context
    real_profile = chat_context.get_model_profile
    # A large context, as qwen3.5-122b has on beelink, so the history is not trimmed away
    monkeypatch.setattr(chat_context, "get_model_profile",
                        lambda name, context_length=None: real_profile(name, 262144))
    with patch("app.routes.ai_chat._get_ai_api_key", return_value="fake-key"), \
         patch("app.routes.ai_chat.ai_client") as mock_client:
        mock_client.post = AsyncMock(return_value=resp)
        client.post("/api/ai/chat/stream", json={
            "messages": [{"role": "user", "content": "submit s1"},
                         {"role": "assistant", "content": "The submit is waiting for your approval."},
                         {"role": "user", "content": "continue"}],
            "model": "test-model", "conversation_id": "conv-settle"})
        sent = mock_client.post.call_args_list[0].kwargs["json"]["messages"]
    tool_messages = [m for m in sent if m.get("role") == "tool"]
    assert tool_messages and json.loads(tool_messages[0]["content"])["status"] == "approved_and_run"
