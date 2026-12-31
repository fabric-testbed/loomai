"""Persistent address and route configuration for an Ext (public IP) uplink.

Builds one shell script that runs on the VM and configures a FABNetv4Ext /
FABNetv6Ext interface the way FABlib does it, so the result survives a reboot:

* NetworkManager when it manages the device (connection ``fabric-<dev>``),
* otherwise netplan (``/etc/netplan/90-fabric-<dev>.yaml``),
* otherwise plain ``ip`` commands (not persistent).

The names match FABlib's (``Node._nm_conn_name``, ``Node._netplan_write_config``),
so a later FABlib ``config()`` updates the same connection or file instead of
adding a second one.

The management network is never touched. When the VM already has a default
route in this family on another device (the management network), the Ext
default goes into its own routing table, used only by traffic from the public
address (policy routing, as in FABlib's ``_nmcli_configure_pbr`` and the Pegasus
``setup-multihomed.sh`` scripts). Without one, the Ext default goes into the
main table at a high metric, so it never outranks another default. As a last
guard, the script checks the management default is still there afterwards and
puts it back if it is not.

The script prints ``__loomai_*`` marker lines; :func:`parse_markers` reads them.
"""

from __future__ import annotations

import shlex
from typing import Any

# Each Ext device gets its own table in 1000-1999 (rule priority equal to the
# table), so two Ext networks on one VM do not overwrite each other's default,
# and FABlib's own table 100 is left alone. Ownership is recorded on the VM;
# see the script for how the table is chosen.
PBR_TABLE_BASE = 1000
FALLBACK_METRIC = 2000

