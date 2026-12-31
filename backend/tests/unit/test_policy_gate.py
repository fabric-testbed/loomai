"""The gate's decision: auto, ask or deny, from declared effects and the level."""

from __future__ import annotations

import copy
import shutil

import pytest
import yaml

from app import policy
from app.policy import gate


@pytest.fixture(autouse=True)
def _fresh_bundle():
    policy.reset_bundle_cache()
    gate.unbind_run()
    yield
    gate.unbind_run()
    policy.reset_bundle_cache()


def _levels_document() -> dict:
    with open(f"{policy.POLICY_DIR}/{policy.LEVELS_FILE}", encoding="utf-8") as handle:
        return yaml.safe_load(handle)


def _use_bundle(monkeypatch, tmp_path, levels: dict | None = None, drop_levels: bool = False):
    """Point the loader at a copy of the shipped bundle with a changed level table."""
    shutil.copy(f"{policy.POLICY_DIR}/{policy.EFFECTS_FILE}", tmp_path / policy.EFFECTS_FILE)
    if not drop_levels:
        (tmp_path / policy.LEVELS_FILE).write_text(yaml.safe_dump(levels or _levels_document()))
    monkeypatch.setattr(policy, "POLICY_DIR", str(tmp_path))
    monkeypatch.setattr(policy, "_bundle", policy.load_bundle(str(tmp_path)))


# --- the shipped table ------------------------------------------------------

def test_shipped_table_loads_and_stays_at_or_below_l2():
    levels = policy.bundle().levels
    assert levels is not None
    assert levels.modes == {"guide": "L0", "ask": "L2", "handle": "L3"}
    assert levels.default_mode == "ask"
    assert levels.max_level == "L2"
    assert "L3" not in levels.rows


def test_no_row_lets_an_irreversible_write_command_or_send_run_unasked():
    for level, row in policy.bundle().levels.rows.items():
        for effect in ("W2", "S", "X", "E"):
            assert row[effect] == "ask", f"{level}.{effect}"


@pytest.mark.parametrize("tool, decision, rule", [
    ("list_slices", "auto", "L2.auto"),            # R
    ("add_node", "auto", "L2.auto"),               # W1: a draft edit
    ("submit_slice", "ask", "L2.S"),               # spend asks every time
    ("delete_slice", "ask", "L2.W2"),
    ("ssh_execute", "ask", "L2.X"),
    ("web_search", "ask", "L2.E"),
])
def test_ask_me_decisions(tool, decision, rule):
    assert policy.is_declared(tool), f"{tool} is not a chat tool any more; pick another"
    result = gate.decide(tool, mode="ask", model_tier="standard")
    assert (result.decision, result.rule, result.level, result.mode) == (decision, rule, "L2", "ask")


def test_guide_me_asks_for_everything_reads_included():
    for name in policy.bundle().tools["chat"]:
        result = gate.decide(name, mode="guide", model_tier="standard")
        assert result.decision == "ask" and result.level == "L0", name


def test_handle_it_is_capped_at_l2_until_an_envelope_exists():
    for name in policy.bundle().tools["chat"]:
        handled, asked = gate.decide(name, mode="handle", model_tier="standard"), gate.decide(name, mode="ask", model_tier="standard")
        assert (handled.mode, handled.level) == ("handle", "L2"), name
        assert (handled.decision, handled.rule) == (asked.decision, asked.rule), name


def test_several_effects_take_the_strictest_and_name_every_class_that_asks():
    result = gate.decide("write_file", mode="ask", model_tier="standard")   # W1 + W2
    assert result.decision == "ask"
    assert result.asks == ("W2",)
    result = gate.decide("start_background_run", mode="ask", model_tier="standard")   # X + S + E
    assert result.asks == ("S", "X", "E")
    assert result.rule == "L2.S"


def test_harness_surface_is_decided_from_its_own_declarations():
    name = next(iter(policy.bundle().tools["harness"]))
    assert gate.decide(name, surface="harness", mode="guide", model_tier="standard").decision == "ask"


# --- the mode setting -------------------------------------------------------

def test_unset_mode_is_the_default(monkeypatch):
    monkeypatch.setattr(gate, "saved_mode", lambda: None)
    assert gate.decide("list_slices", model_tier="standard").mode == "ask"


def test_saved_mode_is_read(monkeypatch):
    monkeypatch.setattr(gate, "saved_mode", lambda: "guide")
    result = gate.decide("list_slices")
    assert (result.mode, result.level, result.decision) == ("guide", "L0", "ask")


