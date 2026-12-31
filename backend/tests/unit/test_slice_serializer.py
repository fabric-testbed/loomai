"""Tests for app.slice_serializer — uses mock FABlib objects."""

from types import SimpleNamespace

import pytest

from app.slice_serializer import (
    _safe,
    serialize_interface,
    serialize_component,
    serialize_node,
    serialize_network,
    serialize_facility_port,
    slice_to_dict,
    slice_summary,
    check_has_errors,
    _node_capacity,
)
from tests.fixtures.fablib_mocks import (
    MockInterface,
    MockComponent,
    MockNode,
    MockNetworkService,
    MockSlice,
)


class FablibStyleFacilityPort:
    """FacilityPort shape used by current FABlib: VLAN/bw live on interfaces."""

    def __init__(self, name: str = "fp-real", site: str = "RENC", vlan: str = "3101", bandwidth: str = "10"):
        self._name = name
        self._site = site
        self._interfaces = [MockInterface(name=f"{name}-iface-1", node=self, vlan=vlan, bandwidth=bandwidth)]

    def get_name(self) -> str:
        return self._name

    def get_site(self) -> str:
        return self._site

    def get_interfaces(self) -> list:
        return self._interfaces


class FablibStyleFacilitySlice(MockSlice):
    """Slice shape used by current FABlib for facility-port access."""

    def __init__(self, *args, facilities: list | None = None, **kwargs):
        super().__init__(*args, **kwargs)
        self._facilities = facilities or []

    def get_facilities(self, refresh: bool = False) -> list:
        return self._facilities


