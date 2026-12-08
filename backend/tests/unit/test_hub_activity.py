"""Backend -> hub "a job is running" reports."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from app import hub_activity


class FakeResponse:
    def __init__(self, status_code=200):
        self.status_code = status_code


class FakeClient:
    def __init__(self, status_code=200, error=None):
        self.calls = []
        self.status_code = status_code
        self.error = error

    async def post(self, url, headers=None, json=None):
        self.calls.append({"url": url, "headers": headers, "json": json})
        if self.error:
            raise self.error
        return FakeResponse(self.status_code)


@pytest.fixture
def hosted(monkeypatch):
    monkeypatch.setenv("LOOMAI_HUB_URL", "http://hub:8081/")
    monkeypatch.setenv("LOOMAI_HUB_ACTIVITY_TOKEN", "tok")


def _busy(monkeypatch, reasons):
    monkeypatch.setattr(hub_activity, "busy_reasons", lambda: list(reasons))


def test_reports_while_a_job_runs(hosted, monkeypatch):
    _busy(monkeypatch, ["weave-run"])
    client = FakeClient()

    assert asyncio.run(hub_activity.report_once(client)) is True

    call = client.calls[0]
    assert call["url"] == "http://hub:8081/hub/api/activity/busy"
    assert call["headers"] == {"Authorization": "Bearer tok"}
    assert call["json"] == {"reasons": ["weave-run"]}


def test_says_nothing_when_idle(hosted, monkeypatch):
    # An idle pod must not keep itself alive.
    _busy(monkeypatch, [])
    client = FakeClient()

    assert asyncio.run(hub_activity.report_once(client)) is False
    assert client.calls == []


def test_does_nothing_outside_a_hub_pod(monkeypatch):
    monkeypatch.delenv("LOOMAI_HUB_URL", raising=False)
    monkeypatch.delenv("LOOMAI_HUB_ACTIVITY_TOKEN", raising=False)
    _busy(monkeypatch, ["weave-run"])
    client = FakeClient()

    assert asyncio.run(hub_activity.report_once(client)) is False
    assert client.calls == []


@pytest.mark.parametrize("client", [FakeClient(status_code=401), FakeClient(error=RuntimeError("hub down"))])
def test_a_hub_failure_never_raises(hosted, monkeypatch, client):
    _busy(monkeypatch, ["slice-submit"])
    assert asyncio.run(hub_activity.report_once(client)) is False


def test_busy_reasons_reads_runs_submits_and_jobs(monkeypatch):
    from app import assistant_jobs, run_manager
    from app.routes import slices

    monkeypatch.setattr(run_manager, "list_runs", lambda: [{"status": "done"}, {"status": "running"}])
    monkeypatch.setattr(slices, "_submitting", {"s1": {}})
    monkeypatch.setattr(assistant_jobs, "_jobs", {
        "a": SimpleNamespace(status="completed"), "b": SimpleNamespace(status="running"),
    })
    assert hub_activity.busy_reasons() == ["weave-run", "slice-submit", "assistant-job"]

    monkeypatch.setattr(run_manager, "list_runs", lambda: [{"status": "done"}])
    monkeypatch.setattr(slices, "_submitting", {})
    monkeypatch.setattr(assistant_jobs, "_jobs", {"a": SimpleNamespace(status="failed")})
    assert hub_activity.busy_reasons() == []


def test_one_broken_source_does_not_hide_the_others(monkeypatch):
    from app import assistant_jobs, run_manager
    from app.routes import slices

    def boom():
        raise RuntimeError("runs dir unreadable")

    monkeypatch.setattr(run_manager, "list_runs", boom)
    monkeypatch.setattr(slices, "_submitting", {"s1": {}})
    monkeypatch.setattr(assistant_jobs, "_jobs", {})
    assert hub_activity.busy_reasons() == ["slice-submit"]
