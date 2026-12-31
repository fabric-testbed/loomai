"""Resource and site information API routes."""

from __future__ import annotations
import ast
import logging
import threading
from typing import Any

from fastapi import APIRouter, HTTPException, Query

from app.fablib_manager import get_fablib
from app.fablib_executor import run_in_fablib_pool
from app.fabric_call_manager import get_call_manager

logger = logging.getLogger(__name__)

router = APIRouter(tags=["resources"])

# Lock to serialize FABlib resource/topology calls (internal dicts mutate during iteration)
_fablib_lock = threading.Lock()

# Default TTL for resource caches (5 minutes)
_RESOURCE_TTL = 300

# FABRIC site GPS coordinates (from FABRIC API)
SITE_LOCATIONS: dict[str, dict[str, float]] = {
    "AMST": {"lat": 52.3545, "lon": 4.9558},
    "ATLA": {"lat": 33.7586, "lon": -84.3877},
    "BRIST": {"lat": 51.4571, "lon": -2.6073},
    "CERN": {"lat": 46.2339, "lon": 6.0470},
    "CIEN": {"lat": 45.4215, "lon": -75.6972},
    "CLEM": {"lat": 34.5865, "lon": -82.8213},
    "DALL": {"lat": 32.7991, "lon": -96.8207},
    "EDC": {"lat": 40.0958, "lon": -88.2415},
    "EDUKY": {"lat": 38.0325, "lon": -84.5028},
    "FIU": {"lat": 25.7543, "lon": -80.3703},
    "GATECH": {"lat": 33.7754, "lon": -84.3875},
    "GPN": {"lat": 39.0343, "lon": -94.5826},
    "HAWI": {"lat": 21.2990, "lon": -157.8164},
    "INDI": {"lat": 39.7737, "lon": -86.1675},
    "KANS": {"lat": 39.1005, "lon": -94.5823},
    "LOSA": {"lat": 34.0491, "lon": -118.2595},
    "MASS": {"lat": 42.2025, "lon": -72.6079},
    "MAX": {"lat": 38.9886, "lon": -76.9435},
    "MICH": {"lat": 42.2931, "lon": -83.7101},
    "NCSA": {"lat": 40.0958, "lon": -88.2415},
    "NEWY": {"lat": 40.7384, "lon": -73.9992},
    "PRIN": {"lat": 40.3461, "lon": -74.6161},
    "PSC": {"lat": 40.4344, "lon": -79.7502},
    "RUTG": {"lat": 40.5225, "lon": -74.4406},
    "SALT": {"lat": 40.7571, "lon": -111.9535},
    "SEAT": {"lat": 47.6144, "lon": -122.3389},
    "SRI": {"lat": 37.4566, "lon": -122.1747},
    "STAR": {"lat": 42.2360, "lon": -88.1575},
    "TACC": {"lat": 30.3899, "lon": -97.7262},
    "TOKY": {"lat": 35.7115, "lon": 139.7641},
    "UCSD": {"lat": 32.8887, "lon": -117.2393},
    "UTAH": {"lat": 40.7504, "lon": -111.8938},
    "WASH": {"lat": 38.9209, "lon": -77.2112},
}

# Available component models
COMPONENT_MODELS = [
    {"model": "NIC_Basic", "type": "SmartNIC", "description": "Basic 100Gbps NIC"},
    {"model": "NIC_ConnectX_5", "type": "SmartNIC", "description": "Mellanox ConnectX-5 25Gbps"},
    {"model": "NIC_ConnectX_6", "type": "SmartNIC", "description": "Mellanox ConnectX-6 100Gbps"},
    {"model": "NIC_ConnectX_7", "type": "SmartNIC", "description": "Mellanox ConnectX-7 100Gbps"},
    {"model": "GPU_TeslaT4", "type": "GPU", "description": "NVIDIA Tesla T4"},
    {"model": "GPU_RTX6000", "type": "GPU", "description": "NVIDIA RTX 6000"},
    {"model": "GPU_A30", "type": "GPU", "description": "NVIDIA A30"},
    {"model": "GPU_A40", "type": "GPU", "description": "NVIDIA A40"},
    {"model": "FPGA_Xilinx_U280", "type": "FPGA", "description": "Xilinx Alveo U280"},
    {"model": "NVME_P4510", "type": "Storage", "description": "Intel P4510 NVMe"},
    {"model": "NIC_ConnectX_7_100", "type": "SmartNIC", "description": "Mellanox ConnectX-7 100Gbps (dual port)"},
    {"model": "NIC_ConnectX_7_400", "type": "SmartNIC", "description": "Mellanox ConnectX-7 400Gbps"},
    {"model": "NIC_BlueField_2_ConnectX_6", "type": "SmartNIC", "description": "NVIDIA BlueField-2 DPU with ConnectX-6"},
    {"model": "FPGA_Xilinx_SN1022", "type": "FPGA", "description": "Xilinx SN1022 FPGA"},
]