_SCRIPT = r'''
DEV=__DEV__; IPF=__IPF__; NMF=__NMF__; OTHER=__OTHER__
ADDR=__ADDR__; PREFIX=__PREFIX__; SUBNET=__SUBNET__; GW=__GW__
WANT_DEFAULT=__WANT_DEFAULT__; EXTRA=__EXTRA__
TABLE_BASE=__TABLE__; METRIC=__METRIC__; ANY=__ANY__
# Policy table for this device. Which tables and rules are LoomAI's is not
# guessed from their shape: it is recorded on the VM, one line per device
# and family ("<dev> <family> <address> <table>"). Only recorded tables are
# reused and only rules pointing at a recorded table are removed; a new
# table is one nothing uses yet (no rule points at it, no routes in it, not
# recorded for another device). The record is written after success.
REC="${LOOMAI_STATE_DIR:-/var/lib/loomai}/ext-policy-tables"
# Only entries whose table is in LoomAI's range count: a damaged line can
# never point LoomAI at main (254), local (255) or any other table.
in_range='$4 ~ /^[0-9]+$/ && $4 + 0 >= 1000 && $4 + 0 < 2000'
recorded() {  # "<address> <table>" recorded for this device and family
  sudo cat "$REC" 2>/dev/null \
    | awk -v d="$DEV" -v f="$IPF" "NF == 4 && \$1 == d && \$2 == f && $in_range { print \$3, \$4 }"
}
used_tables() {  # every table recorded, pointed at by a rule, or holding routes
  {
    sudo cat "$REC" 2>/dev/null | awk 'NF == 4 { print $4 }'
    ip $IPF rule show 2>/dev/null | awk '$(NF-1) == "lookup" { print $NF }'
    ip $IPF route show table all 2>/dev/null \
      | awk '{ for (i = 1; i < NF; i++) if ($i == "table") print $(i + 1) }'
  } | sort -u
}
TABLE=$(recorded | tail -1 | cut -d' ' -f2)
case "$TABLE" in ''|*[!0-9]*) TABLE="";; esac
if [ -z "$TABLE" ]; then
  sum=$(printf '%s' "$DEV" | cksum 2>/dev/null | cut -d' ' -f1)
  case "$sum" in ''|*[!0-9]*) sum=0;; esac
  TABLE=$(used_tables | awk -v base="$TABLE_BASE" -v start=$((sum % 1000)) '
    { used[$1] = 1 }
    END {
      for (i = 0; i < 1000; i++) {
        t = base + (start + i) % 1000
        if (!(t in used)) { print t; exit }
      }
    }')
fi
# Rules LoomAI made for this device before this run (removed when replaced).
OLD_RECORDED=$(recorded)
record_table() {  # fails unless the record really holds the new entry
  tmp=$(mktemp) || return 1
  { sudo cat "$REC" 2>/dev/null | awk -v d="$DEV" -v f="$IPF" '!($1 == d && $2 == f)'
    echo "$DEV $IPF $ADDR $TABLE"; } > "$tmp" \
    && sudo mkdir -p "$(dirname "$REC")" \
    && sudo install -m 644 "$tmp" "$REC"
  rc=$?
  rm -f "$tmp"
  [ "$rc" = 0 ] && recorded | grep -qx "$ADDR $TABLE"
}
PRIO=$TABLE
SAFE=$(printf '%s' "$DEV" | tr . -)
CONN="fabric-$DEV"; PLAN="/etc/netplan/90-fabric-$SAFE.yaml"

mgmt_default() { ip $IPF route show default 2>/dev/null | grep -vE " dev $DEV( |$)" | head -1; }
MGMT=$(mgmt_default)
PBR=0
if [ "$WANT_DEFAULT" = 1 ] && [ -n "$MGMT" ]; then
  # Never the main table instead: without a free, recorded table the Ext
  # default is skipped. The table is recorded before anything uses it, so
  # LoomAI never leaves a rule it does not know is its own.
  if [ -z "$TABLE" ]; then
    echo "__loomai_no_table=1"; WANT_DEFAULT=0
  elif ! record_table; then
    echo "__loomai_record_failed=1"; WANT_DEFAULT=0
  else
    PBR=1
  fi
fi

has_addr() { ip $IPF -o addr show dev "$DEV" 2>/dev/null | grep -qF " $ADDR/"; }

nm_managed() {
  command -v nmcli >/dev/null 2>&1 || return 1
  st=$(nmcli -t -f DEVICE,STATE device status 2>/dev/null | awk -F: -v d="$DEV" '$1 == d { print $2; exit }')
  [ -n "$st" ] && [ "$st" != unmanaged ]
}

apply_nmcli() {
  routes=""
  add_route() { if [ -z "$routes" ]; then routes="$1"; else routes="$routes, $1"; fi; }
  rules=""
  if [ "$WANT_DEFAULT" = 1 ]; then
    if [ "$PBR" = 1 ]; then
      add_route "$SUBNET table=$TABLE"
      add_route "$ANY $GW table=$TABLE"
      rules="priority $PRIO from $ADDR table $TABLE"
    else
      add_route "$ANY $GW $METRIC"
    fi
  fi
  for d in $EXTRA; do add_route "$d $GW"; done
  # The existing connection (FABlib's fabric-<dev>) is never modified while
  # the new settings are unproven: they go into a candidate connection with
  # autoconnect off, which is activated and checked. On failure the candidate
  # is deleted and the original, untouched, is brought back. Only after the
  # check passes does the candidate replace the original, in an order where
  # every intermediate state still boots into working settings.
  conn_exists() { sudo nmcli -t -f NAME c show 2>/dev/null | grep -Fxq "$1"; }
  conn_active() { sudo nmcli -t -f NAME c show --active 2>/dev/null | grep -Fxq "$1"; }
  cand="$CONN-loomai-new"
  # Give the device back to the original before deleting the candidate that
  # holds it. The candidate is deleted only once the original is confirmed
  # active. Otherwise the candidate stays (autoconnect off, so the original
  # still wins at boot) and is put back on the device, since a failed
  # activation of the original tears it down first; the failure is reported
  # and the next run tries again.
  restore_original() {
    for _ in 1 2; do
      if sudo nmcli c up "$CONN" >/dev/null 2>&1 && conn_active "$CONN"; then
        sudo nmcli c delete "$1" >/dev/null 2>&1 || true
        return 0
      fi
    done
    conn_active "$1" || sudo nmcli c up "$1" >/dev/null 2>&1 || true
    echo "__loomai_nm_restore_failed=$CONN"
    return 1
  }
  stale_active=0
  if conn_exists "$cand"; then
    if conn_exists "$CONN"; then
      # Unproven, or proven but the original was not removed yet: the
      # original is intact either way, so the candidate can go. If the
      # candidate held the device, the original goes back on it.
      if conn_active "$cand"; then
        stale_active=1
        restore_original "$cand" || return 1
      else
        sudo nmcli c delete "$cand" >/dev/null 2>&1 || return 1
      fi
    else
      # An earlier run replaced the original but stopped before the rename.
      sudo nmcli c mod "$cand" connection.id "$CONN" || return 1
    fi
  fi
  orig=0; was_active=0
  if conn_exists "$CONN"; then
    orig=1
    if conn_active "$CONN" || [ "$stale_active" = 1 ]; then was_active=1; fi
  else
    cand="$CONN"
  fi
  if sudo nmcli c add type ethernet ifname "$DEV" con-name "$cand" connection.autoconnect no \
       $NMF.method manual $NMF.addresses "$ADDR/$PREFIX" \
       $NMF.never-default yes $NMF.routes "$routes" $NMF.routing-rules "$rules" >/dev/null \
     && { sudo nmcli c mod "$cand" $OTHER.method disabled >/dev/null 2>&1 || true; } \
     && { sudo nmcli c up "$cand" >/dev/null 2>&1 || sudo nmcli c up "$cand"; } \
     && has_addr \
     && sudo nmcli c mod "$cand" connection.autoconnect yes connection.autoconnect-priority 100; then
    if [ "$orig" = 1 ]; then
      # Candidate now wins at boot by priority; removing the original and
      # renaming are both safe to stop between.
      sudo nmcli c delete "$CONN" >/dev/null 2>&1 \
        && sudo nmcli c mod "$cand" connection.id "$CONN" >/dev/null 2>&1
    fi
    return 0
  fi
  if [ "$was_active" = 1 ]; then
    restore_original "$cand"
  else
    sudo nmcli c delete "$cand" >/dev/null 2>&1 || true
  fi
  return 1
}

apply_netplan() {
  command -v netplan >/dev/null 2>&1 || return 1
  {
    echo "network:"
    echo "  version: 2"
    echo "  renderer: networkd"
    echo "  ethernets:"
    echo "    $DEV:"
    echo "      dhcp4: false"
    echo "      dhcp6: false"
    echo "      addresses: [\"$ADDR/$PREFIX\"]"
    if [ "$WANT_DEFAULT" = 1 ] || [ -n "$EXTRA" ]; then
      echo "      routes:"
      if [ "$WANT_DEFAULT" = 1 ]; then
        if [ "$PBR" = 1 ]; then
          echo "        - to: \"$SUBNET\""
          echo "          scope: link"
          echo "          table: $TABLE"
          echo "        - to: default"
          echo "          via: \"$GW\""
          echo "          table: $TABLE"
        else
          echo "        - to: default"
          echo "          via: \"$GW\""
          echo "          metric: $METRIC"
        fi
      fi
      for d in $EXTRA; do
        echo "        - to: \"$d\""
        echo "          via: \"$GW\""
      done
    fi
    if [ "$PBR" = 1 ]; then
      echo "      routing-policy:"
      echo "        - from: \"$ADDR\""
      echo "          table: $TABLE"
      echo "          priority: $PRIO"
    fi
  } > /tmp/loomai-netplan.$$ || return 1
  backup=""
  if sudo test -f "$PLAN"; then backup=$(mktemp); sudo cat "$PLAN" > "$backup"; fi
  sudo install -m 600 /tmp/loomai-netplan.$$ "$PLAN" && rm -f /tmp/loomai-netplan.$$
  # Put the previous file back (or remove ours) on any failure, so a config
  # that did not work is not what the VM boots with.
  restore_plan() {
    if [ -n "$backup" ]; then sudo install -m 600 "$backup" "$PLAN"; else sudo rm -f "$PLAN"; fi
    rm -f "$backup"
  }
  if ! sudo netplan generate >/dev/null 2>&1; then restore_plan; return 1; fi
  if ! sudo netplan apply >/dev/null 2>&1 || ! has_addr; then restore_plan; return 1; fi
  rm -f "$backup"
}

apply_ip() {
  sudo ip link set dev "$DEV" up || return 1
  sudo ip $IPF addr replace "$ADDR/$PREFIX" dev "$DEV" || return 1
  if [ "$WANT_DEFAULT" = 1 ]; then
    if [ "$PBR" = 1 ]; then
      sudo ip $IPF route replace "$SUBNET" dev "$DEV" table "$TABLE" || return 1
      sudo ip $IPF route replace default via "$GW" dev "$DEV" table "$TABLE" || return 1
      # The rule LoomAI recorded for this device goes (its address may have
      # changed); rules a person added are not touched.
      printf '%s\n' "$OLD_RECORDED" | while read -r a t; do
        [ -n "$a" ] || continue
        while sudo ip $IPF rule del priority "$t" from "$a" table "$t" 2>/dev/null; do :; done
      done
      sudo ip $IPF rule add from "$ADDR" table "$TABLE" priority "$PRIO" || return 1
    else
      sudo ip $IPF route replace default via "$GW" dev "$DEV" metric "$METRIC" || return 1
    fi
  fi
  for d in $EXTRA; do sudo ip $IPF route replace "$d" via "$GW" dev "$DEV" || return 1; done
}

BACKEND=""
if nm_managed && apply_nmcli; then BACKEND=nmcli; fi
if [ -z "$BACKEND" ] && apply_netplan; then BACKEND=netplan; fi
if [ -z "$BACKEND" ] && apply_ip && has_addr; then BACKEND=ip; fi

if [ "$PBR" = 1 ] && [ "$IPF" = -4 ]; then
  sudo sysctl -qw net.ipv4.conf.all.rp_filter=2 "net.ipv4.conf.$DEV.rp_filter=2" >/dev/null 2>&1 || true
fi

# Last guard: the management default must still be there.
if [ -n "$MGMT" ] && [ -z "$(mgmt_default)" ]; then
  sudo ip $IPF route add $MGMT && echo "__loomai_mgmt_restored=1"
fi

echo "__loomai_backend=${BACKEND:-none}"
echo "__loomai_pbr=$PBR"
[ "$PBR" = 1 ] && echo "__loomai_table=$TABLE"
'''


