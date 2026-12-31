"""Coding agents as a separate Unix user: off by default, and nothing of the backend's leaks."""

from __future__ import annotations

import os
import pwd
from types import SimpleNamespace

import pytest

from app import agent_boundary as ab


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    ab._agent_pw.cache_clear()
    yield
    ab._agent_pw.cache_clear()


@pytest.fixture
def agent_user(monkeypatch):
    """The boundary on, with an agent user that is not this process."""
    pw = SimpleNamespace(pw_uid=os.getuid() + 4242, pw_name="agent", pw_dir="/home/agent")
    monkeypatch.setenv(ab.BOUNDARY_ENV, "1")
    monkeypatch.setattr(ab.pwd, "getpwnam", lambda name: pw)
    return pw


def test_off_by_default_even_with_the_user(monkeypatch):
    monkeypatch.delenv(ab.BOUNDARY_ENV, raising=False)
    monkeypatch.setattr(ab.pwd, "getpwnam", lambda name: SimpleNamespace(pw_uid=4242, pw_name="agent", pw_dir="/x"))
    assert ab.agent_uid() is None and not ab.enabled() and not ab.boundary_on()
    assert ab.secret_config_mode() == 0o600


def test_on_but_no_user_identifies_no_agent(monkeypatch):
    monkeypatch.setenv(ab.BOUNDARY_ENV, "1")

    def missing(name):
        raise KeyError(name)

    monkeypatch.setattr(ab.pwd, "getpwnam", missing)
    assert ab.agent_uid() is None and not ab.boundary_on()  # and enabled() refuses: see below


def test_the_agent_gets_only_what_it_is_given(agent_user, monkeypatch):
    monkeypatch.setenv("FABRIC_TOKEN_LOCATION", "/home/fabric/work/fabric_config/id_token.json")
    monkeypatch.setenv("HUB_SECRET", "s3cret")
    monkeypatch.setenv("PATH", "/usr/bin")
    argv, env = ab.agent_command(["opencode"], {"OPENAI_API_KEY": "k", "HOME": "/home/fabric"})
    assert argv[:5] == ["sudo", "-n", "-H", "-u", "agent"] and argv[-1] == "opencode"
    assert "FABRIC_TOKEN_LOCATION" not in env and "HUB_SECRET" not in env and "HOME" not in env
    assert env["OPENAI_API_KEY"] == "k" and env["PATH"] == "/usr/bin"
    # TMPDIR goes on argv: the C library drops it from sudo's environment
    assert "TMPDIR" not in env and argv[7:9] == ["env", "TMPDIR=/home/agent/tmp"]
    preserved = argv[5].split("=", 1)[1].split(",")
    assert set(preserved) == set(env) and "k" not in " ".join(argv)


def test_configs_with_keys_are_shared_with_the_agent_only_when_on(agent_user):
    assert ab.enabled() and ab.secret_config_mode() == 0o660


def test_chmod_of_the_other_users_file_is_tolerated_only_when_on(tmp_path, monkeypatch):
    target = tmp_path / "f"
    target.write_text("x")

    def denied(path, mode):
        raise PermissionError(path)

    monkeypatch.setattr(ab.os, "chmod", denied)
    monkeypatch.delenv(ab.BOUNDARY_ENV, raising=False)
    with pytest.raises(PermissionError):
        ab.set_mode(target, 0o755)
    monkeypatch.setenv(ab.BOUNDARY_ENV, "1")
    monkeypatch.setattr(ab.pwd, "getpwnam", lambda name: SimpleNamespace(pw_uid=4242, pw_name="agent", pw_dir="/x"))
    ab._agent_pw.cache_clear()
    ab.set_mode(target, 0o755)  # no error


def test_the_agent_process_itself_does_not_wrap_again(monkeypatch):
    monkeypatch.setenv(ab.BOUNDARY_ENV, "1")
    me = pwd.getpwuid(os.getuid())
    monkeypatch.setattr(ab.pwd, "getpwnam", lambda name: me)
    assert ab.boundary_on() and not ab.enabled()


