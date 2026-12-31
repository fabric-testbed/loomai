"""The policy bundle: every tool declares its effects, or it does not mount."""

from __future__ import annotations

import copy
import json
import shutil

import pytest
import yaml

from app import policy
from app import harness_mcp_server as harness

# Captured at import: an autouse fixture in conftest replaces it for every test.
_REAL_FETCH = harness._fetch_declared_effects


@pytest.fixture(autouse=True)
def _fresh_bundle():
    policy.reset_bundle_cache()
    yield
    policy.reset_bundle_cache()


def _chat_schemas() -> list[dict]:
    from app.routes.ai_chat import TOOL_SCHEMAS

    return TOOL_SCHEMAS


def _harness_tools(monkeypatch) -> list[dict]:
    monkeypatch.setattr(harness, "_mcp_metatools_enabled", lambda: True)
    return harness.tool_definitions()


def _valid_document() -> dict:
    with open(f"{policy.POLICY_DIR}/{policy.EFFECTS_FILE}", encoding="utf-8") as handle:
        return yaml.safe_load(handle)


# --- the shipped bundle -----------------------------------------------------

def test_shipped_bundle_loads():
    bundle = policy.load_bundle()
    assert bundle.load_error is None
    assert bundle.version == policy.SUPPORTED_VERSION
    assert bundle.hash.startswith("sha256:") and len(bundle.hash) == len("sha256:") + 64


def test_every_chat_tool_is_declared_and_every_declaration_is_a_tool():
    names = {schema["function"]["name"] for schema in _chat_schemas()}
    declared = set(policy.bundle().tools["chat"])
    assert names - declared == set(), "chat tools with no effect declaration"
    assert declared - names == set(), "declarations for chat tools that do not exist"


def test_no_chat_tool_was_dropped_at_mount():
    """TOOL_SCHEMAS is filtered at import; the source must define no undeclared tool."""
    import re
    from app.routes import ai_chat

    with open(ai_chat.__file__, encoding="utf-8") as handle:
        source = handle.read()
    start = source.index("TOOL_SCHEMAS: list[dict] = [")
    end = source.index("TOOL_SCHEMAS[:] = _policy.mountable_tool_schemas")
    defined = set(re.findall(r'^            "name": "([a-z_0-9]+)"', source[start:end], re.M))
    mounted = {schema["function"]["name"] for schema in ai_chat.TOOL_SCHEMAS}
    assert defined == mounted


def test_every_harness_tool_matches_its_declaration(monkeypatch):
    tools = {tool["name"]: tool for tool in _harness_tools(monkeypatch)}
    declared = policy.bundle().tools["harness"]
    assert set(tools) == set(declared)
    for name, tool in tools.items():
        assert tuple(tool["_meta"]["loomai"]["effects"]) == declared[name].effects, name


def test_harness_effect_classes_match_the_bundle():
    assert harness.EFFECT_CLASSES == policy.EFFECT_CLASSES


def test_declared_arguments_exist_on_the_tool(monkeypatch):
    for schema in _chat_schemas():
        function = schema["function"]
        declaration = policy.effects_for(function["name"], "chat")
        properties = function.get("parameters", {}).get("properties", {})
        assert policy.undeclared_arguments(declaration, properties) == [], function["name"]
    for tool in _harness_tools(monkeypatch):
        declaration = policy.effects_for(tool["name"], "harness")
        properties = tool["inputSchema"]["properties"]
        assert policy.undeclared_arguments(declaration, properties) == [], tool["name"]


def test_tools_the_old_consent_list_named_are_not_read_only():
    """Nothing gated today may be declared as a plain read."""
    from app.chat_intent import DESTRUCTIVE_TOOLS

    for name in DESTRUCTIVE_TOOLS:
        effects = policy.effects_for(name).effects
        assert set(effects) & {"W2", "S"}, name


def test_command_tools_are_declared_as_commands():
    """The audit's H2 tools: none may pass as a read or a reversible write."""
    for name in ("ssh_execute", "write_vm_file", "execute_recipe", "reboot_and_wait"):
        declaration = policy.effects_for(name)
        assert "X" in declaration.effects and declaration.x_target == "by_argument", name
    for name in ("run_python_script", "run_jupyter_notebook", "start_background_run"):
        declaration = policy.effects_for(name)
        assert "X" in declaration.effects and declaration.x_target == "container", name


