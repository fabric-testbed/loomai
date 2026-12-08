"""ai.harness_command_approval: per-harness generated permissions and toggling.

Every harness with a permission mechanism must ask before shell commands while
the setting is on (the default), render exactly today's config while it is
off, and flip LoomAI-owned values both ways on re-sync without clobbering
values the user owns.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from app import harness_config as hc
from app.harness_config import sync_harness_defaults
from app.settings_manager import (
    get_default_settings,
    get_harness_command_approval,
    harness_command_approval_from,
)


def _shared_assets(root: Path) -> Path:
    shared = root / "ai-tools" / "shared"
    (shared / "agents").mkdir(parents=True)
    (shared / "skills").mkdir()
    (shared / "FABRIC_AI.md").write_text("# FABRIC AI\nlist_slices\n", encoding="utf-8")
    (shared / "agents" / "fabric-slice-operator.md").write_text(
        "---\nid: fabric-slice-operator\ndescription: Slice ops\n---\nUse tools.\n", encoding="utf-8"
    )
    (shared / "skills" / "create-slice.md").write_text(
        "---\nid: create-slice\ndescription: Create slices\n---\nCreate a slice.\n", encoding="utf-8"
    )
    return shared


@pytest.fixture()
def env(tmp_path: Path):
    shared = _shared_assets(tmp_path)
    workspace = tmp_path / "work"
    home = tmp_path / "home"

    def sync(approval, harnesses=None):
        ai = {} if approval is None else {"harness_command_approval": approval}
        with patch("app.harness_config._runtime_ai_settings", return_value=ai):
            sync_harness_defaults(shared, workspace, home, harnesses)

    return shared, workspace, home, sync


def _json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def _opencode_bash(workspace: Path) -> dict:
    return _json(workspace / "opencode.json")["permission"]["bash"]


def _pi_configs(workspace: Path, home: Path) -> list[Path]:
    rel = Path("extensions") / "pi-permission-system" / "config.json"
    return [
        workspace / ".pi" / rel,
        workspace / "pi" / "agent" / rel,
        home / ".pi" / "agent" / rel,
    ]


def _claude_settings(home: Path) -> Path:
    return home / ".claude" / "settings.json"


def _goose_configs(workspace: Path, home: Path) -> list[Path]:
    return [workspace / ".config" / "goose" / "config.yaml", home / ".config" / "goose" / "config.yaml"]


# ---------------------------------------------------------------------------
# Setting accessor
# ---------------------------------------------------------------------------


def test_setting_defaults_true_in_schema() -> None:
    assert get_default_settings()["ai"]["harness_command_approval"] is True


@pytest.mark.parametrize(
    ("ai", "expected"),
    [
        ({}, True),
        ({"harness_command_approval": True}, True),
        ({"harness_command_approval": False}, False),
        ({"harness_command_approval": None}, True),
        ({"harness_command_approval": "garbage"}, True),
        ({"harness_command_approval": ["x"]}, True),
        ({"harness_command_approval": 0}, True),
        ({"harness_command_approval": "false"}, False),
        ({"harness_command_approval": " OFF "}, False),
        (None, True),
        ("not-a-dict", True),
    ],
)
def test_accessor_fails_safe(ai, expected) -> None:
    assert harness_command_approval_from(ai) is expected


def test_get_accessor_fails_safe_when_settings_unreadable() -> None:
    with patch("app.settings_manager._get_settings", side_effect=RuntimeError("boom")):
        assert get_harness_command_approval() is True
    with patch("app.settings_manager._get_settings", return_value={"ai": {"harness_command_approval": False}}):
        assert get_harness_command_approval() is False


def test_generator_fails_safe_when_settings_unavailable() -> None:
    with patch("app.harness_config._runtime_ai_settings", return_value={}):
        assert hc._command_approval_enabled() is True
    with patch("app.harness_config._runtime_ai_settings", return_value={"harness_command_approval": "nope"}):
        assert hc._command_approval_enabled() is True


# ---------------------------------------------------------------------------
# Per-harness rendering in both modes
# ---------------------------------------------------------------------------


def test_opencode_both_modes(env) -> None:
    _shared, workspace, _home, sync = env
    sync(True, ["opencode"])
    bash = _opencode_bash(workspace)
    assert bash["*"] == "deny"
    assert bash["loomai *"] == "ask"
    assert all(value == "ask" for key, value in bash.items() if key != "*")
    permission = _json(workspace / "opencode.json")["permission"]
    assert permission["edit"] == "deny"
    assert permission["webfetch"] == "deny"

    other = env[1].parent / "off"
    with patch("app.harness_config._runtime_ai_settings", return_value={"harness_command_approval": False}):
        sync_harness_defaults(env[0], other, other / "home", ["opencode"])
    off = _json(other / "opencode.json")["permission"]
    # Off is exactly the pre-setting block.
    assert off == hc._opencode_permissions(False)
    assert off["bash"]["loomai *"] == "allow"
    assert off["bash"]["*"] == "deny"


def test_pi_both_modes(env) -> None:
    _shared, workspace, home, sync = env
    sync(True, ["pi"])
    for path in _pi_configs(workspace, home):
        policy = _json(path)["permission"]
        assert policy["bash"]["*"] == "ask"
        assert policy["bash"]["rm -rf *"] == "ask"
        assert policy["bash"]["loomai * delete*"] == "ask"
        assert policy["bash"]["git push --force*"] == "ask"
        assert policy["read"] == "allow"
        assert policy["loomai_harness_*"] == "allow"
        assert policy["loomai_harness_delete_*"] == "ask"
        assert policy["mcp"]["loomai_harness_delete_*"] == "ask"

    sync(False, ["pi"])
    for path in _pi_configs(workspace, home):
        policy = _json(path)["permission"]
        assert policy == hc._pi_permission_config(False)["permission"]
        assert policy["bash"]["*"] == "allow"
        assert policy["bash"]["rm -rf *"] == "ask"
        assert policy["loomai_harness_delete_*"] == "ask"


def test_claude_both_modes(env) -> None:
    _shared, workspace, home, sync = env
    template = hc._claude_settings_template()
    sync(True, ["claude"])
    settings = _json(_claude_settings(home))
    ask = settings["permissions"]["ask"]
    assert "Bash(rm:*)" in ask
    assert "Bash(git:*)" in ask
    assert "Bash(curl:*)" in ask
    assert "Bash(python3:*)" in ask
    assert "Bash(ls:*)" not in ask
    assert "Bash(cat:*)" not in ask
    # The seeded allow/deny lists are untouched.
    assert settings["permissions"]["allow"] == template["permissions"]["allow"]
    assert settings["permissions"]["deny"] == template["permissions"]["deny"]

    sync(False, ["claude"])
    assert _json(_claude_settings(home)) == template


def test_claude_off_from_fresh_seeds_template_only(env) -> None:
    _shared, _workspace, home, sync = env
    sync(False, ["claude"])
    assert _json(_claude_settings(home)) == hc._claude_settings_template()


def test_claude_never_touches_real_home_outside_container(env, monkeypatch) -> None:
    _shared, _workspace, home, sync = env
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("LOOMAI_MANAGE_HOME_AI", "0")
    sync(True, ["claude"])
    assert not _claude_settings(home).exists()
    monkeypatch.setenv("LOOMAI_MANAGE_HOME_AI", "1")
    sync(True, ["claude"])
    assert "Bash(rm:*)" in _json(_claude_settings(home))["permissions"]["ask"]


def test_codex_both_modes(env) -> None:
    _shared, _workspace, home, sync = env
    config = home / ".codex" / "config.toml"
    sync(True, ["codex"])
    text = config.read_text(encoding="utf-8")
    assert 'approval_policy = "untrusted"' in text
    # Top-level key must precede the first table.
    assert text.index("approval_policy") < text.index("[model_providers.")

    sync(False, ["codex"])
    assert "approval_policy" not in config.read_text(encoding="utf-8")

    sync(True, ["codex"])
    assert 'approval_policy = "untrusted"' in config.read_text(encoding="utf-8")


def test_codex_user_owned_config_untouched(env) -> None:
    _shared, _workspace, home, sync = env
    config = home / ".codex" / "config.toml"
    config.parent.mkdir(parents=True)
    config.write_text('model = "mine"\napproval_policy = "never"\n', encoding="utf-8")
    sync(True, ["codex"])
    assert config.read_text(encoding="utf-8") == 'model = "mine"\napproval_policy = "never"\n'


def test_codex_approval_lines_helper() -> None:
    assert hc.codex_approval_toml_lines(False) == []
    assert 'approval_policy = "untrusted"' in hc.codex_approval_toml_lines(True)
    with patch("app.harness_config._runtime_ai_settings", return_value={}):
        assert 'approval_policy = "untrusted"' in hc.codex_approval_toml_lines()


def test_goose_both_modes(env) -> None:
    _shared, workspace, home, sync = env
    sync(False, ["goose"])
    off_text = [path.read_text(encoding="utf-8") for path in _goose_configs(workspace, home)]
    assert all("GOOSE_MODE:" not in text for text in off_text)

    sync(True, ["goose"])
    for path in _goose_configs(workspace, home):
        assert "\nGOOSE_MODE: smart_approve\n" in path.read_text(encoding="utf-8")

    sync(False, ["goose"])
    # Removing the line restores the off-mode file byte-for-byte.
    assert [path.read_text(encoding="utf-8") for path in _goose_configs(workspace, home)] == off_text


def test_goose_user_mode_is_preserved(env) -> None:
    _shared, workspace, home, sync = env
    sync(False, ["goose"])
    path = _goose_configs(workspace, home)[0]
    path.write_text(path.read_text(encoding="utf-8") + "GOOSE_MODE: auto\n", encoding="utf-8")
    sync(True, ["goose"])
    text = path.read_text(encoding="utf-8")
    assert "GOOSE_MODE: auto" in text
    assert "smart_approve" not in text


def test_goose_user_owned_config_untouched(env) -> None:
    _shared, workspace, home, sync = env
    path = _goose_configs(workspace, home)[0]
    path.parent.mkdir(parents=True)
    path.write_text("user-owned: true\n", encoding="utf-8")
    sync(True, ["goose"])
    assert path.read_text(encoding="utf-8") == "user-owned: true\n"


def test_aider_and_crush_unchanged_by_setting(tmp_path: Path) -> None:
    shared = _shared_assets(tmp_path)
    rendered = {}
    for mode in (True, False):
        workspace = tmp_path / f"work-{mode}"
        home = tmp_path / f"home-{mode}"
        with patch("app.harness_config._runtime_ai_settings", return_value={"harness_command_approval": mode}):
            sync_harness_defaults(shared, workspace, home, ["aider", "crush"])
        rendered[mode] = {
            "aider": (workspace / ".aider.conf.yml").read_text(encoding="utf-8"),
            "crush": (workspace / ".crush.json").read_text(encoding="utf-8"),
        }
    assert rendered[True] == rendered[False]


# ---------------------------------------------------------------------------
# Toggle reconciliation and user-owned values
# ---------------------------------------------------------------------------


def test_toggle_rewrites_opencode_and_pi_both_ways(env) -> None:
    _shared, workspace, home, sync = env
    sync(True)
    assert _opencode_bash(workspace)["loomai *"] == "ask"
    sync(False)
    assert _json(workspace / "opencode.json")["permission"] == hc._opencode_permissions(False)
    for path in _pi_configs(workspace, home):
        assert _json(path)["permission"]["bash"]["*"] == "allow"
    sync(True)
    assert _json(workspace / "opencode.json")["permission"] == hc._opencode_permissions(True)
    for path in _pi_configs(workspace, home):
        assert _json(path)["permission"]["bash"]["*"] == "ask"
    state = _json(workspace / hc.COMMAND_APPROVAL_STATE)
    assert state["harnesses"]["opencode"] is True
    assert state["harnesses"]["pi"] is True


def test_upgrade_from_pre_setting_config_tightens(env) -> None:
    """Configs written before the setting existed (no state file) get 'ask'."""
    _shared, workspace, home, sync = env
    workspace.mkdir()
    (workspace / "opencode.json").write_text(
        json.dumps({"permission": hc._opencode_permissions(False), "model": "custom/model"}), encoding="utf-8"
    )
    pi = _pi_configs(workspace, home)[0]
    pi.parent.mkdir(parents=True)
    pi.write_text(json.dumps(hc._pi_permission_config(False)), encoding="utf-8")

    sync(None)  # setting absent: default on

    assert _opencode_bash(workspace)["loomai *"] == "ask"
    assert _json(workspace / "opencode.json")["model"] == "custom/model"
    assert _json(pi)["permission"]["bash"]["*"] == "ask"


def test_user_owned_permission_values_are_respected(env) -> None:
    _shared, workspace, home, sync = env
    sync(True)
    config_path = workspace / "opencode.json"
    config = _json(config_path)
    config["permission"]["bash"]["git status*"] = "allow"  # narrower user rule
    config["permission"]["bash"]["loomai *"] = "deny"        # neither generated value
    config_path.write_text(json.dumps(config), encoding="utf-8")

    sync(False)
    bash = _opencode_bash(workspace)
    assert bash["git status*"] == "allow"
    assert bash["loomai *"] == "deny"
    assert bash["curl http://localhost:8000/*"] == "allow"

    sync(True)
    bash = _opencode_bash(workspace)
    assert bash["git status*"] == "allow"
    assert bash["loomai *"] == "deny"
    assert bash["curl http://localhost:8000/*"] == "ask"


def test_user_reshaped_permission_block_is_respected(env) -> None:
    _shared, workspace, _home, sync = env
    sync(False)
    config_path = workspace / "opencode.json"
    config = _json(config_path)
    config["permission"]["bash"] = "ask"
    config_path.write_text(json.dumps(config), encoding="utf-8")
    sync(True)
    assert _json(config_path)["permission"]["bash"] == "ask"
    sync(False)
    assert _json(config_path)["permission"]["bash"] == "ask"


def test_hand_set_ask_while_off_survives_off_resync(env) -> None:
    """Off only reverts values LoomAI itself wrote; a user's own 'ask' stays."""
    _shared, workspace, home, sync = env
    sync(False, ["pi"])
    path = _pi_configs(workspace, home)[0]
    config = _json(path)
    config["permission"]["bash"]["*"] = "ask"
    path.write_text(json.dumps(config), encoding="utf-8")
    sync(False, ["pi"])
    assert _json(path)["permission"]["bash"]["*"] == "ask"