# Available OS images
DEFAULT_IMAGES = [
    "default_ubuntu_22",
    "default_ubuntu_24",
    "default_ubuntu_20",
    "default_centos_8",
    "default_centos_9",
    "default_rocky_8",
    "default_rocky_9",
    "default_debian_11",
    "default_debian_12",
]


def _derive_component_availability(comp_info: dict) -> tuple[int, int, int]:
    """Return capacity, allocated, and available for a ResourcesV2 component."""
    try:
        capacity = int(comp_info.get("capacity", 0) or 0)
    except (TypeError, ValueError):
        capacity = 0

    raw_allocated = comp_info.get("allocated")
    if raw_allocated is not None:
        try:
            allocated = int(raw_allocated or 0)
        except (TypeError, ValueError):
            allocated = 0
        available = max(0, capacity - allocated)
        return capacity, allocated, available

    try:
        available = int(comp_info.get("available", 0) or 0)
    except (TypeError, ValueError):
        available = 0
    allocated = max(0, capacity - available)
    return capacity, allocated, available


def _host_dict_to_detail(host: dict) -> dict[str, Any]:
    """Convert a ResourcesV2 host dict to our API host detail format."""
    host_components: dict[str, dict[str, int]] = {}
    comp_data = host.get("components", {})
    if isinstance(comp_data, dict):
        for model_name, comp_info in comp_data.items():
            if isinstance(comp_info, dict):
                capacity, allocated, available = _derive_component_availability(comp_info)
                if capacity > 0:
                    host_components[model_name] = {
                        "capacity": capacity,
                        "allocated": allocated,
                        "available": available,
                    }
    return {
        "name": host.get("name", ""),
        "cores_available": host.get("cores_available", 0) or 0,
        "cores_capacity": host.get("cores_capacity", 0) or 0,
        "ram_available": host.get("ram_available", 0) or 0,
        "ram_capacity": host.get("ram_capacity", 0) or 0,
        "disk_available": host.get("disk_available", 0) or 0,
        "disk_capacity": host.get("disk_capacity", 0) or 0,
        "components": host_components,
    }


def _safe_attr(obj: Any, method_name: str, default: Any = None) -> Any:
    """Call a zero-argument method and return default on missing/error."""
    method = getattr(obj, method_name, None)
    if not callable(method):
        return default
    try:
        value = method()
        return default if value is None else value
    except Exception:
        return default


def _safe_count(obj: Any, method_name: str) -> int:
    """Return len(method()) or zero if the method is missing/fails."""
    value = _safe_attr(obj, method_name, [])
    try:
        return len(value)
    except Exception:
        return 0


def _fetch_host_details_v2(resources: Any, site_name: str) -> list[dict[str, Any]]:
    """Fetch host details from ResourcesV2-style get_hosts_by_site data."""
    try:
        hosts_map = resources.get_hosts_by_site(site_name)
        if not hosts_map:
            return []
        host_dicts = hosts_map.values() if isinstance(hosts_map, dict) else hosts_map
        return [_host_dict_to_detail(h) for h in host_dicts if isinstance(h, dict)]
    except Exception:
        return []


