from app.routes.slices import CreateNetworkRequest, UpdateNetworkRequest


def test_create_network_request_accepts_bandwidth_and_route_hops():
    req = CreateNetworkRequest(
        name="ptp",
        type="L2PTP",
        interfaces=["n1-nic1-p1", "n2-nic1-p1"],
        bandwidth=25,
        route_hops=["STAR", "TACC"],
    )
    assert req.bandwidth == 25
    assert req.route_hops == ["STAR", "TACC"]


def test_update_network_request_accepts_bandwidth_and_route_hops():
    req = UpdateNetworkRequest(
        interfaces=["n1-nic1-p1", "n2-nic1-p1"],
        bandwidth=50,
        route_hops=["WASH"],
    )
    assert req.bandwidth == 50
    assert req.route_hops == ["WASH"]

