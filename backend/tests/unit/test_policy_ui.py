"""The mode chip, the protection view and the gate fields on tool-call events."""

from __future__ import annotations

import pytest

from app import policy, settings_manager
from app.policy import gate
from app.request_actor import ACTOR_HEADER


@pytest.fixture(autouse=True)
def _fresh_bundle():
    policy.reset_bundle_cache()
    gate.unbind_run()
    yield
    gate.unbind_run()
    policy.reset_bundle_cache()


# --- explain_level ----------------------------------------------------------

def test_explain_level_names_every_ceiling_below_the_mode():
    levels = policy.bundle().levels
    result = gate.explain_level("handle", levels, model_tier="compact", env="hub")
    assert (result["mode"], result["mode_level"], result["level"]) == ("handle", "L3", "L1")
    kinds = {(c["kind"], c["value"], c["level"]) for c in result["capped_by"]}
    assert kinds == {("rulebook", "", "L2"), ("environment", "hub", "L2"), ("model", "compact", "L1")}


def test_explain_level_agrees_with_resolve_level():
    levels = policy.bundle().levels
    for mode in (None, "guide", "ask", "handle", "bogus"):
        for tier in (None, "compact", "standard", "large"):
            for env in ("hub", "local", "elsewhere"):
                expected = gate.resolve_level(mode, levels, model_tier=tier, env=env)
                got = gate.explain_level(mode, levels, model_tier=tier, env=env)
                assert (got["mode"], got["level"]) == expected


def test_guide_me_is_never_reported_as_capped():
    levels = policy.bundle().levels
    assert gate.explain_level("guide", levels, model_tier="compact", env="hub")["capped_by"] == []


def test_an_unknown_model_is_reported_as_the_cap():
    levels = policy.bundle().levels
    result = gate.explain_level("ask", levels, model_tier=None, env="local")
    assert {"kind": "model", "value": "unknown", "level": "L1"} in result["capped_by"]


# --- /api/policy/mode -------------------------------------------------------

def test_get_mode_reports_the_default_and_every_mode(client):
    body = client.get("/api/policy/mode").json()
    assert body["ok"] is True and body["enforcing"] is False
    assert body["mode"] == "ask" and body["label"] == "Ask me"
    assert [m["id"] for m in body["modes"]] == ["guide", "ask", "handle"]
    assert [m["label"] for m in body["modes"]] == ["Guide me", "Ask me", "Handle it"]


def test_put_mode_saves_it_and_the_gate_reads_it(client):
    body = client.put("/api/policy/mode", json={"mode": "guide"}).json()
    assert (body["mode"], body["level"]) == ("guide", "L0")
    assert settings_manager.get_assistant_settings()["mode"] == "guide"
    assert gate.decide("list_slices").decision == "ask"
    assert client.get("/api/policy/mode").json()["mode"] == "guide"


def test_put_mode_refuses_a_value_that_is_not_a_mode(client):
    response = client.put("/api/policy/mode", json={"mode": "yolo"})
    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "unknown_mode"
    assert client.get("/api/policy/mode").json()["mode"] == "ask"


def test_an_agent_cannot_set_the_mode(client):
    response = client.put("/api/policy/mode", json={"mode": "handle"}, headers={ACTOR_HEADER: "agent"})
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "agent_cannot_set_mode"
    assert client.get("/api/policy/mode").json()["mode"] == "ask"


def test_mode_without_a_level_table_is_not_ok(client, monkeypatch):
    monkeypatch.setattr(policy, "_bundle", policy.PolicyBundle(version=0, tools={}, hash="", load_error="broken"))
    assert client.get("/api/policy/mode").json()["ok"] is False
    assert client.put("/api/policy/mode", json={"mode": "ask"}).status_code == 503


# --- /api/protection --------------------------------------------------------

