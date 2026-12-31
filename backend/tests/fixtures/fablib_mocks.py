"""Mock FABlib objects for testing without live FABRIC infrastructure."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, Optional
from unittest.mock import MagicMock


class MockInterface:
    """Mock FABlib Interface."""

    def __init__(self, name: str = "iface1", node: Any = None,
                 network: Any = None, vlan: str = "", bandwidth: str = ""):
        self._name = name
        self._node = node
        self._network = network
        self._vlan = vlan
        self._bandwidth = bandwidth
        self._fablib_data: dict = {}
        self._mode: str = ""
        self._ip_addr: str = ""

    def get_name(self) -> str:
        return self._name

    def get_node(self):
        return self._node

    def get_network(self):
        return self._network

    def get_vlan(self) -> str:
        return self._vlan

    def get_bandwidth(self) -> str:
        return self._bandwidth

    def get_fablib_data(self) -> dict:
        return self._fablib_data

    def get_fim(self):
        mock_fim = MagicMock()
        mock_fim.label_allocations = None
        return mock_fim

    def set_mode(self, mode: str):
        self._mode = mode
        self._fablib_data["mode"] = mode

    def set_ip_addr(self, addr: str):
        self._ip_addr = addr

    def set_vlan(self, vlan: str):
        self._vlan = vlan


class MockComponent:
    """Mock FABlib Component."""

    def __init__(self, name: str = "nic1", model: str = "NIC_Basic",
                 comp_type: str = "SmartNIC", interfaces: list | None = None):
        self._name = name
        self._model = model
        self._type = comp_type
        self._interfaces = interfaces or []

    def get_name(self) -> str:
        return self._name

    def get_model(self) -> str:
        return self._model

    def get_type(self) -> str:
        return self._type

    def get_interfaces(self) -> list:
        return self._interfaces

    def delete(self):
        pass


class MockNode:
    """Mock FABlib Node."""

    def __init__(self, name: str = "node1", site: str = "RENC",
                 cores: int = 2, ram: int = 8, disk: int = 10,
                 image: str = "default_ubuntu_22", host: str = "",
                 management_ip: str = "", reservation_state: str = "Active",
                 components: list | None = None, interfaces: list | None = None):
        self._name = name
        self._site = site
        self._cores = cores
        self._ram = ram
        self._disk = disk
        self._image = image
        self._host = host
        self._management_ip = management_ip
        self._reservation_state = reservation_state
        self._components = components or []
        self._interfaces = interfaces or []
        self._slice = None
        self._user_data: dict = {}
        self._error_message: str = ""
        for iface in self._interfaces:
            iface._node = self

    def get_name(self) -> str:
        return self._name

    def get_site(self) -> str:
        return self._site

    def get_host(self) -> str:
        return self._host

    def get_cores(self) -> int:
        return self._cores

    def get_ram(self) -> int:
        return self._ram

    def get_disk(self) -> int:
        return self._disk

    def get_image(self) -> str:
        return self._image

    def get_image_type(self) -> str:
        return "qcow2"

    def get_management_ip(self) -> str:
        return self._management_ip

    def get_reservation_state(self) -> str:
        return self._reservation_state

    def get_username(self) -> str:
        return "ubuntu"

    def get_components(self) -> list:
        return self._components

    def get_interfaces(self) -> list:
        return self._interfaces

    def get_user_data(self) -> dict:
        return self._user_data

    def get_error_message(self) -> str:
        return self._error_message

    def get_fim_node(self):
        mock_fim = MagicMock()
        mock_caps = MagicMock()
        mock_caps.core = self._cores
        mock_caps.ram = self._ram
        mock_caps.disk = self._disk
        mock_fim.capacities = mock_caps
        return mock_fim

    def add_component(self, model: str, name: str):
        comp = MockComponent(name=name, model=model)
        self._components.append(comp)
        # Create an interface on the component
        iface = MockInterface(
            name=f"{self._name}-{name}-p1",
            node=self,
        )
        comp._interfaces.append(iface)
        self._interfaces.append(iface)
        return comp

    def get_component(self, name: str):
        for c in self._components:
            if c.get_name() == name:
                return c
        raise Exception(f"Component not found: {name}")

    def set_site(self, site: str):
        self._site = site

    def set_host(self, host: str):
        self._host = host or ""

    def set_capacities(self, cores: int = None, ram: int = None, disk: int = None):
        if cores is not None:
            self._cores = cores
        if ram is not None:
            self._ram = ram
        if disk is not None:
            self._disk = disk

    def set_image(self, image: str, image_type: str = None):
        self._image = image

    def set_username(self, username: str):
        pass

    def set_instance_type(self, instance_type: str):
        pass

    def add_fabnet(self, net_type: str = "IPv4"):
        comp = self.add_component(model="NIC_Basic", name=f"fabnet-{net_type.lower()}")
        iface = comp.get_interfaces()[0]
        iface.set_mode("auto")
        if self._slice is not None:
            net_name = f"fabnetv4-{self._name}" if net_type in ("IPv4", "FABNetv4") else f"fabnetv6-{self._name}"
            self._slice.add_l3network(name=net_name, interfaces=[iface], type=net_type)

    def set_user_data(self, data: dict):
        self._user_data = data

    def delete(self):
        pass


class MockNetworkService:
    """Mock FABlib NetworkService."""

    def __init__(self, name: str = "net1", net_type: str = "L2Bridge",
                 interfaces: list | None = None, subnet: str = "",
                 gateway: str = ""):
        self._name = name
        self._type = net_type
        self._interfaces = interfaces or []
        self._subnet = subnet
        self._gateway = gateway
        self._bandwidth: int | None = None
        self._route_hops: list[str] | None = None
        for iface in self._interfaces:
            iface._network = self

    def get_name(self) -> str:
        return self._name

    def get_type(self) -> str:
        return self._type

    def get_interfaces(self) -> list:
        return self._interfaces

    def add_interface(self, interface):
        if interface not in self._interfaces:
            self._interfaces.append(interface)
        interface._network = self

    def remove_interface(self, interface):
        self._interfaces = [i for i in self._interfaces if i is not interface]
        if getattr(interface, "_network", None) is self:
            interface._network = None

    def get_subnet(self) -> str:
        return self._subnet

    def get_gateway(self) -> str:
        return self._gateway

    def set_subnet(self, subnet: str):
        self._subnet = subnet

    def set_gateway(self, gateway: str):
        self._gateway = gateway

    def set_bandwidth(self, bandwidth: int):
        # Faithful to fablib: the bandwidth lands on the service and only on the
        # interfaces attached at call time; later interfaces do not inherit it.
        self._bandwidth = int(bandwidth)
        for iface in self._interfaces:
            iface._bandwidth = str(int(bandwidth))

    def get_bandwidth(self) -> int:
        # Faithful to fablib: 1 when no bandwidth was set.
        return self._bandwidth if self._bandwidth else 1

    def set_l2_route_hops(self, hops: list[str]):
        # Faithful to fablib: an empty list is ignored, it does not clear a route.
        if not hops:
            return
        if self._type not in ("L2STS", "L2PTP"):
            raise ValueError("set_l2_route_hops requires L2STS/L2PTP network")
        if len(self._interfaces) != 2:
            raise ValueError(f"set_l2_route_hops requires exactly 2 interfaces (got {len(self._interfaces)})")
        if any(str(h).upper() == "INVALID" for h in (hops or [])):
            raise ValueError("invalid requested ERO path")
        self._route_hops = [str(h).upper() for h in (hops or []) if str(h).strip()]
        self._type = "L2PTP"

    def get_fim(self):
        """The FIM view of this network: ``capacities``, ``ero`` and property access.

        As in fablib, bandwidth and route hops are only readable from here.
        """
        network = self

        class _Fim:
            @property
            def capacities(self):
                from fim.slivers.capacities_labels import Capacities
                return Capacities(bw=network._bandwidth) if network._bandwidth else None

            @property
            def ero(self):
                if not network._route_hops:
                    return None
                from fim.slivers.path_info import ERO, Path
                path = Path()
                path.set_symmetric(list(network._route_hops))
                ero = ERO()
                ero.set(payload=path)
                return ero

            def get_property(self, name: str):
                return self.ero if name == "ero" else None

            def unset_property(self, name: str):
                # Faithful to FIM: unsetting a property that is not set raises.
                if name != "ero" or network._route_hops is None:
                    raise RuntimeError(f"Unable to unset property {name}")
                network._route_hops = None

        return _Fim()

    def delete(self):
        pass


class MockFacilityPort:
    """Mock FABlib FacilityPort."""

    def __init__(self, name: str, site: str, vlan: str = "", bandwidth: int = 10, parent: Any = None):
        self._name = name
        self._site = site
        self._vlan = vlan
        self._bandwidth = bandwidth
        self._parent = parent
        self._interfaces = [
            MockInterface(name=f"{name}-p1", node=None, vlan=vlan, bandwidth=str(bandwidth))
        ]

    def get_name(self) -> str:
        return self._name

    def get_site(self) -> str:
        return self._site

    def get_vlan(self) -> str:
        return self._vlan

    def get_bandwidth(self) -> str:
        return str(self._bandwidth)

    def get_interfaces(self) -> list:
        return self._interfaces

    def delete(self):
        if self._parent is not None:
            self._parent._facility_ports = [fp for fp in self._parent._facility_ports if fp is not self]


class MockPortMirror:
    """Mock FABlib PortMirror service."""

    def __init__(self, name: str, mirror_interface_name: str, receive_interface_name: str, direction: str, parent: Any = None):
        self._name = name
        self._mirror_interface_name = mirror_interface_name
        self._receive_interface_name = receive_interface_name
        self._direction = direction
        self._parent = parent

    def get_name(self) -> str:
        return self._name

    def get_type(self) -> str:
        return "PortMirror"

    def get_mirror_interface_name(self) -> str:
        return self._mirror_interface_name

    def get_receive_interface_name(self) -> str:
        return self._receive_interface_name

    def get_mirror_direction(self) -> str:
        return self._direction

    def delete(self):
        if self._parent is not None:
            self._parent._port_mirrors = [pm for pm in self._parent._port_mirrors if pm is not self]


class MockSlice:
    """Mock FABlib Slice."""

    def __init__(self, name: str = "test-slice", slice_id: str = "test-uuid-1234",
                 state: str = "Draft", nodes: list | None = None,
                 networks: list | None = None, lease_end=None):
        self._name = name
        self._slice_id = slice_id
        self._state = state
        self._lease_end = lease_end
        self._nodes = nodes or []
        self._networks = networks or []
        self._facility_ports: list = []
        self._port_mirrors: list = []
        self._error_messages: list = []
        self.submitted_kwargs: dict = {}
        self.renew_kwargs: dict = {}
        for node in self._nodes:
            node._slice = self
        for net in self._networks:
            for iface in net.get_interfaces():
                iface._network = net

    def get_name(self) -> str:
        return self._name

    def get_slice_id(self) -> str:
        return self._slice_id

    def get_state(self) -> str:
        return self._state

    def get_nodes(self) -> list:
        return self._nodes

    def get_network_services(self) -> list:
        return self._networks

    def get_facility_ports(self) -> list:
        return self._facility_ports

    def get_port_mirror_services(self) -> list:
        return self._port_mirrors

    def get_error_messages(self) -> list:
        return self._error_messages

    def get_lease_start(self):
        return None

    def get_lease_end(self):
        return self._lease_end

    def add_node(self, name: str, site: str = "RENC", cores: int = 2,
                 ram: int = 8, disk: int = 10, image: str = "default_ubuntu_22",
                 host: str = None, image_type: str = None) -> MockNode:
        node = MockNode(name=name, site=site, cores=cores, ram=ram,
                        disk=disk, image=image)
        node._slice = self
        self._nodes.append(node)
        return node

    def add_l2network(self, name: str, interfaces: list | None = None,
                      type: str = "L2Bridge") -> MockNetworkService:
        net = MockNetworkService(name=name, net_type=type, interfaces=interfaces or [])
        self._networks.append(net)
        return net

    def add_l3network(self, name: str, interfaces: list | None = None,
                      type: str = "IPv4") -> MockNetworkService:
        net = MockNetworkService(name=name, net_type=type, interfaces=interfaces or [])
        self._networks.append(net)
        return net

    def add_facility_port(self, name: str, site: str, vlan: str = "",
                          bandwidth: int = 10):
        fp = MockFacilityPort(name=name, site=site, vlan=vlan, bandwidth=bandwidth, parent=self)
        self._facility_ports.append(fp)
        return fp

    def add_port_mirror_service(self, name: str, mirror_interface_name: str,
                                receive_interface, mirror_direction: str = "both"):
        receive_name = receive_interface.get_name() if hasattr(receive_interface, "get_name") else str(receive_interface)
        pm = MockPortMirror(name, mirror_interface_name, receive_name, mirror_direction, parent=self)
        self._port_mirrors.append(pm)
        return pm

    def get_node(self, name: str) -> MockNode:
        for n in self._nodes:
            if n.get_name() == name:
                return n
        raise Exception(f"Node not found: {name}")

    def get_network(self, name: str) -> MockNetworkService:
        for n in self._networks:
            if n.get_name() == name:
                return n
        raise Exception(f"Network not found: {name}")

    def get_project_id(self) -> str:
        return ""

    def submit(self, **kwargs):
        self.submitted_kwargs = kwargs
        self._state = "Configuring"
        if kwargs.get("lease_in_hours"):
            self._lease_end = datetime.now(timezone.utc) + timedelta(hours=int(kwargs["lease_in_hours"]))
        elif kwargs.get("lease_end_time"):
            self._lease_end = kwargs["lease_end_time"]

    def renew(self, end_date=None, days=None, **kwargs):
        self.renew_kwargs = {"end_date": end_date, "days": days, **kwargs}
        if end_date:
            self._lease_end = end_date
        elif days:
            self._lease_end = datetime.now(timezone.utc) + timedelta(days=int(days))

    def update(self):
        pass

    def save(self, filename: str = ""):
        if filename:
            with open(filename, "w") as f:
                f.write("<graphml></graphml>")

    def load(self, filename: str = ""):
        pass

    def delete(self):
        self._state = "Dead"


class MockResources:
    """Mock FABlib Resources/Topology."""

    def __init__(self, sites: list[dict] | None = None):
        self._sites = sites or []

    def get_sites(self) -> list:
        return [s["name"] for s in self._sites]

    def get_hosts_by_site(self, site_name: str) -> dict:
        return {}


class MockCoreManager:
    """Mock FABRIC core manager used by fast slice listing."""

    def __init__(self, fablib_manager: "MockFablibManager"):
        self._fablib_manager = fablib_manager

    def list_slices(self, exclude_states: list[str] | None = None, **kwargs) -> list:
        excluded = set(exclude_states or [])
        dtos = []
        for slice_obj in self._fablib_manager.get_slices():
            slice_id = slice_obj.get_slice_id()
            state = slice_obj.get_state()
            if not slice_id or state in excluded:
                continue
            dtos.append(SimpleNamespace(
                name=slice_obj.get_name(),
                slice_id=slice_id,
                state=state,
                lease_end_time=str(slice_obj.get_lease_end() or ""),
                project_id=slice_obj.get_project_id() or self._fablib_manager.get_project_id(),
            ))
        return dtos


class MockFablibManager:
    """Mock FablibManager — replaces get_fablib() return value."""

    FABNETV4_SUBNET = "10.128.0.0/10"
    FABNETV6_SUBNET = "2602:fcfb::/40"

    def __init__(self, slices: list[MockSlice] | None = None,
                 sites: list[dict] | None = None):
        self._slices = {s.get_name(): s for s in (slices or [])}
        self._sites = sites or []
        self._resources = MockResources(self._sites)
        self.get_resources_calls: list[dict] = []
        self._project_id = "test-project-id"
        self._manager = MockCoreManager(self)

    def new_slice(self, name: str) -> MockSlice:
        # Return empty slice_id — the route will assign a draft UUID via the registry
        s = MockSlice(name=name, slice_id="")
        self._slices[name] = s
        return s

    def get_slice(self, name: str = None, slice_id: str = None) -> MockSlice:
        if slice_id:
            for s in self._slices.values():
                if s.get_slice_id() == slice_id:
                    return s
        if name and name in self._slices:
            return self._slices[name]
        raise Exception(f"Slice not found: {name or slice_id}")

    def get_slices(self) -> list[MockSlice]:
        return list(self._slices.values())

    def get_resources(self, update: bool = False, force_refresh: bool = False, **_kwargs):
        self.get_resources_calls.append({"update": bool(update), "force_refresh": bool(force_refresh)})
        return self._resources

    def get_manager(self):
        return self._manager

    def show_config(self) -> dict:
        return {"project_id": self._project_id}

    def set_project_id(self, project_id: str) -> None:
        self._project_id = project_id

    def get_project_id(self) -> str:
        return self._project_id
