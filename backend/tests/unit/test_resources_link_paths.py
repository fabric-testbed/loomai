"""Backbone paths between two sites: FABlib's link graph decides, unknown stays unknown."""

from unittest.mock import MagicMock, patch

import pytest
from fabrictestbed_extensions.fablib.link_capacity import Link, LinkGraph

from app.routes.resources import _fetch_link_paths_locked


def _link(name, a, b, capacity, allocated=0.0, port_limit=None):
    return Link(name=name, site_a=a, site_b=b, layer="L2", capacity=capacity,
                allocated=allocated, port_limit=port_limit)


# A -- B direct but nearly full; A -- C -- B wide; C -- D of unknown capacity.
_LINKS = [
    _link("a-b", "A", "B", 100, 95),
    _link("a-c", "A", "C", 100, 20),
    _link("c-b", "C", "B", 100, 40),
    _link("c-d", "C", "D", None),
    _link("d-b", "D", "B", 100),
]


def _paths(source, dest, bandwidth=None, hops=None, links=_LINKS, max_hops=6, limit=5):
    resources = MagicMock()
    resources.get_link_graph.return_value = LinkGraph(links)
    fablib = MagicMock()
    fablib.get_resources.return_value = resources
    with patch("app.routes.resources.get_fablib", return_value=fablib):
        return _fetch_link_paths_locked(source, dest, bandwidth, hops, max_hops, limit)


def test_paths_without_bandwidth_are_widest_first():
    result = _paths("A", "B")
    assert [p["path"] for p in result["paths"]] == [["A", "C", "B"], ["A", "B"]]
    assert [p["bottleneck"] for p in result["paths"]] == [60, 5]
    assert result["widest"]["path"] == ["A", "C", "B"]
    assert result["selected"] is None


def test_bandwidth_drops_paths_that_cannot_carry_it():
    result = _paths("A", "B", bandwidth=10)
    assert [p["path"] for p in result["paths"]] == [["A", "C", "B"]]
    assert result["paths"][0]["route_hops"] == ["C"]


def test_hop_details_come_from_the_link():
    hop = _paths("A", "B", bandwidth=10)["paths"][0]["hops"][0]
    assert hop == {
        "from": "A", "to": "C", "link": "a-c", "capacity": 100, "allocated": 20,
        "port_speed": None, "usable": 80, "unknown_alternative": False,
    }


def test_path_through_unknown_capacity_is_unknown_not_listed_as_fitting():
    result = _paths("A", "B", bandwidth=10)
    unknown = [p["path"] for p in result["unknown"]]
    assert ["A", "C", "D", "B"] in unknown
    via_d = next(p for p in result["unknown"] if p["path"] == ["A", "C", "D", "B"])
    assert via_d["bottleneck"] is None
    assert [h["usable"] for h in via_d["hops"]] == [80, None, 100]
    assert ["A", "C", "D", "B"] not in [p["path"] for p in result["paths"]]


def test_selected_route_is_evaluated_through_the_given_hops():
    result = _paths("A", "B", bandwidth=10, hops=["C"])
    assert result["selected"]["path"] == ["A", "C", "B"]
    assert result["selected"]["bottleneck"] == 60


def test_empty_hops_selects_the_direct_path():
    result = _paths("A", "B", hops=[])
    assert result["selected"]["path"] == ["A", "B"]
    assert result["selected"]["bottleneck"] == 5


def test_selected_hop_without_a_direct_link_is_unknown():
    result = _paths("A", "B", hops=["D"])
    first = result["selected"]["hops"][0]
    assert (first["from"], first["to"], first["link"], first["usable"]) == ("A", "D", None, None)
    assert result["selected"]["bottleneck"] is None


def test_nothing_known_gives_no_fitting_paths_and_no_widest():
    result = _paths("A", "B", links=[_link("a-b", "A", "B", None)])
    assert result["paths"] == []
    assert result["widest"] is None
    assert [p["path"] for p in result["unknown"]] == [["A", "B"]]


@pytest.mark.parametrize("source,dest,hops", [("A", "ZZ", None), ("ZZ", "B", None), ("A", "B", ["ZZ"])])
def test_site_without_backbone_data_is_an_error(source, dest, hops):
    with pytest.raises(LookupError, match="ZZ"):
        _paths(source, dest, hops=hops)