def test_on_overrides_hand_set_allow_on_owned_key(env) -> None:
    """Fail safe: a LoomAI-owned key holding the off value is tightened."""
    _shared, workspace, _home, sync = env
    sync(True, ["opencode"])
    config_path = workspace / "opencode.json"
    config = _json(config_path)
    config["permission"]["bash"]["loomai *"] = "allow"
    config_path.write_text(json.dumps(config), encoding="utf-8")
    sync(True, ["opencode"])
    assert _opencode_bash(workspace)["loomai *"] == "ask"


def test_claude_user_rules_are_respected(env) -> None:
    _shared, _workspace, home, sync = env
    sync(True, ["claude"])
    path = _claude_settings(home)
    settings = _json(path)
    settings["permissions"]["allow"].append("Bash(make test)")
    settings["permissions"]["ask"].append("Bash(terraform:*)")
    settings["model"] = "opus"
    path.write_text(json.dumps(settings), encoding="utf-8")

    sync(False, ["claude"])
    settings = _json(path)
    assert settings["permissions"]["ask"] == ["Bash(terraform:*)"]
    assert "Bash(make test)" in settings["permissions"]["allow"]
    assert settings["model"] == "opus"

    sync(True, ["claude"])
    ask = _json(path)["permissions"]["ask"]
    assert ask[0] == "Bash(terraform:*)"
    assert "Bash(rm:*)" in ask


