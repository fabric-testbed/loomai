"""Other project members' slices (fabric.show_project_slices): listed, read-only."""

import os
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from app import project_slices
from tests.fixtures.fablib_mocks import MockSlice

OWN_ID = "11111111-1111-4111-8111-111111111111"
SHARED_ID = "22222222-2222-4222-8222-222222222222"


def _dto(name, sid, owner=""):
    return SimpleNamespace(
        name=name, slice_id=sid, state="StableOK", lease_end_time="",
        project_id=os.environ.get("FABRIC_PROJECT_ID", ""), owner_email=owner,
    )


@pytest.fixture()
def project_fabric(mock_fablib):
    """Own slice 'exp' plus a teammate's slice also named 'exp'."""
    own = MockSlice(name="exp", slice_id=OWN_ID, state="StableOK")
    shared = MockSlice(name="exp", slice_id=SHARED_ID, state="StableOK")
    mock_fablib._slices["exp"] = own
    calls = []

    def list_slices(exclude_states=None, as_self=True, slice_id=None, **kwargs):
        calls.append(as_self)
        rows = [_dto("exp", OWN_ID, "me@example.org")]
        if not as_self:
            rows.append(_dto("exp", SHARED_ID, "mate@example.org"))
        if slice_id:
            rows = [r for r in rows if r.slice_id == slice_id]
        return rows

    name_lookups = []
    orig_get = mock_fablib.get_slice

    def get_slice(name=None, slice_id=None, user_only=True):
        # Stands in for FABlib's name cache: a teammate's slice must never be
        # fetched through here, or it would shadow the user's own "exp".
        name_lookups.append((name, slice_id, user_only))
        if slice_id == SHARED_ID:
            raise AssertionError("teammate slice fetched through fablib.get_slice")
        return orig_get(name=name, slice_id=slice_id)

    class FakeSlice:
        """Replaces fablib's Slice: returns the teammate MockSlice for its DTO."""
        def __new__(cls, fablib_manager=None, sm_slice=None, user_only=True):
            assert sm_slice.slice_id == SHARED_ID and user_only is False
            return shared

    mock_fablib._manager.list_slices = list_slices
    mock_fablib.get_slice = get_slice
    shared.update_topology = lambda: None
    shared.update_slivers = lambda: None
    slice_patch = patch("fabrictestbed_extensions.fablib.slice.Slice", FakeSlice)
    slice_patch.start()
    project_slices.forget_all()
    yield SimpleNamespace(fablib=mock_fablib, own=own, shared=shared, calls=calls,
                          name_lookups=name_lookups)
    slice_patch.stop()
    project_slices.forget_all()


def _enable(on=True):
    return patch("app.project_slices.get_show_project_slices", return_value=on)


def _list(client):
    resp = client.get("/api/slices?max_age=0")
    assert resp.status_code == 200
    return resp.json()


def test_disabled_lists_only_own_slices(client, project_fabric):
    with _enable(False):
        rows = _list(client)
    assert [r["id"] for r in rows if r["id"] in (OWN_ID, SHARED_ID)] == [OWN_ID]
    assert all(r.get("owned", True) for r in rows)
    assert False not in project_fabric.calls


def test_enabled_appends_teammate_slices_read_only(client, project_fabric):
    with _enable():
        rows = _list(client)
    by_id = {r["id"]: r for r in rows}
    assert by_id[OWN_ID]["owned"] is True
    shared = by_id[SHARED_ID]
    assert shared["read_only"] is True and shared["owned"] is False
    assert shared["owner_email"] == "mate@example.org"
    # The teammate's same-named slice never reaches the name-keyed registry.
    from app.slice_registry import get_slice_uuid
    assert get_slice_uuid("exp") == OWN_ID


def test_get_teammate_slice_is_read_only(client, project_fabric):
    with _enable():
        _list(client)
        resp = client.get(f"/api/slices/{SHARED_ID}")
    assert resp.status_code == 200
    data = resp.json()
    assert data["id"] == SHARED_ID
    assert data["read_only"] is True
    assert data["owner_email"] == "mate@example.org"
    from app.slice_registry import get_slice_uuid
    assert get_slice_uuid("exp") == OWN_ID


