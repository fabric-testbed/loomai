"""The JupyterLab token: read from a file, sent by the backend, never on a command line."""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

import pytest

from app import jupyter_auth
from app.routes import jupyter

_real_sleep = asyncio.sleep


@pytest.fixture
def token_file(tmp_path, monkeypatch):
    path = tmp_path / "jupyter-token"
    monkeypatch.setenv(jupyter_auth.TOKEN_FILE_ENV, str(path))
    return path


def test_no_token_file_means_no_token(token_file):
    assert jupyter_auth.jupyter_token() == ""
    assert jupyter_auth.auth_headers() == {}
    assert "--ServerApp.token=" in jupyter_auth.launch_args("")


def test_the_token_is_read_and_sent(token_file):
    token_file.write_text("abc123\n")
    assert jupyter_auth.jupyter_token() == "abc123"
    assert jupyter_auth.auth_headers() == {"Authorization": "token abc123"}
    args = jupyter_auth.launch_args("abc123")
    assert not any(a.startswith("--ServerApp.token") for a in args)
    assert any(jupyter_auth.MCP_OFF in a for a in args)  # the unauthenticated MCP port is off
    assert not any(jupyter_auth.MCP_OFF in a for a in jupyter_auth.launch_args(""))


def test_the_boundary_turns_the_personas_off(token_file, monkeypatch):
    from app import agent_boundary
    monkeypatch.setattr(agent_boundary, "boundary_on", lambda: True)
    (ext,) = [a for a in jupyter_auth.launch_args("t") if "jpserver_extensions" in a]
    assert "'jupyter_server_mcp': False" in ext and "'jupyter_ai_acp_client': False" in ext
    monkeypatch.setattr(agent_boundary, "boundary_on", lambda: False)
    (ext,) = [a for a in jupyter_auth.launch_args("t") if "jpserver_extensions" in a]
    assert "persona" not in ext


def _start(monkeypatch):
    seen = {}

    def popen(cmd, **kwargs):
        seen["cmd"], seen["env"] = cmd, kwargs["env"]
        proc = MagicMock()
        proc.poll.return_value = 1  # exits at once; the start reports an error, which is fine here
        return proc

    monkeypatch.setattr(jupyter, "_jupyter_proc", None)
    monkeypatch.setattr(jupyter, "_jupyter_port", lambda: 8889)
    monkeypatch.setattr(jupyter, "get_tool_env", lambda: {})
    monkeypatch.setattr(jupyter, "_is_jupyter_listening", lambda port=None: False)
    monkeypatch.setattr(jupyter, "is_tool_installed", lambda name: True)
    monkeypatch.setattr(jupyter, "get_tool_binary_path", lambda name: "jupyter")
    monkeypatch.setattr(jupyter, "_configure_jupyter_ai", lambda env: None)
    monkeypatch.setattr(jupyter, "_workdir", lambda: "/tmp")
    monkeypatch.setattr(jupyter.subprocess, "Popen", popen)
    monkeypatch.setattr(jupyter.asyncio, "sleep", lambda s: _real_sleep(0))
    asyncio.run(jupyter.start_jupyter())
    return seen


def test_an_on_demand_start_passes_the_token_in_the_environment(token_file, monkeypatch):
    token_file.write_text("s3cret")
    seen = _start(monkeypatch)
    assert seen["env"]["JUPYTER_TOKEN"] == "s3cret"
    assert not any("s3cret" in a or a.startswith("--ServerApp.token") for a in seen["cmd"])


def test_an_on_demand_start_without_a_token_stays_tokenless(token_file, monkeypatch):
    monkeypatch.setenv("JUPYTER_TOKEN", "stale")
    seen = _start(monkeypatch)
    assert "--ServerApp.token=" in seen["cmd"]
    assert "JUPYTER_TOKEN" not in seen["env"]
