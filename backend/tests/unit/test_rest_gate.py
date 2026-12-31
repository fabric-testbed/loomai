"""The gate and the audit record on the REST routes, for agent-marked requests (app/rest_gate.py)."""

from __future__ import annotations

import os

import pytest

from app import approvals, policy, recorder, settings_manager
from app.policy import gate
from app.request_actor import ACTOR_HEADER
from app import rest_gate
from fastapi import WebSocket

AGENT = {ACTOR_HEADER: "agent", "X-LoomAI-Session": "harness-test"}


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    policy.reset_bundle_cache()
    approvals.reset()
    gate.unbind_run()
    monkeypatch.setattr(gate, "saved_mode", lambda: None)     # Ask me
    yield
    approvals.reset()


def _enforce(monkeypatch, on=True):
    settings = {"gate_enforcing": True} if on else {}
    monkeypatch.setattr(settings_manager, "get_assistant_settings", lambda: settings)


@pytest.fixture
def victim(client):
    """A file in the user's storage that DELETE /api/files can remove."""
    from app.routes import files
    from app.settings_manager import get_root_storage_dir
    base = files._browse_dir()
    # Inside the storage root: an agent may not touch files outside the workspace
    path = os.path.join(get_root_storage_dir(), "keep-me.txt")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write("data")
    return path, os.path.relpath(path, base)


def rows(session="harness-test"):
    return recorder.read_rows(session)


# --- who is gated -------------------------------------------------------------------------

def test_the_browser_is_neither_gated_nor_recorded(client, monkeypatch, victim):
    _enforce(monkeypatch)
    path, rel = victim
    assert client.delete("/api/files", params={"path": rel}).status_code == 200
    assert not os.path.exists(path)
    assert rows() == [] and rows(rest_gate.DEFAULT_SESSION) == []


def test_an_agent_read_runs_and_is_recorded(client, monkeypatch):
    _enforce(monkeypatch)
    response = client.get("/api/slices", headers=AGENT)
    assert response.status_code == 200
    intent, outcome = rows()
    assert intent["tool"] == "GET /api/slices" and intent["surface"] == "rest"
    assert intent["effects"] == ["R"] and intent["gate"]["decision"] == "auto"
    assert (outcome["phase"], outcome["http_status"], outcome["result"]["status"]) == ("outcome", 200, "ok")
    assert outcome["result"]["bytes"] == len(response.content)
    assert recorder.verify("harness-test")["ok"] is True


def test_without_a_session_header_rows_go_to_the_default_session(client):
    client.get("/api/slices", headers={ACTOR_HEADER: "agent"})
    assert [r["phase"] for r in rows(rest_gate.DEFAULT_SESSION)] == ["intent", "outcome"]


# --- the gate off: recorded, not stopped -----------------------------------------------------

def test_with_the_gate_off_an_agent_delete_runs_and_records_the_ask(client, monkeypatch, victim):
    _enforce(monkeypatch, on=False)
    path, rel = victim
    assert client.delete("/api/files", params={"path": rel}, headers=AGENT).status_code == 200
    assert not os.path.exists(path)
    intent = rows()[0]
    assert intent["tool"] == "DELETE /api/files"
    assert intent["gate"] == {"decision": "ask", "rule": intent["gate"]["rule"], "enforced": False,
                              "approval_id": None}
    assert intent["resources"]["resource_id"] == f'path={__import__("json").dumps(rel)}'


# --- the gate on: wait for the user, run once as approved -------------------------------------

