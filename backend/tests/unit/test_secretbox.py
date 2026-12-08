"""At-rest encryption of settings.json secrets (app.secretbox + settings_manager).

Fixture values are deliberately not token-shaped (GitGuardian scans PRs).
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from unittest.mock import patch

import pytest

import app.secretbox as secretbox
import app.settings_manager as sm

MASTER = "test-master-secret-not-real"
OTHER_MASTER = "a-different-test-secret-not-real"
FABRIC_KEY = "test-fabric-key-not-real"
NRP_KEY = "test-nrp-key-not-real"
CUSTOM_KEY = "test-custom-key-not-real"
RENCI_KEY = "test-renci-key-not-real"
LANGFUSE_SECRET = "test-langfuse-secret-not-real"
CHI_SECRET = "test-chameleon-secret-not-real"
CHI_PASSWORD = "test-chameleon-password-not-real"
SPHERE_TOKEN = "test-sphere-token-not-real"

PLAINTEXTS = [FABRIC_KEY, NRP_KEY, CUSTOM_KEY, RENCI_KEY, LANGFUSE_SECRET,
              CHI_SECRET, CHI_PASSWORD, SPHERE_TOKEN]


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    storage = tmp_path / "fabric_work"
    config_dir = storage / "fabric_config"
    keys_dir = config_dir / "slice_keys" / "default"
    keys_dir.mkdir(parents=True)
    (keys_dir / "slice_key").write_text("fake-private-key")
    (keys_dir / "slice_key.pub").write_text("fake-public-key")
    monkeypatch.setenv("FABRIC_STORAGE_DIR", str(storage))
    monkeypatch.setenv("FABRIC_CONFIG_DIR", str(config_dir))
    for var in (secretbox.SECRET_ENV, secretbox.SECRET_FILE_ENV,
                "SPHERE_PASSWORD", "SPHERE_TOKEN"):
        monkeypatch.delenv(var, raising=False)
    for var in list(os.environ):
        if var.startswith("LOOMAI_CUSTOM_PROVIDER_"):
            monkeypatch.delenv(var, raising=False)
    secretbox._reset_for_tests()
    old_cache = sm._cached_settings
    sm._cached_settings = None
    with patch("app.user_registry.get_user_storage_dir", return_value=None):
        yield storage
    sm._cached_settings = old_cache
    secretbox._reset_for_tests()


def _settings_path(storage: Path) -> Path:
    return storage / ".loomai" / "settings.json"


def _raw(storage: Path) -> dict:
    return json.loads(_settings_path(storage).read_text())


def _secret_update() -> dict:
    return {
        "ai": {
            "fabric_api_key": FABRIC_KEY,
            "nrp_api_key": NRP_KEY,
            "custom_providers": [
                {"name": "my-llm", "base_url": "https://llm.example.invalid", "api_key": CUSTOM_KEY},
                {"name": "ai-renci", "base_url": "https://renci.example.invalid", "api_key": RENCI_KEY},
            ],
            "langfuse": {"host": "", "public_key": "pk-public", "secret_key": LANGFUSE_SECRET},
        },
        "chameleon": {
            "password_auth": {"username": "someone", "password": CHI_PASSWORD},
            "sites": {"CHI@TACC": {"app_credential_secret": CHI_SECRET}},
        },
        "sphere": {"token": SPHERE_TOKEN},
    }


def _write_plain_settings(storage: Path, data: dict) -> None:
    path = _settings_path(storage)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))


# ---------------------------------------------------------------------------
# secretbox primitives
# ---------------------------------------------------------------------------


class TestSecretbox:
    def test_round_trip(self, monkeypatch):
        monkeypatch.setenv(secretbox.SECRET_ENV, MASTER)
        enc = secretbox.encrypt(FABRIC_KEY)
        assert enc.startswith("enc:v1:")
        assert FABRIC_KEY not in enc
        assert secretbox.decrypt(enc) == FABRIC_KEY

    def test_encrypt_is_idempotent_and_skips_empty(self, monkeypatch):
        monkeypatch.setenv(secretbox.SECRET_ENV, MASTER)
        enc = secretbox.encrypt(FABRIC_KEY)
        assert secretbox.encrypt(enc) == enc
        assert secretbox.encrypt("") == ""
        assert secretbox.encrypt(None) is None

    def test_key_file(self, monkeypatch, tmp_path):
        key_file = tmp_path / "master"
        key_file.write_text(MASTER + "\n")
        monkeypatch.setenv(secretbox.SECRET_FILE_ENV, str(key_file))
        assert secretbox.is_active()
        enc = secretbox.encrypt(FABRIC_KEY)
        monkeypatch.delenv(secretbox.SECRET_FILE_ENV)
        monkeypatch.setenv(secretbox.SECRET_ENV, MASTER)
        assert secretbox.decrypt(enc) == FABRIC_KEY

    def test_legacy_plaintext_passes_through(self, monkeypatch):
        monkeypatch.setenv(secretbox.SECRET_ENV, MASTER)
        assert secretbox.decrypt(FABRIC_KEY) == FABRIC_KEY

    def test_fail_open_without_secret_warns_once(self, caplog):
        assert not secretbox.is_active()
        with caplog.at_level(logging.WARNING, logger="app.secretbox"):
            assert secretbox.encrypt(FABRIC_KEY) == FABRIC_KEY
            assert secretbox.encrypt(NRP_KEY) == NRP_KEY
        warnings = [r for r in caplog.records if "unencrypted at rest" in r.getMessage()]
        assert len(warnings) == 1

    def test_wrong_key_returns_empty_never_ciphertext(self, monkeypatch, caplog):
        monkeypatch.setenv(secretbox.SECRET_ENV, MASTER)
        enc = secretbox.encrypt(FABRIC_KEY)
        monkeypatch.setenv(secretbox.SECRET_ENV, OTHER_MASTER)
        with caplog.at_level(logging.ERROR, logger="app.secretbox"):
            assert secretbox.try_decrypt(enc) == ("", False)
            assert secretbox.decrypt(enc) == ""
        assert sum("Could not decrypt" in r.getMessage() for r in caplog.records) == 1

    def test_missing_key_for_encrypted_value_returns_empty(self, monkeypatch):
        monkeypatch.setenv(secretbox.SECRET_ENV, MASTER)
        enc = secretbox.encrypt(FABRIC_KEY)
        monkeypatch.delenv(secretbox.SECRET_ENV)
        assert secretbox.decrypt(enc) == ""

    def test_corrupted_blob_returns_empty(self, monkeypatch):
        monkeypatch.setenv(secretbox.SECRET_ENV, MASTER)
        assert secretbox.decrypt("enc:v1:not-a-fernet-token") == ""


# ---------------------------------------------------------------------------
# settings.json integration
# ---------------------------------------------------------------------------


class TestSettingsAtRest:
    def test_save_encrypts_every_secret_field_and_load_decrypts(self, isolated, monkeypatch):
        monkeypatch.setenv(secretbox.SECRET_ENV, MASTER)
        sm.save_settings(_secret_update())

        text = _settings_path(isolated).read_text()
        for plaintext in PLAINTEXTS:
            assert plaintext not in text
        raw = _raw(isolated)
        for _path, container, key in sm.iter_secret_fields(raw):
            if container.get(key):
                assert container[key].startswith("enc:v1:"), _path
        # Non-secret neighbours stay readable.
        assert raw["ai"]["langfuse"]["public_key"] == "pk-public"
        assert raw["ai"]["custom_providers"][0]["base_url"] == "https://llm.example.invalid"

        sm.invalidate_settings_cache()
        loaded = sm.load_settings()
        assert loaded["ai"]["fabric_api_key"] == FABRIC_KEY
        assert loaded["ai"]["custom_providers"][0]["api_key"] == CUSTOM_KEY
        assert loaded["chameleon"]["sites"]["CHI@TACC"]["app_credential_secret"] == CHI_SECRET
        assert loaded["chameleon"]["password_auth"]["password"] == CHI_PASSWORD
        assert loaded["sphere"]["token"] == SPHERE_TOKEN
        assert loaded["ai"]["langfuse"]["secret_key"] == LANGFUSE_SECRET

    def test_accessors_and_env_get_plaintext(self, isolated, monkeypatch):
        monkeypatch.setenv(secretbox.SECRET_ENV, MASTER)
        sm.save_settings(_secret_update())
        sm.invalidate_settings_cache()

        assert sm.get_fabric_api_key() == FABRIC_KEY
        assert sm.get_nrp_api_key() == NRP_KEY
        assert sm.get_ai_renci_api_key() == RENCI_KEY
        assert {p["name"]: p["api_key"] for p in sm.get_custom_providers()}["my-llm"] == CUSTOM_KEY

        with patch.dict(os.environ, {}):
            sm.apply_env_vars(sm.load_settings())
            assert os.environ["FABRIC_AI_API_KEY"] == FABRIC_KEY
            assert os.environ["NRP_API_KEY"] == NRP_KEY
            assert os.environ["AI_RENCI_API_KEY"] == RENCI_KEY
            assert os.environ[sm.custom_provider_env_key("my-llm")] == CUSTOM_KEY

    def test_legacy_plaintext_file_reads_and_migrates_on_next_write(self, isolated, monkeypatch):
        # The migration marker keeps load_settings() from persisting a
        # one-time migration, so this load is a pure read.
        _write_plain_settings(isolated, {
            "ai": {"fabric_api_key": FABRIC_KEY, "nrp_api_key": NRP_KEY},
            "migrations": {"slice_policy_default_seeded": True},
        })
        monkeypatch.setenv(secretbox.SECRET_ENV, MASTER)

        assert sm.load_settings()["ai"]["fabric_api_key"] == FABRIC_KEY
        # Reading alone does not rewrite the file.
        assert _raw(isolated)["ai"]["fabric_api_key"] == FABRIC_KEY

        sm.save_settings({"fabric": {"project_id": "proj-not-real"}})
        raw = _raw(isolated)
        assert raw["ai"]["fabric_api_key"].startswith("enc:v1:")
        assert raw["ai"]["nrp_api_key"].startswith("enc:v1:")
        sm.invalidate_settings_cache()
        assert sm.get_fabric_api_key() == FABRIC_KEY

    def test_mixed_plaintext_and_encrypted_coexist(self, isolated, monkeypatch):
        monkeypatch.setenv(secretbox.SECRET_ENV, MASTER)
        _write_plain_settings(isolated, {"ai": {
            "fabric_api_key": secretbox.encrypt(FABRIC_KEY),
            "nrp_api_key": NRP_KEY,
        }})
        loaded = sm.load_settings()
        assert loaded["ai"]["fabric_api_key"] == FABRIC_KEY
        assert loaded["ai"]["nrp_api_key"] == NRP_KEY

    def test_fail_open_without_secret_stores_plaintext(self, isolated):
        sm.save_settings({"ai": {"fabric_api_key": FABRIC_KEY}})
        assert _raw(isolated)["ai"]["fabric_api_key"] == FABRIC_KEY
        sm.invalidate_settings_cache()
        assert sm.get_fabric_api_key() == FABRIC_KEY

    def test_wrong_key_reads_empty_does_not_crash_and_keeps_ciphertext(self, isolated, monkeypatch):
        monkeypatch.setenv(secretbox.SECRET_ENV, MASTER)
        sm.save_settings({"ai": {"fabric_api_key": FABRIC_KEY,
                                 "custom_providers": [{"name": "my-llm", "base_url": "u", "api_key": CUSTOM_KEY}]}})
        stored = _raw(isolated)["ai"]["fabric_api_key"]

        monkeypatch.setenv(secretbox.SECRET_ENV, OTHER_MASTER)
        sm.invalidate_settings_cache()
        loaded = sm.load_settings()
        assert loaded["ai"]["fabric_api_key"] == ""
        assert loaded["ai"]["custom_providers"][0]["api_key"] == ""

        # An unrelated save under the wrong key must not destroy the ciphertext.
        sm.save_settings({"fabric": {"project_id": "proj-not-real"}})
        raw = _raw(isolated)
        assert raw["ai"]["fabric_api_key"] == stored
        assert raw["ai"]["custom_providers"][0]["api_key"].startswith("enc:v1:")

        # With the right key back, the original values return.
        monkeypatch.setenv(secretbox.SECRET_ENV, MASTER)
        sm.invalidate_settings_cache()
        assert sm.get_fabric_api_key() == FABRIC_KEY
        assert sm.get_custom_providers()[0]["api_key"] == CUSTOM_KEY

    def test_new_value_under_wrong_key_replaces_old_ciphertext(self, isolated, monkeypatch):
        monkeypatch.setenv(secretbox.SECRET_ENV, MASTER)
        sm.save_settings({"ai": {"fabric_api_key": FABRIC_KEY}})
        monkeypatch.setenv(secretbox.SECRET_ENV, OTHER_MASTER)
        sm.invalidate_settings_cache()
        sm.save_settings({"ai": {"fabric_api_key": NRP_KEY}})
        sm.invalidate_settings_cache()
        assert sm.get_fabric_api_key() == NRP_KEY

    def test_env_seeded_custom_provider_key_is_encrypted(self, isolated, monkeypatch):
        monkeypatch.setenv(secretbox.SECRET_ENV, MASTER)
        monkeypatch.setenv("LOOMAI_CUSTOM_PROVIDER_MY_LLM_BASE_URL", "https://llm.example.invalid")
        monkeypatch.setenv("LOOMAI_CUSTOM_PROVIDER_MY_LLM_API_KEY", CUSTOM_KEY)
        _write_plain_settings(isolated, {"fabric": {"project_id": "proj-not-real"}})
        assert sm.load_settings()["ai"]["custom_providers"][0]["api_key"] == CUSTOM_KEY
        assert CUSTOM_KEY not in _settings_path(isolated).read_text()

    def test_settings_api_masking_uses_the_same_field_list(self, isolated, monkeypatch):
        from app.routes.config import _mask_secrets

        monkeypatch.setenv(secretbox.SECRET_ENV, MASTER)
        sm.save_settings(_secret_update())
        sm.invalidate_settings_cache()
        masked = json.dumps(_mask_secrets(sm.load_settings()))
        for plaintext in PLAINTEXTS:
            assert plaintext not in masked
        assert "enc:v1:" not in masked


# ---------------------------------------------------------------------------
# Derived files must carry plaintext (or env refs), never the enc:v1: blob
# ---------------------------------------------------------------------------


def _shared_assets(root: Path) -> Path:
    shared = root / "ai-tools" / "shared"
    (shared / "agents").mkdir(parents=True)
    (shared / "skills").mkdir()
    (shared / "FABRIC_AI.md").write_text("# FABRIC AI\nlist_slices\n", encoding="utf-8")
    return shared


def _files_containing(root: Path, needle: str) -> list[str]:
    hits = []
    for p in root.rglob("*"):
        if p.is_file() and not p.is_symlink():
            try:
                if needle in p.read_text(encoding="utf-8", errors="ignore"):
                    hits.append(str(p))
            except OSError:
                pass
    return hits


class TestDerivedFiles:
    def test_fabric_rc_and_harness_configs_never_hold_ciphertext(self, isolated, monkeypatch, tmp_path):
        from app.harness_config import sync_harness_defaults

        monkeypatch.setenv(secretbox.SECRET_ENV, MASTER)
        sm.save_settings(_secret_update())
        assert "enc:v1:" in _settings_path(isolated).read_text()

        # fabric_rc is regenerated by save_settings from the in-memory plaintext.
        rc = (isolated / "fabric_config" / "fabric_rc").read_text()
        assert "enc:v1:" not in rc
        assert f"export FABRIC_AI_API_KEY={FABRIC_KEY}" in rc

        # Harness configs read settings through load_settings() (not patched here).
        sm.invalidate_settings_cache()
        workspace, home = tmp_path / "work", tmp_path / "home"
        sync_harness_defaults(_shared_assets(tmp_path), workspace, home)
        assert (workspace / "opencode.json").is_file()
        assert _files_containing(workspace, "enc:v1:") == []
        assert _files_containing(home, "enc:v1:") == []

    def test_crush_workspace_gets_plaintext_key(self, isolated, monkeypatch, tmp_path):
        from app.routes import ai_terminal

        monkeypatch.setenv(secretbox.SECRET_ENV, MASTER)
        sm.save_settings(_secret_update())
        sm.invalidate_settings_cache()

        cwd = tmp_path / "crush"
        cwd.mkdir()
        with patch.object(ai_terminal, "_fetch_models", return_value=[]), \
             patch.object(ai_terminal, "_fetch_nrp_models", return_value=[{"id": "m1"}]):
            ai_terminal._setup_crush_workspace(str(cwd), sm.get_fabric_api_key())
        crush = (cwd / ".crush.json").read_text()
        assert "enc:v1:" not in crush
        cfg = json.loads(crush)
        assert cfg["providers"]["fabric"]["api_key"] == FABRIC_KEY
        assert cfg["providers"]["nrp"]["api_key"] == NRP_KEY
