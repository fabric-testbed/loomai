"""New settings take their FABRIC hosts from the environment a hub pod is given.

On a k3s test hub pointed at beta (2026-12-22), the hub gave the pod beta
hosts, but LoomAI's new settings, and so fabric_rc, used production, and
nothing worked until the hosts were changed by hand in Settings.
"""

from __future__ import annotations

import pytest

from app import settings_manager

HOST_VARS = ("FABRIC_CREDMGR_HOST", "FABRIC_ORCHESTRATOR_HOST", "FABRIC_CORE_API_HOST",
             "FABRIC_BASTION_HOST", "FABRIC_AM_HOST")


@pytest.fixture(autouse=True)
def _no_host_env(monkeypatch):
    for name in HOST_VARS:
        monkeypatch.delenv(name, raising=False)


def test_without_environment_hosts_the_defaults_are_production():
    hosts = settings_manager.get_default_settings()["fabric"]["hosts"]
    assert hosts == {"credmgr": "cm.fabric-testbed.net", "orchestrator": "orchestrator.fabric-testbed.net",
                     "core_api": "uis.fabric-testbed.net", "bastion": "bastion.fabric-testbed.net",
                     "artifact_manager": "artifacts.fabric-testbed.net"}


def test_a_hub_pods_hosts_become_the_defaults(monkeypatch):
    # Older hubs passed the scheme; newer ones pass bare names. Both work.
    monkeypatch.setenv("FABRIC_CREDMGR_HOST", "https://beta-2.fabric-testbed.net")
    monkeypatch.setenv("FABRIC_ORCHESTRATOR_HOST", "beta-7.fabric-testbed.net")
    monkeypatch.setenv("FABRIC_CORE_API_HOST", "https://beta-3.fabric-testbed.net/")
    hosts = settings_manager.get_default_settings()["fabric"]["hosts"]
    assert (hosts["credmgr"], hosts["orchestrator"], hosts["core_api"]) == (
        "beta-2.fabric-testbed.net", "beta-7.fabric-testbed.net", "beta-3.fabric-testbed.net")
    assert hosts["bastion"] == "bastion.fabric-testbed.net"


def test_fabric_rc_written_from_new_settings_uses_them(storage_dir, monkeypatch):
    monkeypatch.setenv("FABRIC_CREDMGR_HOST", "beta-2.fabric-testbed.net")
    settings = settings_manager.get_default_settings()
    settings_manager.save_settings(settings)
    import os
    rc = open(os.path.join(storage_dir, "fabric_config", "fabric_rc")).read()
    assert "export FABRIC_CREDMGR_HOST=beta-2.fabric-testbed.net" in rc


def test_saved_settings_keep_their_hosts(storage_dir, monkeypatch):
    settings = settings_manager.get_default_settings()
    settings_manager.save_settings(settings)
    monkeypatch.setenv("FABRIC_CREDMGR_HOST", "beta-2.fabric-testbed.net")
    monkeypatch.setattr(settings_manager, "_cached_settings", None)
    assert settings_manager.load_settings()["fabric"]["hosts"]["credmgr"] == "cm.fabric-testbed.net"