# --- mounting ---------------------------------------------------------------

def test_undeclared_tool_does_not_mount():
    schemas = [
        {"type": "function", "function": {"name": "list_slices"}},
        {"type": "function", "function": {"name": "brand_new_tool"}},
        {"type": "function", "function": {}},
    ]
    assert [s["function"]["name"] for s in policy.mountable_tool_schemas(schemas)] == ["list_slices"]


def test_a_declaration_on_one_surface_does_not_cover_the_other():
    assert policy.is_declared("vm_exec", "harness")
    assert not policy.is_declared("vm_exec", "chat")


async def test_execute_tool_refuses_an_undeclared_tool(monkeypatch):
    from app.routes import ai_chat

    called = []

    async def _never(name, arguments, request=None):
        called.append(name)
        return "{}"

    monkeypatch.setattr(ai_chat, "_execute_tool", _never)
    result = json.loads(await ai_chat.execute_tool("brand_new_tool", {}))
    assert result["error_code"] == "TOOL_NOT_DECLARED"
    assert called == []


def test_harness_tool_cannot_be_defined_without_effects():
    with pytest.raises(TypeError):
        harness._tool("x", "y", {})  # type: ignore[call-arg]
    with pytest.raises(ValueError):
        harness._tool("x", "y", {}, effects=())
    with pytest.raises(ValueError):
        harness._tool("x", "y", {}, effects=("Z",))


def test_harness_annotations_follow_effects(monkeypatch):
    tools = {tool["name"]: tool["annotations"] for tool in _harness_tools(monkeypatch)}
    assert tools["list_slices"] == {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False}
    # a draft is a reversible write: no longer marked destructive
    assert tools["create_slice"] == {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False}
    # spend and commands still ask, through the only hint a harness acts on
    for name in ("submit_slice", "renew_slice", "vm_exec", "execute_recipe", "run_weave", "delete_slice"):
        assert tools[name]["destructiveHint"] is True, name
        assert tools[name]["readOnlyHint"] is False, name
    assert tools["create_tunnel"]["openWorldHint"] is True


# --- fail closed ------------------------------------------------------------

def test_missing_bundle_declares_nothing(tmp_path):
    bundle = policy.load_bundle(str(tmp_path))
    assert bundle.load_error
    assert bundle.hash == ""
    assert bundle.get("list_slices") is None


def test_broken_bundle_declares_nothing(tmp_path):
    (tmp_path / policy.EFFECTS_FILE).write_text("version: 1\nchat: [not, a, mapping]\n")
    bundle = policy.load_bundle(str(tmp_path))
    assert bundle.load_error
    assert bundle.tools == {"chat": {}, "harness": {}, "rest": {}}


def test_one_bad_entry_voids_the_whole_bundle(tmp_path):
    document = _valid_document()
    document["chat"]["list_slices"] = {"effects": ["R"], "surprise": True}
    (tmp_path / policy.EFFECTS_FILE).write_text(yaml.safe_dump(document))
    bundle = policy.load_bundle(str(tmp_path))
    assert bundle.load_error and "surprise" in bundle.load_error
    assert bundle.get("get_slice") is None


def test_status_reports_a_failed_load(monkeypatch, tmp_path):
    monkeypatch.setattr(policy, "_bundle", policy.load_bundle(str(tmp_path)))
    status = policy.status()
    assert status["ok"] is False and status["error"]
    assert status["declared"] == {"chat": 0, "harness": 0, "rest": 0}
    assert policy.mountable_tool_schemas(_chat_schemas()) == []


# --- schema rules -----------------------------------------------------------

