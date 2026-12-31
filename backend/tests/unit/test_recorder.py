"""app.recorder: the hash-chained audit record of assistant tool dispatches (spec 04 §4.1)."""

from __future__ import annotations

import asyncio
import json
import os

import pytest

from app import approvals, policy, recorder, settings_manager
from app.policy import gate
from app.routes import ai_chat


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    policy.reset_bundle_cache()
    approvals.reset()
    gate.unbind_run()
    monkeypatch.setattr(gate, "saved_mode", lambda: None)
    yield
    approvals.reset()
    gate.unbind_run()


@pytest.fixture
def ran(monkeypatch):
    calls = []

    async def fake(name, arguments, request=None):
        calls.append((name, dict(arguments)))
        return json.dumps({"ok": True, "secret_looking": "result text never stored"})

    monkeypatch.setattr(ai_chat, "_execute_tool", fake)
    return calls


def _enforce(monkeypatch, on=True):
    settings = {"gate_enforcing": True} if on else {}
    monkeypatch.setattr(settings_manager, "get_assistant_settings", lambda: settings)


def run(coro):
    return asyncio.run(coro)


def rows(session="c1"):
    return recorder.read_rows(session)


# --- a run: intent before, outcome after -------------------------------------------

def test_a_run_writes_intent_then_outcome_with_one_op_id(monkeypatch, ran):
    _enforce(monkeypatch, on=False)
    run(ai_chat.execute_tool("delete_slice", {"slice_name": "exp1"}, conversation_id="c1"))
    intent, outcome = rows()
    assert (intent["phase"], outcome["phase"]) == ("intent", "outcome")
    assert intent["op_id"] == outcome["op_id"] and intent["op_id"]
    assert intent["result"] is None
    assert outcome["result"]["status"] == "ok" and outcome["result"]["bytes"] > 0
    assert intent["tool"] == "delete_slice" and intent["effects"] == ["W2"]
    assert intent["args_canonical"] == '{"slice_name":"exp1"}'
    assert intent["gate"] == {"decision": "ask", "rule": intent["gate"]["rule"], "enforced": False,
                              "approval_id": None}
    assert intent["resources"]["resource_id"] == 'slice_name="exp1"'
    assert intent["policy_bundle"] == policy.bundle_hash()
    # The result's text is never stored, only its hash and size
    assert "never stored" not in json.dumps(rows())
    assert recorder.verify("c1")["ok"] is True


def test_the_op_id_is_the_one_sent_to_fabric(monkeypatch):
    """The row joins to the Orchestrator's records by X-LoomAI-Op-Id."""
    from app import request_actor
    seen = []
    real = request_actor.fabric_op_id

    def spy(op_id):
        seen.append(op_id)
        return real(op_id)

    monkeypatch.setattr(request_actor, "fabric_op_id", spy)

    async def fake(name, arguments, request=None):
        return "[]"

    monkeypatch.setattr(ai_chat, "_execute_tool", fake)
    run(ai_chat.execute_tool("list_slices", {}, conversation_id="c1"))
    assert seen and rows()[0]["op_id"] == seen[0]


def test_a_failing_call_records_failed_and_a_cancelled_one_unknown(monkeypatch):
    async def boom(name, arguments, request=None):
        raise RuntimeError("down")

    monkeypatch.setattr(ai_chat, "_execute_tool", boom)
    with pytest.raises(RuntimeError):
        run(ai_chat.execute_tool("list_slices", {}, conversation_id="c1"))

    async def cancelled(name, arguments, request=None):
        raise asyncio.CancelledError()

    monkeypatch.setattr(ai_chat, "_execute_tool", cancelled)
    with pytest.raises(asyncio.CancelledError):
        run(ai_chat.execute_tool("list_slices", {}, conversation_id="c1"))
    assert [(r["phase"], (r["result"] or {}).get("status")) for r in rows()] == [
        ("intent", None), ("outcome", "failed"), ("intent", None), ("outcome", "unknown")]


# --- the gate and the buttons -------------------------------------------------------

def test_a_waiting_call_and_the_buttons_are_recorded(client, monkeypatch, ran):
    _enforce(monkeypatch)
    waiting = json.loads(run(ai_chat.execute_tool("delete_slice", {"slice_name": "a"}, conversation_id="c1")))
    approval_id = waiting["approval_id"]
    client.post(f"/api/approvals/{approval_id}/approve", params={"run": "true"})
    denied = json.loads(run(ai_chat.execute_tool("delete_slice", {"slice_name": "b"}, conversation_id="c1")))
    client.post(f"/api/approvals/{denied['approval_id']}/deny")

    got = [(r["kind"], r.get("phase"), r["gate"]["decision"], r["gate"]["approval_id"],
            (r["result"] or {}).get("status")) for r in rows()]
    assert got == [
        ("dispatch", "refused", "ask", approval_id, "waiting"),
        ("approval", None, "approved", approval_id, None),
        ("dispatch", "intent", "ask", approval_id, None),
        ("dispatch", "outcome", "ask", approval_id, "ok"),
        ("dispatch", "refused", "ask", denied["approval_id"], "waiting"),
        ("approval", None, "denied", denied["approval_id"], None),
    ]
    assert rows()[1]["actor"]["kind"] == "user"
    assert recorder.verify("c1") == {"ok": True, "rows": 6, "last_hash": rows()[-1]["row_hash"],
                                     "anchored": False, "anchor_set": False, "anchored_through": 0}