class CountingInterface(MockInterface):
    """Mock interface that records expensive network lookup attempts."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.get_network_calls = 0

    def get_network(self):
        self.get_network_calls += 1
        return super().get_network()


class TopologyBackedSlice(MockSlice):
    """Mock slice exposing a FIM-like topology index."""

    def __init__(self, *args, topology, **kwargs):
        super().__init__(*args, **kwargs)
        self._topology = topology

    def get_fim_topology(self):
        return self._topology


# ---------------------------------------------------------------------------
# _safe
# ---------------------------------------------------------------------------

class TestSafe:
    def test_successful_call(self):
        assert _safe(lambda: "hello") == "hello"

    def test_exception_returns_default(self):
        assert _safe(lambda: 1/0, "fallback") == "fallback"

    def test_none_returns_default(self):
        assert _safe(lambda: None) == ""

    def test_custom_default(self):
        assert _safe(lambda: None, []) == []


# ---------------------------------------------------------------------------
# serialize_interface
# ---------------------------------------------------------------------------

class TestSerializeInterface:
    def test_basic_interface(self):
        node = MockNode(name="n1")
        iface = MockInterface(name="n1-nic1-p1", node=node, vlan="100")
        result = serialize_interface(iface)
        assert result["name"] == "n1-nic1-p1"
        assert result["node_name"] == "n1"
        assert result["vlan"] == "100"

    def test_interface_with_network(self):
        net = MockNetworkService(name="lan")
        iface = MockInterface(name="iface1", network=net)
        result = serialize_interface(iface)
        assert result["network_name"] == "lan"

    def test_interface_without_network(self):
        iface = MockInterface(name="iface1")
        result = serialize_interface(iface)
        assert result["network_name"] == ""


# ---------------------------------------------------------------------------
# serialize_component
# ---------------------------------------------------------------------------

class TestSerializeComponent:
    def test_basic_component(self):
        comp = MockComponent(name="nic1", model="NIC_Basic", comp_type="SmartNIC")
        result = serialize_component(comp)
        assert result["name"] == "nic1"
        assert result["model"] == "NIC_Basic"
        assert result["type"] == "SmartNIC"
        assert result["interfaces"] == []

    def test_component_with_interfaces(self):
        iface = MockInterface(name="nic1-p1")
        comp = MockComponent(name="nic1", model="NIC_Basic", interfaces=[iface])
        result = serialize_component(comp)
        assert len(result["interfaces"]) == 1
        assert result["interfaces"][0]["name"] == "nic1-p1"


# ---------------------------------------------------------------------------
# serialize_node
# ---------------------------------------------------------------------------

class TestSerializeNode:
    def test_basic_node(self):
        node = MockNode(name="node1", site="RENC", cores=4, ram=16, disk=50)
        result = serialize_node(node)
        assert result["name"] == "node1"
        assert result["site"] == "RENC"
        assert result["cores"] == 4
        assert result["ram"] == 16
        assert result["disk"] == 50

    def test_node_with_components(self):
        comp = MockComponent(name="nic1", model="NIC_Basic")
        node = MockNode(name="node1", components=[comp])
        result = serialize_node(node)
        assert len(result["components"]) == 1
        assert result["components"][0]["model"] == "NIC_Basic"

    def test_node_management_ip(self):
        node = MockNode(name="node1", management_ip="10.0.0.1")
        result = serialize_node(node)
        assert result["management_ip"] == "10.0.0.1"

    def test_node_reservation_state(self):
        node = MockNode(name="node1", reservation_state="Active")
        result = serialize_node(node)
        assert result["reservation_state"] == "Active"

    def test_node_with_user_data(self):
        node = MockNode(name="node1")
        node._user_data = {"boot_config": {"commands": ["apt update"]}}
        result = serialize_node(node)
        assert result["user_data"]["boot_config"]["commands"] == ["apt update"]

    def test_node_with_error_message(self):
        node = MockNode(name="node1")
        node._error_message = "Resource unavailable"
        result = serialize_node(node)
        assert result["error_message"] == "Resource unavailable"


# ---------------------------------------------------------------------------
# _node_capacity
# ---------------------------------------------------------------------------

class TestNodeCapacity:
    def test_reads_from_getter(self):
        node = MockNode(cores=8)
        assert _node_capacity(node, "cores") == 8

    def test_fallback_to_fim(self):
        node = MockNode(cores=0, ram=0, disk=0)  # 0 triggers FIM fallback
        # Override get_fim_node to return an object with numeric capacities
        from unittest.mock import MagicMock
        mock_fim = MagicMock()
        mock_caps = MagicMock()
        mock_caps.core = 4
        mock_caps.ram = 16
        mock_caps.disk = 50
        mock_fim.capacities = mock_caps
        node.get_fim_node = lambda: mock_fim
        assert _node_capacity(node, "cores") == 4
        assert _node_capacity(node, "ram") == 16
        assert _node_capacity(node, "disk") == 50


# ---------------------------------------------------------------------------
# serialize_network
# ---------------------------------------------------------------------------

class TestSerializeNetwork:
    def test_l2_network(self):
        net = MockNetworkService(name="lan", net_type="L2Bridge")
        result = serialize_network(net)
        assert result["name"] == "lan"
        assert result["type"] == "L2Bridge"
        assert result["layer"] == "L2"

    def test_l3_fabnet_network(self):
        net = MockNetworkService(name="fabnet", net_type="FABNetv4")
        result = serialize_network(net)
        assert result["layer"] == "L3"

    def test_network_with_subnet(self):
        net = MockNetworkService(name="lan", subnet="192.168.1.0/24",
                                  gateway="192.168.1.1")
        result = serialize_network(net)
        assert result["subnet"] == "192.168.1.0/24"
        assert result["gateway"] == "192.168.1.1"

    def test_network_serializes_bandwidth_and_route_hops(self):
        net = MockNetworkService(name="ptp", net_type="L2PTP")
        net.set_bandwidth(25)
        net._interfaces = [MockInterface(name="n1-nic1-p1"), MockInterface(name="n2-nic1-p1")]
        net.set_l2_route_hops(["STAR", "TACC"])
        result = serialize_network(net)
        assert result["bandwidth"] == 25
        assert result["route_hops"] == ["STAR", "TACC"]


# ---------------------------------------------------------------------------
# slice_to_dict
# ---------------------------------------------------------------------------

class TestSliceToDict:
    def test_empty_slice(self):
        s = MockSlice(name="test", slice_id="uuid-1")
        result = slice_to_dict(s)
        assert result["name"] == "test"
        assert result["id"] == "uuid-1"
        assert result["state"] == "Draft"
        assert result["nodes"] == []
        assert result["networks"] == []
        assert result["facility_ports"] == []

    def test_slice_with_nodes(self):
        node = MockNode(name="node1", site="RENC")
        s = MockSlice(name="test", nodes=[node])
        result = slice_to_dict(s)
        assert len(result["nodes"]) == 1
        assert result["nodes"][0]["name"] == "node1"

    def test_slice_with_networks(self):
        net = MockNetworkService(name="lan", net_type="L2Bridge")
        s = MockSlice(name="test", networks=[net])
        result = slice_to_dict(s)
        assert len(result["networks"]) == 1
        assert result["networks"][0]["name"] == "lan"

    def test_slice_to_dict_uses_topology_index_for_interface_networks(self):
        iface1 = CountingInterface(name="n1-if1")
        iface2 = CountingInterface(name="n2-if1")
        node1 = MockNode(name="n1", interfaces=[iface1])
        node2 = MockNode(name="n2", interfaces=[iface2])
        topology = SimpleNamespace(
            nodes={"n1": {}, "n2": {}},
            interface_list=[
                SimpleNamespace(name="n1-if1"),
                SimpleNamespace(name="n2-if1"),
            ],
            network_services={
                "lan": SimpleNamespace(
                    name="lan",
                    type="L2Bridge",
                    layer="L2",
                    interfaces={"n1-if1": {}, "n2-if1": {}},
                    interface_list=(),
                    user_data={},
                    subnet="",
                    gateway="",
                )
            },
        )
        s = TopologyBackedSlice(name="test", nodes=[node1, node2], topology=topology)

        result = slice_to_dict(s)

        assert iface1.get_network_calls == 0
        assert iface2.get_network_calls == 0
        assert result["nodes"][0]["interfaces"][0]["network_name"] == "lan"
        assert result["nodes"][1]["interfaces"][0]["network_name"] == "lan"
        assert result["networks"] == [{
            "name": "lan",
            "type": "L2Bridge",
            "layer": "L2",
            "subnet": "",
            "gateway": "",
            "bandwidth": None,
            "route_hops": None,
            "public_ips": [],
            "interfaces": [
                result["nodes"][0]["interfaces"][0],
                result["nodes"][1]["interfaces"][0],
            ],
        }]

    def test_slice_with_current_fablib_facilities(self):
        fp = FablibStyleFacilityPort()
        s = FablibStyleFacilitySlice(name="test", facilities=[fp])
        result = slice_to_dict(s)
        assert len(result["facility_ports"]) == 1
        assert result["facility_ports"][0] == {
            "name": "fp-real",
            "site": "RENC",
            "vlan": "3101",
            "bandwidth": "10",
            "interfaces": result["facility_ports"][0]["interfaces"],
        }
        assert result["facility_ports"][0]["interfaces"][0]["name"] == "fp-real-iface-1"
        assert result["facility_ports"][0]["interfaces"][0]["node_name"] == "fp-real"
        assert result["facility_ports"][0]["interfaces"][0]["vlan"] == "3101"
        assert result["facility_ports"][0]["interfaces"][0]["bandwidth"] == "10"

    def test_slice_error_messages(self):
        s = MockSlice(name="test")
        s._error_messages = [{"notice": "Something failed", "sliver": None}]
        result = slice_to_dict(s)
        assert len(result["error_messages"]) == 1
        assert result["error_messages"][0]["message"] == "Something failed"


# ---------------------------------------------------------------------------
# slice_summary
# ---------------------------------------------------------------------------

class TestSliceSummary:
    def test_summary(self):
        s = MockSlice(name="test", slice_id="uuid-1", state="StableOK")
        result = slice_summary(s)
        assert result["name"] == "test"
        assert result["id"] == "uuid-1"
        assert result["state"] == "StableOK"


# ---------------------------------------------------------------------------
# check_has_errors
# ---------------------------------------------------------------------------

class TestCheckHasErrors:
    def test_no_errors(self):
        s = MockSlice(name="test")
        assert check_has_errors(s) is False

    def test_with_errors(self):
        s = MockSlice(name="test")
        s._error_messages = [{"notice": "Error occurred"}]
        assert check_has_errors(s) is True

    def test_empty_notice_ignored(self):
        s = MockSlice(name="test")
        s._error_messages = [{"notice": ""}]
        assert check_has_errors(s) is False


# ---------------------------------------------------------------------------
# Public IP labels
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    ("net_type", "labels", "expected"),
    [
        ("FABNetv4Ext", SimpleNamespace(ipv4=["203.0.113.10", "203.0.113.11"]),
         ["203.0.113.10", "203.0.113.11"]),
        ("FABNetv6Ext", SimpleNamespace(ipv6=["2001:db8::10"]), ["2001:db8::10"]),
        ("IPv4Ext", SimpleNamespace(ipv4="203.0.113.12"), ["203.0.113.12"]),
        ("L2Bridge", SimpleNamespace(ipv4=["203.0.113.13"]), []),
        ("FABNetv4Ext", None, []),
    ],
)
def test_label_public_ips(net_type, labels, expected):
    from app.slice_serializer import _label_public_ips

    assert _label_public_ips(net_type, labels) == expected


class TestNetworkSettingsFromFim:
    """Bandwidth and route hops are read from a real FIM network service.

    A draft is serialized from the FIM topology, so these must work on the FIM
    object itself, not only through a FABlib network.
    """

    @staticmethod
    def _fim_net():
        from fim.user import ComponentModelType, ServiceType
        from fim.user.topology import ExperimentTopology

        topo = ExperimentTopology()
        ifaces = []
        for name, site in (("n1", "RENC"), ("n2", "UKY")):
            node = topo.add_node(name=name, site=site)
            nic = node.add_component(name="nic1", model_type=ComponentModelType.SmartNIC_ConnectX_6)
            ifaces.append(nic.interface_list[0])
        return topo.add_network_service(name="net1", nstype=ServiceType.L2PTP, interfaces=ifaces)

    def test_unset_bandwidth_and_hops_are_none(self):
        from app.slice_serializer import _network_bandwidth, _network_route_hops

        net = self._fim_net()
        assert _network_bandwidth(net) is None
        assert _network_route_hops(net) is None

    def test_reads_bandwidth_and_ordered_hops(self):
        from fim.slivers.capacities_labels import Capacities
        from fim.slivers.path_info import ERO, Path

        from app.slice_serializer import _network_bandwidth, _network_route_hops

        net = self._fim_net()
        path = Path()
        path.set_symmetric(["LBNL", "STAR"])
        ero = ERO()
        ero.set(payload=path)
        net.set_properties(ero=ero, capacities=Capacities(bw=5))
        assert _network_bandwidth(net) == 5
        assert _network_route_hops(net) == ["LBNL", "STAR"]

    def test_fablib_network_without_bandwidth_is_none_not_one(self):
        # FABlib's get_bandwidth answers 1 when nothing was set.
        net = MockNetworkService(name="ptp", net_type="L2PTP")
        assert net.get_bandwidth() == 1
        assert serialize_network(net)["bandwidth"] is None