@pytest.mark.parametrize(
    "entry, message",
    [
        ({}, "declares no effects"),
        ({"effects": []}, "non-empty list"),
        ({"effects": "R"}, "non-empty list"),
        ({"effects": ["R", "R"]}, "repeats"),
        ({"effects": ["Q"]}, "unknown class"),
        ({"effects": ["X"]}, "needs x_target"),
        ({"effects": ["X"], "x_target": "moon"}, "needs x_target"),
        ({"effects": ["R"], "x_target": "node"}, "without the X effect"),
        ({"effects": ["W2"]}, "needs resource_id_args"),
        ({"effects": ["W2"], "resource_id_args": []}, "non-empty list"),
        ({"effects": ["W1"], "resource_id_args": ["path"]}, "without the W2 effect"),
        ({"effects": ["R"], "spend_args": ["hours"]}, "without the S effect"),
        ({"effects": ["R"], "path_arg": ""}, "non-empty string"),
        ({"effects": ["R"], "note": "x"}, "unknown field"),
        ("R", "must be a mapping"),
    ],
)
def test_entry_rules(entry, message):
    document = _valid_document()
    document["chat"]["list_slices"] = entry
    with pytest.raises(policy.PolicyError, match=message):
        policy.parse_effects(document)


@pytest.mark.parametrize(
    "mutate, message",
    [
        (lambda d: d.update(version=2), "version must be"),
        (lambda d: d.pop("harness"), "non-empty `harness`"),
        (lambda d: d.update(chat={}), "non-empty `chat`"),
        (lambda d: d.update(extra={}), "unknown section"),
    ],
)
def test_document_rules(mutate, message):
    document = copy.deepcopy(_valid_document())
    mutate(document)
    with pytest.raises(policy.PolicyError, match=message):
        policy.parse_effects(document)


def test_document_must_be_a_mapping():
    with pytest.raises(policy.PolicyError):
        policy.parse_effects(["chat"])


# --- the hash ---------------------------------------------------------------

def test_hash_is_stable_and_changes_with_one_byte(tmp_path):
    for filename in (policy.EFFECTS_FILE, policy.LEVELS_FILE):
        shutil.copy(f"{policy.POLICY_DIR}/{filename}", tmp_path / filename)
    first = policy.compute_hash(str(tmp_path))
    assert first == policy.compute_hash(str(tmp_path)) == policy.compute_hash()
    with open(tmp_path / policy.EFFECTS_FILE, "a", encoding="utf-8") as handle:
        handle.write("#")
    assert policy.compute_hash(str(tmp_path)) != first


def test_hash_covers_every_bundle_file_and_ignores_code(tmp_path):
    shutil.copy(f"{policy.POLICY_DIR}/{policy.EFFECTS_FILE}", tmp_path / policy.EFFECTS_FILE)
    first = policy.compute_hash(str(tmp_path))
    (tmp_path / "__init__.py").write_text("x = 1\n")
    assert policy.compute_hash(str(tmp_path)) == first
    (tmp_path / "deny_lists").mkdir()
    (tmp_path / "deny_lists" / "shell_v1.yaml").write_text("patterns: []\n")
    assert policy.compute_hash(str(tmp_path)) != first


def test_hash_tells_a_renamed_file_from_changed_content(tmp_path):
    (tmp_path / "a.yaml").write_text("bc")
    one = policy.compute_hash(str(tmp_path))
    (tmp_path / "a.yaml").unlink()
    (tmp_path / "ab.yaml").write_text("c")
    assert policy.compute_hash(str(tmp_path)) != one


def test_tool_declared_with_an_argument_it_lacks_does_not_mount():
    schemas = [
        {"type": "function", "function": {"name": "delete_slice", "parameters": {"properties": {"slice_name": {}}}}},
        {"type": "function", "function": {"name": "delete_path", "parameters": {"properties": {"target": {}}}}},
        {"type": "function", "function": {"name": "submit_slice"}},
    ]
    assert [s["function"]["name"] for s in policy.mountable_tool_schemas(schemas)] == ["delete_slice"]


# --- the harness server asks the backend ------------------------------------

class _Client:
    def __init__(self, reply=None, raises=False):
        self.reply, self.raises, self.calls = reply, raises, []

    def request(self, method, path, payload=None, timeout=300):
        self.calls.append((method, path))
        if self.raises:
            raise OSError("connection refused")
        return self.reply


def _reply(body, ok=True):
    return {"ok": ok, "http_status": 200 if ok else 500, "body": body}