def _site_dict_to_api(site: dict, hosts_data: list[dict]) -> dict[str, Any]:
    """Convert a ResourcesV2 site dict + its hosts to our API site format."""
    site_name = site.get("name", "")
    fallback = SITE_LOCATIONS.get(site_name, {"lat": 0, "lon": 0})

    # Extract components
    components: dict[str, dict[str, int]] = {}
    comp_data = site.get("components", {})
    if isinstance(comp_data, dict):
        for model_name, comp_info in comp_data.items():
            if isinstance(comp_info, dict):
                capacity, allocated, available = _derive_component_availability(comp_info)
                if capacity > 0:
                    components[model_name] = {
                        "capacity": capacity,
                        "allocated": allocated,
                        "available": available,
                    }

    # Host details for this site
    hosts_detail = [_host_dict_to_detail(h) for h in hosts_data if h.get("site") == site_name]

    # Recompute site-level totals from host data — the orchestrator's site-level
    # aggregates can be inaccurate (e.g., reporting 0 cores when hosts have cores).
    if hosts_detail:
        agg_cores_a = sum(h["cores_available"] for h in hosts_detail)
        agg_cores_c = sum(h["cores_capacity"] for h in hosts_detail)
        agg_ram_a = sum(h["ram_available"] for h in hosts_detail)
        agg_ram_c = sum(h["ram_capacity"] for h in hosts_detail)
        agg_disk_a = sum(h["disk_available"] for h in hosts_detail)
        agg_disk_c = sum(h["disk_capacity"] for h in hosts_detail)

        # Aggregate components from hosts
        agg_components: dict[str, dict[str, int]] = {}
        for h in hosts_detail:
            for model_name, comp_info in h.get("components", {}).items():
                if model_name not in agg_components:
                    agg_components[model_name] = {"capacity": 0, "allocated": 0, "available": 0}
                agg_components[model_name]["capacity"] += comp_info.get("capacity", 0)
                agg_components[model_name]["allocated"] += comp_info.get("allocated", 0)
                agg_components[model_name]["available"] += comp_info.get("available", 0)

        # Also include components from site data that may not appear in host data
        for model_name, comp_info in components.items():
            if model_name not in agg_components:
                agg_components[model_name] = comp_info
    else:
        agg_cores_a = site.get("cores_available", 0) or 0
        agg_cores_c = site.get("cores_capacity", 0) or 0
        agg_ram_a = site.get("ram_available", 0) or 0
        agg_ram_c = site.get("ram_capacity", 0) or 0
        agg_disk_a = site.get("disk_available", 0) or 0
        agg_disk_c = site.get("disk_capacity", 0) or 0
        agg_components = components

    loc = site.get("location", [0, 0])
    lat = loc[0] if isinstance(loc, (list, tuple)) and len(loc) >= 2 else fallback["lat"]
    lon = loc[1] if isinstance(loc, (list, tuple)) and len(loc) >= 2 else fallback["lon"]

    return {
        "name": site_name,
        "lat": lat,
        "lon": lon,
        "state": site.get("state", "Active"),
        "hosts": site.get("hosts_count", site.get("hosts", 0)) or 0,
        "cores_available": agg_cores_a,
        "cores_capacity": agg_cores_c,
        "ram_available": agg_ram_a,
        "ram_capacity": agg_ram_c,
        "disk_available": agg_disk_a,
        "disk_capacity": agg_disk_c,
        "components": agg_components,
        "hosts_detail": hosts_detail,
    }


def _refreshed_resources(fablib: Any, *, force: bool = False) -> Any:
    """FABlib's resources, re-read from FABRIC.

    FABlib keeps the resources object it built first and hands it back unchanged
    unless asked to update, so without this every site, host and link figure
    stays as it was when the backend first asked. Callers are the call manager's
    fetchers, which already limit how often this runs. ``force`` also bypasses
    the caches between FABlib and the orchestrator.
    """
    return fablib.get_resources(update=True, force_refresh=force)


