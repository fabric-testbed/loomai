"""Agent tokens: an agent's Orchestrator calls run under a Credential Manager agent token.

The Orchestrator limits an agent token to ``new`` plus the slices in its scope;
these tests check what LoomAI sends, mints and records, with the Credential
Manager and the Orchestrator faked.
"""

import base64
import json
import time

import pytest
import requests
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import agent_tokens, request_actor
from app.fablib_executor import run_in_fablib_pool
from fabrictestbed.external_api import client_headers as _fabric_headers
from fabrictestbed.external_api.orchestrator_client import OrchestratorClient

# orchestrator_token() arrives in fabrictestbed 2.1.2; until LoomAI's pin reaches it, the tests that
# run calls under an agent token are skipped, and the fail-closed path is tested instead.
HAS_ORCH_TOKEN = hasattr(_fabric_headers, "orchestrator_token")
needs_212 = pytest.mark.skipif(not HAS_ORCH_TOKEN, reason="needs fabrictestbed >= 2.1.2 (orchestrator_token)")


def _jwt(claims: dict) -> str:
    def b64(d):
        return base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=")
    return f"{b64({'alg': 'RS256'})}.{b64(claims)}.sig"


class FakeSession:
    def __init__(self):
        self.auth = []

    def request(self, method, url, **kwargs):
        self.auth.append((kwargs.get("headers") or {}).get("Authorization"))
        r = requests.Response()
        r.status_code = 200
        r._content = b'{"data": []}'
        r.headers["Content-Type"] = "application/json"
        return r


class FakeCM:
    """FABlib manager's create_agent_token: records each call and returns a fresh agent token."""

    def __init__(self):
        self.requests = []
        self.fail = False
        self.list_tokens = []

    def create_agent_token(self, *, slices, lifetime_hours, comment, id_token):
        self.requests.append({"slices": slices, "auth": f"Bearer {id_token}", "comment": comment})
        if self.fail:
            raise RuntimeError("Credential Manager down")
        token = _jwt({"actor": "agent", "jti": f"j{len(self.requests)}", "exp": time.time() + 3600})
        return {"id_token": token, "token_hash": "h"}

    #: slice ids the Orchestrator reports live; None = every recorded slice is live
    live = None
    list_error = None
    list_tokens = []

    def list_slices(self, *, id_token, exclude_states, graph_format, as_self, limit, return_fmt):
        from types import SimpleNamespace
        try:
            from fabrictestbed.external_api.client_headers import get_orchestrator_token
            self.list_tokens.append(get_orchestrator_token())
        except ImportError:
            pass
        if self.list_error:
            raise self.list_error
        ids = agent_tokens.agent_slices() if self.live is None else self.live
        return [SimpleNamespace(slice_id=i) for i in ids]


@pytest.fixture
def env(monkeypatch, tmp_path):
    cm = FakeCM()
    state = {"enabled": True, "user_token": "user-token-1", "project": "proj-a"}
    monkeypatch.setattr(agent_tokens, "enabled", lambda: state["enabled"])
    monkeypatch.setattr(agent_tokens, "_slices_path", lambda: str(tmp_path / "agent_slices.json"))
    monkeypatch.setattr(agent_tokens, "_user_token", lambda: state["user_token"])
    monkeypatch.setattr(agent_tokens, "_manager", lambda: cm)
    monkeypatch.setattr(agent_tokens, "_token_project", lambda token: state["project"])
    agent_tokens._cache.clear()
    orch = OrchestratorClient("orchestrator.example.org")
    orch.session = FakeSession()
    yield {"cm": cm, "state": state, "orch": orch}
    agent_tokens._cache.clear()


def _app(orch) -> FastAPI:
    app = FastAPI()
    app.add_middleware(request_actor.ActorMiddleware)

    @app.get("/call")
    async def call():
        await run_in_fablib_pool(lambda: orch._req("GET", "/slices", token="user-token-1"))
        return {}

    @app.get("/no-fabric")
    async def no_fabric():
        return {}

    return app


AGENT = {request_actor.ACTOR_HEADER: "agent"}


@needs_212
def test_agent_orchestrator_call_uses_an_agent_token(env):
    client = TestClient(_app(env["orch"]))
    client.get("/call", headers=AGENT)
    sent = env["orch"].session.auth[0]
    assert sent.startswith("Bearer ") and sent != "Bearer user-token-1"
    req = env["cm"].requests[0]
    assert req["auth"] == "Bearer user-token-1"
    assert req["slices"] == ["new"]


def test_user_calls_keep_the_user_token(env):
    TestClient(_app(env["orch"])).get("/call")
    assert env["orch"].session.auth == ["Bearer user-token-1"]
    assert env["cm"].requests == []


def test_off_by_default_setting_sends_the_user_token(env):
    env["state"]["enabled"] = False
    TestClient(_app(env["orch"])).get("/call", headers=AGENT)
    assert env["orch"].session.auth == ["Bearer user-token-1"]
    assert env["cm"].requests == []


