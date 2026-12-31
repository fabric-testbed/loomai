"""Tests for resource endpoints — sites, images, component models, hosts, links, facility ports."""

import time
from unittest.mock import patch, MagicMock

from app.fabric_call_manager import get_call_manager, CacheEntry


class TestListSites:
    def test_returns_list(self, client):
        resp = client.get("/api/sites")
        assert resp.status_code == 200
        data = resp.json()
        assert isinstance(data, list)
        assert len(data) > 0

    def test_site_has_expected_fields(self, client):
        resp = client.get("/api/sites")
        site = resp.json()[0]
        assert "name" in site
        assert "state" in site
        assert "cores_available" in site

    def test_site_has_location_coordinates(self, client):
        """Sites should include lat/lon coordinates."""
        resp = client.get("/api/sites")
        site = resp.json()[0]
        assert "location" in site or "lat" in site

    def test_derives_component_availability_from_capacity_allocated(self, client):
        """ResourcesV2 components may omit or lie about available counts."""
        fake_resources = MagicMock()
        fake_resources.get_site_names.return_value = ["DALL"]
        fake_resources.get_site.return_value = {
            "name": "DALL",
            "state": "Active",
            "hosts_count": 1,
            "components": {
                # Site-level ResourcesV2 can carry a defaulted/lying zero.
                "GPU-Tesla T4": {"capacity": 2, "allocated": 0, "available": 0},
            },
        }
        fake_resources._hosts_data = [{
            "name": "dall-w1.fabric-testbed.net",
            "site": "DALL",
            "cores_available": 32,
            "cores_capacity": 64,
            "ram_available": 128,
            "ram_capacity": 256,
            "disk_available": 500,
            "disk_capacity": 1000,
            "components": {
                # Host-level ResourcesV2 omits available entirely.
                "GPU-RTX6000": {"capacity": 3, "allocated": 2},
            },
        }]
        fake_fablib = MagicMock()
        fake_fablib.get_resources.return_value = fake_resources

        with patch("app.routes.resources.get_fablib", return_value=fake_fablib):
            resp = client.get("/api/sites?max_age=0")

        assert resp.status_code == 200
        site = resp.json()[0]
        assert site["name"] == "DALL"
        assert site["components"]["GPU-RTX6000"] == {
            "capacity": 3,
            "allocated": 2,
            "available": 1,
        }
        assert site["components"]["GPU-Tesla T4"] == {
            "capacity": 2,
            "allocated": 0,
            "available": 2,
        }
        assert site["hosts_detail"][0]["components"]["GPU-RTX6000"] == {
            "capacity": 3,
            "allocated": 2,
            "available": 1,
        }


class TestListImages:
    def test_returns_list(self, client):
        resp = client.get("/api/images")
        assert resp.status_code == 200
        data = resp.json()
        assert isinstance(data, list)
        assert "default_ubuntu_22" in data

    def test_contains_common_images(self, client):
        images = client.get("/api/images").json()
        assert "default_ubuntu_22" in images
        assert "default_rocky_9" in images


class TestListComponentModels:
    def test_returns_list(self, client):
        resp = client.get("/api/component-models")
        assert resp.status_code == 200
        data = resp.json()
        assert isinstance(data, list)
        assert len(data) > 0

    def test_model_has_expected_fields(self, client):
        models = client.get("/api/component-models").json()
        model = models[0]
        assert "model" in model
        assert "type" in model
        assert "description" in model

    def test_includes_known_models(self, client):
        models = client.get("/api/component-models").json()
        model_names = [m["model"] for m in models]
        assert "NIC_Basic" in model_names
        assert "GPU_TeslaT4" in model_names
        assert "GPU_RTX6000" in model_names


