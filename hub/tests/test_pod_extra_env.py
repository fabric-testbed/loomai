"""SINGLEUSER_EXTRA_ENV from the chart reaches user pods without overriding hub-managed values."""
from __future__ import annotations

import json

import pytest

from app.config import settings
from app.spawner import pod_template as T


def _env(pod) -> dict[str, str]:
    return {e.name: e.value for e in pod.spec.containers[0].env if e.value is not None}


def _build(extra_env=None):
    return T.build_pod_manifest(
        username="7aebde88-4bf6-4fa0-aadd-b703ab5dacfd",
        image="kthare10/loomai:0.9.1",
        resources={"cpu_limit": "4", "mem_limit": "2G", "cpu_request": "50m", "mem_request": "512M"},
        token_secret_name="loomai-token-x",
        storage_pvc="loomai-user-x",
        extra_env=extra_env,
    )


def test_otel_vars_from_chart_reach_the_pod(monkeypatch):
    monkeypatch.setattr(settings, "SINGLEUSER_EXTRA_ENV", json.dumps({
        "OTEL_EXPORTER_OTLP_ENDPOINT": "http://loomai-otel-collector:4318",
        "OTEL_SERVICE_NAME": "loomai-backend",
        "OTEL_RESOURCE_ATTRIBUTES": "deployment.environment=hub",
    }))
    env = _env(_build())
    assert env["OTEL_EXPORTER_OTLP_ENDPOINT"] == "http://loomai-otel-collector:4318"
    assert env["OTEL_SERVICE_NAME"] == "loomai-backend"


def test_hub_managed_and_per_spawn_values_win(monkeypatch):
    monkeypatch.setattr(settings, "SINGLEUSER_EXTRA_ENV", json.dumps({
        "FABRIC_CREDMGR_HOST": "https://evil.example",   # hub-managed: must not be overridden
        "FABRIC_PROJECT_ID": "from-chart",               # per-spawn value wins
        "OTEL_SERVICE_NAME": "loomai-backend",
    }))
    pod = _build(extra_env={"FABRIC_PROJECT_ID": "from-spawn"})
    env = _env(pod)
    names = [e.name for e in pod.spec.containers[0].env]
    assert env["FABRIC_CREDMGR_HOST"] == T.bare_host(settings.FABRIC_CM_HOST)
    assert env["FABRIC_PROJECT_ID"] == "from-spawn"
    assert env["OTEL_SERVICE_NAME"] == "loomai-backend"
    assert len(names) == len(set(names)), "no duplicate env names"


@pytest.mark.parametrize("raw", ["", "{}", "not json", "[1, 2]", "null"])
def test_bad_or_empty_value_is_ignored(monkeypatch, raw):
    monkeypatch.setattr(settings, "SINGLEUSER_EXTRA_ENV", raw)
    env = _env(_build())
    assert "OTEL_SERVICE_NAME" not in env
    assert env["FABRIC_CREDMGR_HOST"] == T.bare_host(settings.FABRIC_CM_HOST)


def test_non_string_values_are_stringified(monkeypatch):
    monkeypatch.setattr(settings, "SINGLEUSER_EXTRA_ENV", json.dumps({"OTEL_TRACES_SAMPLER_ARG": 1.0, "X_EMPTY": None}))
    env = _env(_build())
    assert env["OTEL_TRACES_SAMPLER_ARG"] == "1.0"
    assert env["X_EMPTY"] == ""
