"""Backbone links: capacity, allocations and usable bandwidth come from FABlib's link graph.

The summary's ``available_bandwidth`` does not subtract existing reservations, so
these tests give it misleading values on purpose: it must never leak into the result.
"""

from unittest.mock import MagicMock, patch

from fabrictestbed_extensions.fablib.link_capacity import Link, LinkGraph

from app.routes.resources import _fetch_links_locked


def _rec(name, a, b, ports=()):
    """A summary record: sites, name and ports, with a stale available_bandwidth."""
    return {
        "name": name,
        "sites": [a, b],
        "bandwidth": 999,
        "available_bandwidth": 999,
        "layer": "L2",
        "endpoints": [{"site": s, "port": p} for s, p in ports],
    }


def _link(name, a, b, capacity, allocated=0.0, port_limit=None):
    return Link(name=name, site_a=a, site_b=b, layer="L2", capacity=capacity,
                allocated=allocated, port_limit=port_limit)


def _fetch(records, links=None, graph_error=None):
    resources = MagicMock()
    resources._links_data = records
    if graph_error is not None:
        resources.get_link_graph.side_effect = graph_error
    elif links is not None:
        resources.get_link_graph.return_value = LinkGraph(links)
    fablib = MagicMock()
    fablib.get_resources.return_value = resources
    with patch("app.routes.resources.get_fablib", return_value=fablib):
        return _fetch_links_locked()


def test_parallel_links_merge_with_allocations_from_fablib():
    links = _fetch(
        [_rec("tenge", "GATECH", "WASH", [("GATECH", "TenGigE0/0/0/20/0.3401")]),
         _rec("hundredge", "WASH", "GATECH")],
        [_link("tenge", "GATECH", "WASH", 10, 2, port_limit=10),
         _link("hundredge", "WASH", "GATECH", 100, 30, port_limit=100)],
    )
    assert len(links) == 1
    merged = links[0]
    assert (merged["site_a"], merged["site_b"]) == ("GATECH", "WASH")
    assert merged["bandwidth"] == 110
    assert merged["allocated_bandwidth"] == 32
    assert merged["available_bandwidth"] == 78
    assert merged["min_available_bandwidth"] == 8
    assert merged["max_reservable_bandwidth"] == 70
    assert merged["unknown_alternative"] is False
    per_link = {l["name"]: l for l in merged["links"]}
    assert per_link["tenge"]["port_speed"] == 10
    assert per_link["tenge"]["endpoints"] == [{"site": "GATECH", "port": "TenGigE0/0/0/20/0.3401"}]


def test_existing_reservations_are_subtracted():
    # The summary says 999 available; 100G of the 960G link is already reserved.
    link = _fetch([_rec("losa-salt", "LOSA", "SALT")],
                  [_link("losa-salt", "LOSA", "SALT", 960, 100)])[0]
    assert link["allocated_bandwidth"] == 100
    assert link["available_bandwidth"] == 860
    assert link["max_reservable_bandwidth"] == 860


def test_max_reservable_is_best_single_link_not_sum():
    links = _fetch(
        [_rec("a", "CERN", "NEWY"), _rec("b", "NEWY", "CERN")],
        [_link("a", "CERN", "NEWY", 400, 390), _link("b", "NEWY", "CERN", 400, 80)],
    )
    assert links[0]["available_bandwidth"] == 330
    assert links[0]["max_reservable_bandwidth"] == 320
    assert sorted(l["reservable_bandwidth"] for l in links[0]["links"]) == [10, 320]


def test_port_slower_than_capacity_is_unknown_not_guessed():
    link = _fetch([_rec("toky", "SEAT", "TOKY")],
                  [_link("toky", "SEAT", "TOKY", 80, port_limit=10)])[0]
    assert link["links"][0]["port_speed"] == 10
    assert link["links"][0]["reservable_bandwidth"] is None
    assert link["max_reservable_bandwidth"] is None


def test_unknown_capacity_is_null_not_zero():
    links = _fetch(
        [_rec("known", "GATECH", "WASH"), _rec("unknown", "WASH", "GATECH")],
        [_link("known", "GATECH", "WASH", 10, 2), _link("unknown", "WASH", "GATECH", None)],
    )
    merged = links[0]
    assert merged["bandwidth"] is None
    assert merged["available_bandwidth"] is None
    assert merged["allocated_bandwidth"] is None
    assert merged["min_available_bandwidth"] is None
    per_link = {l["name"]: l for l in merged["links"]}
    assert per_link["unknown"]["bandwidth"] is None
    assert per_link["unknown"]["allocated_bandwidth"] is None
    assert per_link["unknown"]["available_bandwidth"] is None
    # The known parallel link still gives a usable figure, flagged as possibly more.
    assert merged["max_reservable_bandwidth"] == 8
    assert merged["unknown_alternative"] is True


def test_unknown_alternative_false_when_nothing_is_known():
    links = _fetch([_rec("a", "CAPE", "WASH")], [_link("a", "CAPE", "WASH", None)])
    assert links[0]["max_reservable_bandwidth"] is None
    assert links[0]["unknown_alternative"] is False


def test_link_missing_from_graph_is_unknown():
    links = _fetch([_rec("not-in-topology", "GATECH", "WASH")], [])
    link = links[0]["links"][0]
    assert link["bandwidth"] is None
    assert link["reservable_bandwidth"] is None
    assert link["allocated_bandwidth"] is None


def test_graph_failure_reports_unknown_instead_of_summary_values():
    links = _fetch([_rec("a", "GATECH", "WASH")], graph_error=RuntimeError("orchestrator down"))
    assert links[0]["bandwidth"] is None
    assert links[0]["available_bandwidth"] is None
    assert links[0]["max_reservable_bandwidth"] is None


def test_fablib_without_link_graph_reports_unknown():
    # FABlib older than 2.0.10 has no get_link_graph: no numbers, not summary values.
    resources = MagicMock(spec=["_links_data"])
    resources._links_data = [_rec("a", "GATECH", "WASH")]
    fablib = MagicMock()
    fablib.get_resources.return_value = resources
    with patch("app.routes.resources.get_fablib", return_value=fablib):
        links = _fetch_links_locked()
    assert links[0]["bandwidth"] is None
    assert links[0]["available_bandwidth"] is None
    assert links[0]["max_reservable_bandwidth"] is None