def test_fetch_returns_the_backend_declarations():
    client = _Client(_reply({"ok": True, "tools": {"vm_exec": {"effects": ["X"]}}}))
    assert _REAL_FETCH(client) == {"vm_exec": ["X"]}
    assert client.calls == [("GET", harness.DECLARED_EFFECTS_PATH)]


@pytest.mark.parametrize(
    "client",
    [
        _Client(raises=True),
        _Client(_reply({"ok": True, "tools": {"vm_exec": {"effects": ["X"]}}}, ok=False)),
        _Client(_reply({"ok": False, "tools": {}})),
        _Client(_reply({"tools": {"vm_exec": {"effects": ["X"]}}})),
        _Client(_reply({"ok": True, "tools": ["vm_exec"]})),
        _Client(_reply("<html>bad gateway</html>")),
        _Client(None),
    ],
)
def test_fetch_fails_closed(client):
    assert _REAL_FETCH(client) == {}


def test_malformed_entries_are_skipped_not_trusted():
    client = _Client(_reply({"ok": True, "tools": {"a": {"effects": "X"}, "b": ["X"], "c": {"effects": ["R"]}}}))
    assert _REAL_FETCH(client) == {"c": ["R"]}


def test_harness_offers_no_tools_when_the_backend_declares_none(monkeypatch):
    monkeypatch.setattr(harness, "_fetch_declared_effects", lambda _client: {})
    client = _Client(_reply({}))
    server = harness.MCPServer(client=client)
    listed = server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert listed["result"]["tools"] == []
    for name in ("vm_exec", "submit_slice", "list_slices"):
        result = server.call_tool(name, {"slice_name": "s", "node_name": "n", "command": "id"})
        assert result["error_code"] == "TOOL_NOT_DECLARED"
    assert client.calls == [], "a refused tool must not reach the backend"


def test_harness_tool_with_different_effects_than_declared_does_not_mount(monkeypatch):
    declared = {name: list(d.effects) for name, d in policy.bundle().tools["harness"].items()}
    declared["vm_exec"] = ["R"]          # the rulebook and the code disagree
    del declared["submit_slice"]         # not declared at all
    monkeypatch.setattr(harness, "_fetch_declared_effects", lambda _client: declared)
    server = harness.MCPServer(client=_Client(_reply({})))
    names = {tool["name"] for tool in server.mounted_tools()}
    assert "vm_exec" not in names and "submit_slice" not in names
    assert "get_slice" in names
    assert server.call_tool("vm_exec", {})["error_code"] == "TOOL_NOT_DECLARED"


def test_harness_rereads_declarations_after_the_ttl(monkeypatch):
    answers = [{}, {"list_slices": ["R"]}]
    monkeypatch.setattr(harness, "_fetch_declared_effects", lambda _client: answers.pop(0))
    clock = [100.0]
    monkeypatch.setattr(harness.time, "monotonic", lambda: clock[0])
    server = harness.MCPServer(client=_Client(_reply({})))
    assert server.mounted_tools() == []
    assert server.mounted_tools() == []          # cached: no second fetch
    clock[0] += harness.DECLARED_EFFECTS_TTL_SECONDS
    assert [tool["name"] for tool in server.mounted_tools()] == ["list_slices"]


async def test_effects_endpoint_lists_declared_harness_tools():
    from app.routes.policy import get_declared_effects

    body = await get_declared_effects("harness")
    assert body["ok"] is True and body["hash"] == policy.bundle_hash()
    assert body["tools"]["vm_exec"] == {"effects": ["X"]}
    assert _REAL_FETCH(_Client(_reply(body))) == {
        name: list(d.effects) for name, d in policy.bundle().tools["harness"].items()
    }


async def test_effects_endpoint_reports_a_failed_bundle(monkeypatch, tmp_path):
    from app.routes.policy import get_declared_effects

    monkeypatch.setattr(policy, "_bundle", policy.load_bundle(str(tmp_path)))
    body = await get_declared_effects("harness")
    assert body["ok"] is False and body["tools"] == {}
    assert _REAL_FETCH(_Client(_reply(body))) == {}


async def test_effects_endpoint_rejects_an_unknown_surface():
    from fastapi import HTTPException
    from app.routes.policy import get_declared_effects

    with pytest.raises(HTTPException):
        await get_declared_effects("elsewhere")