@pytest.mark.parametrize("value", ["auto", "HANDLE", 3, ["ask"], {"mode": "handle"}, True])
def test_a_mode_that_is_not_a_mode_is_the_strictest_one(value):
    result = gate.decide("list_slices", mode=value, model_tier="standard")
    assert (result.mode, result.level, result.decision) == ("guide", "L0", "ask")


def test_default_settings_carry_the_mode():
    from app import settings_manager

    assert settings_manager.get_default_settings()["ai"]["assistant"]["mode"] == "ask"


# --- ceilings and the bound level -------------------------------------------

def test_a_compact_model_caps_the_run_at_l1():
    result = gate.decide("list_slices", mode="handle", model_tier="compact")
    assert (result.mode, result.level) == ("handle", "L1")


def test_an_unknown_model_gets_the_lowest_model_ceiling():
    assert gate.decide("list_slices", mode="ask").level == "L1"


def test_a_ceiling_never_raises_the_level():
    assert gate.decide("list_slices", mode="guide", model_tier="large").level == "L0"


@pytest.mark.parametrize("env, expected", [("hub", "L2"), ("local", "L2"), ("elsewhere", "L2")])
def test_environment_ceiling_applies(env, expected):
    levels = policy.bundle().levels
    assert gate.resolve_level("handle", levels, model_tier="large", env=env) == ("handle", expected)


def test_environment_ceiling_is_the_lowest_one_that_applies(monkeypatch, tmp_path):
    document = _levels_document()
    document["ceilings"]["environment"] = {"hub": "L0", "local": "L2"}
    _use_bundle(monkeypatch, tmp_path, levels=document)
    levels = policy.bundle().levels
    assert gate.resolve_level("ask", levels, model_tier="large", env="hub")[1] == "L0"
    assert gate.resolve_level("ask", levels, model_tier="large", env="local")[1] == "L2"
    assert gate.resolve_level("ask", levels, model_tier="large", env="elsewhere")[1] == "L0"


def test_the_bound_level_holds_for_the_run_whatever_the_setting_becomes(monkeypatch):
    monkeypatch.setattr(gate, "saved_mode", lambda: "guide")
    assert gate.bind_run(model_tier="standard") == ("guide", "L0")
    monkeypatch.setattr(gate, "saved_mode", lambda: "ask")
    assert gate.decide("list_slices").level == "L0"
    assert gate.decide("list_slices", mode="handle", model_tier="large").level == "L0"


def test_binding_again_can_lower_the_level_and_never_raise_it(monkeypatch):
    monkeypatch.setattr(gate, "saved_mode", lambda: "ask")
    assert gate.bind_run(model_tier="standard") == ("ask", "L2")
    assert gate.bind_run(model_tier="compact") == ("ask", "L1")
    assert gate.bind_run(model_tier="standard") == ("ask", "L1")
    monkeypatch.setattr(gate, "saved_mode", lambda: "guide")
    assert gate.bind_run(model_tier="standard") == ("guide", "L0")


def test_a_fallback_to_a_weaker_model_lowers_the_turns_level(monkeypatch):
    from app.routes import ai_chat

    monkeypatch.setattr(gate, "saved_mode", lambda: "ask")
    assert gate.bind_run(model_tier="standard") == ("ask", "L2")
    profile, _, _ = ai_chat._reprofile_for_model({"max_output": 4096}, "qwen3-small", False)
    assert profile["tier"] == "compact"
    assert gate.decide("list_slices").level == "L1"


def test_a_run_whose_level_cannot_be_worked_out_is_bound_to_the_lowest(monkeypatch):
    def boom():
        raise RuntimeError("settings unreadable")

    monkeypatch.setattr(gate, "saved_mode", boom)
    assert gate.bind_run(model_tier="standard") == ("", "L0")
    assert gate.decide("list_slices").decision == "ask"


# --- fail closed ------------------------------------------------------------

def test_undeclared_tool_is_denied():
    result = gate.decide("no_such_tool", mode="handle", model_tier="standard")
    assert (result.decision, result.rule) == ("deny", gate.RULE_UNDECLARED)


def test_a_tool_of_the_other_surface_is_denied():
    only_chat = set(policy.bundle().tools["chat"]) - set(policy.bundle().tools["harness"])
    assert gate.decide(sorted(only_chat)[0], surface="harness").decision == "deny"


def test_missing_level_table_denies_everything_and_mounts_nothing(monkeypatch, tmp_path):
    _use_bundle(monkeypatch, tmp_path, drop_levels=True)
    assert policy.bundle().load_error is not None
    assert policy.bundle().tools == {"chat": {}, "harness": {}, "rest": {}}
    result = gate.decide("list_slices", mode="ask", model_tier="standard")
    assert (result.decision, result.rule) == ("deny", gate.RULE_NO_BUNDLE)