def test_refresh_and_state_work_on_teammate_slice(client, project_fabric):
    with _enable():
        _list(client)
        assert client.post(f"/api/slices/{SHARED_ID}/refresh").json()["read_only"] is True
        state = client.get(f"/api/slices/{SHARED_ID}/state").json()
        assert state["id"] == SHARED_ID and state["state"] == "StableOK"


@pytest.mark.parametrize("method,path,body", [
    ("delete", "", None),
    ("post", "/renew", {"lease_end_time": "2030-01-01 00:00:00 +0000"}),
    ("post", "/submit", {}),
    ("post", "/nodes", {"name": "n1"}),
])
def test_writes_on_teammate_slice_are_refused(client, project_fabric, method, path, body):
    with _enable():
        _list(client)
        kwargs = {"json": body} if body is not None else {}
        resp = getattr(client, method)(f"/api/slices/{SHARED_ID}{path}", **kwargs)
    assert resp.status_code == 403, resp.text
    assert resp.json()["detail"]["code"] == "SLICE_READ_ONLY"


def test_own_slice_writes_unaffected_by_teammate_uuid(client, project_fabric):
    """The user's own slice id never resolves to the read-only guard."""
    with _enable():
        _list(client)
        resp = client.get(f"/api/slices/{OWN_ID}/state")
    assert resp.status_code == 200
    assert resp.json()["id"] == OWN_ID


def test_lookup_falls_back_to_project_scope_only_when_enabled(project_fabric):
    fablib = project_fabric.fablib
    with _enable(False), pytest.raises(Exception):
        project_slices.lookup_fabric_slice(fablib, SHARED_ID, allow_shared=True)
    with _enable():
        assert project_slices.lookup_fabric_slice(
            fablib, SHARED_ID, allow_shared=True) is project_fabric.shared
        # Names never take the project-scope path.
        with pytest.raises(Exception):
            project_slices.lookup_fabric_slice(fablib, "no-such-slice")


def test_ssh_failure_hint_names_owner(project_fabric):
    with _enable():
        project_slices.list_shared_sync(project_fabric.fablib.get_manager(), "", {OWN_ID})
    hint = project_slices.ssh_failure_hint(SHARED_ID, Exception("Authentication failed."))
    assert "mate@example.org" in hint and "authorized_keys" in hint
    assert project_slices.ssh_failure_hint(SHARED_ID, Exception("timed out")) == ""
    assert project_slices.ssh_failure_hint(OWN_ID, Exception("Authentication failed.")) == ""


def test_teammate_fetch_bypasses_fablib_name_cache(client, project_fabric):
    """Regression: FABlib caches by name, so a teammate's same-named slice
    fetched via fablib.get_slice would answer later name lookups for the
    user's own slice (and a delete by name would hit the teammate's)."""
    with _enable():
        _list(client)
        assert client.get(f"/api/slices/{SHARED_ID}").status_code == 200
        assert client.get(f"/api/slices/{SHARED_ID}/slivers").status_code == 200
    assert all(sid != SHARED_ID for _, sid, _ in project_fabric.name_lookups)
    assert project_fabric.fablib.get_slice(name="exp") is project_fabric.own


def test_lookup_by_unique_teammate_name(project_fabric):
    """The UI may send a name; a teammate slice name no own slice uses resolves."""
    fablib = project_fabric.fablib
    project_fabric.shared._name = "bigtest"
    mgr = fablib.get_manager()
    orig = mgr.list_slices

    def renamed(*a, **kw):
        rows = orig(*a, **kw)
        for r in rows:
            if r.slice_id == SHARED_ID:
                r.name = "bigtest"
        return rows

    mgr.list_slices = renamed
    with _enable():
        project_slices.list_shared_sync(mgr, "", {OWN_ID})
        assert project_slices.lookup_fabric_slice(
            fablib, "bigtest", allow_shared=True) is project_fabric.shared
        # The user's own name still resolves to their own slice.
        assert project_slices.lookup_fabric_slice(fablib, "exp") is project_fabric.own
    with _enable(False), pytest.raises(Exception):
        project_slices.lookup_fabric_slice(fablib, "bigtest", allow_shared=True)