def _fetch_sites_sync(force: bool = False) -> list[dict[str, Any]]:
    """Fetch sites from FABlib using ResourcesV2 data APIs (plain dicts).

    Uses list_sites() and _hosts_data instead of iterating FIM topology
    objects, avoiding thread-safety issues with the NetworkX graph.
    """
    fablib = get_fablib()
    resources = _refreshed_resources(fablib, force=force)

    # ResourcesV2: _sites_data is a list of dicts, _hosts_data likewise
    hosts_data = getattr(resources, '_hosts_data', []) or []

    sites = []
    for site_name in list(resources.get_site_names()):
        site = resources.get_site(site_name)
        if site is None:
            continue
        if isinstance(site, dict):
            sites.append(_site_dict_to_api(site, hosts_data))
        else:
            # Fallback for non-dict (shouldn't happen with ResourcesV2)
            sites.append({"name": site_name, "state": "Unknown"})
    return sites


def _fetch_sites_locked(force: bool = False) -> list[dict[str, Any]]:
    """Fetch sites with lock held (used as call manager fetcher)."""
    with _fablib_lock:
        return _fetch_sites_sync(force)


def get_cached_sites() -> list[dict[str, Any]]:
    """Return cached sites data, fetching fresh if cache is empty.

    This is used by the site resolver so it doesn't duplicate FABlib calls.
    Safe to call from a synchronous context (e.g. inside asyncio.to_thread).

    Reads the call manager cache without awaiting (safe under GIL); an entry
    that was invalidated (user/token change, forced refresh) is not used.
    Falls back to a locked fetch when there is no usable cached data.
    """
    mgr = get_call_manager()
    cached = mgr.peek("sites")
    if cached is not None:
        return cached
    # No usable cache — must block and fetch
    result = _fetch_sites_locked()
    mgr.store("sites", result)
    return result


def get_fresh_sites() -> list[dict[str, Any]]:
    """Force-refresh site data, bypassing cache.

    Used before slice submission to ensure site assignments are based on
    current resource availability including host-level data.
    Safe to call from a synchronous context (e.g. inside asyncio.to_thread).
    """
    mgr = get_call_manager()
    mgr.invalidate("sites")
    result = _fetch_sites_locked(force=True)
    # store() clears the invalidated flag; writing the entry fields directly
    # would leave it marked invalidated and never served.
    mgr.store("sites", result)
    return result


@router.get("/sites")
async def list_sites(max_age: float = Query(_RESOURCE_TTL, ge=0)) -> list[dict[str, Any]]:
    """List all FABRIC sites with location and availability.

    Uses stale-while-revalidate via the unified call manager.
    """
    mgr = get_call_manager()
    return await mgr.get(
        "sites",
        fetcher=_fetch_sites_locked,
        max_age=max_age,
        stale_while_revalidate=(max_age > 0),
    )


def _fablib_links_by_name(resources: Any) -> dict[str, Any]:
    """Per-link capacity from FABlib's backbone link graph, keyed by link name.

    FABlib reads each link from the advertised FIM topology: ``capacity`` is the
    link's total, ``allocated`` what existing reservations hold, ``port_limit``
    the slowest endpoint port, and ``usable`` what one new reservation can get
    (None when unknown). Returns {} when this FABlib has no link graph (older
    than 2.0.10) or the topology cannot be loaded, so every link is reported as
    unknown rather than guessed from the summary.
    """
    try:
        graph = resources.get_link_graph()
    except Exception as exc:
        logger.warning("Could not load the backbone link graph: %s", exc)
        return {}
    return {link.name: link for link in graph.links}