def test_a_missing_or_unfit_agent_user_refuses_rather_than_failing_open(monkeypatch):
    monkeypatch.setenv(ab.BOUNDARY_ENV, "1")

    def missing(name):
        raise KeyError(name)

    monkeypatch.setattr(ab.pwd, "getpwnam", missing)
    with pytest.raises(ab.BoundaryUnavailable):
        ab.enabled()
    ab._agent_pw.cache_clear()
    monkeypatch.setattr(ab.pwd, "getpwnam", lambda name: SimpleNamespace(pw_uid=0, pw_name="root", pw_dir="/root"))
    with pytest.raises(ab.BoundaryUnavailable):
        ab.enabled()


def test_uvicorn_must_not_trust_proxy_headers(monkeypatch, agent_user):
    import sys
    monkeypatch.setattr(sys, "argv", ["/usr/local/bin/uvicorn", "app.main:app", "--port", "8000"])
    with pytest.raises(ab.BoundaryUnavailable):
        ab.enabled()
    ab._agent_pw.cache_clear()
    monkeypatch.setattr(sys, "argv", ["/usr/local/bin/uvicorn", "app.main:app", "--no-proxy-headers"])
    assert ab.enabled()


def test_agents_may_not_reach_credentials_through_the_backend(tmp_path, monkeypatch):
    work = tmp_path / "work"
    (work / "fabric_config").mkdir(parents=True)
    (work / "my_artifacts").mkdir()
    (work / ".ai-tools").mkdir()
    monkeypatch.delenv("FABRIC_CONFIG_DIR", raising=False)
    roots = [str(work)]
    w = str(work.resolve())
    assert ab.agent_denied_path(f"{w}/fabric_config/id_token.json", roots)
    assert ab.agent_denied_path(f"{w}/.loomai/users/u1/fabric_config/slice_key", roots)
    assert ab.agent_denied_path("/home/fabric/.bashrc", roots)
    assert not ab.agent_denied_path(f"{w}/my_artifacts/w/weave.json", roots)
    assert not ab.agent_denied_path(f"{w}/.ai-tools/venv/bin/x", roots)
    assert ab.agent_denied_path(f"{w}/.ai-tools/venv/bin/x", roots, writable=True)
    assert ab.agent_denied_path(f"{w}/.git/config", roots, writable=True)


def test_the_backend_will_not_follow_a_link_the_agent_made(tmp_path, monkeypatch):
    work = tmp_path / "work"
    (work / "fabric_config").mkdir(parents=True)
    (work / "fabric_config" / "id_token.json").write_text("{}")
    (work / "my_artifacts" / "w").mkdir(parents=True)
    (work / "my_artifacts" / "w" / "weave.json").symlink_to(work / "fabric_config" / "id_token.json")
    (work / "my_artifacts" / "plain.txt").write_text("ok")
    monkeypatch.setenv("FABRIC_STORAGE_DIR", str(work))
    # Links here are this test's own: stand them in for the agent's
    monkeypatch.setattr(ab, "agent_uid", lambda: os.getuid())
    monkeypatch.setattr(ab, "agent_home", lambda: None)
    with pytest.raises(ab.RefusedLink):
        ab._audit_open("open", (str(work / "my_artifacts" / "w" / "weave.json"), "r", 0))
    ab._audit_open("open", (str(work / "my_artifacts" / "plain.txt"), "r", 0))  # no link: fine
    ab._audit_open("open", ("/etc/hosts", "r", 0))  # outside the watched roots
    ab._audit_open("open", (3, "r", 0))  # a descriptor
    # A link someone else made, to an ordinary file, is followed
    monkeypatch.setattr(ab, "agent_uid", lambda: os.getuid() + 4242)
    (work / "my_artifacts" / "w" / "readme").symlink_to(work / "my_artifacts" / "plain.txt")
    ab._audit_open("open", (str(work / "my_artifacts" / "w" / "readme"), "r", 0))