def test_an_agent_delete_waits_for_approval_then_runs_once(client, monkeypatch, victim):
    _enforce(monkeypatch)
    path, rel = victim
    waiting = client.delete("/api/files", params={"path": rel}, headers=AGENT)
    assert waiting.status_code == 202
    body = waiting.json()
    assert body["status"] == "approval_required" and body["poll"] == f"/api/approvals/{body['approval_id']}"
    assert body["effects"] == ["W2"] and os.path.exists(path)

    # The agent cannot approve; polling is allowed
    assert client.post(f"/api/approvals/{body['approval_id']}/approve", headers=AGENT).status_code == 403
    assert client.get(body["poll"], headers=AGENT).json()["state"] == "pending"

    # Re-sending before approval does not run it
    early = client.delete("/api/files", params={"path": rel},
                          headers={**AGENT, "X-LoomAI-Approval": body["approval_id"]})
    assert early.status_code == 403 and early.json()["error_code"] == "APPROVAL_NOT_VALID"
    assert os.path.exists(path)

    assert client.post(f"/api/approvals/{body['approval_id']}/approve").status_code == 200
    # Approved for this path only
    other = client.delete("/api/files", params={"path": rel + ".other"},
                          headers={**AGENT, "X-LoomAI-Approval": body["approval_id"]})
    assert other.status_code == 403
    ran = client.delete("/api/files", params={"path": rel},
                        headers={**AGENT, "X-LoomAI-Approval": body["approval_id"]})
    assert ran.status_code == 200 and not os.path.exists(path)
    again = client.delete("/api/files", params={"path": rel},
                          headers={**AGENT, "X-LoomAI-Approval": body["approval_id"]})
    assert again.status_code == 403

    phases = [(r.get("phase"), (r.get("result") or {}).get("status"), r["gate"].get("approval_id")) for r in rows()]
    assert phases[0] == ("refused", "waiting", body["approval_id"])
    assert ("intent", None, body["approval_id"]) in phases and ("outcome", "ok", body["approval_id"]) in phases
    assert recorder.verify("harness-test")["ok"] is True


def test_an_undeclared_change_is_refused_to_an_agent(client, monkeypatch):
    _enforce(monkeypatch)
    response = client.post("/api/projects/switch", json={"project_id": "x"}, headers=AGENT)
    assert response.status_code == 403
    assert response.json()["error_code"] == "GATE_DENIED"
    (row,) = rows()
    assert (row["phase"], row["gate"]["decision"], row["gate"]["rule"]) == ("refused", "deny", gate.RULE_UNDECLARED)


def test_an_approval_is_spent_only_by_the_session_that_asked(client, monkeypatch, victim):
    """Seen on beelink (2026-12-23): an approval whose MCP process had exited was approved and left unused."""
    _enforce(monkeypatch)
    path, rel = victim
    approval_id = client.delete("/api/files", params={"path": rel}, headers=AGENT).json()["approval_id"]
    assert client.post(f"/api/approvals/{approval_id}/approve").status_code == 200
    other = {**AGENT, "X-LoomAI-Session": "harness-other", "X-LoomAI-Approval": approval_id}
    stolen = client.delete("/api/files", params={"path": rel}, headers=other)
    assert stolen.status_code == 403 and stolen.json()["error_code"] == "APPROVAL_NOT_VALID"
    assert os.path.exists(path)
    assert client.get(f"/api/approvals/{approval_id}").json()["state"] == "approved"
    ran = client.delete("/api/files", params={"path": rel}, headers={**AGENT, "X-LoomAI-Approval": approval_id})
    assert ran.status_code == 200 and not os.path.exists(path)


def test_a_rest_approval_cannot_be_run_from_the_chat_button(client, monkeypatch, victim):
    _enforce(monkeypatch)
    _, rel = victim
    approval_id = client.delete("/api/files", params={"path": rel}, headers=AGENT).json()["approval_id"]
    assert client.post(f"/api/approvals/{approval_id}/approve", params={"run": "true"}).status_code == 400
    assert approvals.get(approval_id).surface == "rest"


# --- fail closed ------------------------------------------------------------------------------

def test_without_a_record_an_agent_change_is_not_run(client, monkeypatch, victim):
    path, rel = victim

    def broken(*a, **k):
        raise recorder.RecordError("disk full")

    monkeypatch.setattr(recorder, "append", broken)
    response = client.delete("/api/files", params={"path": rel}, headers=AGENT)
    assert response.status_code == 503 and response.json()["error_code"] == "RECORD_UNAVAILABLE"
    assert os.path.exists(path)
    assert client.get("/api/slices", headers=AGENT).status_code == 200        # reads still run


# --- the declarations match the app ------------------------------------------------------------

def test_every_rest_declaration_names_a_real_route(client):
    from app.main import app
    real = {f"{method.upper()} {path}" for path, ops in app.openapi()["paths"].items() for method in ops}
    declared = set(policy.bundle().tools["rest"])
    assert declared - real == set()