def _fetch_links_locked() -> list[dict[str, Any]]:
    """Fetch backbone links, merged per site pair, with live capacity.

    Sites, names and endpoint ports come from the resources summary
    (``ResourcesV2._links_data``). Capacity, allocations, port speed and what a
    new reservation can use come from FABlib's link graph (see
    :func:`_fablib_links_by_name`); the summary's ``available_bandwidth`` is not
    used because it does not subtract existing reservations.
    """
    def _coerce_number(value: float | None) -> float | int | None:
        if value is None:
            return None
        if float(value).is_integer():
            return int(value)
        return value

    def _sum_if_all_known(values: list[float | None]) -> float | None:
        if not values or any(v is None for v in values):
            return None
        return float(sum(values))

    with _fablib_lock:
        fablib = get_fablib()
        resources = _refreshed_resources(fablib)
        raw = getattr(resources, '_links_data', None)
        if raw is None:
            raw = resources.list_links(output='list', quiet=True, pretty_names=False) or []
        fablib_links = _fablib_links_by_name(resources)

        by_pair: dict[tuple[str, str], dict[str, Any]] = {}

        for raw_link in raw:
            if not isinstance(raw_link, dict):
                continue

            sites = raw_link.get("sites", [])
            if len(sites) < 2:
                continue

            try:
                site_a = str(sites[0]).upper()
                site_b = str(sites[1]).upper()
            except Exception:
                continue

            if not site_a or not site_b or site_a == site_b:
                continue

            pair = tuple(sorted((site_a, site_b)))

            endpoints: list[dict[str, Any]] = []
            for endpoint in raw_link.get("endpoints", []) or []:
                if not isinstance(endpoint, dict):
                    continue
                endpoint_site = endpoint.get("site")
                endpoint_port = endpoint.get("port")
                endpoints.append({
                    "site": str(endpoint_site).upper() if endpoint_site else None,
                    "port": str(endpoint_port) if endpoint_port is not None else None,
                })

            fl = fablib_links.get(raw_link.get("name"))
            capacity = fl.capacity if fl is not None else None
            allocated = fl.allocated if capacity is not None else None
            available = max(0.0, capacity - allocated) if capacity is not None else None

            link_entry = {
                "name": raw_link.get("name"),
                "port_speed": _coerce_number(fl.port_limit if fl is not None else None),
                "reservable_bandwidth": _coerce_number(fl.usable if fl is not None else None),
                "bandwidth": _coerce_number(capacity),
                "available_bandwidth": _coerce_number(available),
                "allocated_bandwidth": _coerce_number(allocated),
                "layer": raw_link.get("layer", ""),
                "endpoints": endpoints,
            }

            pair_entry = by_pair.setdefault(pair, {
                "site_a": pair[0],
                "site_b": pair[1],
                "layer": raw_link.get("layer", ""),
                "links": [],
            })
            pair_entry["links"].append(link_entry)
            if not pair_entry.get("layer") and raw_link.get("layer"):
                pair_entry["layer"] = raw_link.get("layer")

        result: list[dict[str, Any]] = []
        for pair in sorted(by_pair.keys()):
            item = by_pair[pair]
            links = item["links"]
            available = [l["available_bandwidth"] for l in links]
            item["bandwidth"] = _coerce_number(_sum_if_all_known([l["bandwidth"] for l in links]))
            item["available_bandwidth"] = _coerce_number(_sum_if_all_known(available))
            item["allocated_bandwidth"] = _coerce_number(
                _sum_if_all_known([l["allocated_bandwidth"] for l in links]))
            item["min_available_bandwidth"] = (
                _coerce_number(min(available)) if None not in available and available else None)
            # A reservation uses one physical link, so the pair's usable figure is the
            # best single link -- never the sum of parallel links.
            reservable = [l["reservable_bandwidth"] for l in links
                          if l["reservable_bandwidth"] is not None]
            item["max_reservable_bandwidth"] = max(reservable) if reservable else None
            # A parallel link of unknown capacity might carry more than the best known one.
            item["unknown_alternative"] = bool(reservable) and len(reservable) < len(links)
            result.append(item)

        return result


@router.get("/links")
async def list_links(max_age: float = Query(_RESOURCE_TTL, ge=0)) -> list[dict[str, Any]]:
    """List unique FABRIC backbone links between sites."""
    mgr = get_call_manager()
    return await mgr.get(
        "links",
        fetcher=_fetch_links_locked,
        max_age=max_age,
        stale_while_revalidate=(max_age > 0),
    )




