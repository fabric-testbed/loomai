"""secrets.atRest: the settings master secret reaches user pods only via secretKeyRef."""
from __future__ import annotations

import json

from app.config import settings
from app.spawner import pod_template as T


def _build(extra_env=None):
    return T.build_pod_manifest(
        username="7aebde88-4bf6-4fa0-aadd-b703ab5dacfd",
        image="kthare10/loomai:0.9.1",
        resources={"cpu_limit": "4", "mem_limit": "2G", "cpu_request": "50m", "mem_request": "512M"},
        token_secret_name="loomai-token-x",
        storage_pvc="loomai-user-x",
        extra_env=extra_env,
    )


def _secret_env(pod):
    return [e for e in pod.spec.containers[0].env if e.name == "LOOMAI_SECRET_KEY"]


def test_absent_by_default(monkeypatch):
    monkeypatch.setattr(settings, "SINGLEUSER_SECRET_KEY_SECRET", "")
    assert _secret_env(_build()) == []


def test_injected_from_secret_ref(monkeypatch):
    monkeypatch.setattr(settings, "SINGLEUSER_SECRET_KEY_SECRET", "loomai-secret-at-rest")
    monkeypatch.setattr(settings, "SINGLEUSER_SECRET_KEY_SECRET_KEY", "master")
    (env,) = _secret_env(_build())
    assert env.value is None, "the value must never be inlined in the pod spec"
    ref = env.value_from.secret_key_ref
    assert ref.name == "loomai-secret-at-rest"
    assert ref.key == "master"
    assert ref.optional is False


def test_extras_cannot_shadow_it(monkeypatch):
    monkeypatch.setattr(settings, "SINGLEUSER_SECRET_KEY_SECRET", "loomai-secret-at-rest")
    monkeypatch.setattr(settings, "SINGLEUSER_SECRET_KEY_SECRET_KEY", "LOOMAI_SECRET_KEY")
    monkeypatch.setattr(settings, "SINGLEUSER_EXTRA_ENV", json.dumps({"LOOMAI_SECRET_KEY": "from-chart"}))
    pod = _build(extra_env={"LOOMAI_SECRET_KEY": "from-spawn"})
    envs = _secret_env(pod)
    assert len(envs) == 1
    assert envs[0].value is None
    assert envs[0].value_from.secret_key_ref.name == "loomai-secret-at-rest"
