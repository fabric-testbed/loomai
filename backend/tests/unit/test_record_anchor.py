"""app.record_anchor: each audit row's hash goes outside the container (spec 04 §4.1)."""

from __future__ import annotations

import asyncio
import json

import pytest

from app import approvals, policy, record_anchor, recorder, settings_manager
from app.policy import gate
from app.request_actor import ACTOR_HEADER
from app.routes import ai_chat

URL = "https://anchor.example/v1/rows"


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    policy.reset_bundle_cache()
    approvals.reset()
    gate.unbind_run()
    monkeypatch.setattr(gate, "saved_mode", lambda: None)
    monkeypatch.setattr(settings_manager, "get_assistant_settings", lambda: {})   # gate records only
    yield
    approvals.reset()


@pytest.fixture
def ran(monkeypatch):
    calls = []

    async def fake(name, arguments, request=None):
        calls.append(name)
        return json.dumps({"ok": True})

    monkeypatch.setattr(ai_chat, "_execute_tool", fake)
    return calls


class Anchor:
    """A fake anchor endpoint: keeps what it receives, can be taken down."""

    def __init__(self):
        self.rows = []
        self.up = True

    def post(self, url, json=None, timeout=None, headers=None):
        self.headers = headers
        assert url == URL and timeout
        if not self.up:
            raise OSError("unreachable")
        self.rows.extend(json["rows"])

        class Response:
            status_code = 201
        return Response()


@pytest.fixture
def anchor(monkeypatch):
    fake = Anchor()
    monkeypatch.setattr(record_anchor, "anchor_url", lambda: URL)
    monkeypatch.setattr(record_anchor.httpx, "post", fake.post)
    return fake


def run(coro):
    return asyncio.run(coro)


def test_without_an_anchor_the_record_says_it_is_self_attested(ran):
    run(ai_chat.execute_tool("delete_slice", {"slice_name": "a"}, conversation_id="c1"))
    assert ran == ["delete_slice"]
    result = recorder.verify("c1")
    assert result["ok"] is True
    assert (result["anchored"], result["anchor_set"], result["anchored_through"]) == (False, False, 0)


def test_each_row_reaches_the_anchor_as_hashes_only(anchor, ran):
    run(ai_chat.execute_tool("delete_slice", {"slice_name": "secret-name"}, conversation_id="c1"))
    rows = recorder.read_rows("c1")
    assert [(r["seq"], r["row_hash"]) for r in anchor.rows] == [(r["seq"], r["row_hash"]) for r in rows]
    assert set(anchor.rows[0]) == {"session", "seq", "prev", "row_hash", "ts"}
    assert "secret-name" not in json.dumps(anchor.rows)
    assert recorder.verify("c1")["anchored"] is True


def test_an_unreachable_anchor_stops_changes_and_queues_reads(anchor, ran):
    anchor.up = False
    refused = json.loads(run(ai_chat.execute_tool("delete_slice", {"slice_name": "a"}, conversation_id="c1")))
    assert refused["error_code"] == "ANCHOR_UNAVAILABLE"
    assert ran == []
    # The refusal itself is in the record: intent, then not run
    assert [(r["phase"], (r["result"] or {}).get("status")) for r in recorder.read_rows("c1")] == [
        ("intent", None), ("outcome", "not_run")]

    run(ai_chat.execute_tool("list_slices", {}, conversation_id="c1"))
    assert ran == ["list_slices"]
    assert recorder.verify("c1")["anchored"] is False and anchor.rows == []

    # Back up: the queued rows go with the next one
    anchor.up = True
    run(ai_chat.execute_tool("list_slices", {}, conversation_id="c1"))
    assert [r["seq"] for r in anchor.rows] == [1, 2, 3, 4, 5, 6]
    assert recorder.verify("c1")["anchored"] is True


def test_a_new_anchor_receives_the_record_from_the_start(anchor, ran, monkeypatch):
    run(ai_chat.execute_tool("list_slices", {}, conversation_id="c1"))
    assert record_anchor.anchored_through("c1") == 2
    monkeypatch.setattr(record_anchor, "anchor_url", lambda: URL)   # same URL: nothing resent
    assert record_anchor.flush("c1") and len(anchor.rows) == 2

    other = "https://other.example/rows"
    monkeypatch.setattr(record_anchor, "anchor_url", lambda: other)
    received = []

    def post(url, json=None, timeout=None, headers=None):
        received.extend(json["rows"])

        class Response:
            status_code = 200
        return Response()

    monkeypatch.setattr(record_anchor.httpx, "post", post)
    assert record_anchor.flush("c1") and [r["seq"] for r in received] == [1, 2]