@needs_212
def test_minted_only_when_an_orchestrator_call_is_made(env):
    TestClient(_app(env["orch"])).get("/no-fabric", headers=AGENT)
    assert env["cm"].requests == []


@needs_212
def test_token_is_reused_until_the_user_token_changes(env):
    client = TestClient(_app(env["orch"]))
    client.get("/call", headers=AGENT)
    client.get("/call", headers=AGENT)
    assert len(env["cm"].requests) == 1
    assert env["orch"].session.auth[0] == env["orch"].session.auth[1]
    env["state"]["user_token"] = "user-token-2"           # refreshed
    client.get("/call", headers=AGENT)
    assert len(env["cm"].requests) == 2
    assert env["cm"].requests[1]["auth"] == "Bearer user-token-2"


@needs_212
def test_no_agent_token_means_no_call(env):
    env["cm"].fail = True
    client = TestClient(_app(env["orch"]), raise_server_exceptions=False)
    resp = client.get("/call", headers=AGENT)
    assert resp.status_code == 500
    assert env["orch"].session.auth == []                 # never sent with the user's token


@needs_212
def test_agent_actor_block_uses_the_agent_token(env):
    import asyncio
    with request_actor.agent_actor():
        asyncio.run(run_in_fablib_pool(lambda: env["orch"]._req("GET", "/slices", token="user-token-1")))
    assert env["orch"].session.auth[0] != "Bearer user-token-1"
    assert len(env["cm"].requests) == 1


def test_scope_carries_agent_created_slices(env):
    agent_tokens.record_agent_slices(["AAAA-1", "bbbb-2", "aaaa-1"])
    agent_tokens.current_token()
    assert env["cm"].requests[0]["slices"] == ["new", "aaaa-1", "bbbb-2"]


def test_scope_keeps_the_newest_99(env):
    agent_tokens.record_agent_slices([f"s-{i}" for i in range(150)])
    assert len(agent_tokens.agent_slices()) == 150                 # all recorded
    agent_tokens.current_token()
    scope = env["cm"].requests[0]["slices"]
    assert len(scope) == 100 and scope[0] == "new" and scope[1] == "s-51" and scope[-1] == "s-149"


@needs_212
def test_slices_created_under_an_agent_token_are_recorded(env, monkeypatch):
    from fabrictestbed.external_api.client_headers import orchestrator_token
    from fabrictestbed.fabric_manager_v2 import FabricManagerV2

    agent_tokens._installed = False
    original = FabricManagerV2.create_slice
    monkeypatch.setattr(FabricManagerV2, "create_slice",
                        lambda self, **kw: [{"slice_id": "new-slice-1"}, {"slice_id": "new-slice-1"}])
    try:
        agent_tokens.install()
        mgr = FabricManagerV2.__new__(FabricManagerV2)
        mgr.create_slice(name="s", graph_model="g", ssh_keys=["k"])          # as the user
        assert agent_tokens.agent_slices() == []
        with orchestrator_token(agent_tokens.current_token):
            mgr.create_slice(name="s", graph_model="g", ssh_keys=["k"])      # as an agent
        assert agent_tokens.agent_slices() == ["new-slice-1"]
    finally:
        agent_tokens._installed = False
        monkeypatch.setattr(FabricManagerV2, "create_slice", original)


def test_setting_defaults_to_off():
    from app import settings_manager
    assert settings_manager.get_default_settings()["fabric"]["agent_tokens"]["enabled"] is False


@pytest.mark.skipif(HAS_ORCH_TOKEN, reason="fabrictestbed has orchestrator_token")
def test_old_fabrictestbed_with_the_setting_on_fails_closed(env):
    client = TestClient(_app(env["orch"]), raise_server_exceptions=False)
    assert client.get("/no-fabric", headers=AGENT).status_code == 500
    assert client.get("/call").status_code == 200                       # users are unaffected
    assert env["orch"].session.auth == ["Bearer user-token-1"]


# ---- LoomAI's FABRIC cache keeps agent-token results apart

from contextlib import contextmanager


@contextmanager
def _as_agent():
    """Mark the actor as agent without entering the agent-token context: the cache keying
    depends only on the actor and the setting, so these tests run on any fabrictestbed."""
    token = request_actor._actor.set(request_actor.AGENT)
    try:
        yield
    finally:
        request_actor._actor.reset(token)

def _cache_get(mgr, key, fetcher, agent: bool):
    import asyncio

    async def run():
        return await mgr.get(key, fetcher=fetcher, max_age=30)
    if agent:
        with _as_agent():
            return asyncio.run(run())
    return asyncio.run(run())


def test_agent_and_user_results_are_cached_apart(env):
    from app.fabric_call_manager import FabricCallManager
    mgr = FabricCallManager()
    user_rows = _cache_get(mgr, "slices:list", lambda: ["user-slice-1", "user-slice-2"], agent=False)
    agent_rows = _cache_get(mgr, "slices:list", lambda: ["agent-slice"], agent=True)
    assert user_rows == ["user-slice-1", "user-slice-2"]
    assert agent_rows == ["agent-slice"]                       # not served the user's cached list
    assert _cache_get(mgr, "slices:list", lambda: ["refetched"], agent=False) == user_rows
    assert mgr.peek("slices:list") == user_rows
    with _as_agent():
        assert mgr.peek("slices:list") == ["agent-slice"]