def test_protection_view_is_honest_while_the_gate_only_records(client):
    body = client.get("/api/protection").json()
    rows = {row["id"]: row for row in body["rows"]}
    assert body["enforcing"] is False
    assert rows["mode"]["status"] == "not_in_force"
    assert rows["rules"]["status"] == "in_force"
    assert rows["coding_agents"]["status"] == "advisory"
    assert rows["boundary"]["status"] == "not_in_force"
    assert rows["approvals"]["status"] == "not_in_force"
    assert rows["confirm"]["status"] == "in_force"
    assert rows["receipts"]["status"] == "advisory"  # recorded, but not anchored outside
    for row in body["rows"]:
        assert row["status"] in {"in_force", "not_in_force", "advisory", "unknown"}
        assert row["title"] and row["summary"]


def _rows(client):
    return {row["id"]: row for row in client.get("/api/protection").json()["rows"]}


def test_protection_view_follows_gate_enforcement(client, monkeypatch):
    monkeypatch.setattr(gate, "enforcing", lambda: True)
    rows = _rows(client)
    assert rows["mode"]["status"] == "in_force"
    assert rows["approvals"]["status"] == "in_force"
    assert rows["confirm"]["status"] == "not_in_force"  # buttons replace typed consent
    assert rows["coding_agents"]["status"] == "in_force"


def test_protection_view_follows_the_credential_boundary(client, monkeypatch):
    import app.agent_boundary as ab
    monkeypatch.setattr(ab, "boundary_on", lambda: True)
    rows = _rows(client)
    assert rows["boundary"]["status"] == "in_force"
    # Even with the gate only recording, the boundary makes it stop commands and undeclared calls
    assert rows["coding_agents"]["status"] == "in_force"
    assert not any("bypassing the gate" in d for d in rows["coding_agents"]["details"])
    monkeypatch.setattr(ab, "boundary_on", lambda: False)
    rows = _rows(client)
    assert rows["boundary"]["status"] == "not_in_force"
    assert any("bypassing the gate" in d for d in rows["coding_agents"]["details"])


def test_protection_view_follows_the_receipt_anchor(client, monkeypatch):
    from app import record_anchor
    monkeypatch.setattr(record_anchor, "anchor_url", lambda: "https://hub.example/anchor")
    assert _rows(client)["receipts"]["status"] == "in_force"
    monkeypatch.setattr(record_anchor, "anchor_url", lambda: "")
    assert _rows(client)["receipts"]["status"] == "advisory"


def test_protection_view_reports_harness_command_approval(client, monkeypatch):
    import app.harness_config as hc
    monkeypatch.setattr(hc, "_command_approval_enabled", lambda: False)
    assert any("command approval is off" in d for d in _rows(client)["coding_agents"]["details"])


def test_protection_view_reports_the_lease_cap(client, monkeypatch):
    monkeypatch.setattr(settings_manager, "get_max_slice_lease_hours", lambda: 6)
    rows = {row["id"]: row for row in client.get("/api/protection").json()["rows"]}
    assert rows["lease_cap"]["status"] == "in_force" and "6 hours" in rows["lease_cap"]["summary"]
    monkeypatch.setattr(settings_manager, "get_max_slice_lease_hours", lambda: None)
    rows = {row["id"]: row for row in client.get("/api/protection").json()["rows"]}
    assert rows["lease_cap"]["status"] == "not_in_force"


def test_protection_view_with_a_broken_rulebook(client, monkeypatch):
    monkeypatch.setattr(policy, "_bundle", policy.PolicyBundle(version=0, tools={}, hash="", load_error="broken"))
    rows = {row["id"]: row for row in client.get("/api/protection").json()["rows"]}
    assert rows["rules"]["status"] == "not_in_force"
    assert rows["mode"]["status"] == "unknown"


# --- tool_call events -------------------------------------------------------

def test_the_tool_call_event_carries_the_gate_decision():
    from app.routes.ai_chat import _gate_event

    gate.bind_run(model_tier="standard", mode="ask")
    assert _gate_event("list_slices") == {
        "decision": "auto", "rule": "L2.auto", "level": "L2", "effects": ["R"], "asks": [], "enforcing": False,
    }
    submit = _gate_event("submit_slice")
    assert (submit["decision"], submit["asks"]) == ("ask", ["S"])
    assert _gate_event("no_such_tool")["decision"] == "deny"