def test_claude_restored_backup_is_reapplied(env) -> None:
    _shared, workspace, home, sync = env
    sync(True, ["claude"])
    # Simulate _restore_claude_config() copying an older backup over the file.
    _claude_settings(home).write_text(json.dumps(hc._claude_settings_template()), encoding="utf-8")
    with patch("app.harness_config._runtime_ai_settings", return_value={}):
        hc.sync_claude_command_approval(workspace=workspace, home=home)
    assert "Bash(rm:*)" in _json(_claude_settings(home))["permissions"]["ask"]


def test_sync_is_idempotent_in_both_modes(env) -> None:
    _shared, workspace, home, sync = env
    files = [
        workspace / "opencode.json",
        *_pi_configs(workspace, home),
        _claude_settings(home),
        home / ".codex" / "config.toml",
        *_goose_configs(workspace, home),
    ]
    for mode in (True, False):
        sync(mode)
        first = [path.read_text(encoding="utf-8") for path in files]
        sync(mode)
        assert [path.read_text(encoding="utf-8") for path in files] == first


def test_status_reports_configured_after_toggle(env) -> None:
    shared, workspace, home, sync = env
    sync(True, ["opencode", "pi"])
    sync(False, ["opencode", "pi"])
    with patch("app.harness_config._runtime_ai_settings", return_value={"harness_command_approval": False}):
        statuses = hc.harness_statuses(shared, workspace, home, ["opencode", "pi"])
    assert [row["status"] for row in statuses["harnesses"]] == ["configured", "configured"]


def test_mapping_documents_command_approval(env) -> None:
    _shared, workspace, _home, sync = env
    sync(None)
    mapping = (workspace / ".loomai" / "harness-defaults" / "MAPPING.md").read_text(encoding="utf-8")
    assert "ai.harness_command_approval" in mapping
    assert 'approval_policy = "untrusted"' in mapping
    assert "GOOSE_MODE: smart_approve" in mapping
    agents_md = (workspace / "AGENTS.md").read_text(encoding="utf-8")
    assert "Ask before coding agents run shell commands" in agents_md