class TestSiteHosts:
    def test_returns_host_list_from_cache(self, client):
        """GET /api/sites/{name}/hosts should return hosts from cached site data."""
        # The cache is pre-populated by the client fixture with default_sites(),
        # which includes hosts_detail for each site.
        resp = client.get("/api/sites/RENC/hosts")
        assert resp.status_code == 200
        data = resp.json()
        assert isinstance(data, list)

    def test_unknown_site_returns_empty(self, client):
        """GET /api/sites/UNKNOWN/hosts should return empty list."""
        resp = client.get("/api/sites/NOSUCHSITE/hosts")
        assert resp.status_code == 200
        data = resp.json()
        assert isinstance(data, list)


class TestListLinks:
    def test_returns_link_list(self, client):
        """GET /api/links should return a list of inter-site links."""
        mock_links = [
            {"site_a": "RENC", "site_b": "UCSD", "bandwidth": "100 Gbps"},
            {"site_a": "RENC", "site_b": "LOSA", "bandwidth": "100 Gbps"},
        ]
        with patch("app.routes.resources._fetch_links_locked", return_value=mock_links):
            resp = client.get("/api/links")
        assert resp.status_code == 200
        data = resp.json()
        assert isinstance(data, list)
        assert len(data) == 2
        assert data[0]["site_a"] == "RENC"

    @staticmethod
    def _fablib(records, links):
        from fabrictestbed_extensions.fablib.link_capacity import LinkGraph

        fake_resources = MagicMock()
        fake_resources._links_data = records
        fake_resources.get_link_graph.return_value = LinkGraph(links)
        fake_fablib = MagicMock()
        fake_fablib.get_resources.return_value = fake_resources
        return fake_fablib

    def test_parallel_links_are_merged_with_per_link_details(self, client):
        from fabrictestbed_extensions.fablib.link_capacity import Link

        records = [
            {
                "name": "link-a",
                "sites": ["GATECH", "WASH"],
                "available_bandwidth": 999,  # summary value: must be ignored
                "layer": "L2",
                "endpoints": [
                    {"site": "GATECH", "port": "TenGigE0/0/0/20/0.3401"},
                    {"site": "WASH", "port": "HundredGigE0/0/0/15.3401"},
                ],
            },
            {
                "name": "link-b",
                "sites": ["WASH", "GATECH"],
                "available_bandwidth": 999,
                "layer": "L2",
                "endpoints": [
                    {"site": "WASH", "port": "HundredGigE0/0/0/16.3401"},
                    {"site": "GATECH", "port": "HundredGigE0/0/0/21/0.3401"},
                ],
            },
        ]
        links = [
            Link("link-a", "GATECH", "WASH", "L2", capacity=10, allocated=2, port_limit=10),
            Link("link-b", "WASH", "GATECH", "L2", capacity=100, allocated=30, port_limit=100),
        ]
        with patch("app.routes.resources.get_fablib", return_value=self._fablib(records, links)):
            resp = client.get("/api/links?max_age=0")

        assert resp.status_code == 200
        data = resp.json()
        assert len(data) == 1

        merged = data[0]
        assert merged["site_a"] == "GATECH"
        assert merged["site_b"] == "WASH"
        assert merged["bandwidth"] == 110
        assert merged["available_bandwidth"] == 78
        assert merged["allocated_bandwidth"] == 32
        assert merged["min_available_bandwidth"] == 8
        assert merged["max_reservable_bandwidth"] == 70
        assert merged["unknown_alternative"] is False
        assert merged["layer"] == "L2"
        assert len(merged["links"]) == 2
        assert {l["name"] for l in merged["links"]} == {"link-a", "link-b"}

    def test_unknown_bandwidth_fields_return_null_not_zero(self, client):
        from fabrictestbed_extensions.fablib.link_capacity import Link

        records = [
            {"name": "link-unknown", "sites": ["GATECH", "WASH"], "layer": "L2", "endpoints": []},
            {"name": "link-not-in-topology", "sites": ["WASH", "GATECH"], "layer": "L2",
             "endpoints": []},
        ]
        links = [Link("link-unknown", "GATECH", "WASH", "L2", capacity=None)]
        with patch("app.routes.resources.get_fablib", return_value=self._fablib(records, links)):
            resp = client.get("/api/links?max_age=0")

        assert resp.status_code == 200
        data = resp.json()
        assert len(data) == 1

        merged = data[0]
        assert merged["bandwidth"] is None
        assert merged["available_bandwidth"] is None
        assert merged["allocated_bandwidth"] is None
        assert merged["min_available_bandwidth"] is None
        assert merged["max_reservable_bandwidth"] is None

        details = {l["name"]: l for l in merged["links"]}
        for name in ("link-unknown", "link-not-in-topology"):
            assert details[name]["bandwidth"] is None
            assert details[name]["allocated_bandwidth"] is None
            assert details[name]["reservable_bandwidth"] is None