def _clean_path(path: dict[str, Any] | None) -> dict[str, Any] | None:
    """A FABlib path evaluation with whole numbers as ints; unknown stays null."""
    if path is None:
        return None

    def num(value: Any) -> float | int | None:
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            return None
        if value != value or value in (float("inf"), float("-inf")):
            return None
        return int(value) if float(value).is_integer() else value

    return {
        "path": list(path.get("path") or []),
        "route_hops": list(path.get("route_hops") or []),
        "bottleneck": num(path.get("bottleneck")),
        "hops": [
            {
                "from": hop.get("from"),
                "to": hop.get("to"),
                "link": hop.get("link"),
                "capacity": num(hop.get("capacity")),
                "allocated": num(hop.get("allocated")),
                "port_speed": num(hop.get("port_speed")),
                "usable": num(hop.get("usable")),
                "unknown_alternative": bool(hop.get("unknown_alternative")),
            }
            for hop in path.get("hops") or []
        ],
    }


def _fetch_link_paths_locked(
    source: str,
    dest: str,
    bandwidth: float | None,
    hops: list[str] | None,
    max_hops: int,
    limit: int,
) -> dict[str, Any]:
    """Backbone paths between two sites, from FABlib's link graph.

    ``paths`` meet ``bandwidth`` on known capacity (all fully known paths when
    no bandwidth is given), ``unknown`` might once unknown capacity is counted,
    ``widest`` is the known path with the largest bottleneck. ``selected`` is the
    path through ``hops`` (the direct path when ``hops`` is empty), or null when
    ``hops`` was not given. A hop between sites with no direct link has a null
    ``link``. Raises LookupError for a site with no backbone link data.
    """
    with _fablib_lock:
        graph = get_fablib().get_resources().get_link_graph()
        known = set(graph.sites())
        for site in [source, dest, *(hops or [])]:
            if site not in known:
                raise LookupError(f"No backbone link data for site {site}")
        found = graph.find_paths(source, dest, bandwidth=bandwidth, max_hops=max_hops, limit=limit)
        selected = graph.evaluate([source, *hops, dest]) if hops is not None else None
    return {
        "source": source,
        "dest": dest,
        "bandwidth": bandwidth,
        "paths": [_clean_path(p) for p in found.get("paths") or []],
        "unknown": [_clean_path(p) for p in found.get("unknown") or []],
        "widest": _clean_path(found.get("widest")),
        "selected": _clean_path(selected),
    }


@router.get("/links/paths")
async def list_link_paths(
    source: str = Query(..., min_length=1, max_length=32),
    dest: str = Query(..., min_length=1, max_length=32),
    bandwidth: float | None = Query(None, gt=0),
    hops: str | None = Query(None, max_length=256),
    max_hops: int = Query(6, ge=1, le=8),
    limit: int = Query(5, ge=1, le=10),
) -> dict[str, Any]:
    """Backbone paths between two sites, with per-hop capacity and the bottleneck.

    ``hops`` is a comma-separated ordered list of intermediate sites (empty for
    the direct path); when given, ``selected`` evaluates that route.
    """
    source, dest = source.strip().upper(), dest.strip().upper()
    if source == dest:
        raise HTTPException(status_code=400, detail="source and dest must be different sites")
    hop_list = None if hops is None else [h.strip().upper() for h in hops.split(",") if h.strip()]
    if hop_list is not None and (source in hop_list or dest in hop_list or len(set(hop_list)) != len(hop_list)):
        raise HTTPException(status_code=400, detail="hops must be distinct sites other than source and dest")
    try:
        return await run_in_fablib_pool(
            lambda: _fetch_link_paths_locked(source, dest, bandwidth, hop_list, max_hops, limit))
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except AttributeError as exc:
        # FABlib older than 2.0.10 has no link graph.
        raise HTTPException(status_code=501, detail="This FABlib has no backbone link graph") from exc


@router.get("/sites/{site_name}/hosts")
async def list_site_hosts(site_name: str) -> list[dict[str, Any]]:
    """Get per-host resource availability for a site."""
    # Try cached data first (from call manager); invalidated data is skipped.
    cached_sites = get_call_manager().peek("sites")
    if cached_sites:
        for site in cached_sites:
            if site.get("name") == site_name:
                return site.get("hosts_detail", [])

    def _do():
        with _fablib_lock:
            fablib = get_fablib()
            resources = fablib.get_resources()
            hosts_map = resources.get_hosts_by_site(site_name)
            if not hosts_map:
                return []
            host_dicts = hosts_map.values() if isinstance(hosts_map, dict) else hosts_map
            return [_host_dict_to_detail(h) for h in host_dicts if isinstance(h, dict)]
    try:
        return await run_in_fablib_pool(_do)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/sites/{site_name}")