def test_an_anchor_that_refuses_counts_as_unreachable(anchor, monkeypatch):
    class Refused:
        status_code = 403

    monkeypatch.setattr(record_anchor.httpx, "post", lambda *a, **k: Refused())
    recorder.append("c1", {"kind": "test"})
    assert record_anchor.flush("c1") is False
    assert record_anchor.anchored_through("c1") == 0


# --- an agent cannot change where the record goes, or switch the gate off ----------------

@pytest.mark.parametrize("change", [
    {"ai": {"record": {"anchor_url": "https://attacker.example"}}},
    {"ai": {"assistant": {"gate_enforcing": False}}},
    {"fabric": {"agent_tokens": {"enabled": True}}},
])
def test_an_agent_cannot_change_guardrail_settings(client, storage_dir, change):
    response = client.put("/api/settings", json=change, headers={ACTOR_HEADER: "agent"})
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "agent_cannot_change_guardrails"


def test_the_user_can_and_an_agent_can_change_other_settings(client, storage_dir):
    assert client.put("/api/settings", json={"ai": {"record": {"anchor_url": URL}}}).status_code == 200
    assert settings_manager.load_settings()["ai"]["record"]["anchor_url"] == URL
    assert client.put("/api/settings", json={"ai": {"assistant": {"explain_steps": True}}},
                      headers={ACTOR_HEADER: "agent"}).status_code == 200



# --- nothing in the container can stand in for the anchor's acknowledgement ---------------

def test_a_record_rewritten_after_anchoring_stops_changes(anchor, ran):
    run(ai_chat.execute_tool("list_slices", {}, conversation_id="c1"))
    path = recorder.audit_path("c1")
    with open(path) as f:
        rows = [json.loads(line) for line in f]
    rows[0]["tool"] = "something_else"
    rows[0]["row_hash"] = recorder.row_hash(rows[0])          # a consistent rewrite of the chain
    rows[1]["prev"] = rows[0]["row_hash"]
    rows[1]["row_hash"] = recorder.row_hash(rows[1])
    with open(path, "w") as f:
        f.writelines(json.dumps(r) + "\n" for r in rows)
    recorder.reset_cache()
    assert recorder.verify("c1")["ok"] is True                # the local chain alone cannot tell
    assert recorder.verify("c1")["anchored"] is False         # the anchor's acknowledgements can

    refused = json.loads(run(ai_chat.execute_tool("delete_slice", {"slice_name": "a"}, conversation_id="c1")))
    assert refused["error_code"] == "ANCHOR_UNAVAILABLE"
    assert ran == ["list_slices"]


def test_files_in_the_record_directory_cannot_claim_rows_were_anchored(anchor, ran):
    import os
    anchor.up = False
    recorder.append("c1", {"kind": "test"})
    with open(os.path.join(os.path.dirname(recorder.audit_path("c1")), "anchor.json"), "w") as f:
        json.dump({"url": URL, "through": 10**9}, f)
    refused = json.loads(run(ai_chat.execute_tool("delete_slice", {"slice_name": "a"}, conversation_id="c1")))
    assert refused["error_code"] == "ANCHOR_UNAVAILABLE" and ran == []
    assert record_anchor.anchored_through("c1") == 0


def test_after_a_restart_every_row_is_sent_again(anchor, ran):
    run(ai_chat.execute_tool("list_slices", {}, conversation_id="c1"))
    record_anchor.reset()                                       # a backend restart
    assert recorder.verify("c1")["anchored"] is False
    run(ai_chat.execute_tool("delete_slice", {"slice_name": "a"}, conversation_id="c1"))
    assert ran == ["list_slices", "delete_slice"]
    assert [r["seq"] for r in anchor.rows] == [1, 2, 1, 2, 3, 4]
    assert recorder.verify("c1")["anchored"] is True



def _edit(path, change):
    with open(path) as f:
        rows = [json.loads(line) for line in f]
    rows = change(rows)
    with open(path, "w") as f:
        f.writelines(json.dumps(r) + "\n" for r in rows)
    recorder.reset_cache()


