"""Advance reservations: find windows for a draft, submit with a future start."""

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

from tests.integration.test_slices_advanced import _create_draft_with_node


def _no_site_resolution():
    return (
        patch("app.routes.slices.get_fresh_sites", return_value=[]),
        patch("app.routes.slices.resolve_sites", side_effect=lambda nodes, sites: (nodes, {})),
    )


def _iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def test_submit_with_future_start_reserves_the_exact_window(client, mock_fablib):
    sid, _ = _create_draft_with_node(client, "future-start")
    start = (datetime.now(timezone.utc) + timedelta(days=3)).replace(microsecond=0)
    a, b = _no_site_resolution()
    with a, b:
        resp = client.post(f"/api/slices/{sid}/submit",
                           json={"lease_start": _iso(start), "lease_hours": 48, "wait": True})
    assert resp.status_code == 200, resp.text
    kw = mock_fablib.get_slice(name="future-start").submitted_kwargs
    assert kw["lease_start_time"] == start
    assert kw["lease_end_time"] == start + timedelta(hours=48)
    assert kw["lease_in_hours"] == 48
    # Nothing to wait for until FABRIC starts it.
    assert kw["wait"] is False


def test_future_start_defaults_to_24_hours(client, mock_fablib):
    sid, _ = _create_draft_with_node(client, "future-default")
    start = (datetime.now(timezone.utc) + timedelta(days=1)).replace(microsecond=0)
    a, b = _no_site_resolution()
    with a, b:
        resp = client.post(f"/api/slices/{sid}/submit", json={"lease_start": _iso(start)})
    assert resp.status_code == 200, resp.text
    kw = mock_fablib.get_slice(name="future-default").submitted_kwargs
    assert kw["lease_end_time"] - kw["lease_start_time"] == timedelta(hours=24)


def test_future_start_in_the_past_is_refused(client, mock_fablib):
    sid, _ = _create_draft_with_node(client, "past-start")
    past = datetime.now(timezone.utc) - timedelta(hours=1)
    resp = client.post(f"/api/slices/{sid}/submit", json={"lease_start": _iso(past)})
    assert resp.status_code == 400
    assert "future" in resp.text


def test_future_start_with_end_date_is_refused(client, mock_fablib):
    sid, _ = _create_draft_with_node(client, "start-and-end")
    start = datetime.now(timezone.utc) + timedelta(days=1)
    resp = client.post(f"/api/slices/{sid}/submit",
                       json={"lease_start": _iso(start), "end_date": "2099-01-01T00:00:00Z"})
    assert resp.status_code == 400
    assert "lease_hours" in resp.text


def test_submit_without_start_is_unchanged(client, mock_fablib):
    sid, _ = _create_draft_with_node(client, "plain-submit")
    a, b = _no_site_resolution()
    with a, b:
        resp = client.post(f"/api/slices/{sid}/submit", json={"lease_hours": 6})
    assert resp.status_code == 200
    kw = mock_fablib.get_slice(name="plain-submit").submitted_kwargs
    assert kw["lease_in_hours"] == 6
    assert "lease_start_time" not in kw


def test_check_availability_searches_the_requested_window(client, mock_fablib):
    sid, _ = _create_draft_with_node(client, "find-windows")
    starts = [_iso(datetime.now(timezone.utc) + timedelta(days=d)) for d in (2, 4)]
    mock_fablib.find_resource_slot = MagicMock(return_value={
        "windows": [{"start": s, "end": s} for s in starts], "total": len(starts)})
    resp = client.post(f"/api/slices/{sid}/check-availability",
                       json={"duration_hours": 72, "days": 14, "max_results": 5})
    assert resp.status_code == 200, resp.text
    kwargs = mock_fablib.find_resource_slot.call_args.kwargs
    assert kwargs["duration"] == 72 and kwargs["max_results"] == 5
    assert timedelta(days=13) < kwargs["end"] - kwargs["start"] <= timedelta(days=14)
    body = resp.json()
    assert [s["start"] for s in body["slots"]] == starts
    assert body["feasible_now"] is False and body["duration_hours"] == 72


def test_check_availability_defaults_are_unchanged(client, mock_fablib):
    sid, _ = _create_draft_with_node(client, "find-default")
    mock_fablib.find_resource_slot = MagicMock(return_value={"windows": [], "total": 0})
    resp = client.post(f"/api/slices/{sid}/check-availability")
    assert resp.status_code == 200
    kwargs = mock_fablib.find_resource_slot.call_args.kwargs
    assert kwargs["duration"] == 24 and kwargs["max_results"] == 3
    assert resp.json()["message"] == "No availability found in the next 7 days"


def test_check_availability_reads_fabric_windows_shape(client, mock_fablib):
    """FABRIC returns ``windows``; a result without ``slots`` must still list them."""
    sid, _ = _create_draft_with_node(client, "find-real-shape")
    start = _iso(datetime.now(timezone.utc) + timedelta(days=9))
    mock_fablib.find_resource_slot = MagicMock(return_value={
        "windows": [{"start": start, "end": start}], "total": 1,
        "search_start": "x", "search_end": "y", "duration_hours": 24,
    })
    resp = client.post(f"/api/slices/{sid}/check-availability", json={"days": 14})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert [s["start"] for s in body["slots"]] == [start]
    assert body["next_slot"]["start"] == start
    assert body["message"].startswith("Earliest availability")