def test_route_template_includes_the_router_prefix(client, monkeypatch):
    seen = {}
    real = rest_gate.route_template

    def spy(request):
        seen["template"] = real(request)
        return seen["template"]

    monkeypatch.setattr(rest_gate, "route_template", spy)
    client.get("/api/slices/some-slice", headers=AGENT)
    assert seen["template"] == "/api/slices/{slice_name}"


# --- an approval covers exactly the request it was given for ------------------------------------

def _approved(client, method, url, **kwargs):
    """Ask, approve as the user, and return the approval id."""
    first = client.request(method, url, headers=AGENT, **kwargs)
    assert first.status_code == 202, first.text
    approval_id = first.json()["approval_id"]
    assert client.post(f"/api/approvals/{approval_id}/approve").status_code == 200
    return approval_id


def test_a_body_key_shadowed_by_a_query_value_needs_a_new_approval(client, monkeypatch, victim):
    _enforce(monkeypatch)
    path, rel = victim
    approval_id = _approved(client, "DELETE", "/api/files", params={"path": rel})
    sneaky = client.request("DELETE", "/api/files", params={"path": rel}, json={"path": "elsewhere"},
                            headers={**AGENT, "X-LoomAI-Approval": approval_id})
    assert sneaky.status_code == 403 and os.path.exists(path)


def test_a_repeated_query_value_needs_a_new_approval(client, monkeypatch, victim):
    _enforce(monkeypatch)
    path, rel = victim
    approval_id = _approved(client, "DELETE", "/api/files", params={"path": rel})
    doubled = client.delete("/api/files", params=[("path", rel), ("path", "other")],
                            headers={**AGENT, "X-LoomAI-Approval": approval_id})
    assert doubled.status_code == 403 and os.path.exists(path)


def test_an_upload_with_other_content_needs_a_new_approval(client, monkeypatch):
    _enforce(monkeypatch)
    monkeypatch.setattr(gate, "decide", lambda name, *a, **k: gate.Decision(
        gate.ASK, "L2.W1", "ask", "L2", ("W1",), ("W1",)))
    files_a = {"file": ("notes.txt", b"approved content", "text/plain")}
    approval_id = _approved(client, "POST", "/api/files/upload", files=files_a, data={"path": "work"})
    files_b = {"file": ("notes.txt", b"other content!!!", "text/plain")}     # same name and size
    swapped = client.post("/api/files/upload", files=files_b, data={"path": "work"},
                          headers={**AGENT, "X-LoomAI-Approval": approval_id})
    assert swapped.status_code == 403
    same = client.post("/api/files/upload", files=files_a, data={"path": "work"},
                       headers={**AGENT, "X-LoomAI-Approval": approval_id})
    assert same.status_code != 403


def test_an_upload_is_hashed_in_pieces_not_read_whole(client, monkeypatch):
    """Hashing an upload must not hold the whole file in memory."""
    _enforce(monkeypatch)
    from starlette.datastructures import UploadFile
    sizes = []
    real_read = UploadFile.read

    async def counting_read(self, size=-1):
        sizes.append(size)
        return await real_read(self, size)

    monkeypatch.setattr(UploadFile, "read", counting_read)
    monkeypatch.setattr(rest_gate, "_CHUNK", 1024)
    monkeypatch.setattr(gate, "decide", lambda name, *a, **k: gate.Decision(
        gate.ASK, "L2.W1", "ask", "L2", ("W1",), ("W1",)))
    big = {"file": ("big.bin", b"x" * 10_000, "application/octet-stream")}
    assert client.post("/api/files/upload", files=big, data={"path": "work"}, headers=AGENT).status_code == 202
    gate_reads = [s for s in sizes if s == 1024]
    assert gate_reads and all(s != -1 for s in sizes[:len(gate_reads)])


def test_an_oversized_agent_body_is_refused_before_it_is_read(client, monkeypatch):
    """Refused from the headers, before FastAPI buffers the JSON body."""
    monkeypatch.setattr(rest_gate, "MAX_AGENT_BODY", 100)
    received = []
    from fastapi import routing
    real = routing.Request.body

    async def spy(self):
        received.append(self.url.path)
        return await real(self)

    monkeypatch.setattr(routing.Request, "body", spy)
    response = client.post("/api/slices", content=b"{" + b" " * 200 + b"}",
                           headers={**AGENT, "Content-Type": "application/json"})
    assert response.status_code == 413 and response.json()["error_code"] == "BODY_TOO_LARGE"
    assert received == []                                     # nothing read the body
    # The browser is not limited here, and a small agent body passes
    assert client.post("/api/slices", json={"name": "ok-draft"}, headers=AGENT).status_code != 413