def test_an_error_inside_the_decision_is_a_deny(monkeypatch):
    def boom():
        raise RuntimeError("settings unreadable")

    monkeypatch.setattr(gate, "saved_mode", boom)
    result = gate.decide("list_slices")
    assert (result.decision, result.rule) == ("deny", gate.RULE_ERROR)


def _changed(**changes) -> dict:
    document = copy.deepcopy(_levels_document())
    for key, value in changes.items():
        if value is None:
            document.pop(key)
        else:
            document[key] = value
    return document


def _row(**changes) -> dict:
    levels = copy.deepcopy(_levels_document()["levels"])
    levels["L2"].update(changes)
    return levels


@pytest.mark.parametrize("document", [
    "not a mapping",
    _changed(version=2),
    _changed(extra=1),
    _changed(max_level=None),
    _changed(max_level="L9"),
    _changed(max_level="L3"),                                   # no L3 row
    _changed(levels={}),
    _changed(levels=_row(S="deny")),                            # a row cannot refuse
    _changed(levels=_row(S="plan")),
    _changed(levels={**_levels_document()["levels"], "L7": _levels_document()["levels"]["L2"]}),
    _changed(levels={"L0": {"R": "ask"}, **{k: v for k, v in _levels_document()["levels"].items() if k != "L0"}}),
    _changed(ceilings=None),
    _changed(ceilings={"environment": {"hub": "L2", "local": "L3"}}),
    _changed(ceilings={"environment": {"hub": "L2"}, "model_tier": {}}),
    _changed(ceilings={"environment": {"hub": "L2", "local": "L9"}, "model_tier": {}}),
    _changed(ceilings={"environment": {"hub": "L2", "local": "L3"}, "model_tier": {"compact": "high"}}),
    _changed(modes={}),
    _changed(modes={"guide": "L0", "ask": "L5"}),
    _changed(default_mode="auto"),
    _changed(invalid_mode="auto"),
    _changed(invalid_mode="ask"),                               # not the strictest mode
], ids=lambda d: "doc")
def test_a_broken_level_table_is_rejected(document):
    with pytest.raises(policy.PolicyError):
        policy.parse_levels(document)


def test_the_level_table_is_part_of_the_bundle_hash(monkeypatch, tmp_path):
    before = policy.compute_hash()
    changed = _changed(default_mode="guide")
    _use_bundle(monkeypatch, tmp_path, levels=changed)
    assert policy.bundle().load_error is None
    assert policy.bundle().hash != before


# --- recorded on each call, not enforced ------------------------------------

def test_health_says_the_gate_is_not_enforcing():
    assert gate.enforcing() is False
    assert policy.status()["gate_enforcing"] is False


class _Span:
    def __init__(self):
        self.attributes: dict = {}

    def is_recording(self):
        return True

    def set_attribute(self, key, value):
        self.attributes[key] = value


def test_record_gate_decision_writes_only_allowlisted_attributes():
    from app import telemetry

    span = _Span()
    result = gate.decide("submit_slice", mode="ask", model_tier="standard")
    telemetry.record_gate_decision(
        span, decision=result.telemetry_decision, rule=result.rule, effects=result.effects,
        level=result.level, policy_bundle=policy.bundle_hash(),
    )
    assert span.attributes["loomai.gate.decision"] == "call"
    assert span.attributes["loomai.gate.rule"] == "L2.S"
    assert span.attributes["loomai.effects"] == ["S"]
    assert span.attributes["loomai.level"] == "L2"
    assert span.attributes["loomai.policy_bundle"].startswith("sha256:")
    assert set(span.attributes) <= telemetry._SPAN_ATTR_ALLOWLIST


@pytest.mark.asyncio
async def test_dispatch_records_the_decision_and_still_runs_the_tool(monkeypatch):
    """An "ask" is recorded on the span; the tool runs all the same, for now."""
    from app import telemetry
    from app.routes import ai_chat

    recorded: dict = {}
    ran: list = []

    def record(span, **kwargs):
        recorded.update(kwargs)

    async def run(name, arguments, request=None):
        ran.append(name)
        return "{}"

    monkeypatch.setattr(telemetry, "record_gate_decision", record)
    monkeypatch.setattr(ai_chat, "_execute_tool", run)
    monkeypatch.setattr(gate, "saved_mode", lambda: "ask")
    gate.bind_run(model_tier="standard")

    await ai_chat.execute_tool("delete_slice", {"slice_name": "x"})

    assert ran == ["delete_slice"]
    assert recorded["decision"] == "call"
    assert recorded["rule"] == "L2.W2"
    assert recorded["level"] == "L2"