def build_script(
    *,
    family: str,
    dev: str,
    address: str,
    prefixlen: int,
    subnet: str,
    gateway: str,
    want_default: bool,
    extra_routes: list[str],
) -> str:
    """Return the shell command that configures one Ext interface.

    All values must already be validated: ``dev`` against the device-name
    pattern, addresses and CIDRs through :mod:`ipaddress`. They are quoted
    anyway.
    """
    v6 = family == "ipv6"
    values = {
        "__DEV__": shlex.quote(dev),
        "__IPF__": "-6" if v6 else "-4",
        "__NMF__": "ipv6" if v6 else "ipv4",
        "__OTHER__": "ipv4" if v6 else "ipv6",
        "__ADDR__": shlex.quote(address),
        "__PREFIX__": str(int(prefixlen)),
        "__SUBNET__": shlex.quote(subnet),
        "__GW__": shlex.quote(gateway),
        "__WANT_DEFAULT__": "1" if want_default else "0",
        "__EXTRA__": shlex.quote(" ".join(extra_routes)),
        "__TABLE__": str(PBR_TABLE_BASE),
        "__METRIC__": str(FALLBACK_METRIC),
        "__ANY__": "::/0" if v6 else "0.0.0.0/0",
    }
    script = _SCRIPT
    for key, value in values.items():
        script = script.replace(key, value)
    return "bash -c " + shlex.quote(script)


def parse_markers(stdout: str) -> dict[str, Any]:
    """Read the ``__loomai_*`` lines the script prints."""
    markers: dict[str, str] = {}
    for line in (stdout or "").splitlines():
        line = line.strip()
        if line.startswith("__loomai_") and "=" in line:
            key, _, value = line.partition("=")
            markers[key[len("__loomai_"):]] = value
    backend = markers.get("backend", "none")
    return {
        "backend": backend,
        "ok": backend in ("nmcli", "netplan", "ip"),
        "persistent": backend in ("nmcli", "netplan"),
        "policy_routing": markers.get("pbr") == "1",
        "policy_table": int(markers["table"]) if markers.get("table", "").isdigit() else None,
        # No unused policy table was left, so the default route was skipped.
        "no_policy_table": markers.get("no_table") == "1",
        # The table could not be recorded on the VM, so the default route was
        # skipped (LoomAI never makes a rule it cannot recognise later).
        "record_failed": markers.get("record_failed") == "1",
        "mgmt_restored": markers.get("mgmt_restored") == "1",
        # The VM's own connection for this device could not be re-activated
        # after a failed attempt (its settings are intact).
        "nm_restore_failed": bool(markers.get("nm_restore_failed")),
    }