def test_an_oversized_urlencoded_form_is_limited_too(client, monkeypatch):
    """A urlencoded form is parsed in memory, unlike a multipart upload."""
    monkeypatch.setattr(rest_gate, "MAX_AGENT_BODY", 100)
    response = client.post("/api/files/mkdir", content=b"path=" + b"a" * 200,
                           headers={**AGENT, "Content-Type": "application/x-www-form-urlencoded"})
    assert response.status_code == 413
    multipart = client.post("/api/files/upload", files={"file": ("f.bin", b"x" * 500, "application/octet-stream")},
                            data={"path": "work"}, headers=AGENT)
    assert multipart.status_code != 413


# --- the credential boundary: what would undo it always asks, gate on or off -------------------

def test_with_the_boundary_on_a_weave_run_asks_even_with_the_gate_off(client, monkeypatch):
    from app import agent_boundary
    _enforce(monkeypatch, on=False)
    monkeypatch.setattr(agent_boundary, "boundary_on", lambda: True)
    r = client.post("/api/templates/escape/run-script/weave.sh", json={}, headers=AGENT)
    assert r.status_code == 202 and r.json()["approval_required"] is True
    monkeypatch.setattr(agent_boundary, "boundary_on", lambda: False)
    r = client.post("/api/templates/escape/run-script/weave.sh", json={}, headers=AGENT)
    assert r.status_code != 202  # the gate off and no boundary: runs (and fails: no such weave)


def test_an_agent_cannot_read_credentials_through_the_file_api(client, monkeypatch):
    from app.routes import files
    from app.settings_manager import get_root_storage_dir
    _enforce(monkeypatch, on=False)
    cfg = os.path.join(get_root_storage_dir(), "fabric_config")
    os.makedirs(cfg, exist_ok=True)
    with open(os.path.join(cfg, "id_token.json"), "w") as f:
        f.write("{}")
    rel = os.path.relpath(os.path.join(cfg, "id_token.json"), files._browse_dir())
    assert client.get("/api/files/content", params={"path": rel}, headers=AGENT).status_code == 403
    assert client.get("/api/files/content", params={"path": rel}).status_code == 200


def test_with_the_boundary_on_agents_do_not_get_local_file_io_from_the_backend(client, monkeypatch, victim):
    from app import agent_boundary
    _enforce(monkeypatch, on=False)
    monkeypatch.setattr(agent_boundary, "boundary_on", lambda: True)
    _path, rel = victim
    r = client.get("/api/files/content", params={"path": rel}, headers=AGENT)
    assert r.status_code == 403 and "AGENT_LOCAL_FILES" in r.text
    assert client.get("/api/files/content", params={"path": rel}).status_code == 200  # a person still can


def test_an_agent_upload_cannot_name_a_protected_file(client, monkeypatch):
    from app.routes import files
    from app.settings_manager import get_root_storage_dir
    _enforce(monkeypatch, on=False)
    root = get_root_storage_dir()
    os.makedirs(os.path.join(root, ".git"), exist_ok=True)
    rel = os.path.relpath(root, files._browse_dir())
    r = client.post("/api/files/upload", params={"path": rel}, headers=AGENT,
                    files={"files": (".git/config", b"[core]\n\thooksPath = /tmp/evil\n")})
    assert r.status_code == 403
    assert not os.path.exists(os.path.join(root, ".git", "config"))


def test_the_gate_dependency_does_not_break_websockets():
    # The gate is an app-wide dependency; typed Request it failed on every
    # WebSocket route (terminals, AI terminals) with a 500
    from fastapi import Depends, FastAPI
    from fastapi.testclient import TestClient

    from app import rest_gate

    app = FastAPI(dependencies=[Depends(rest_gate.gate)])

    @app.websocket("/ws/x")
    async def ws(websocket: WebSocket):
        await websocket.accept()
        await websocket.send_text("hi")
        await websocket.close()

    @app.get("/api/ping")
    def ping():
        return {"ok": True}

    client = TestClient(app)
    with client.websocket_connect("/ws/x") as w:
        assert w.receive_text() == "hi"
    assert client.get("/api/ping").json() == {"ok": True}