def test_weave_json_cannot_name_files_outside_the_weave(tmp_path):
    import json
    from app.routes import templates
    w = tmp_path / "w"
    w.mkdir()
    (w / "weave.json").write_text(json.dumps({"log_file": "/etc/loomai/jupyter-token",
                                               "run_script": "../../fabric_config/x.sh"}))
    config = templates._read_weave_config(str(w))
    assert config["log_file"] == "weave.log" and config["run_script"] == "weave.sh"
    (w / "weave.json").write_text(json.dumps({"log_file": "logs/run.log", "run_script": "deploy.sh"}))
    config = templates._read_weave_config(str(w))
    assert config["log_file"] == "logs/run.log" and config["run_script"] == "deploy.sh"


def test_a_laundered_link_to_credentials_is_still_refused(tmp_path, monkeypatch):
    # A link the agent planted, chowned to fabric by a restart: not the
    # agent's any more, but it points at a key and is not one of the backend's
    work = tmp_path / "work"
    (work / "fabric_config").mkdir(parents=True)
    (work / "fabric_config" / "slice_key").write_text("k")
    (work / "my_artifacts" / "p" / "tools").mkdir(parents=True)
    (work / "my_artifacts" / "p" / "tools" / "t.txt").symlink_to(work / "fabric_config" / "slice_key")
    (work / "my_artifacts" / "p" / "tools" / "ok.txt").symlink_to(work / "my_artifacts" / "p")
    monkeypatch.setenv("FABRIC_STORAGE_DIR", str(work))
    monkeypatch.setattr(ab, "agent_uid", lambda: os.getuid() + 4242)  # nobody's links are the agent's
    monkeypatch.setattr(ab, "agent_home", lambda: None)
    with pytest.raises(PermissionError):
        ab._audit_open("open", (str(work / "my_artifacts" / "p" / "tools" / "t.txt"), "r", 0))
    ab._audit_open("open", (str(work / "my_artifacts" / "p" / "tools" / "ok.txt"), "r", 0))


def test_run_metadata_cannot_name_a_log_outside_storage(tmp_path, monkeypatch):
    from app import run_manager
    storage = tmp_path / "work"
    (storage / ".runs" / "r1").mkdir(parents=True)
    monkeypatch.setattr("app.user_context.get_user_storage", lambda: str(storage))
    monkeypatch.setattr(run_manager, "_run_dir", lambda rid: str(storage / ".runs" / rid))
    default = str(storage / ".runs" / "r1" / "output.log")
    assert run_manager._trusted_log_path("r1", {"log_path": "/etc/loomai/jupyter-token"}) == default
    assert run_manager._trusted_log_path("r1", {"log_path": str(storage / "fabric_config" / "id_token.json")}) == default
    ok = str(storage / "my_artifacts" / "w" / "weave.log")
    assert run_manager._trusted_log_path("r1", {"log_path": ok}) == ok


def test_the_backend_runs_no_git_in_a_repository_others_can_write(tmp_path, monkeypatch):
    from app.routes import ai_terminal
    monkeypatch.setattr(ab, "boundary_on", lambda: True)
    git = tmp_path / ".git"
    (git / "hooks").mkdir(parents=True)
    (git / "config").write_text("[core]\n")
    for p in (git, git / "hooks", git / "config"):
        os.chmod(p, 0o700 if p.is_dir() else 0o600)
    assert ai_terminal._git_repo_trusted(str(git))
    os.chmod(git / "hooks", 0o770)
    assert not ai_terminal._git_repo_trusted(str(git))
    assert ai_terminal._git_cmd("commit")[1:3] == ["-c", "core.hooksPath=/dev/null"]
    monkeypatch.setattr(ab, "boundary_on", lambda: False)
    assert ai_terminal._git_repo_trusted(str(git)) and ai_terminal._git_cmd("commit") == ["git", "commit"]


def test_a_refused_link_is_a_403_not_a_500():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.error_handler import install_error_handlers

    app = FastAPI()
    install_error_handlers(app)

    @app.get("/x")
    def x():
        raise ab.RefusedLink("refusing to follow /w/link")

    r = TestClient(app, raise_server_exceptions=False).get("/x")
    assert r.status_code == 403 and "/w/link" not in r.text
