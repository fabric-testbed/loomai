"""Site and link fetches must re-read resources from FABRIC.

FABlib keeps the resources object it built first and returns it unchanged unless
``update=True`` is passed. The fake below behaves the same way, so a fetcher
that forgets to ask keeps serving what FABRIC said at the first call.
"""

from unittest.mock import patch

from fabrictestbed_extensions.fablib.link_capacity import Link, LinkGraph

from app.routes import resources as res


class _Resources:
    """Snapshot of what FABRIC advertised when it was last (re)built."""

    def __init__(self, live: dict):
        self._live = live
        self.refresh()

    def refresh(self):
        self._hosts_data = [dict(h, components=dict(h["components"])) for h in self._live["hosts"]]
        self._links_data = [dict(l) for l in self._live["links"]]
        self._allocated = dict(self._live["allocated"])

    def get_site_names(self):
        return ["RENC"]

    def get_site(self, name):
        return {"name": name, "state": "Active", "hosts": 1}

    def get_link_graph(self):
        return LinkGraph([
            Link(name=l["name"], site_a=l["sites"][0], site_b=l["sites"][1], layer="L2",
                 capacity=8, allocated=self._allocated.get(l["name"], 0.0))
            for l in self._links_data
        ])


class _Fablib:
    """get_resources() as FABlib does it: built once, refreshed only on update=True."""

    def __init__(self, live: dict):
        self._live = live
        self.resources = None
        self.calls: list[dict] = []

    def get_resources(self, update=False, force_refresh=False, **_kwargs):
        self.calls.append({"update": update, "force_refresh": force_refresh})
        if self.resources is None:
            self.resources = _Resources(self._live)
        elif update:
            self.resources.refresh()
        return self.resources


def _live():
    return {
        "hosts": [{"name": "renc-w2", "site": "RENC", "cores_available": 128, "cores_capacity": 128,
                   "components": {"SmartNIC-ConnectX-6": {"capacity": 2, "allocated": 0, "available": 2}}}],
        "links": [{"name": "renc-lbnl", "sites": ["RENC", "LBNL"], "endpoints": []}],
        "allocated": {},
    }


def _host(sites):
    return next(h for s in sites if s["name"] == "RENC" for h in s["hosts_detail"])


def test_sites_fetch_sees_an_allocation_made_after_the_first_fetch():
    live = _live()
    fablib = _Fablib(live)
    with patch("app.routes.resources.get_fablib", return_value=fablib):
        assert _host(res._fetch_sites_locked())["cores_available"] == 128

        live["hosts"][0]["cores_available"] = 126
        live["hosts"][0]["components"]["SmartNIC-ConnectX-6"] = {"capacity": 2, "allocated": 1, "available": 1}

        host = _host(res._fetch_sites_locked())
    assert host["cores_available"] == 126
    assert host["components"]["SmartNIC-ConnectX-6"]["available"] == 1


def test_links_fetch_sees_a_reservation_made_after_the_first_fetch():
    live = _live()
    fablib = _Fablib(live)
    with patch("app.routes.resources.get_fablib", return_value=fablib):
        assert res._fetch_links_locked()[0]["allocated_bandwidth"] == 0

        live["allocated"]["renc-lbnl"] = 5.0

        link = res._fetch_links_locked()[0]
    assert link["allocated_bandwidth"] == 5
    assert link["available_bandwidth"] == 3


def test_fetch_before_submit_also_bypasses_the_caches_in_between():
    fablib = _Fablib(_live())
    with patch("app.routes.resources.get_fablib", return_value=fablib):
        res._fetch_sites_locked()
        assert fablib.calls[-1] == {"update": True, "force_refresh": False}
        res.get_fresh_sites()
    assert fablib.calls[-1] == {"update": True, "force_refresh": True}
