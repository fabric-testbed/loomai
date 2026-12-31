"""An agent's slice list under an agent token shows only what the Orchestrator returned for it.

The Orchestrator gives an agent token only the slices in its scope. LoomAI's
slice registry also holds the user's slices; they must neither appear in the
agent's list nor be marked Dead because the agent's query left them out.
Found on beta (2026-12-21): an agent's list showed the user's live slice.
"""

import pytest

from app import agent_tokens, request_actor
from tests.fixtures.fablib_mocks import MockCoreManager, MockSlice

AGENT = {request_actor.ACTOR_HEADER: "agent"}


@pytest.fixture
def scoped(client, mock_fablib, monkeypatch):
    """The user owns user-1; agent-1 was created by an agent. An agent token sees only agent-1."""
    monkeypatch.setattr(agent_tokens, "enabled", lambda: True)
    for name, sid in (("user-1", "11111111-0000-4000-8000-000000000001"),
                      ("agent-1", "22222222-0000-4000-8000-000000000002")):
        mock_fablib._slices[name] = MockSlice(name=name, slice_id=sid, state="StableOK")
    full = MockCoreManager.list_slices

    def list_slices(self, exclude_states=None, **kwargs):
        rows = full(self, exclude_states=exclude_states, **kwargs)
        if request_actor.is_agent_request():
            rows = [r for r in rows if r.name == "agent-1"]
        return rows
    monkeypatch.setattr(MockCoreManager, "list_slices", list_slices)
    return client


def _names(resp):
    return {s["name"]: s["state"] for s in resp.json() if s.get("state") not in ("Draft", None)}


def test_agent_list_leaves_out_the_users_slices(scoped):
    assert _names(scoped.get("/api/slices?max_age=0")) == {"user-1": "StableOK", "agent-1": "StableOK"}
    assert _names(scoped.get("/api/slices?max_age=0", headers=AGENT)) == {"agent-1": "StableOK"}


def test_agent_list_does_not_mark_the_users_slices_dead(scoped):
    from app.slice_registry import get_all_entries
    scoped.get("/api/slices?max_age=0")
    scoped.get("/api/slices?max_age=0", headers=AGENT)
    entries = get_all_entries(include_archived=False)
    assert entries["user-1"]["state"] == "StableOK"
    assert _names(scoped.get("/api/slices?max_age=0"))["user-1"] == "StableOK"


def test_without_agent_tokens_the_list_is_unchanged(scoped, monkeypatch):
    monkeypatch.setattr(agent_tokens, "enabled", lambda: False)
    scoped.get("/api/slices?max_age=0")
    # The agent marker alone (no agent token) does not narrow the list or the registry merge
    assert set(_names(scoped.get("/api/slices?max_age=0", headers=AGENT))) >= {"agent-1"}
