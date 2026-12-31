"""Unit tests for live public-IP and SSH-key slice operations."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from tests.fixtures.fablib_mocks import MockInterface, MockNetworkService, MockNode, MockSlice


class LiveNetwork(MockNetworkService):
    def __init__(self, *args, public_ips=None, requested=None, request_error=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.public_ips = list(public_ips or [])
        self.requested = list(requested or [])
        self.request_error = request_error
        self.public_ip_calls: list[dict] = []

    def get_public_ips(self):
        return self.public_ips

    def make_ip_publicly_routable(self, **kwargs):
        self.public_ip_calls.append(kwargs)
        if self.request_error:
            raise self.request_error
        return self.requested


class LiveSlice(MockSlice):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.submit_calls: list[dict] = []

    def submit(self, **kwargs):
        self.submit_calls.append(kwargs)


class LiveNode(MockNode):
    def __init__(self, *args, execute_stdout="", execute_error=None, key_error=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.execute_stdout = execute_stdout
        self.execute_error = execute_error
        self.key_error = key_error
        self.commands: list[str] = []
        self.added_keys: list[str] = []
        self.removed_keys: list[str] = []

    def execute(self, command, timeout=None, quiet=True):
        self.commands.append(command)
        if self.execute_error:
            raise self.execute_error
        return self.execute_stdout, ""

    def add_public_key(self, *, sliver_public_key):
        if self.key_error:
            raise self.key_error
        self.added_keys.append(sliver_public_key)

    def remove_public_key(self, *, sliver_public_key):
        if self.key_error:
            raise self.key_error
        self.removed_keys.append(sliver_public_key)


class DummyCallManager:
    def invalidate(self, _key):
        pass

    def invalidate_prefix(self, _prefix):
        pass


def _run(coro):
    return asyncio.run(coro)


def _iface(name, dev, ip=""):
    iface = MockInterface(name=name)
    iface.get_os_interface = lambda: dev
    if ip:
        iface._fablib_data["addr"] = ip
    return iface


@pytest.fixture()
def live_ops(monkeypatch):
    from app.routes import slice_live_ops, slices

    async def inline_pool(callable_):
        return callable_()

    monkeypatch.setattr(slice_live_ops, "run_in_fablib_pool", inline_pool)
    monkeypatch.setattr(slice_live_ops, "update_slice_state", lambda *args, **kwargs: None)
    monkeypatch.setattr(slice_live_ops, "get_call_manager", lambda: DummyCallManager())
    monkeypatch.setattr(slices, "_resolve_slice_name", lambda name: name)
    monkeypatch.setattr(slices, "_is_draft", lambda _name: False)
    monkeypatch.setattr(slices, "_is_new_draft", lambda _name: False)
    monkeypatch.setattr(slices, "_store_draft", lambda *args, **kwargs: None)
    monkeypatch.setattr(slices, "_draft_dirty", set())
    return slice_live_ops, slices


def _install_slice(monkeypatch, slices, slice_obj):
    monkeypatch.setattr(slices, "_resolve_fabric_slice_obj", lambda _name: slice_obj)


def _http_error(coro):
    with pytest.raises(HTTPException) as caught:
        _run(coro)
    return caught.value


def test_request_public_ips_by_count_keeps_granted_and_picks_candidates(live_ops, monkeypatch):
    """Released FABlib has no ``count=``: the route picks explicit addresses."""
    route, slices = live_ops
    net = LiveNetwork(name="wan", net_type="FABNetv4Ext", requested=None)
    net.public_ips = ["203.0.113.5"]
    net.get_available_ips = lambda count=256: [f"203.0.113.{i}" for i in range(2, 2 + count)]
    slice_obj = LiveSlice(name="bench", state="StableOK", networks=[net])
    _install_slice(monkeypatch, slices, slice_obj)

    result = _run(route.request_public_ips("bench", "wan", route.PublicIpRequest(count=3)))

    # The granted address is kept first; the rest are the next subnet candidates.
    expected = ["203.0.113.5", "203.0.113.2", "203.0.113.3"]
    assert net.public_ip_calls == [{"ipv4": expected}]
    assert slice_obj.submit_calls == [{"wait": False, "progress": False, "post_boot_config": False}]
    # Older FABlib returns None from make_ip_publicly_routable.
    assert result == {
        "status": "submitted",
        "network": "wan",
        "family": "ipv4",
        "requested": expected,
    }


def test_request_public_ips_by_count_never_releases_granted(live_ops, monkeypatch):
    route, slices = live_ops
    net = LiveNetwork(name="wan", net_type="FABNetv4Ext")
    net.public_ips = ["203.0.113.5", "203.0.113.6", "203.0.113.7"]
    net.get_available_ips = lambda count=256: [f"203.0.113.{i}" for i in range(2, 2 + count)]
    slice_obj = LiveSlice(name="bench", state="StableOK", networks=[net])
    _install_slice(monkeypatch, slices, slice_obj)

    exc = _http_error(route.request_public_ips("bench", "wan", route.PublicIpRequest(count=1)))

    assert exc.status_code == 400
    assert exc.detail["code"] == "WOULD_RELEASE_PUBLIC_IPS"
    assert net.public_ip_calls == []
    assert slice_obj.submit_calls == []


def test_request_public_ips_by_count_already_satisfied_does_not_modify(live_ops, monkeypatch):
    route, slices = live_ops
    net = LiveNetwork(name="wan", net_type="FABNetv4Ext")
    net.public_ips = ["203.0.113.5"]
    slice_obj = LiveSlice(name="bench", state="StableOK", networks=[net])
    _install_slice(monkeypatch, slices, slice_obj)

    result = _run(route.request_public_ips("bench", "wan", route.PublicIpRequest(count=1)))

    assert result["status"] == "unchanged"
    assert result["requested"] == ["203.0.113.5"]
    assert net.public_ip_calls == []
    assert slice_obj.submit_calls == []


def test_request_public_ips_by_count_fails_closed_when_granted_unreadable(live_ops, monkeypatch):
    route, slices = live_ops
    net = LiveNetwork(name="wan", net_type="FABNetv4Ext")

    def _boom():
        raise RuntimeError("topology unavailable")

    net.get_public_ips = _boom
    net.get_available_ips = lambda count=256: [f"203.0.113.{i}" for i in range(2, 2 + count)]
    slice_obj = LiveSlice(name="bench", state="StableOK", networks=[net])
    _install_slice(monkeypatch, slices, slice_obj)

    exc = _http_error(route.request_public_ips("bench", "wan", route.PublicIpRequest(count=1)))

    assert exc.status_code != 200
    assert net.public_ip_calls == []
    assert slice_obj.submit_calls == []


def test_request_public_ips_by_count_without_subnet_is_refused(live_ops, monkeypatch):
    route, slices = live_ops
    net = LiveNetwork(name="wan", net_type="FABNetv4Ext")
    net.public_ips = []
    net.get_available_ips = lambda count=256: None
    slice_obj = LiveSlice(name="bench", state="StableOK", networks=[net])
    _install_slice(monkeypatch, slices, slice_obj)

    exc = _http_error(route.request_public_ips("bench", "wan", route.PublicIpRequest(count=1)))

    assert exc.status_code == 409
    assert exc.detail["code"] == "NO_SUBNET_YET"
    assert net.public_ip_calls == []
    assert slice_obj.submit_calls == []


def _uninstantiated_ext(name="wan", gateway="23.134.233.241", subnet="23.134.233.240/28"):
    """An Ext network FABRIC provisioned but FABlib never marked instantiated.

    That is a network added by a modify with no post_boot_config afterwards:
    FABlib returns placeholders for its subnet and gateway and no candidate
    addresses, while the FIM model holds what FABRIC assigned.
    """
    net = LiveNetwork(name=name, net_type="FABNetv4Ext",
                      subnet=f"{name}.subnet", gateway=f"{name}.gateway")
    net.get_available_ips = lambda count=256: None
    net.get_fim = lambda: SimpleNamespace(gateway=SimpleNamespace(gateway=gateway, subnet=subnet))
    return net


def test_request_public_ips_on_network_fablib_has_not_marked_instantiated(live_ops, monkeypatch):
    route, slices = live_ops
    net = _uninstantiated_ext()
    slice_obj = LiveSlice(name="bench", state="StableOK", networks=[net])
    _install_slice(monkeypatch, slices, slice_obj)

    result = _run(route.request_public_ips("bench", "wan", route.PublicIpRequest(count=2)))

    assert net.public_ip_calls == [{"ipv4": ["23.134.233.242", "23.134.233.243"]}]
    assert result["status"] == "submitted"
    assert len(slice_obj.submit_calls) == 1


def test_runtime_subnet_and_gateway_fall_back_to_the_fim_model(live_ops):
    _route, slices = live_ops
    net = _uninstantiated_ext()
    assert slices._network_subnet_for_runtime(net) == "23.134.233.240/28"
    assert slices._network_gateway_for_runtime(net) == "23.134.233.241"

    # A value FABlib knows wins; with nothing in the model the placeholder stays.
    known = LiveNetwork(name="lan", net_type="FABNetv4", subnet="10.145.2.0/24", gateway="10.145.2.1")
    known.get_fim = lambda: SimpleNamespace(gateway=SimpleNamespace(gateway="192.0.2.1", subnet="192.0.2.0/24"))
    assert slices._network_subnet_for_runtime(known) == "10.145.2.0/24"
    assert slices._network_gateway_for_runtime(known) == "10.145.2.1"
    draft = LiveNetwork(name="new", net_type="FABNetv4Ext", subnet="new.subnet", gateway="new.gateway")
    draft.get_fim = lambda: SimpleNamespace(gateway=None)
    assert slices._network_subnet_for_runtime(draft) == "new.subnet"
    assert slices._network_gateway_for_runtime(draft) == "new.gateway"


def test_subnet_candidates_stop_before_the_broadcast_address(live_ops):
    route, _slices = live_ops
    net = _uninstantiated_ext(gateway="203.0.113.1", subnet="203.0.113.0/30")
    assert route._subnet_candidates(net, 5) == ["203.0.113.2"]
    v6 = _uninstantiated_ext(gateway="2001:db8::1", subnet="2001:db8::/64")
    assert route._subnet_candidates(v6, 2) == ["2001:db8::2", "2001:db8::3"]


@pytest.mark.parametrize(
    ("net_type", "addresses", "family"),
    [
        ("FABNetv4Ext", ["203.0.113.10", "203.0.113.11"], "ipv4"),
        ("FABNetv6Ext", ["2001:db8::10", "2001:db8::11"], "ipv6"),
    ],
)
def test_request_public_ips_explicit_addresses_use_family_keyword(
    live_ops, monkeypatch, net_type, addresses, family
):
    route, slices = live_ops
    net = LiveNetwork(name="wan", net_type=net_type, requested=addresses)
    slice_obj = LiveSlice(name="bench", state="StableOK", networks=[net])
    _install_slice(monkeypatch, slices, slice_obj)

    result = _run(route.request_public_ips(
        "bench", "wan", route.PublicIpRequest(addresses=addresses)
    ))

    assert net.public_ip_calls == [{family: addresses}]
    assert result["requested"] == addresses


def test_request_public_ips_rejects_non_ext_network(live_ops, monkeypatch):
    route, slices = live_ops
    net = LiveNetwork(name="lan", net_type="L2Bridge")
    slice_obj = LiveSlice(name="bench", state="StableOK", networks=[net])
    _install_slice(monkeypatch, slices, slice_obj)

    exc = _http_error(route.request_public_ips("bench", "lan", route.PublicIpRequest()))

    assert exc.status_code == 400
    assert exc.detail["code"] == "NOT_EXT_NETWORK"


def test_request_public_ips_rejects_slice_not_ready_without_submit(live_ops, monkeypatch):
    route, slices = live_ops
    net = LiveNetwork(name="wan", net_type="FABNetv4Ext")
    slice_obj = LiveSlice(name="bench", state="Configuring", networks=[net])
    _install_slice(monkeypatch, slices, slice_obj)

    exc = _http_error(route.request_public_ips("bench", "wan", route.PublicIpRequest()))

    assert exc.status_code == 409
    assert exc.detail["code"] == "SLICE_NOT_READY"
    assert slice_obj.submit_calls == []


def test_request_public_ips_rejects_new_draft(live_ops, monkeypatch):
    route, slices = live_ops
    monkeypatch.setattr(slices, "_is_draft", lambda _name: True)
    monkeypatch.setattr(slices, "_is_new_draft", lambda _name: True)

    exc = _http_error(route.request_public_ips("bench", "wan", route.PublicIpRequest()))

    assert exc.status_code == 409
    assert exc.detail["code"] == "SLICE_NOT_SUBMITTED"


def test_request_public_ips_rejects_dirty_draft(live_ops, monkeypatch):
    route, slices = live_ops
    monkeypatch.setattr(slices, "_draft_dirty", {"bench"})

    exc = _http_error(route.request_public_ips("bench", "wan", route.PublicIpRequest()))

    assert exc.status_code == 409
    assert exc.detail["code"] == "SLICE_HAS_UNSAVED_EDITS"


def test_request_public_ips_rejects_wrong_address_family(live_ops, monkeypatch):
    route, slices = live_ops
    net = LiveNetwork(name="wan", net_type="FABNetv4Ext")
    slice_obj = LiveSlice(name="bench", state="StableOK", networks=[net])
    _install_slice(monkeypatch, slices, slice_obj)

    exc = _http_error(route.request_public_ips(
        "bench", "wan", route.PublicIpRequest(addresses=["2001:db8::1"])
    ))

    assert exc.status_code == 400
    assert "not an IPv4" in exc.detail


def test_request_public_ips_maps_fablib_validation_to_400(live_ops, monkeypatch):
    route, slices = live_ops
    net = LiveNetwork(
        name="wan", net_type="FABNetv4Ext", request_error=ValueError("outside subnet")
    )
    slice_obj = LiveSlice(name="bench", state="StableOK", networks=[net])
    _install_slice(monkeypatch, slices, slice_obj)

    exc = _http_error(route.request_public_ips(
        "bench", "wan", route.PublicIpRequest(addresses=["203.0.113.9"])
    ))

    assert exc.status_code == 400
    assert exc.detail == "outside subnet"


def test_request_public_ips_unknown_network_is_404(live_ops, monkeypatch):
    route, slices = live_ops
    slice_obj = LiveSlice(name="bench", state="StableOK")
    _install_slice(monkeypatch, slices, slice_obj)

    exc = _http_error(route.request_public_ips("bench", "missing", route.PublicIpRequest()))

    assert exc.status_code == 404


def test_configure_assigns_ips_keeps_existing_and_skips_extra_interface(live_ops, monkeypatch):
    route, slices = live_ops
    iface1 = _iface("node1-wan-p1", "ens7", "203.0.113.11")
    iface2 = _iface("node2-wan-p1", "ens8")
    iface3 = _iface("node3-wan-p1", "ens9")
    node1 = LiveNode(name="node1", interfaces=[iface1], execute_stdout="__loomai_backend=nmcli\n__loomai_pbr=0\n")
    node2 = LiveNode(name="node2", interfaces=[iface2], execute_stdout="__loomai_backend=nmcli\n__loomai_pbr=0\n")
    node3 = LiveNode(name="node3", interfaces=[iface3], execute_stdout="__loomai_backend=nmcli\n__loomai_pbr=0\n")
    net = LiveNetwork(
        name="wan", net_type="FABNetv4Ext", interfaces=[iface1, iface2, iface3],
        subnet="203.0.113.0/24", gateway="203.0.113.1",
        public_ips=["203.0.113.10", "203.0.113.11"],
    )
    slice_obj = LiveSlice(
        name="bench", state="StableOK", nodes=[node1, node2, node3], networks=[net]
    )
    _install_slice(monkeypatch, slices, slice_obj)

    result = _run(route.configure_public_ips("bench", "wan"))

    assert [(row["node"], row["ip"]) for row in result["assignments"]] == [
        ("node1", "203.0.113.11"),
        ("node2", "203.0.113.10"),
    ]
    assert "ADDR=203.0.113.11; PREFIX=24" in node1.commands[0]
    assert "DEV=ens7;" in node1.commands[0]
    assert "ADDR=203.0.113.10; PREFIX=24" in node2.commands[0]
    assert "WANT_DEFAULT=0; EXTRA=" in node2.commands[0]
    assert all(row["ok"] and row["persistent"] for row in result["assignments"])
    assert result["assignments"][0]["backend"] == "nmcli"
    assert result["skipped"] == [{
        "node": "node3", "interface": "node3-wan-p1", "reason": "no-public-ip-left"
    }]


def test_configure_rejects_when_no_public_ips_are_granted(live_ops, monkeypatch):
    route, slices = live_ops
    net = LiveNetwork(
        name="wan", net_type="FABNetv4Ext", subnet="203.0.113.0/24", public_ips=[]
    )
    slice_obj = LiveSlice(name="bench", state="StableOK", networks=[net])
    _install_slice(monkeypatch, slices, slice_obj)

    exc = _http_error(route.configure_public_ips("bench", "wan"))

    assert exc.status_code == 409
    assert exc.detail["code"] == "NO_PUBLIC_IPS"


def test_configure_adds_cidr_route(live_ops, monkeypatch):
    route, slices = live_ops
    iface = _iface("node1-wan-p1", "ens7")
    node = LiveNode(name="node1", interfaces=[iface], execute_stdout="__loomai_backend=nmcli\n__loomai_pbr=0\n")
    net = LiveNetwork(
        name="wan", net_type="FABNetv4Ext", interfaces=[iface],
        subnet="203.0.113.0/24", gateway="203.0.113.1", public_ips=["203.0.113.10"],
    )
    slice_obj = LiveSlice(name="bench", state="StableOK", nodes=[node], networks=[net])
    _install_slice(monkeypatch, slices, slice_obj)

    result = _run(route.configure_public_ips(
        "bench", "wan", route.PublicIpConfigureRequest(routes=["8.8.8.0/24"])
    ))

    assert len(node.commands) == 1
    assert "EXTRA=8.8.8.0/24\n" in node.commands[0]
    assert "WANT_DEFAULT=0;" in node.commands[0]
    assert result["routes"][0]["ok"] is True


def test_configure_rejects_route_with_host_bits(live_ops, monkeypatch):
    route, slices = live_ops
    net = LiveNetwork(
        name="wan", net_type="FABNetv4Ext", subnet="203.0.113.0/24",
        gateway="203.0.113.1", public_ips=["203.0.113.10"],
    )
    slice_obj = LiveSlice(name="bench", state="StableOK", networks=[net])
    _install_slice(monkeypatch, slices, slice_obj)

    exc = _http_error(route.configure_public_ips(
        "bench", "wan", route.PublicIpConfigureRequest(routes=["8.8.8.8/24"])
    ))

    assert exc.status_code == 400
    assert "host bits set" in exc.detail


@pytest.mark.parametrize("destination", ["default", "0.0.0.0/0"])
def test_configure_default_route_reports_policy_routing(live_ops, monkeypatch, destination):
    route, slices = live_ops
    iface = _iface("node1-wan-p1", "ens7")
    node = LiveNode(
        name="node1", interfaces=[iface],
        execute_stdout="__loomai_backend=netplan\n__loomai_pbr=1\n__loomai_table=1500\n",
    )
    net = LiveNetwork(
        name="wan", net_type="FABNetv4Ext", interfaces=[iface],
        subnet="203.0.113.0/24", gateway="203.0.113.1", public_ips=["203.0.113.10"],
    )
    slice_obj = LiveSlice(name="bench", state="StableOK", nodes=[node], networks=[net])
    _install_slice(monkeypatch, slices, slice_obj)

    result = _run(route.configure_public_ips(
        "bench", "wan", route.PublicIpConfigureRequest(routes=[destination])
    ))

    assert "WANT_DEFAULT=1;" in node.commands[0]
    assert result["assignments"][0]["backend"] == "netplan"
    assert result["assignments"][0]["persistent"] is True
    entry = result["routes"][0]
    assert entry["destination"] == "default"
    assert entry["ok"] is True
    assert entry["policy_table"] == 1500
    assert "policy table 1500" in entry["note"]
    assert "SSH keeps working" in entry["note"]
    assert result["status"] == "ok"


def test_configure_reports_failure_when_nothing_applied(live_ops, monkeypatch):
    route, slices = live_ops
    iface = _iface("node1-wan-p1", "ens7")
    node = LiveNode(name="node1", interfaces=[iface], execute_stdout="__loomai_backend=none\n")
    net = LiveNetwork(
        name="wan", net_type="FABNetv4Ext", interfaces=[iface],
        subnet="203.0.113.0/24", gateway="203.0.113.1", public_ips=["203.0.113.10"],
    )
    slice_obj = LiveSlice(name="bench", state="StableOK", nodes=[node], networks=[net])
    _install_slice(monkeypatch, slices, slice_obj)

    result = _run(route.configure_public_ips(
        "bench", "wan", route.PublicIpConfigureRequest(routes=["default"])
    ))

    assert result["assignments"][0]["ok"] is False
    assert "did not come up" in result["assignments"][0]["error"]
    assert result["routes"][0]["ok"] is False
    assert result["status"] == "partial"


def test_configure_ipv6_uses_ip_dash_6(live_ops, monkeypatch):
    route, slices = live_ops
    iface = _iface("node1-wan6-p1", "ens7")
    node = LiveNode(name="node1", interfaces=[iface], execute_stdout="__loomai_backend=nmcli\n__loomai_pbr=0\n")
    net = LiveNetwork(
        name="wan6", net_type="FABNetv6Ext", interfaces=[iface],
        subnet="2001:db8::/64", gateway="2001:db8::1", public_ips=["2001:db8::10"],
    )
    slice_obj = LiveSlice(name="bench", state="StableOK", nodes=[node], networks=[net])
    _install_slice(monkeypatch, slices, slice_obj)

    _run(route.configure_public_ips(
        "bench", "wan6", route.PublicIpConfigureRequest(routes=["2001:4860::/32"])
    ))

    assert "IPF=-6; NMF=ipv6; OTHER=ipv4" in node.commands[0]
    assert "ADDR=2001:db8::10; PREFIX=64" in node.commands[0]
    assert "EXTRA=2001:4860::/32\n" in node.commands[0]


def test_ssh_pasted_key_is_normalized_and_added_to_all_nodes(live_ops, monkeypatch):
    route, slices = live_ops
    node1 = LiveNode(name="node1")
    node2 = LiveNode(name="node2")
    slice_obj = LiveSlice(name="bench", state="StableOK", nodes=[node1, node2])
    _install_slice(monkeypatch, slices, slice_obj)

    result = _run(route.update_slice_ssh_keys(
        "bench", route.SshKeyRequest(public_key="ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIA== person@example")
    ))

    normalized = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIA=="
    assert node1.added_keys == [normalized]
    assert node2.added_keys == [normalized]
    assert result["status"] == "ok"


def test_ssh_nodes_filter_targets_only_named_node(live_ops, monkeypatch):
    route, slices = live_ops
    node1 = LiveNode(name="node1")
    node2 = LiveNode(name="node2")
    slice_obj = LiveSlice(name="bench", nodes=[node1, node2])
    _install_slice(monkeypatch, slices, slice_obj)

    _run(route.update_slice_ssh_keys(
        "bench", route.SshKeyRequest(nodes=["node2"], public_key="ssh-rsa AAAAB3NzaC1yc2EAAAADAQABAAABAQ==")
    ))

    assert node1.added_keys == []
    assert node2.added_keys == ["ssh-rsa AAAAB3NzaC1yc2EAAAADAQABAAABAQ=="]


def test_ssh_remove_calls_remove_public_key(live_ops, monkeypatch):
    route, slices = live_ops
    node = LiveNode(name="node1")
    slice_obj = LiveSlice(name="bench", nodes=[node])
    _install_slice(monkeypatch, slices, slice_obj)

    result = _run(route.update_slice_ssh_keys(
        "bench", route.SshKeyRequest(public_key="ssh-ed25519 AAAA==", remove=True)
    ))

    assert node.removed_keys == ["ssh-ed25519 AAAA=="]
    assert result["operation"] == "remove"


@pytest.mark.parametrize(
    "request_factory",
    [
        lambda route: route.SshKeyRequest(),
        lambda route: route.SshKeyRequest(
            sliver_key_name="portal", public_key="ssh-ed25519 AAAA=="
        ),
    ],
)
def test_ssh_requires_exactly_one_key_source(live_ops, request_factory):
    route, _slices = live_ops

    exc = _http_error(route.update_slice_ssh_keys("bench", request_factory(route)))

    assert exc.status_code == 400
    assert exc.detail["code"] == "KEY_SOURCE_REQUIRED"


def test_ssh_rejects_garbage_public_key(live_ops):
    route, _slices = live_ops

    exc = _http_error(route.update_slice_ssh_keys(
        "bench", route.SshKeyRequest(public_key="definitely not a key")
    ))

    assert exc.status_code == 400
    assert exc.detail["code"] == "INVALID_PUBLIC_KEY"


def test_ssh_resolves_portal_key_by_name(live_ops, monkeypatch):
    route, slices = live_ops
    node = LiveNode(name="node1")
    slice_obj = LiveSlice(name="bench", nodes=[node])
    _install_slice(monkeypatch, slices, slice_obj)
    monkeypatch.setattr(route, "_sliver_keys", lambda email="": [{
        "comment": "collaborator", "ssh_key_type": "ssh-ed25519", "public_key": "AAAA=="
    }])

    _run(route.update_slice_ssh_keys(
        "bench", route.SshKeyRequest(sliver_key_name="collaborator", email="friend@example.org")
    ))

    assert node.added_keys == ["ssh-ed25519 AAAA=="]


def test_ssh_missing_portal_key_is_404(live_ops, monkeypatch):
    route, _slices = live_ops
    monkeypatch.setattr(route, "_sliver_keys", lambda email="": [])

    exc = _http_error(route.update_slice_ssh_keys(
        "bench", route.SshKeyRequest(sliver_key_name="missing")
    ))

    assert exc.status_code == 404
    assert exc.detail["code"] == "SLIVER_KEY_NOT_FOUND"


def test_ssh_unknown_node_is_404(live_ops, monkeypatch):
    route, slices = live_ops
    slice_obj = LiveSlice(name="bench", nodes=[LiveNode(name="node1")])
    _install_slice(monkeypatch, slices, slice_obj)

    exc = _http_error(route.update_slice_ssh_keys(
        "bench", route.SshKeyRequest(nodes=["missing"], public_key="ssh-ed25519 AAAA==")
    ))

    assert exc.status_code == 404


def test_ssh_one_node_failure_returns_partial(live_ops, monkeypatch):
    route, slices = live_ops
    node1 = LiveNode(name="node1")
    node2 = LiveNode(name="node2", key_error=RuntimeError("POA failed"))
    slice_obj = LiveSlice(name="bench", nodes=[node1, node2])
    _install_slice(monkeypatch, slices, slice_obj)

    result = _run(route.update_slice_ssh_keys(
        "bench", route.SshKeyRequest(public_key="ssh-ed25519 AAAA==")
    ))

    assert result["status"] == "partial"
    assert result["results"] == [
        {"node": "node1", "ok": True, "error": ""},
        {"node": "node2", "ok": False, "error": "POA failed"},
    ]


def test_list_sliver_keys_maps_portal_fields(live_ops, monkeypatch):
    route, _slices = live_ops
    monkeypatch.setattr(route, "_sliver_keys", lambda email="": [{
        "comment": "laptop",
        "ssh_key_type": "ssh-ed25519",
        "fingerprint": "SHA256:abc",
        "description": "daily driver",
        "expires_on": "2027-01-01",
        "public_key": "not returned",
    }])

    result = _run(route.list_sliver_keys(" person@example.org "))

    assert result == {"keys": [{
        "name": "laptop",
        "type": "ssh-ed25519",
        "fingerprint": "SHA256:abc",
        "description": "daily driver",
        "expires_on": "2027-01-01",
    }]}


def test_sliver_keys_filters_bastion_keys(monkeypatch):
    from app.routes import slice_live_ops as route

    keys = [
        {"comment": "sliver", "fabric_key_type": "sliver"},
        {"comment": "bastion", "fabric_key_type": "bastion"},
        {"comment": "legacy-without-type"},
    ]
    manager = SimpleNamespace(get_ssh_keys=lambda email=None: keys)
    fablib = SimpleNamespace(get_manager=lambda: manager)
    monkeypatch.setattr(route, "get_fablib", lambda: fablib)

    assert [item["comment"] for item in route._sliver_keys()] == [
        "sliver", "legacy-without-type"
    ]