def test_a_denied_call_is_one_refused_row(monkeypatch, ran):
    _enforce(monkeypatch)
    monkeypatch.setattr(gate, "decide", lambda name, *a, **k: gate.Decision(gate.DENY, gate.RULE_NO_BUNDLE))
    run(ai_chat.execute_tool("list_slices", {}, conversation_id="c1"))
    (row,) = rows()
    assert (row["phase"], row["gate"]["decision"], row["result"]["status"]) == ("refused", "deny", "not_run")
    assert ran == []


# --- fail closed when the record cannot be written ----------------------------------

def test_without_a_record_a_change_is_not_run_but_a_read_is(monkeypatch, ran):
    def broken(*a, **k):
        raise recorder.RecordError("disk full")

    monkeypatch.setattr(recorder, "append", broken)
    refused = json.loads(run(ai_chat.execute_tool("delete_slice", {"slice_name": "x"}, conversation_id="c1")))
    assert refused["error_code"] == "RECORD_UNAVAILABLE"
    from app import tool_steps
    assert tool_steps.result_status(json.dumps(refused)) == "not_run"
    run(ai_chat.execute_tool("list_slices", {}, conversation_id="c1"))
    assert ran == [("list_slices", {})]


# --- the chain ---------------------------------------------------------------------

def _three_rows():
    for i in range(3):
        recorder.append("s", {"kind": "test", "n": i})
    return recorder.audit_path("s")


def _rewrite(path, change):
    with open(path) as f:
        lines = [json.loads(line) for line in f if line.strip()]
    lines = change(lines)
    with open(path, "w") as f:
        f.writelines(json.dumps(r) + "\n" for r in lines)


def test_editing_a_row_breaks_the_chain():
    path = _three_rows()
    assert recorder.verify("s")["ok"] is True

    def edit(lines):
        lines[1]["n"] = 99
        return lines

    _rewrite(path, edit)
    assert recorder.verify("s") == {"ok": False, "rows": 1, "bad_seq": 2,
                                    "reason": "row_hash does not match the row", "anchored": False, "anchor_set": False, "anchored_through": 0}


def test_dropping_or_reordering_rows_breaks_the_chain():
    path = _three_rows()
    _rewrite(path, lambda lines: [lines[0], lines[2]])
    assert recorder.verify("s")["bad_seq"] == 3
    recorder.reset_cache()
    os.remove(path)
    path = _three_rows()
    _rewrite(path, lambda lines: [lines[1], lines[0], lines[2]])
    assert recorder.verify("s")["ok"] is False


def test_the_chain_continues_after_a_restart():
    _three_rows()
    recorder.reset_cache()           # a new process reads the tail from the file
    row = recorder.append("s", {"kind": "test", "n": 3})
    assert row["seq"] == 4 and recorder.verify("s")["rows"] == 4


def test_a_session_id_cannot_leave_the_record_directory():
    path = recorder.audit_path("../../etc/x")
    assert os.path.realpath(path).startswith(os.path.realpath(recorder.record_root()) + os.sep)
    assert recorder.audit_path("") == recorder.audit_path(None) != recorder.audit_path("c1")


# --- the file tools cannot touch it ---------------------------------------------------

@pytest.mark.real_record_dir
@pytest.mark.parametrize("tool,args", [
    ("write_file", {"path": ".loomai/record/c1/audit.jsonl", "content": "{}"}),
    ("delete_path", {"path": ".loomai/record"}),
    ("delete_path", {"path": ".loomai"}),
    ("create_directory", {"path": ".loomai/record/fake"}),
])
def test_file_tools_refuse_the_record(storage_dir, tool, args):
    recorder.reset_cache()
    recorder.append("c1", {"kind": "test"})
    result = json.loads(run(ai_chat._execute_tool(tool, args)))
    assert result["error_code"] == "RECORD_PROTECTED"
    assert recorder.verify("c1") == {"ok": True, "rows": 1, "last_hash": recorder.read_rows("c1")[0]["row_hash"],
                                     "anchored": False, "anchor_set": False, "anchored_through": 0}


@pytest.mark.real_record_dir
def test_file_tools_still_work_elsewhere(storage_dir):
    assert json.loads(run(ai_chat._execute_tool("write_file", {"path": "notes/a.txt", "content": "hi"})))\
        .get("error") is None


# --- the read API ----------------------------------------------------------------------

def test_the_api_lists_rows_and_verifies(client, monkeypatch, ran):
    _enforce(monkeypatch, on=False)
    run(ai_chat.execute_tool("list_slices", {}, conversation_id="c1"))
    assert "c1" in client.get("/api/record").json()["sessions"]
    body = client.get("/api/record/c1/audit", params={"after": 1}).json()
    assert [r["seq"] for r in body["rows"]] == [2]
    assert client.get("/api/record/c1/verify").json()["ok"] is True


def test_every_chat_dispatch_names_its_conversation():
    """A call without conversation_id is recorded under "no-session", apart from its chat."""
    import ast
    import inspect
    from app.routes import approvals as approvals_route

    for module in (ai_chat, approvals_route):
        tree = ast.parse(inspect.getsource(module))
        calls = [node for node in ast.walk(tree)
                 if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "execute_tool"]
        assert calls, module.__name__
        missing = [node.lineno for node in calls
                   if "conversation_id" not in {kw.arg for kw in node.keywords}]
        assert missing == [], f"{module.__name__}: execute_tool without conversation_id at lines {missing}"


def test_the_session_state_block_records_under_its_conversation(monkeypatch, ran):
    _enforce(monkeypatch, on=False)
    run(ai_chat._build_current_session_state_block({"exp1"}, [], "status?", None, conversation_id="c9"))
    assert [r["tool"] for r in rows("c9")] == ["get_slice", "get_slice"]
    assert rows(recorder.NO_SESSION) == []