async def get_site_detail(site_name: str) -> dict[str, Any]:
    """Get detailed site info including per-component resource allocation."""
    def _do():
        with _fablib_lock:
            fablib = get_fablib()
            resources = fablib.get_resources()
            site = resources.get_site(site_name)
            if site is None:
                raise HTTPException(status_code=404, detail=f"Site '{site_name}' not found")
            location = SITE_LOCATIONS.get(site_name, {"lat": 0, "lon": 0})

            components: dict[str, dict[str, int]] = {}
            comp_data = site.get("components", {})
            if isinstance(comp_data, dict):
                for model_name, comp_info in comp_data.items():
                    if isinstance(comp_info, dict):
                        capacity, allocated, available = _derive_component_availability(comp_info)
                        if capacity > 0:
                            components[model_name] = {
                                "capacity": capacity,
                                "allocated": allocated,
                                "available": available,
                            }

            # Fetch host data and recompute site totals from hosts
            # (orchestrator site-level aggregates can be inaccurate)
            hosts_data = getattr(resources, '_hosts_data', []) or []
            hosts_detail = [_host_dict_to_detail(h) for h in hosts_data if h.get("site") == site_name]

            if hosts_detail:
                agg_cores_a = sum(h["cores_available"] for h in hosts_detail)
                agg_cores_c = sum(h["cores_capacity"] for h in hosts_detail)
                agg_ram_a = sum(h["ram_available"] for h in hosts_detail)
                agg_ram_c = sum(h["ram_capacity"] for h in hosts_detail)
                agg_disk_a = sum(h["disk_available"] for h in hosts_detail)
                agg_disk_c = sum(h["disk_capacity"] for h in hosts_detail)

                agg_components: dict[str, dict[str, int]] = {}
                for h in hosts_detail:
                    for mn, ci in h.get("components", {}).items():
                        if mn not in agg_components:
                            agg_components[mn] = {"capacity": 0, "allocated": 0, "available": 0}
                        agg_components[mn]["capacity"] += ci.get("capacity", 0)
                        agg_components[mn]["allocated"] += ci.get("allocated", 0)
                        agg_components[mn]["available"] += ci.get("available", 0)
                for mn, ci in components.items():
                    if mn not in agg_components:
                        agg_components[mn] = ci
            else:
                agg_cores_a = site.get("cores_available", 0) or 0
                agg_cores_c = site.get("cores_capacity", 0) or 0
                agg_ram_a = site.get("ram_available", 0) or 0
                agg_ram_c = site.get("ram_capacity", 0) or 0
                agg_disk_a = site.get("disk_available", 0) or 0
                agg_disk_c = site.get("disk_capacity", 0) or 0
                agg_components = components

            loc = site.get("location", [0, 0])
            lat = loc[0] if isinstance(loc, (list, tuple)) and len(loc) >= 2 else location["lat"]
            lon = loc[1] if isinstance(loc, (list, tuple)) and len(loc) >= 2 else location["lon"]

            return {
                "name": site_name,
                "lat": lat,
                "lon": lon,
                "state": site.get("state", "Active"),
                "hosts": site.get("hosts_count", site.get("hosts", 0)) or 0,
                "cores_available": agg_cores_a,
                "cores_capacity": agg_cores_c,
                "cores_allocated": agg_cores_c - agg_cores_a,
                "ram_available": agg_ram_a,
                "ram_capacity": agg_ram_c,
                "ram_allocated": agg_ram_c - agg_ram_a,
                "disk_available": agg_disk_a,
                "disk_capacity": agg_disk_c,
                "disk_allocated": agg_disk_c - agg_disk_a,
                "components": agg_components,
            }
    try:
        return await run_in_fablib_pool(_do)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/resources")
