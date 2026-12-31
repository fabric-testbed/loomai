"""Approval objects: one call, one rulebook, one use, a time limit."""

from __future__ import annotations

import pytest

from app import approvals, policy
from app.request_actor import ACTOR_HEADER


@pytest.fixture(autouse=True)
def _clean():
    policy.reset_bundle_cache()
    approvals.reset()
    yield
    approvals.reset()
    policy.reset_bundle_cache()


def _ask(tool="delete_slice", arguments=None, **kwargs):
    arguments = {"slice_name": "exp1"} if arguments is None else arguments
    return approvals.request(tool, arguments, level="L2", rule="L2.W2", **kwargs)


# --- what an approval is bound to -------------------------------------------

def test_request_records_the_call_the_rulebook_and_the_time_limit():
    approval = _ask(conversation_id="c1", actor="assistant:m")
    assert approval.state == "pending"
    assert approval.approval_id.startswith("apr-")
    assert approval.kind == "call"
    assert approval.effects == ("W2",)
    assert approval.resource_id == 'slice_name="exp1"'
    assert approval.policy_bundle == policy.bundle_hash()
    assert approval.expires - approval.created == approvals.CALL_TTL_SECONDS
    assert approval.ui_action is None
    assert approval.to_dict()["arguments"] == {"slice_name": "exp1"}


def test_call_hash_ignores_key_order_and_changes_with_one_byte():
    a = approvals.call_hash("t", {"a": 1, "b": "x"})
    assert a == approvals.call_hash("t", {"b": "x", "a": 1})
    assert a != approvals.call_hash("t", {"a": 1, "b": "x "})
    assert a != approvals.call_hash("u", {"a": 1, "b": "x"})
    assert a != approvals.call_hash("t", {"a": 1, "b": "x"}, surface="harness")
    assert a != approvals.call_hash("t", {"a": "1", "b": "x"})


def test_a_missing_resource_argument_is_shown_as_missing():
    approval = _ask(arguments={})
    assert approval.resource_id == "slice_name=<missing>"


def test_a_tool_without_resource_arguments_has_no_resource_id():
    assert approvals.request("submit_slice", {"slice_name": "s"}, level="L2", rule="L2.S").resource_id is None


def test_the_stored_arguments_are_a_copy():
    arguments = {"slice_name": "exp1"}
    approval = _ask(arguments=arguments)
    arguments["slice_name"] = "other"
    assert approval.arguments == {"slice_name": "exp1"}


def test_an_undeclared_tool_cannot_be_approved():
    with pytest.raises(approvals.ApprovalError) as err:
        approvals.request("no_such_tool", {}, level="L2", rule="x")
    assert err.value.code == "not_declared"


def test_asking_again_for_the_same_pending_call_returns_the_same_approval():
    first = _ask(conversation_id="c1")
    assert _ask(conversation_id="c1") is first
    assert _ask(conversation_id="c2") is not first
    assert _ask(arguments={"slice_name": "exp2"}, conversation_id="c1") is not first


# --- deciding ---------------------------------------------------------------

def test_approve_and_deny_only_from_pending():
    approval = _ask()
    assert approvals.approve(approval.approval_id).state == "approved"
    assert approval.ui_action == "button:approve"
    for action in (approvals.approve, approvals.deny):
        with pytest.raises(approvals.ApprovalError) as err:
            action(approval.approval_id)
        assert err.value.code == "not_pending"

    denied = _ask(arguments={"slice_name": "b"})
    assert approvals.deny(denied.approval_id).state == "denied"
    assert denied.ui_action == "button:deny"
    with pytest.raises(approvals.ApprovalError):
        approvals.approve(denied.approval_id)


def test_unknown_approval():
    with pytest.raises(approvals.ApprovalError) as err:
        approvals.approve("apr-nope")
    assert err.value.code == "not_found"


# --- consuming --------------------------------------------------------------

def test_consume_needs_an_approved_approval_for_the_exact_call_and_is_single_use():
    approval = _ask()
    assert approvals.consume("delete_slice", {"slice_name": "exp1"}) is None          # still pending
    approvals.approve(approval.approval_id)
    assert approvals.consume("delete_slice", {"slice_name": "exp2"}) is None          # another object
    assert approvals.consume("delete_slice", {"slice_name": "exp1", "force": True}) is None
    assert approvals.consume("delete_slice", {"slice_name": "exp1"}, surface="harness") is None
    used = approvals.consume("delete_slice", {"slice_name": "exp1"})
    assert used is approval and used.state == "consumed" and used.consumed is not None
    assert approvals.consume("delete_slice", {"slice_name": "exp1"}) is None          # used up


