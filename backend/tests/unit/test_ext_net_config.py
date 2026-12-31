"""Run the Ext uplink script against stub ip/nmcli/netplan commands."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from app import ext_net_config

BASH = shutil.which("bash")
pytestmark = pytest.mark.skipif(not BASH, reason="bash not available")

MGMT = "default via 10.30.6.1 dev ens3 proto dhcp src 10.30.6.20 metric 100"

_IP_STUB = r'''#!/bin/sh
echo "ip $*" >> "$LOG"
case "$*" in
  *"route show default"*)
    if [ -f "$STATE/mgmt_gone" ]; then exit 0; fi
    printf '%s\n' "$MGMT_DEFAULT"; exit 0;;
  *"rule show"*) printf '%b' "${RULES:-}"; exit 0;;
  *"route show table all"*)
    if [ -n "$BUSY_ALL" ]; then
      t=1000; while [ $t -lt 2000 ]; do echo "default via 198.51.100.1 dev ens99 table $t"; t=$((t+1)); done
    fi
    for t in $BUSY_TABLES; do echo "default via 198.51.100.1 dev ens99 table $t"; done
    exit 0;;
  *"addr show"*)
    [ -f "$STATE/addr" ] && echo "3: ens7    inet $(cat "$STATE/addr") brd + scope global ens7"
    exit 0;;
  *"addr replace"*)
    echo "$4" > "$STATE/addr"
    [ -n "$DROP_MGMT" ] && touch "$STATE/mgmt_gone"
    exit 0;;
  *"rule del"*) exit 1;;
esac
exit 0
'''

_NMCLI_STUB = r'''#!/bin/sh
echo "nmcli $*" >> "$LOG"
case "$*" in
  *"c show --active"*)
    if [ -n "$NM_ACTIVE" ] || [ -f "$STATE/orig_up" ]; then echo fabric-ens7; fi
    if [ -n "$NM_CAND_ACTIVE" ] && [ ! -f "$STATE/cand_gone" ] && [ ! -f "$STATE/cand_down" ]; then
      echo fabric-ens7-loomai-new
    fi
    exit 0;;
  "c delete fabric-ens7-loomai-new") touch "$STATE/cand_gone"; rm -f "$STATE/cand_added"; exit 0;;
  "c up fabric-ens7")
    if [ -n "$NM_EXISTING" ]; then
      # Re-activating the VM's own connection.
      if [ -n "$NM_ORIG_UP_FAIL" ]; then touch "$STATE/cand_down"; exit 1; fi
      touch "$STATE/orig_up"; exit 0
    fi
    # No original: fabric-ens7 is the new connection itself.
    [ "${NM_UP_RC:-0}" = 0 ] && echo "203.0.113.10/24" > "$STATE/addr"
    exit "${NM_UP_RC:-0}";;
  *"-f NAME c show"*)
    [ -n "$NM_EXISTING" ] && echo fabric-ens7
    if { [ -n "$NM_CAND" ] && [ ! -f "$STATE/cand_gone" ]; } || [ -f "$STATE/cand_added" ]; then
      echo fabric-ens7-loomai-new
    fi
    exit 0;;
  *"con-name fabric-ens7-loomai-new"*) touch "$STATE/cand_added"; exit 0;;
  *"device status"*) printf '%s\n' "$NM_STATUS"; exit 0;;
  "c up fabric-ens7-loomai-new")
    rm -f "$STATE/cand_down"
    [ "${NM_UP_RC:-0}" = 0 ] && echo "203.0.113.10/24" > "$STATE/addr"
    exit "${NM_UP_RC:-0}";;
  "c up "*)
    [ "${NM_UP_RC:-0}" = 0 ] && echo "203.0.113.10/24" > "$STATE/addr"
    exit "${NM_UP_RC:-0}";;
esac
exit 0
'''

_NETPLAN_STUB = r'''#!/bin/sh
echo "netplan $*" >> "$LOG"
if [ "$1" = apply ]; then
  [ -n "$NETPLAN_APPLY_FAIL" ] && exit 1
  echo "203.0.113.10/24" > "$STATE/addr"
fi
exit 0
'''

# `sudo install -m 600 src /etc/netplan/...` lands in the test directory.
_INSTALL_STUB = r'''#!/bin/sh
echo "install $*" >> "$LOG"
for last; do :; done
src=""
for a; do [ "$a" = "$last" ] && break; src="$a"; done
case "$last" in
  /etc/*) cp "$src" "$STATE/netplan.yaml";;
  *) [ -n "$RECORD_FAIL" ] && exit 1; cp "$src" "$last";;
esac
'''


def _run(tmp_path: Path, *, nmcli: bool, netplan: bool, mgmt: str = MGMT,
         want_default: bool = True, extra: list[str] | None = None, dev: str = "ens7",
         **env_extra: str):
    bin_dir = tmp_path / "bin"
    state = tmp_path / "state"
    bin_dir.mkdir()
    state.mkdir()
    stubs = {
        "ip": _IP_STUB,
        "sudo": '#!/bin/sh\n"$@"\n',
        "sysctl": '#!/bin/sh\necho "sysctl $*" >> "$LOG"\n',
        "install": _INSTALL_STUB,
        # Logs, and never touches the real /etc.
        "rm": '#!/bin/sh\necho "rm $*" >> "$LOG"\ncase "$*" in */etc/*) exit 0;; esac\nexec /bin/rm "$@"\n',
    }
    if nmcli:
        stubs["nmcli"] = _NMCLI_STUB
    if netplan:
        stubs["netplan"] = _NETPLAN_STUB
    for name, body in stubs.items():
        path = bin_dir / name
        path.write_text(body)
        path.chmod(0o755)
    # Only the stubs plus the basic tools the script itself needs.
    tools = tmp_path / "tools"
    tools.mkdir()
    for tool in ("grep", "head", "awk", "tr", "printf", "cat", "mktemp", "cp", "test", "cut", "touch", "cksum", "sed", "mkdir", "dirname", "tail", "sort"):
        found = shutil.which(tool)
        if found:
            (tools / tool).symlink_to(found)
    log = tmp_path / "calls.log"
    state_dir = tmp_path / "loomai-state"
    env = {
        "LOOMAI_STATE_DIR": str(state_dir),
        "PATH": f"{bin_dir}:{tools}",
        "LOG": str(log),
        "STATE": str(state),
        "MGMT_DEFAULT": mgmt,
        "NM_STATUS": "ens3:connected\nens7:disconnected",
        **env_extra,
    }
    cmd = ext_net_config.build_script(
        family="ipv4", dev=dev, address="203.0.113.10", prefixlen=24,
        subnet="203.0.113.0/24", gateway="203.0.113.1",
        want_default=want_default, extra_routes=extra or [],
    )
    assert cmd.startswith("bash -c ")
    script = cmd[len("bash -c "):]
    out = subprocess.run(
        [BASH, "-c", _unquote(script)],
        env=env, capture_output=True, text=True, timeout=30,
    )
    calls = log.read_text().splitlines() if log.exists() else []
    plan = (state / "netplan.yaml").read_text() if (state / "netplan.yaml").exists() else ""
    return ext_net_config.parse_markers(out.stdout), calls, plan, out


def _name_table(dev: str) -> int:
    """The table the script derives from a device name (POSIX cksum)."""
    out = subprocess.run(["cksum"], input=dev.encode(), capture_output=True, check=True)
    return 1000 + int(out.stdout.split()[0]) % 1000


T = _name_table("ens7")


def _unquote(quoted: str) -> str:
    import shlex
    parts = shlex.split(quoted)
    assert len(parts) == 1
    return parts[0]


def _main_default_replaced(calls: list[str]) -> bool:
    return any("route replace default" in c and "table" not in c and "metric 2000" not in c
               for c in calls)


def test_nmcli_new_connection_uses_policy_routing(tmp_path):
    result, calls, plan, _ = _run(tmp_path, nmcli=True, netplan=True)

    assert result == {"backend": "nmcli", "ok": True, "persistent": True,
                      "policy_routing": True, "policy_table": T, "no_policy_table": False, "record_failed": False, "mgmt_restored": False,
                      "nm_restore_failed": False}
    add = next(c for c in calls if c.startswith("nmcli c add"))
    # No existing connection: created under FABlib's name, autoconnect off until proven.
    assert "con-name fabric-ens7 connection.autoconnect no" in add
    assert "ipv4.addresses 203.0.113.10/24" in add
    assert "ipv4.never-default yes" in add
    assert f"203.0.113.0/24 table={T}, 0.0.0.0/0 203.0.113.1 table={T}" in add
    assert f"priority {T} from 203.0.113.10 table {T}" in add
    assert ("nmcli c mod fabric-ens7 connection.autoconnect yes "
            "connection.autoconnect-priority 100") in calls
    assert any("rp_filter=2" in c for c in calls)
    assert not plan
    assert not _main_default_replaced(calls)


def test_unmanaged_device_falls_to_netplan_with_policy(tmp_path):
    result, calls, plan, _ = _run(
        tmp_path, nmcli=True, netplan=True, NM_STATUS="ens3:connected\nens7:unmanaged",
    )

    assert result["backend"] == "netplan"
    assert result["policy_routing"] is True
    assert not any(c.startswith("nmcli c add") or c.startswith("nmcli c mod") for c in calls)
    assert 'addresses: ["203.0.113.10/24"]' in plan
    assert "routing-policy:" in plan
    assert 'from: "203.0.113.10"' in plan
    assert f"table: {T}" in plan
    assert f"priority: {T}" in plan
    assert "metric:" not in plan
    assert "netplan generate" in calls and "netplan apply" in calls


def _touches_original(calls: list[str]) -> list[str]:
    """nmcli calls that change the existing fabric-ens7 connection itself."""
    return [c for c in calls
            if c.startswith("nmcli c mod fabric-ens7 ") or c == "nmcli c delete fabric-ens7"]


def test_existing_connection_is_untouched_when_candidate_fails(tmp_path):
    result, calls, plan, _ = _run(
        tmp_path, nmcli=True, netplan=True, NM_UP_RC="1", NM_EXISTING="1", NM_ACTIVE="1",
    )

    assert result["backend"] == "netplan"
    assert "routing-policy:" in plan
    assert any(c.startswith("nmcli c add") and "con-name fabric-ens7-loomai-new" in c
               for c in calls)
    assert _touches_original(calls) == []
    # It was active before: it takes the device back first, then the candidate goes.
    assert calls.index("nmcli c up fabric-ens7") < calls.index("nmcli c delete fabric-ens7-loomai-new")
    assert result["nm_restore_failed"] is False


def test_inactive_original_is_not_activated_after_failure(tmp_path):
    _, calls, _, _ = _run(tmp_path, nmcli=True, netplan=True, NM_UP_RC="1", NM_EXISTING="1")

    assert "nmcli c up fabric-ens7" not in calls


def test_new_connection_is_removed_when_it_fails(tmp_path):
    result, calls, _, _ = _run(tmp_path, nmcli=True, netplan=True, NM_UP_RC="1")

    assert result["backend"] == "netplan"
    assert "nmcli c delete fabric-ens7" in calls


def test_proven_candidate_replaces_existing_connection(tmp_path):
    result, calls, _, _ = _run(tmp_path, nmcli=True, netplan=True, NM_EXISTING="1")

    assert result["backend"] == "nmcli"
    priority = calls.index("nmcli c mod fabric-ens7-loomai-new connection.autoconnect yes "
                           "connection.autoconnect-priority 100")
    delete = calls.index("nmcli c delete fabric-ens7")
    rename = calls.index("nmcli c mod fabric-ens7-loomai-new connection.id fabric-ens7")
    # The candidate wins at boot before the original goes, then takes its name.
    assert priority < delete < rename


def test_stale_candidate_next_to_original_is_discarded(tmp_path):
    _, calls, _, _ = _run(tmp_path, nmcli=True, netplan=True, NM_EXISTING="1", NM_CAND="1")

    first_add = next(i for i, c in enumerate(calls) if c.startswith("nmcli c add"))
    assert calls.index("nmcli c delete fabric-ens7-loomai-new") < first_add


def test_active_stale_candidate_gives_the_device_back_to_the_original(tmp_path):
    # An interrupted run left its candidate holding the device.
    result, calls, _, _ = _run(
        tmp_path, nmcli=True, netplan=True, NM_EXISTING="1", NM_CAND="1",
        NM_CAND_ACTIVE="1", NM_UP_RC="1",
    )

    # The original takes the device back before the leftover is deleted.
    assert calls.index("nmcli c up fabric-ens7") < calls.index("nmcli c delete fabric-ens7-loomai-new")
    # This run fails too: the original counts as active and is brought back again.
    assert calls.count("nmcli c up fabric-ens7") == 2
    assert result["backend"] == "netplan"


def test_active_candidate_is_kept_when_original_will_not_come_back(tmp_path):
    result, calls, _, _ = _run(
        tmp_path, nmcli=True, netplan=True, NM_EXISTING="1", NM_CAND="1",
        NM_CAND_ACTIVE="1", NM_ORIG_UP_FAIL="1",
    )

    assert result["nm_restore_failed"] is True
    assert calls.count("nmcli c up fabric-ens7") == 2
    # The failed activation tore the candidate down; it is put back, so the
    # device is never left without a connection.
    assert "nmcli c up fabric-ens7-loomai-new" in calls
    assert not (tmp_path / "state" / "cand_down").exists()
    assert "nmcli c delete fabric-ens7-loomai-new" not in calls
    assert not any(c.startswith("nmcli c add") for c in calls)


def test_failed_attempt_keeps_candidate_when_original_will_not_come_back(tmp_path):
    result, calls, _, _ = _run(
        tmp_path, nmcli=True, netplan=True, NM_EXISTING="1", NM_ACTIVE="1",
        NM_UP_RC="1", NM_ORIG_UP_FAIL="1",
    )

    assert result["nm_restore_failed"] is True
    assert "nmcli c delete fabric-ens7-loomai-new" not in calls
    assert "nmcli c delete fabric-ens7" not in calls


def test_candidate_without_original_finishes_the_earlier_rename(tmp_path):
    _, calls, _, _ = _run(tmp_path, nmcli=True, netplan=True, NM_CAND="1")

    assert "nmcli c mod fabric-ens7-loomai-new connection.id fabric-ens7" in calls
    assert "nmcli c delete fabric-ens7-loomai-new" not in calls


def test_netplan_apply_failure_removes_file_and_falls_back_to_ip(tmp_path):
    result, calls, _, _ = _run(tmp_path, nmcli=False, netplan=True, NETPLAN_APPLY_FAIL="1")

    assert result["backend"] == "ip"
    assert result["persistent"] is False
    assert "rm -f /etc/netplan/90-fabric-ens7.yaml" in calls


def test_no_mgmt_default_adds_main_default_at_high_metric(tmp_path):
    result, _, plan, _ = _run(tmp_path, nmcli=False, netplan=True, mgmt="")

    assert result["backend"] == "netplan"
    assert result["policy_routing"] is False
    assert "routing-policy" not in plan
    assert "metric: 2000" in plan


def test_ip_fallback_is_not_persistent_and_keeps_mgmt(tmp_path):
    result, calls, _, _ = _run(tmp_path, nmcli=False, netplan=False, extra=["8.8.8.0/24"])

    assert result == {"backend": "ip", "ok": True, "persistent": False,
                      "policy_routing": True, "policy_table": T, "no_policy_table": False, "record_failed": False, "mgmt_restored": False,
                      "nm_restore_failed": False}
    assert f"ip -4 route replace default via 203.0.113.1 dev ens7 table {T}" in calls
    assert f"ip -4 rule add from 203.0.113.10 table {T} priority {T}" in calls
    assert "ip -4 route replace 8.8.8.0/24 via 203.0.113.1 dev ens7" in calls
    assert not _main_default_replaced(calls)


def _record(tmp_path: Path, text: str) -> None:
    state_dir = tmp_path / "loomai-state"
    state_dir.mkdir(parents=True, exist_ok=True)
    (state_dir / "ext-policy-tables").write_text(text)


def _read_record(tmp_path: Path) -> str:
    path = tmp_path / "loomai-state" / "ext-policy-tables"
    return path.read_text() if path.exists() else ""


def test_success_records_the_table(tmp_path):
    result, _, _, _ = _run(tmp_path, nmcli=False, netplan=False)

    assert _read_record(tmp_path) == f"ens7 -4 203.0.113.10 {T}\n"
    assert result["policy_table"] == T


def test_recorded_table_is_reused_and_its_old_rule_removed(tmp_path):
    # Recorded earlier with a different address on the same device.
    _record(tmp_path, "ens8 -4 198.51.100.7 1200\nens7 -4 203.0.113.9 1500\n")
    result, calls, _, _ = _run(tmp_path, nmcli=False, netplan=False)

    assert result["policy_table"] == 1500
    assert "ip -4 rule del priority 1500 from 203.0.113.9 table 1500" in calls
    assert "ip -4 rule add from 203.0.113.10 table 1500 priority 1500" in calls
    assert not any("198.51.100.7" in c for c in calls)  # another device's entry
    assert _read_record(tmp_path) == (
        "ens8 -4 198.51.100.7 1200\nens7 -4 203.0.113.10 1500\n"
    )


def test_rules_a_person_added_are_left_alone(tmp_path):
    # Same shape as LoomAI's rules, but not recorded: not LoomAI's.
    rules = ("200:\tfrom 203.0.113.10 lookup 42\n"
             "1500:\tfrom 203.0.113.10 lookup 1500\n"
             f"{T}:\tfrom 203.0.113.10 lookup {T}\n")
    result, calls, _, _ = _run(tmp_path, nmcli=False, netplan=False, RULES=rules)

    assert not any("rule del" in c for c in calls)
    # The table a manual rule points at is not taken either.
    assert result["policy_table"] not in (1500, T)


def test_table_with_routes_on_this_device_is_not_taken(tmp_path):
    busy = str(T)  # routes in T (the stub reports them on another device)
    result, _, _, _ = _run(tmp_path, nmcli=False, netplan=False, BUSY_TABLES=busy)

    assert result["policy_table"] != T


def test_no_free_table_skips_the_default_and_keeps_main(tmp_path):
    result, calls, _, _ = _run(tmp_path, nmcli=False, netplan=False, BUSY_ALL="1")

    assert result["no_policy_table"] is True
    assert result["policy_routing"] is False
    assert not any("route replace default" in c for c in calls)
    assert not any("rule add" in c for c in calls)
    assert _read_record(tmp_path) == ""


def test_record_failure_skips_the_default(tmp_path):
    result, calls, _, _ = _run(tmp_path, nmcli=False, netplan=False, RECORD_FAIL="1")

    assert result["record_failed"] is True
    assert result["policy_routing"] is False
    assert not any("route replace default" in c for c in calls)
    assert not any("rule add" in c for c in calls)
    assert result["backend"] == "ip"  # the address itself is still configured


def test_damaged_record_never_points_at_main(tmp_path):
    _record(tmp_path, "ens7 -4 203.0.113.9 254\nens7 -4 203.0.113.9 main\n")
    result, calls, _, _ = _run(tmp_path, nmcli=False, netplan=False)

    assert result["policy_table"] == T
    assert not any("table 254" in c or "table main" in c for c in calls)
    assert not any("rule del" in c for c in calls)


def test_table_recorded_for_another_device_is_not_taken(tmp_path):
    _record(tmp_path, f"ens9 -4 192.0.2.5 {T}\n")
    result, _, _, _ = _run(tmp_path, nmcli=False, netplan=False)

    assert result["policy_table"] != T


def test_table_used_by_another_device_is_skipped(tmp_path):
    busy = f"{T} {T + 1 if T < 1999 else 1000}"
    result, _, _, _ = _run(tmp_path, nmcli=False, netplan=False, BUSY_TABLES=busy)

    expected = 1000 + (T - 1000 + 2) % 1000
    assert result["policy_table"] == expected


def test_two_ext_devices_get_separate_tables(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    first, _, _, _ = _run(tmp_path / "a", nmcli=False, netplan=False, dev="ens7")
    # ens8 finds ens7's table taken if their names happen to map to the same one.
    second, _, _, _ = _run(
        tmp_path / "b", nmcli=False, netplan=False, dev="ens8",
        BUSY_TABLES=str(first["policy_table"]),
    )

    assert first["policy_table"] == T
    assert second["policy_table"] != first["policy_table"]
    assert 1000 <= second["policy_table"] < 2000


def test_table_is_the_same_on_every_run(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    one, _, _, _ = _run(tmp_path / "a", nmcli=False, netplan=False)
    two, _, _, _ = _run(tmp_path / "b", nmcli=False, netplan=False)

    assert one["policy_table"] == two["policy_table"] == T


def test_existing_default_on_ext_device_is_not_management(tmp_path):
    result, calls, _, _ = _run(
        tmp_path, nmcli=False, netplan=False,
        mgmt="default via 203.0.113.1 dev ens7 metric 2000",
    )

    assert result["policy_routing"] is False
    assert "ip -4 route replace default via 203.0.113.1 dev ens7 metric 2000" in calls


def test_lost_mgmt_default_is_restored(tmp_path):
    # Something drops the management default while the interface is configured.
    result, calls, _, _ = _run(tmp_path, nmcli=False, netplan=False, DROP_MGMT="1")

    assert result["mgmt_restored"] is True
    assert f"ip -4 route add {MGMT}" in calls


def test_parse_markers_without_output():
    assert ext_net_config.parse_markers("") == {
        "backend": "none", "ok": False, "persistent": False,
        "policy_routing": False, "policy_table": None, "no_policy_table": False,
        "record_failed": False, "mgmt_restored": False,
        "nm_restore_failed": False,
    }