async def get_resources() -> dict[str, Any]:
    """Get resource availability across all sites."""
    def _do():
        with _fablib_lock:
            fablib = get_fablib()
            resources = fablib.get_resources()
            hosts_data = getattr(resources, '_hosts_data', []) or []
            result = {}
            for site_name in list(resources.get_site_names()):
                try:
                    site = resources.get_site(site_name)
                    if site is None:
                        continue
                    # Recompute from hosts for accuracy
                    site_hosts = [_host_dict_to_detail(h) for h in hosts_data if h.get("site") == site_name]
                    if site_hosts:
                        result[site_name] = {
                            "cores_available": sum(h["cores_available"] for h in site_hosts),
                            "cores_capacity": sum(h["cores_capacity"] for h in site_hosts),
                            "ram_available": sum(h["ram_available"] for h in site_hosts),
                            "ram_capacity": sum(h["ram_capacity"] for h in site_hosts),
                            "disk_available": sum(h["disk_available"] for h in site_hosts),
                            "disk_capacity": sum(h["disk_capacity"] for h in site_hosts),
                        }
                    else:
                        result[site_name] = {
                            "cores_available": site.get("cores_available", 0) or 0,
                            "cores_capacity": site.get("cores_capacity", 0) or 0,
                            "ram_available": site.get("ram_available", 0) or 0,
                            "ram_capacity": site.get("ram_capacity", 0) or 0,
                            "disk_available": site.get("disk_available", 0) or 0,
                            "disk_capacity": site.get("disk_capacity", 0) or 0,
                        }
                except Exception:
                    result[site_name] = {"error": "unavailable"}
            return result
    try:
        return await run_in_fablib_pool(_do)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


def _fetch_facility_ports_locked() -> list[dict[str, Any]]:
    """Fetch facility ports using ResourcesV2 _facility_ports_data (plain dicts).

    No FIM topology iteration needed — all data comes from the REST API
    response cached in ResourcesV2.
    """
    with _fablib_lock:
        fablib = get_fablib()
        resources = fablib.get_resources()
        raw = getattr(resources, '_facility_ports_data', None)
        if raw is None:
            # Fallback: use the old FacilityPorts object
            fp_obj = fablib.get_facility_ports()
            raw = getattr(fp_obj, '_facility_ports_data', None)
            if raw is None:
                raw = fp_obj.list_facility_ports(output='list') or []

        result = []
        for fp in raw:
            fp_name = fp.get("name", "")
            switch = fp.get("switch", "")
            local_name = switch.split(":")[-1] if ":" in switch else switch
            vlans_raw = fp.get("vlans", "")
            if isinstance(vlans_raw, list):
                vlan_range = vlans_raw
            elif isinstance(vlans_raw, str) and vlans_raw.startswith("["):
                try:
                    vlan_range = ast.literal_eval(vlans_raw)
                except Exception:
                    vlan_range = [vlans_raw]
            else:
                vlan_range = [vlans_raw] if vlans_raw else []

            result.append({
                "name": fp_name,
                "site": fp.get("site", ""),
                "interfaces": [{
                    "name": fp.get("port", ""),
                    "vlan_range": vlan_range,
                    "local_name": local_name,
                    "device_name": "",
                    "allocated_vlans": [],
                    "region": "",
                }],
            })
        return result


@router.get("/facility-ports")
async def list_facility_ports(max_age: float = Query(_RESOURCE_TTL, ge=0)) -> list[dict[str, Any]]:
    """List available FABRIC facility ports with VLAN availability."""
    mgr = get_call_manager()
    return await mgr.get(
        "facility_ports",
        fetcher=_fetch_facility_ports_locked,
        max_age=max_age,
        stale_while_revalidate=(max_age > 0),
    )


@router.get("/images")
async def list_images() -> list[str]:
    """List available VM images."""
    return DEFAULT_IMAGES


@router.get("/component-models")
async def list_component_models() -> list[dict[str, str]]:
    """List available component models."""
    return COMPONENT_MODELS
