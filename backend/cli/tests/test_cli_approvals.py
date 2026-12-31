"""``loomai approvals``: list, show, approve and deny (WARP phase 1, step 2)."""

import json
from unittest.mock import patch

from loomai_cli.main import cli

REST = {
    "approval_id": "apr-1", "state": "pending", "surface": "rest", "tool": "POST /api/slices/{slice_name}/submit",
    "arguments": {"slice_name": "s1", "_request": {"body_sha256": "abc"}}, "effects": ["S"],
    "resource_id": "s1", "conversation_id": "harness-x", "expires": 9e9,
    "shown": {"method": "POST", "path": "/api/slices/s1/submit"},
}
CHAT = {**REST, "approval_id": "apr-2", "surface": "chat", "tool": "submit_slice", "shown": {},
        "arguments": {"slice_name": "s1"}}


def _calls(mock):
    return [(c.args[0], c.args[1], c.kwargs.get("params")) for c in mock.call_args_list]


def test_list_shows_pending_with_the_request(runner):
    with patch("loomai_cli.client.Client._request") as mock:
        mock.return_value = {"approvals": [REST]}
        result = runner.invoke(cli, ["approvals", "list"])
    assert result.exit_code == 0, result.output
    assert "POST /api/slices/s1/submit" in result.output and "apr-1" in result.output
    assert _calls(mock) == [("GET", "/approvals", {"state": "pending"})]


def test_show_hides_the_digest_record_but_names_the_body_hash(runner):
    with patch("loomai_cli.client.Client._request") as mock:
        mock.return_value = REST
        result = runner.invoke(cli, ["approvals", "show", "apr-1"])
    assert result.exit_code == 0
    assert '"slice_name": "s1"' in result.output and "_request" not in result.output
    assert "Body sha256: abc" in result.output


def test_approve_a_rest_call_only_marks_it_approved(runner, monkeypatch):
    monkeypatch.delenv("LOOMAI_ACTOR", raising=False)
    with patch("loomai_cli.client.Client._request") as mock:
        mock.side_effect = [REST, {**REST, "state": "approved"}]
        result = runner.invoke(cli, ["approvals", "approve", "apr-1"], input="y\n")
    assert result.exit_code == 0, result.output
    assert _calls(mock)[1] == ("POST", "/approvals/apr-1/approve", None)


def test_approve_a_chat_call_runs_it(runner, monkeypatch):
    monkeypatch.delenv("LOOMAI_ACTOR", raising=False)
    with patch("loomai_cli.client.Client._request") as mock:
        mock.side_effect = [CHAT, {**CHAT, "state": "approved", "status": "running"}]
        result = runner.invoke(cli, ["approvals", "approve", "apr-2"], input="y\n")
    assert result.exit_code == 0, result.output
    assert _calls(mock)[1] == ("POST", "/approvals/apr-2/approve", {"run": "true"})


def test_approve_asks_first_and_no_sends_nothing(runner, monkeypatch):
    monkeypatch.delenv("LOOMAI_ACTOR", raising=False)
    with patch("loomai_cli.client.Client._request") as mock:
        mock.return_value = REST
        result = runner.invoke(cli, ["approvals", "approve", "apr-1"], input="n\n")
    assert result.exit_code == 1
    assert [c[0] for c in _calls(mock)] == ["GET"]


def test_an_agent_terminal_cannot_approve_or_deny(runner, monkeypatch):
    monkeypatch.setenv("LOOMAI_ACTOR", "agent")
    for action in ("approve", "deny"):
        with patch("loomai_cli.client.Client._request") as mock:
            result = runner.invoke(cli, ["approvals", action, "apr-1"], input="y\n")
        assert result.exit_code != 0
        assert "not by an agent" in result.output
        mock.assert_not_called()


def test_deciding_a_closed_approval_says_so(runner, monkeypatch):
    monkeypatch.delenv("LOOMAI_ACTOR", raising=False)
    with patch("loomai_cli.client.Client._request") as mock:
        mock.return_value = {**REST, "state": "expired"}
        result = runner.invoke(cli, ["approvals", "deny", "apr-1"], input="y\n")
    assert result.exit_code != 0 and "is expired" in result.output
    assert len(mock.call_args_list) == 1


def test_json_format_passes_the_list_through(runner):
    with patch("loomai_cli.client.Client._request") as mock:
        mock.return_value = {"approvals": [REST]}
        result = runner.invoke(cli, ["--format", "json", "approvals", "list", "--all"])
    assert result.exit_code == 0
    assert json.loads(result.output)[0]["approval_id"] == "apr-1"
    assert _calls(mock) == [("GET", "/approvals", None)]