class TestLinkPaths:
    @staticmethod
    def _fablib():
        from fabrictestbed_extensions.fablib.link_capacity import Link, LinkGraph

        links = [
            Link(name="a-b", site_a="RENC", site_b="UCSD", layer="L2", capacity=100, allocated=95),
            Link(name="a-c", site_a="RENC", site_b="LOSA", layer="L2", capacity=100, allocated=20),
            Link(name="c-b", site_a="LOSA", site_b="UCSD", layer="L2", capacity=100, allocated=40),
        ]
        fake_resources = MagicMock()
        fake_resources.get_link_graph.return_value = LinkGraph(links)
        fake_fablib = MagicMock()
        fake_fablib.get_resources.return_value = fake_resources
        return fake_fablib

    def test_returns_paths_and_the_selected_route(self, client):
        with patch("app.routes.resources.get_fablib", return_value=self._fablib()):
            resp = client.get("/api/links/paths?source=renc&dest=UCSD&bandwidth=10&hops=LOSA")
        assert resp.status_code == 200
        data = resp.json()
        assert (data["source"], data["dest"], data["bandwidth"]) == ("RENC", "UCSD", 10)
        assert [p["path"] for p in data["paths"]] == [["RENC", "LOSA", "UCSD"]]
        assert data["selected"]["bottleneck"] == 60
        assert data["widest"]["path"] == ["RENC", "LOSA", "UCSD"]

    def test_no_hops_parameter_means_no_selected_route(self, client):
        with patch("app.routes.resources.get_fablib", return_value=self._fablib()):
            data = client.get("/api/links/paths?source=RENC&dest=UCSD").json()
        assert data["selected"] is None
        assert len(data["paths"]) == 2

    def test_empty_hops_parameter_selects_the_direct_path(self, client):
        with patch("app.routes.resources.get_fablib", return_value=self._fablib()):
            data = client.get("/api/links/paths?source=RENC&dest=UCSD&hops=").json()
        assert data["selected"]["path"] == ["RENC", "UCSD"]
        assert data["selected"]["bottleneck"] == 5

    def test_unknown_site_is_404(self, client):
        with patch("app.routes.resources.get_fablib", return_value=self._fablib()):
            resp = client.get("/api/links/paths?source=RENC&dest=NOPE")
        assert resp.status_code == 404
        assert "NOPE" in resp.json()["detail"]

    def test_same_site_is_400(self, client):
        resp = client.get("/api/links/paths?source=RENC&dest=renc")
        assert resp.status_code == 400

    def test_hop_that_is_an_endpoint_is_400(self, client):
        resp = client.get("/api/links/paths?source=RENC&dest=UCSD&hops=LOSA,UCSD")
        assert resp.status_code == 400

    def test_fablib_without_a_link_graph_is_501(self, client):
        fake_resources = MagicMock(spec=[])
        fake_fablib = MagicMock()
        fake_fablib.get_resources.return_value = fake_resources
        with patch("app.routes.resources.get_fablib", return_value=fake_fablib):
            resp = client.get("/api/links/paths?source=RENC&dest=UCSD")
        assert resp.status_code == 501


class TestListFacilityPorts:
    def test_returns_facility_port_list(self, client):
        """GET /api/facility-ports should return a list of facility ports."""
        mock_ports = [
            {"site": "RENC", "name": "RENC-FP-1", "interfaces": [
                {"local_name": "p1", "device_name": "xe-0/0/1", "allocated_vlans": [], "region": ""}
            ]},
        ]
        with patch("app.routes.resources._fetch_facility_ports_locked", return_value=mock_ports):
            resp = client.get("/api/facility-ports")
        assert resp.status_code == 200
        data = resp.json()
        assert isinstance(data, list)
        assert len(data) == 1
        assert data[0]["site"] == "RENC"