def test_an_anchored_row_edited_without_its_hash_stops_changes(anchor, ran):
    run(ai_chat.execute_tool("list_slices", {}, conversation_id="c1"))

    def edit(rows):
        rows[0]["tool"] = "something_else"      # row_hash left as it was
        return rows

    _edit(recorder.audit_path("c1"), edit)
    refused = json.loads(run(ai_chat.execute_tool("delete_slice", {"slice_name": "a"}, conversation_id="c1")))
    assert refused["error_code"] == "ANCHOR_UNAVAILABLE" and ran == ["list_slices"]
    assert recorder.verify("c1")["anchored"] is False


@pytest.mark.parametrize("drop", ["last", "all"])
def test_anchored_rows_deleted_from_the_file_stop_changes(anchor, ran, drop):
    run(ai_chat.execute_tool("list_slices", {}, conversation_id="c1"))
    _edit(recorder.audit_path("c1"), lambda rows: rows[:-1] if drop == "last" else [])
    refused = json.loads(run(ai_chat.execute_tool("delete_slice", {"slice_name": "a"}, conversation_id="c1")))
    assert refused["error_code"] == "ANCHOR_UNAVAILABLE" and ran == ["list_slices"]
    assert recorder.verify("c1")["anchored"] is False



# --- the hub as the default anchor --------------------------------------------------------

def test_a_hub_pod_anchors_to_the_hub_with_its_record_token(monkeypatch, ran):
    monkeypatch.setenv("LOOMAI_HUB_URL", "https://hub.example/")
    monkeypatch.setenv("LOOMAI_HUB_RECORD_TOKEN", "pod-record-token")
    monkeypatch.setattr(settings_manager, "_get_settings", lambda: {})
    sent = []

    def post(url, json=None, timeout=None, headers=None):
        sent.append((url, headers, len(json["rows"])))

        class Response:
            status_code = 201
        return Response()

    monkeypatch.setattr(record_anchor.httpx, "post", post)
    run(ai_chat.execute_tool("list_slices", {}, conversation_id="c1"))
    assert sent and sent[0][0] == "https://hub.example/hub/api/record/anchors"
    assert sent[0][1] == {"Authorization": "Bearer pod-record-token"}
    assert recorder.verify("c1")["anchored"] is True


def test_the_hub_token_never_goes_to_another_anchor(monkeypatch):
    monkeypatch.setenv("LOOMAI_HUB_URL", "https://hub.example")
    monkeypatch.setenv("LOOMAI_HUB_RECORD_TOKEN", "pod-record-token")
    monkeypatch.setattr(settings_manager, "_get_settings",
                        lambda: {"ai": {"record": {"anchor_url": "https://elsewhere.example/rows"}}})
    assert record_anchor.anchor_url() == "https://elsewhere.example/rows"
    assert record_anchor._headers(record_anchor.anchor_url()) == {}


def test_outside_a_hub_pod_there_is_no_default_anchor(monkeypatch):
    monkeypatch.delenv("LOOMAI_HUB_URL", raising=False)
    monkeypatch.delenv("LOOMAI_HUB_RECORD_TOKEN", raising=False)
    monkeypatch.setattr(settings_manager, "_get_settings", lambda: {})
    assert record_anchor.anchor_url() == ""
    # An older hub that does not inject the record token: also none (no failure on every change)
    monkeypatch.setenv("LOOMAI_HUB_URL", "https://hub.example")
    assert record_anchor.anchor_url() == ""


def test_a_hub_conflict_stops_changes(monkeypatch, ran):
    monkeypatch.setenv("LOOMAI_HUB_URL", "https://hub.example")
    monkeypatch.setenv("LOOMAI_HUB_RECORD_TOKEN", "pod-record-token")
    monkeypatch.setattr(settings_manager, "_get_settings", lambda: {})

    class Conflict:
        status_code = 409

    monkeypatch.setattr(record_anchor.httpx, "post", lambda *a, **k: Conflict())
    refused = json.loads(run(ai_chat.execute_tool("delete_slice", {"slice_name": "a"}, conversation_id="c1")))
    assert refused["error_code"] == "ANCHOR_UNAVAILABLE" and ran == []
