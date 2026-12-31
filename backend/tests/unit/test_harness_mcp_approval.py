"""The harness MCP server waits for the user's approval (WARP phase 1, step 3).

When the REST gate answers 202 ``approval_required``, the MCP server polls the
approval and, once the user approves it, sends exactly the same request again
with ``X-LoomAI-Approval``. A denial or an expired approval is returned as
not run; a call still pending at the wait limit says so and calling the tool
again with the same arguments resumes waiting.
"""

from __future__ import annotations

import time

import pytest

from app import harness_mcp_server as mcp


ASKED = {"status": "approval_required", "approval_required": True, "approval_id": "apr-1",
         "expires": time.time() + 600}


class ScriptedClient(mcp.LoomAIRestClient):
    """A REST client whose responses are scripted; records what it sent."""

    def __init__(self, states, first=(202, ASKED), after=(200, {"deleted": True})):
        super().__init__("http://backend")
        self.states = list(states)
        self.first, self.after = first, after
        self.sent: list[tuple[str, str, bytes | None, str | None]] = []
        self._sleep = lambda seconds: None

    def _send(self, method, path, data, timeout, approval_id=None):
        self.sent.append((method, path, data, approval_id))
        if path.startswith("/api/approvals/"):
            state = self.states.pop(0) if self.states else "pending"
            if isinstance(state, Exception):
                raise state
            if state == 404:
                return 404, {"detail": "no"}, ""
            return 200, {"approval_id": "apr-1", "state": state}, ""
        if approval_id:
            return self.after[0], self.after[1], ""
        return self.first[0], self.first[1], ""


def test_an_approved_call_is_sent_again_unchanged_with_the_approval():
    client = ScriptedClient(["pending", "pending", "approved"])
    out = client.request("POST", "/api/slices/s1/renew", {"hours": 6})
    assert out["ok"] is True and out["body"] == {"deleted": True}
    assert out["approval_state"] == "approved"
    first, *polls, last = client.sent
    assert [p[1] for p in polls] == ["/api/approvals/apr-1"] * 3
    assert last == ("POST", "/api/slices/s1/renew", first[2], "apr-1")
    assert first[3] is None


def test_a_denied_call_is_not_sent_again():
    client = ScriptedClient(["denied"])
    out = client.request("DELETE", "/api/slices/s1")
    assert out["ok"] is False and out["body"]["error_code"] == "APPROVAL_DENIED"
    assert [s[3] for s in client.sent if not s[1].startswith("/api/approvals/")] == [None]


@pytest.mark.parametrize("state, shown", [("expired", "expired"), ("voided", "voided"), (404, "not_found")])
def test_an_approval_that_ended_is_not_valid(state, shown):
    client = ScriptedClient([state])
    out = client.request("DELETE", "/api/slices/s1")
    assert out["ok"] is False and out["body"]["error_code"] == "APPROVAL_NOT_VALID"
    assert out["approval_state"] == shown


def test_still_pending_at_the_limit_says_how_to_keep_waiting(monkeypatch):
    monkeypatch.setenv("LOOMAI_APPROVAL_WAIT_SECONDS", "0")
    client = ScriptedClient([])
    out = client.request("DELETE", "/api/slices/s1")
    assert out["ok"] is False and out["http_status"] == 202
    assert out["body"]["error_code"] == "APPROVAL_PENDING" and "same arguments" in out["body"]["message"]
    assert all(s[3] is None for s in client.sent)


def test_a_backend_restart_while_waiting_is_retried():
    client = ScriptedClient([OSError("connection refused"), "approved"])
    out = client.request("DELETE", "/api/slices/s1")
    assert out["ok"] is True and out["approval_state"] == "approved"


def test_a_plain_answer_is_returned_as_before():
    client = ScriptedClient([], first=(200, {"slices": []}))
    out = client.request("GET", "/api/slices")
    assert out["ok"] is True and out["body"] == {"slices": []}
    assert len(client.sent) == 1


def test_a_job_shows_waiting_for_approval_then_finishes():
    gate = {"open": False}

    class Gated(ScriptedClient):
        def _send(self, method, path, data, timeout, approval_id=None):
            if path.startswith("/api/approvals/") and not gate["open"]:
                self.sent.append((method, path, data, approval_id))
                time.sleep(0.01)
                return 200, {"approval_id": "apr-1", "state": "pending"}, ""
            return super()._send(method, path, data, timeout, approval_id)

    client = Gated(["approved"])
    server = mcp.MCPServer(client=client)
    job_id = server.jobs.start("renew_slice", client.request, "POST", "/api/slices/s1/renew", {"hours": 6})
    deadline = time.time() + 5
    while server.jobs.status(job_id)["status"] != "waiting_for_approval":
        assert time.time() < deadline
        time.sleep(0.01)
    assert server.jobs.status(job_id)["approval_id"] == "apr-1"
    gate["open"] = True
    while server.jobs.status(job_id)["status"] in ("running", "waiting_for_approval"):
        assert time.time() < deadline
        time.sleep(0.01)
    status = server.jobs.status(job_id)
    assert status["status"] == "succeeded" and status["result"]["approval_state"] == "approved"


def test_a_job_waits_for_the_approval_lifetime_not_the_short_limit(monkeypatch):
    monkeypatch.setenv("LOOMAI_APPROVAL_WAIT_SECONDS", "0")
    client = ScriptedClient(["pending", "pending", "approved"])
    server = mcp.MCPServer(client=client)
    job_id = server.jobs.start("renew_slice", client.request, "POST", "/api/slices/s1/renew", {"hours": 6})
    deadline = time.time() + 5
    while server.jobs.status(job_id)["status"] in ("pending", "running", "waiting_for_approval"):
        assert time.time() < deadline
        time.sleep(0.01)
    assert server.jobs.status(job_id)["result"]["approval_state"] == "approved"