# ---------------------------------------------------------------------------
# Image and component model details
# ---------------------------------------------------------------------------

class TestImageDetails:
    def test_all_default_images_present(self, client):
        images = client.get("/api/images").json()
        for img in ["default_ubuntu_22", "default_ubuntu_24", "default_centos_9",
                     "default_rocky_8", "default_rocky_9", "default_debian_12"]:
            assert img in images

    def test_image_list_is_strings(self, client):
        images = client.get("/api/images").json()
        for img in images:
            assert isinstance(img, str)


class TestComponentModelDetails:
    def test_gpu_models_present(self, client):
        models = client.get("/api/component-models").json()
        model_names = [m["model"] for m in models]
        for gpu in ["GPU_TeslaT4", "GPU_RTX6000", "GPU_A30", "GPU_A40"]:
            assert gpu in model_names

    def test_nic_models_present(self, client):
        models = client.get("/api/component-models").json()
        model_names = [m["model"] for m in models]
        for nic in ["NIC_Basic", "NIC_ConnectX_5", "NIC_ConnectX_6"]:
            assert nic in model_names

    def test_storage_model_present(self, client):
        models = client.get("/api/component-models").json()
        model_names = [m["model"] for m in models]
        assert "NVME_P4510" in model_names

    def test_model_types_are_valid(self, client):
        models = client.get("/api/component-models").json()
        valid_types = {"SmartNIC", "GPU", "FPGA", "Storage"}
        for m in models:
            assert m["type"] in valid_types


# ---------------------------------------------------------------------------
# Site data details
# ---------------------------------------------------------------------------

class TestSiteDetails:
    def test_site_has_available_resource_fields(self, client):
        """Mock sites include *_available fields; capacity fields come from FABlib."""
        resp = client.get("/api/sites")
        site = resp.json()[0]
        for field in ["cores_available", "ram_available", "disk_available"]:
            assert field in site

    def test_site_has_name_and_state(self, client):
        resp = client.get("/api/sites")
        site = resp.json()[0]
        assert "name" in site
        assert "state" in site

    def test_site_has_components(self, client):
        resp = client.get("/api/sites")
        site = resp.json()[0]
        assert "components" in site

    def test_site_coordinates_are_numbers(self, client):
        resp = client.get("/api/sites")
        for site in resp.json():
            if "lat" in site:
                assert isinstance(site["lat"], (int, float))
                assert isinstance(site["lon"], (int, float))

    def test_site_detail_derives_component_availability(self, client):
        """GET /api/sites/{site} should derive component availability too."""
        fake_resources = MagicMock()
        fake_resources.get_site.return_value = {
            "name": "DALL",
            "state": "Active",
            "components": {
                "GPU-Tesla T4": {"capacity": 2, "allocated": 0, "available": 0},
            },
        }
        fake_resources._hosts_data = [{
            "name": "dall-w1.fabric-testbed.net",
            "site": "DALL",
            "components": {"GPU-RTX6000": {"capacity": 3, "allocated": 2}},
        }]
        fake_fablib = MagicMock()
        fake_fablib.get_resources.return_value = fake_resources

        with patch("app.routes.resources.get_fablib", return_value=fake_fablib):
            resp = client.get("/api/sites/DALL")

        assert resp.status_code == 200
        components = resp.json()["components"]
        assert components["GPU-RTX6000"] == {
            "capacity": 3,
            "allocated": 2,
            "available": 1,
        }
        assert components["GPU-Tesla T4"] == {
            "capacity": 2,
            "allocated": 0,
            "available": 2,
        }


# ---------------------------------------------------------------------------
# Resource helper functions (unit level)
# ---------------------------------------------------------------------------

