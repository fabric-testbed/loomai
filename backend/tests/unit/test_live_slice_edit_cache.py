"""Edits to a loaded (submitted) slice survive other readers' get_slice.

FABlib caches slice objects and ``get_slice`` calls ``update()`` on the cached
object, reloading its topology from FABRIC; and FIM keeps every load of a slice
model under the same graph id in one shared store. The object LoomAI edited
shared both, so the sliver poll dropped a NIC added to a provisioned VM and the
network attached to it next had no interfaces. Edits now go to a private copy.
"""
from unittest.mock import patch

import pytest

from app.routes import slices


class FakeSlice:
    def __init__(self, name: str, slice_id: str):
        self.name = name
        self.slice_id = slice_id
        self.components: list[str] = []
        self.updates = 0

    def get_name(self):
        return self.name

    def get_slice_id(self):
        return self.slice_id

    def update(self):
        # What FABRIC holds: none of the local edits.
        self.updates += 1
        self.components = []


class FakeFablib:
    """FABlib's slice cache and get_slice, as at the pinned commit."""

    def __init__(self):
        self.by_id: dict[str, FakeSlice] = {}
        self.by_name: dict[str, FakeSlice] = {}

    def cache_slice(self, s):
        self.by_name[s.get_name()] = s
        self.by_id[s.get_slice_id()] = s

    def remove_slice_from_cache(self, s):
        self.by_id.pop(s.get_slice_id(), None)
        self.by_name.pop(s.get_name(), None)

    def _get_slice_from_cache(self, slice_id=None, slice_name=None):
        return self.by_id.get(slice_id) if slice_id else self.by_name.get(slice_name)

    def get_slice(self, name=None, slice_id=None):
        cached = self._get_slice_from_cache(slice_id=slice_id, slice_name=name)
        if cached is not None:
            cached.update()
            return cached
        fresh = FakeSlice(name or "s", slice_id or "id-1")
        self.cache_slice(fresh)
        return fresh


@pytest.fixture(autouse=True)
def _clean_state(monkeypatch):
    monkeypatch.setattr(slices, "_resolve_slice_name", lambda n: n)
    with slices._draft_lock:
        slices._draft_slices.clear()
        slices._draft_is_new.clear()
        slices._draft_dirty.clear()
    yield
    with slices._draft_lock:
        slices._draft_slices.clear()
        slices._draft_is_new.clear()
        slices._draft_dirty.clear()


@pytest.fixture()
def fablib():
    fake = FakeFablib()
    copies: list[FakeSlice] = []

    def _copy(obj):
        # A fresh object from FABRIC that never enters the cache.
        c = FakeSlice(obj.get_name(), obj.get_slice_id())
        copies.append(c)
        return c

    with patch.object(slices, "get_fablib", return_value=fake), \
         patch.object(slices, "_private_slice_copy", side_effect=_copy):
        fake.copies = copies
        yield fake


def _load(fablib, name="s", slice_id="id-1"):
    """GET /slices/{id}: fetch through FABlib and hold the object for editing."""
    obj = fablib.get_slice(slice_id=slice_id)
    obj.name = name
    fablib.cache_slice(obj)
    slices._store_draft(name, obj, is_new=False)
    return obj


@slices._slice_mutation
def _add_nic(slice_name: str, comp: str):
    obj = slices._get_draft(slice_name)
    obj.components.append(comp)
    return obj


def test_edit_survives_a_poll_get_slice(fablib):
    loaded = _load(fablib)
    _add_nic("s", "nic2")
    edited = slices._get_draft("s")

    polled = fablib.get_slice(slice_id="id-1")  # the sliver poll

    assert edited is not loaded and edited is not polled
    assert edited.components == ["nic2"]
    assert edited.updates == 0


def test_edit_survives_a_poll_already_holding_the_loaded_object(fablib):
    """A poll that fetched the cached object before the edit reloads it after."""
    loaded = _load(fablib)
    in_flight = fablib.get_slice(slice_id="id-1")  # poll grabbed it first
    assert in_flight is loaded

    _add_nic("s", "nic2")
    in_flight.update()  # ...and finishes its reload after the edit

    assert slices._get_draft("s").components == ["nic2"]


def test_private_copy_is_taken_once_per_editing_session(fablib):
    _load(fablib)
    _add_nic("s", "nic2")
    first = slices._get_draft("s")
    _add_nic("s", "nic3")

    assert len(fablib.copies) == 1
    assert slices._get_draft("s") is first
    assert first.components == ["nic2", "nic3"]


def test_edit_is_refused_when_no_private_copy_can_be_built(fablib):
    from fastapi import HTTPException

    loaded = _load(fablib)
    with patch.object(slices, "_private_slice_copy", side_effect=RuntimeError("FABRIC down")):
        with pytest.raises(HTTPException) as err:
            _add_nic("s", "nic2")

    assert err.value.status_code == 503
    assert err.value.detail["code"] == "SLICE_EDIT_UNAVAILABLE"
    assert loaded.components == []          # the handler never ran
    assert "s" not in slices._draft_dirty
    assert slices._get_draft("s") is loaded


def test_unedited_loaded_slice_stays_cached(fablib):
    held = _load(fablib)
    assert fablib.get_slice(slice_id="id-1") is held
    assert fablib.copies == []


def test_new_drafts_are_not_touched(fablib):
    draft = FakeSlice("d", "")
    fablib.by_name["d"] = draft
    slices._store_draft("d", draft, is_new=True)
    _add_nic("d", "nic1")
    assert fablib.by_name["d"] is draft
    assert slices._get_draft("d") is draft
    assert fablib.copies == []


def test_private_copy_has_its_own_fim_graph():
    """Reloading the slice model elsewhere must not replace the copy's graph.

    FIM keeps graphs in one in-memory store keyed by graph id, and every load
    of a slice model uses the model's id unless told otherwise.
    """
    from types import SimpleNamespace

    from fim.user import Capacities, NodeType
    from fim.user.topology import ExperimentTopology

    source = ExperimentTopology()
    source.add_node(name="site1", site="GATECH", ntype=NodeType.VM,
                    capacities=Capacities(core=2, ram=8, disk=10))
    model = source.serialize()

    class StubSlice:
        def __init__(self, fablib_manager=None, sm_slice=None, user_only=True):
            self.topology = None

        def get_nodes(self): pass
        def get_facilities(self): pass
        def get_network_services(self): pass
        def get_interfaces(self, refresh=False): pass
        def update_slivers(self): pass

    manager = SimpleNamespace(get_manager=lambda: SimpleNamespace(
        list_slices=lambda **kw: [SimpleNamespace(model=model)]))
    held = SimpleNamespace(sm_slice=SimpleNamespace(slice_id="id-1"), user_only=True,
                           get_fablib_manager=lambda: manager)

    with patch("fabrictestbed_extensions.fablib.slice.Slice", StubSlice):
        copy = slices._private_slice_copy(held)

    assert copy is not held
    copy.topology.add_node(name="site2", site="STAR", ntype=NodeType.VM,
                           capacities=Capacities(core=2, ram=8, disk=10))

    # What another reader's get_slice does: load the model under its own id.
    ExperimentTopology().load(graph_string=model)

    assert set(copy.topology.nodes) == {"site1", "site2"}