def test_automation_never_reaches_teammate_slice(project_fabric):
    """Recipes, boot config, execute and reboot use _get_node without
    allow_shared: a teammate's slice is refused, not resolved."""
    from app.routes.files import _get_node
    fablib = project_fabric.fablib
    with _enable():
        project_slices.list_shared_sync(fablib.get_manager(), "", {OWN_ID})
        with pytest.raises(PermissionError, match="read-only"):
            project_slices.lookup_fabric_slice(fablib, SHARED_ID)
        with patch("app.routes.files.get_fablib", return_value=fablib), \
                pytest.raises(PermissionError):
            _get_node(SHARED_ID, "mate-node")
        # Interactive access (terminal, file transfer, tunnels) opts in.
        assert project_slices.lookup_fabric_slice(
            fablib, SHARED_ID, allow_shared=True) is project_fabric.shared
        # The user's own slice is unaffected.
        assert project_slices.lookup_fabric_slice(fablib, "exp") is project_fabric.own


def test_execute_route_refuses_teammate_slice(client, project_fabric):
    with _enable():
        _list(client)
        resp = client.post(
            f"/api/files/vm/{SHARED_ID}/mate-node/execute", json={"command": "id"})
    assert resp.status_code == 403, resp.text
    assert resp.json()["detail"]["code"] == "SLICE_READ_ONLY"


def _make_recipe(storage_dir):
    import json as _json
    d = storage_dir / "my_artifacts" / "Hello_Recipe"
    d.mkdir(parents=True, exist_ok=True)
    (d / "recipe.json").write_text(_json.dumps({
        "name": "Hello Recipe", "image_patterns": {"*": "hello.sh"}, "steps": [],
    }))
    (d / "hello.sh").write_text("#!/bin/bash\necho hi\n")
    return "Hello_Recipe"


def test_recipe_on_teammate_slice_is_refused_before_streaming(client, project_fabric, storage_dir):
    recipe = _make_recipe(storage_dir)
    with _enable():
        _list(client)
        resp = client.post(f"/api/recipes/{recipe}/execute/{SHARED_ID}/mate-node")
    assert resp.status_code == 403, resp.text
    assert resp.json()["detail"]["code"] == "SLICE_READ_ONLY"


def test_recipe_worker_failure_ends_the_stream(client, project_fabric, storage_dir):
    """A failing worker (here: unknown node) must finish the SSE stream with
    a done/error event instead of keepalives forever."""
    recipe = _make_recipe(storage_dir)
    with patch("app.routes.files.get_fablib", return_value=project_fabric.fablib):
        resp = client.post(f"/api/recipes/{recipe}/execute/{OWN_ID}/no-such-node")
    assert resp.status_code == 200
    events = [line for line in resp.text.splitlines() if line.startswith("data: ")]
    assert events and '"event": "done"' in events[-1] and '"status": "error"' in events[-1]


@pytest.mark.parametrize("path,body", [
    ("/api/files/boot-config/{sid}/mate-node/execute", None),
    ("/api/files/boot-config/{sid}/execute-all-stream", None),
    ("/api/files/vm/{sid}/mate-node/reboot", {"timeout": 30}),
])
def test_automation_routes_refuse_teammate_slice(client, project_fabric, path, body):
    with _enable():
        _list(client)
        kwargs = {"json": body} if body is not None else {}
        resp = client.post(path.format(sid=SHARED_ID), **kwargs)
    assert resp.status_code == 403, resp.text
    assert resp.json()["detail"]["code"] == "SLICE_READ_ONLY"