def test_a_denied_approval_is_never_consumed():
    approval = _ask()
    approvals.deny(approval.approval_id)
    assert approvals.consume("delete_slice", {"slice_name": "exp1"}) is None


def test_approval_id_narrows_and_never_widens():
    approval = _ask()
    approvals.approve(approval.approval_id)
    assert approvals.consume("delete_slice", {"slice_name": "exp1"}, approval_id="apr-other") is None
    assert approvals.consume("delete_slice", {"slice_name": "exp2"}, approval_id=approval.approval_id) is None
    assert approvals.consume("delete_slice", {"slice_name": "exp1"}, approval_id=approval.approval_id) is approval


# --- time and rulebook ------------------------------------------------------

def test_an_approval_expires_pending_or_approved(monkeypatch):
    pending, approved = _ask(), _ask(arguments={"slice_name": "b"})
    approvals.approve(approved.approval_id)
    later = approved.expires
    monkeypatch.setattr(approvals, "_now", lambda: later)
    assert approvals.get(pending.approval_id).state == "expired"
    assert approvals.consume("delete_slice", {"slice_name": "b"}) is None
    assert approved.state == "expired"
    with pytest.raises(approvals.ApprovalError):
        approvals.approve(pending.approval_id)


def test_a_rulebook_change_voids_open_approvals(monkeypatch):
    pending, approved = _ask(), _ask(arguments={"slice_name": "b"})
    approvals.approve(approved.approval_id)
    monkeypatch.setattr(policy, "bundle_hash", lambda: "sha256:" + "0" * 64)
    assert approvals.consume("delete_slice", {"slice_name": "b"}) is None
    assert approved.state == "voided"
    with pytest.raises(approvals.ApprovalError):
        approvals.approve(pending.approval_id)
    assert pending.state == "voided"


def test_no_bundle_voids_open_approvals(monkeypatch):
    approval = _ask()
    monkeypatch.setattr(policy, "bundle_hash", lambda: "")
    assert approvals.get(approval.approval_id).state == "voided"
    with pytest.raises(approvals.ApprovalError):
        _ask(arguments={"slice_name": "c"})


def test_closed_approvals_are_pruned_and_open_ones_kept(monkeypatch):
    monkeypatch.setattr(approvals, "MAX_KEPT", 3)
    keep = _ask(arguments={"slice_name": "keep"})
    for i in range(6):
        approvals.deny(_ask(arguments={"slice_name": f"s{i}"}).approval_id)
    remaining = approvals.list_approvals()
    assert keep in remaining
    assert len(remaining) <= 4


# --- the API ----------------------------------------------------------------

def test_api_lists_shows_approves_and_denies(client):
    approval = _ask()
    listed = client.get("/api/approvals", params={"state": "pending"}).json()["approvals"]
    assert [a["approval_id"] for a in listed] == [approval.approval_id]
    assert client.get(f"/api/approvals/{approval.approval_id}").json()["tool"] == "delete_slice"

    body = client.post(f"/api/approvals/{approval.approval_id}/approve").json()
    assert body["state"] == "approved" and body["ui_action"] == "button:approve"
    assert client.post(f"/api/approvals/{approval.approval_id}/deny").status_code == 409

    other = _ask(arguments={"slice_name": "b"})
    assert client.post(f"/api/approvals/{other.approval_id}/deny").json()["state"] == "denied"


def test_api_errors(client):
    assert client.get("/api/approvals/apr-nope").status_code == 404
    assert client.post("/api/approvals/apr-nope/approve").status_code == 404
    assert client.get("/api/approvals", params={"state": "maybe"}).status_code == 400


def test_an_agent_request_cannot_approve_or_deny(client):
    approval = _ask()
    headers = {ACTOR_HEADER: "agent"}
    for action in ("approve", "deny"):
        response = client.post(f"/api/approvals/{approval.approval_id}/{action}", headers=headers)
        assert response.status_code == 403
        assert response.json()["detail"]["code"] == "agent_cannot_decide"
    assert approvals.get(approval.approval_id).state == "pending"
    assert client.get("/api/approvals", headers=headers).status_code == 200