class TestResourceHelpers:
    def test_safe_attr_returns_value(self):
        from app.routes.resources import _safe_attr
        class Obj:
            def get_value(self):
                return 42
        assert _safe_attr(Obj(), "get_value") == 42

    def test_safe_attr_returns_default_on_error(self):
        from app.routes.resources import _safe_attr
        class Obj:
            def get_value(self):
                raise RuntimeError("fail")
        assert _safe_attr(Obj(), "get_value", 0) == 0

    def test_safe_attr_returns_default_missing(self):
        from app.routes.resources import _safe_attr
        assert _safe_attr(object(), "nonexistent_method", -1) == -1

    def test_safe_count_returns_length(self):
        from app.routes.resources import _safe_count
        class Obj:
            def get_hosts(self):
                return [1, 2, 3]
        assert _safe_count(Obj(), "get_hosts") == 3

    def test_safe_count_returns_zero_on_error(self):
        from app.routes.resources import _safe_count
        class Obj:
            def get_hosts(self):
                raise RuntimeError("fail")
        assert _safe_count(Obj(), "get_hosts") == 0

    def test_site_locations_has_known_sites(self):
        from app.routes.resources import SITE_LOCATIONS
        assert "RENC" in SITE_LOCATIONS or "NCSA" in SITE_LOCATIONS
        for name, loc in SITE_LOCATIONS.items():
            assert "lat" in loc
            assert "lon" in loc

    def test_get_cached_sites(self, client):
        """get_cached_sites should return data from the call manager cache."""
        from app.routes.resources import get_cached_sites
        sites = get_cached_sites()
        assert isinstance(sites, list)
        assert len(sites) > 0

    def test_fetch_host_details_v2_empty(self):
        """_fetch_host_details_v2 with no hosts returns empty list."""
        from app.routes.resources import _fetch_host_details_v2
        mock_resources = MagicMock()
        mock_resources.get_hosts_by_site.return_value = {}
        result = _fetch_host_details_v2(mock_resources, "RENC")
        assert result == []

    def test_fetch_host_details_v2_with_data(self):
        """_fetch_host_details_v2 should extract host info from dict format."""
        from app.routes.resources import _fetch_host_details_v2
        mock_resources = MagicMock()
        mock_resources.get_hosts_by_site.return_value = {
            "host1": {
                "name": "renc-w1.fabric-testbed.net",
                "cores_available": 32,
                "cores_capacity": 64,
                "ram_available": 128,
                "ram_capacity": 256,
                "disk_available": 500,
                "disk_capacity": 1000,
                "components": {
                    "GPU-Tesla T4": {"capacity": 2, "available": 1},
                },
            }
        }
        result = _fetch_host_details_v2(mock_resources, "RENC")
        assert len(result) == 1
        assert result[0]["name"] == "renc-w1.fabric-testbed.net"
        assert result[0]["cores_available"] == 32
        assert "GPU-Tesla T4" in result[0]["components"]
        assert result[0]["components"]["GPU-Tesla T4"]["available"] == 1

    def test_fetch_host_details_v2_derives_missing_available(self):
        """Host component availability should come from capacity - allocated."""
        from app.routes.resources import _fetch_host_details_v2
        mock_resources = MagicMock()
        mock_resources.get_hosts_by_site.return_value = {
            "host1": {
                "name": "dall-w1.fabric-testbed.net",
                "components": {
                    "GPU-RTX6000": {"capacity": 3, "allocated": 2},
                },
            }
        }
        result = _fetch_host_details_v2(mock_resources, "DALL")
        assert result[0]["components"]["GPU-RTX6000"] == {
            "capacity": 3,
            "allocated": 2,
            "available": 1,
        }

    def test_fetch_host_details_v2_exception(self):
        """_fetch_host_details_v2 should handle exceptions gracefully."""
        from app.routes.resources import _fetch_host_details_v2
        mock_resources = MagicMock()
        mock_resources.get_hosts_by_site.side_effect = Exception("network error")
        result = _fetch_host_details_v2(mock_resources, "RENC")
        assert result == []