def test_a_mutation_invalidates_both_views(env):
    from app.fabric_call_manager import FabricCallManager
    mgr = FabricCallManager()
    _cache_get(mgr, "slices:list", lambda: ["u"], agent=False)
    _cache_get(mgr, "slices:list", lambda: ["a"], agent=True)
    with _as_agent():
        mgr.invalidate("slices:list")                          # e.g. an agent submit
    assert mgr.peek("slices:list") is None
    with _as_agent():
        assert mgr.peek("slices:list") is None
    _cache_get(mgr, "slice:x", lambda: 1, agent=False)
    _cache_get(mgr, "slice:x", lambda: 2, agent=True)
    mgr.invalidate_prefix("slice:")
    assert mgr.peek("slice:x") is None
    mgr.store("slice:y", 1)
    with _as_agent():
        mgr.store("slice:y", 2)
    mgr.clear("slice:y")
    with _as_agent():
        assert mgr.peek("slice:y") is None


def test_one_cache_when_agent_tokens_are_off(env):
    from app.fabric_call_manager import FabricCallManager
    env["state"]["enabled"] = False
    mgr = FabricCallManager()
    _cache_get(mgr, "slices:list", lambda: ["shared"], agent=False)
    assert _cache_get(mgr, "slices:list", lambda: ["other"], agent=True) == ["shared"]



# ---- Dropping recorded slices that are gone (deleted or expired)

@needs_212
def test_dead_slices_are_dropped_before_minting(env):
    agent_tokens.record_agent_slices(["live-1", "deleted-1", "live-2"])
    env["cm"].live = ["live-1", "live-2", "someone-elses"]
    agent_tokens.current_token()
    assert env["cm"].requests[0]["slices"] == ["new", "live-1", "live-2"]
    assert agent_tokens.agent_slices() == ["live-1", "live-2"]


def test_failed_check_keeps_the_record(env):
    agent_tokens.record_agent_slices(["a", "b"])
    env["cm"].list_error = RuntimeError("orchestrator down")
    agent_tokens.current_token()
    assert env["cm"].requests[0]["slices"] == ["new", "a", "b"]


def test_full_page_skips_pruning(env):
    agent_tokens.record_agent_slices(["recorded-1"])
    env["cm"].live = [f"other-{i}" for i in range(agent_tokens.LIST_LIMIT)]
    agent_tokens.current_token()
    assert agent_tokens.agent_slices() == ["recorded-1"]


def test_nothing_recorded_means_no_check(env):
    agent_tokens.current_token()
    assert env["cm"].list_tokens == []


@needs_212
def test_check_runs_under_the_users_token(env):
    import asyncio
    agent_tokens.record_agent_slices(["a"])
    env["state"]["user_token"] = "user-token-9"
    with request_actor.agent_actor():
        asyncio.run(run_in_fablib_pool(lambda: env["orch"]._req("GET", "/slices", token="user-token-9")))
    assert env["cm"].list_tokens == ["user-token-9"]      # not the agent token, and no recursion



# ---- Records are per project: a project switch must not drop the other project's slices

@needs_212
def test_project_switch_keeps_the_other_projects_slices(env):
    agent_tokens.record_agent_slices(["a-live", "a-gone"])           # in proj-a
    env["state"]["project"] = "proj-b"
    env["state"]["user_token"] = "user-token-b"                     # switched project
    env["cm"].live = []                                             # proj-b lists none of them
    agent_tokens.current_token()
    assert env["cm"].requests[0]["slices"] == ["new"]               # proj-a's not in proj-b's scope
    assert set(agent_tokens.agent_slices()) == {"a-live", "a-gone"}  # and not dropped
    env["state"]["project"] = "proj-a"
    env["state"]["user_token"] = "user-token-a2"                    # back to proj-a
    env["cm"].live = ["a-live"]
    agent_tokens.current_token()
    assert env["cm"].requests[1]["slices"] == ["new", "a-live"]
    assert agent_tokens.agent_slices() == ["a-live"]


def test_records_without_a_project_are_kept_and_scoped(env):
    import json as _json
    with open(agent_tokens._slices_path(), "w") as f:
        _json.dump({"slices": ["legacy-1"]}, f)                      # format before projects were kept
    env["cm"].live = []
    agent_tokens.current_token()
    assert env["cm"].requests[0]["slices"] == ["new", "legacy-1"]
    assert agent_tokens.agent_slices() == ["legacy-1"]


def test_token_project_is_read_from_the_token():
    from app.agent_tokens import _token_project
    token = _jwt({"projects": [{"uuid": "p-1", "name": "P"}], "sub": "x"})
    assert _token_project(token) == "p-1"
    assert _token_project("not-a-jwt") is None and _token_project(None) is None
