#!/bin/bash
# Credential boundary (WARP spec 05 A2.6). Run as root at container start, by
# the combined image's entrypoint, before supervisord starts anything.
#
# Coding agents run as the `agent` user (no sudo). They share the workspace
# with the backend's `fabric` user through the `loomai` group, but cannot read
# the token, the keys, the settings, the audit record or fabric's own home.
# Off unless LOOMAI_AGENT_BOUNDARY=1. Safe to run on every start: it only sets
# owners, modes, groups and ACLs.
#
# Rules learned from the spike:
#   - never recurse into a mount point (a bind-mounted checkout belongs to the
#     host) and never follow a symbolic link: an agent can plant either;
#   - lock by path, in every layout: the hosted pod keeps fabric_config/ as a
#     real folder in the workspace, the standalone multi-user layout keeps it
#     under .loomai/users/<id>/ behind a link.
set -u
[ "${LOOMAI_AGENT_BOUNDARY:-}" = "1" ] || exit 0
AGENT_USER="${LOOMAI_AGENT_USER:-agent}"
WORK="${FABRIC_STORAGE_DIR:-/home/fabric/work}"
id "$AGENT_USER" >/dev/null 2>&1 || { echo "agent_boundary: no $AGENT_USER user" >&2; exit 1; }
# The agent user must be separate and unprivileged: not root, not fabric, no sudo
case "$(id -u "$AGENT_USER")" in 0) echo "agent_boundary: $AGENT_USER is root" >&2; exit 1 ;; esac
[ "$AGENT_USER" != fabric ] || { echo "agent_boundary: the agent user cannot be fabric" >&2; exit 1; }
if sudo -l -U "$AGENT_USER" 2>/dev/null | grep -q "may run the following"; then
    echo "agent_boundary: $AGENT_USER has sudo rights" >&2; exit 1
fi

# fabric's home: traversable to reach the workspace, nothing else readable.
# Each top-level entry is closed, not recursed into.
chmod 0711 /home/fabric
for p in /home/fabric/* /home/fabric/.[!.]*; do
    [ -e "$p" ] && [ ! -L "$p" ] || continue
    [ "$p" = "$WORK" ] && continue
    mountpoint -q "$p" 2>/dev/null && continue
    chmod go-rwx "$p"
done

# The shared workspace: group loomai, setgid, group read/write through a
# default ACL, nothing for other users (the hub image ships it 0777).
mkdir -p "$WORK"
chgrp -R loomai "$WORK" 2>/dev/null
find "$WORK" -xdev -type d -exec chmod g+rwxs,o-rwx {} + 2>/dev/null
find "$WORK" -xdev -type f -exec chmod o-rwx {} + 2>/dev/null
setfacl -R -P -m g:loomai:rwX "$WORK" 2>/dev/null
setfacl -R -P -d -m g:loomai:rwX "$WORK" 2>/dev/null

# chown that never touches a link: chown -R would change the link itself, and a
# link the agent planted would then pass for one of fabric's own (the
# backend refuses to follow links the agent owns, app.agent_boundary)
own() {
    find "$2" -xdev ! -type l -exec chown "$1" {} + 2>/dev/null
}

# What the agent must never read or change.
lock() {
    [ -e "$1" ] || return 0
    [ -L "$1" ] && return 0
    mountpoint -q "$1" 2>/dev/null && return 0
    own fabric:fabric "$1"
    setfacl -R -P -b "$1" 2>/dev/null
    chmod -R go-rwx "$1"
}
mkdir -p "$WORK/.loomai/users"
# .loomai/*: the session secret, global settings, the slice registry, the
# audit record. harness-defaults/ holds the generated-config mapping and the
# command-approval state, which the agent-side sync rewrites; users/ is below.
for p in "$WORK"/.loomai/* "$WORK"/.loomai/.[!.]*; do
    case "$(basename "$p")" in users|harness-defaults) ;; *) lock "$p" ;; esac
done
for u in "$WORK"/.loomai/users/*/; do
    [ -d "$u" ] && [ ! -L "${u%/}" ] || continue
    lock "${u}fabric_config"
    lock "${u}.loomai"
done
lock "$WORK/fabric_config"              # the hosted layout: a real folder
lock "$WORK/fabric_config.pre-multiuser"
lock "$WORK/.ssh"
if [ -n "${FABRIC_CONFIG_DIR:-}" ]; then
    lock "$FABRIC_CONFIG_DIR"
fi
# What fabric runs but the agent must not change: the backend and JupyterLab
# put .ai-tools' bin directories first on PATH, a person's git runs the
# workspace repository's hooks and config, and matplotlib reads its config
# from .cache. The agent may read and run what is there, not write it,
# or it would get its code run as fabric.
read_only_for_agent() {
    [ -L "$1" ] && return 0
    # Created here when missing: otherwise the agent could create it first,
    # fill it, and have fabric run its contents
    [ -e "$1" ] || mkdir -p "$1"
    mountpoint -q "$1" 2>/dev/null && return 0
    own fabric:loomai "$1"
    setfacl -R -P -b "$1" 2>/dev/null
    setfacl -R -P -m g::rX,g:loomai:rX,o::- "$1" 2>/dev/null
    find "$1" -xdev -type d -exec setfacl -d -m u::rwX,g::rX,g:loomai:rX,o::- {} + 2>/dev/null
}
# The backend's own state in each storage directory (the hosted workspace, and
# each user's in the standalone multi-user layout). Created here if missing,
# so a later one cannot inherit the workspace's group-writable default ACL.
#   locked:     per-slice SSH keys and other private state
#   read-only:  state the backend trusts (run metadata names log files and
#               process groups it signals; drafts and the slice registry)
for S in "$WORK" "$WORK"/.loomai/users/*; do
    [ -d "$S" ] && [ ! -L "$S" ] || continue
    # Sticky: the agent may add and remove its own entries here but cannot
    # rename fabric's (fabric_config, .loomai, .runs, .slice-keys) to slip a
    # credential out from under its lock
    chmod +t "$S"
    for d in .slice-keys .boot_info .monitoring .tmp .artifacts; do
        [ -L "$S/$d" ] || mkdir -p "$S/$d"
        lock "$S/$d"
    done
    for d in .runs .boot-config .provisions .artifact-originals .all_slices my_slices; do
        [ -L "$S/$d" ] || mkdir -p "$S/$d"
        read_only_for_agent "$S/$d"
    done
    # A repository the backend commits in (ai_terminal._ensure_git_ready):
    # hooks and config would run the agent's code as fabric. Initialised by
    # fabric when missing, so the agent cannot be first to create it.
    if [ ! -e "$S/.git" ]; then
        runuser -u fabric -- git -C "$S" init -q 2>/dev/null
    fi
    [ -e "$S/.git" ] && read_only_for_agent "$S/.git"
done
read_only_for_agent "$WORK/.ai-tools"
# (each storage root's .git, WORK's included, is handled in the loop above)
read_only_for_agent "$WORK/.cache"
# Renaming needs write on the parent, not on the folder: with the sticky bit
# the agent may add and remove its own top-level entries but cannot move
# fabric's aside (.ai-tools, .git, the my_artifacts link) to plant its own.
chmod +t "$WORK"

# .loomai and .loomai/users: the agent may pass through, not list
for d in "$WORK/.loomai" "$WORK/.loomai/users"; do
    setfacl -b "$d" 2>/dev/null
    chgrp loomai "$d"
    chmod 2710 "$d"
done

# The agent's home: its own, with a private temporary directory (the shared
# /tmp holds the backend's logs)
AGENT_HOME="$(getent passwd "$AGENT_USER" | cut -d: -f6)"
# The agent owns its home: a "tmp" there may be its link; chmod would follow it
if [ -L "$AGENT_HOME/tmp" ] || { [ -e "$AGENT_HOME/tmp" ] && [ ! -d "$AGENT_HOME/tmp" ]; }; then
    rm -f "$AGENT_HOME/tmp"
fi
mkdir -p "$AGENT_HOME/tmp"
own "$AGENT_USER:$AGENT_USER" "$AGENT_HOME"
chmod 0700 "$AGENT_HOME"
[ -L "$AGENT_HOME/tmp" ] || chmod 0700 "$AGENT_HOME/tmp"
# Verify, as the agent, instead of trusting each command above (they run with
# errors discarded: a volume without ACL support, a read-only mount or a
# failed chown must not leave the container starting as if separated).
# Exit non-zero on any gap; the entrypoint then refuses to start.
CHECK="$(mktemp)" && ALL="$(mktemp)" || { echo "agent_boundary: cannot verify (mktemp)" >&2; exit 1; }
AGENT_UID="$(id -u "$AGENT_USER")"
# Controls: one file the agent must read, one it must not. Without them an
# empty result could mean "nothing reachable" or "the check never ran".
# Each goes in a fresh directory mktemp creates (random name, created
# atomically, writable by root only): a fixed name in the agent-writable
# workspace could be a link the agent planted, and root would write through it.
CANARY_DIR=""
for d in "$WORK/fabric_config" "$WORK"/.loomai/users/*/fabric_config "$WORK/.slice-keys"; do
    [ -d "$d" ] && [ ! -L "$d" ] && { CANARY_DIR="$d"; break; }
done
[ -n "$CANARY_DIR" ] || { echo "agent_boundary: cannot verify (no locked folder found)" >&2; exit 1; }
CONTROL_DIR="$(mktemp -d "$WORK/.loomai-boundary.XXXXXXXX")" && CANARY_SUB="$(mktemp -d "$CANARY_DIR/.loomai-boundary.XXXXXXXX")" \
    || { echo "agent_boundary: cannot verify (mktemp -d)" >&2; exit 1; }
chgrp loomai "$CONTROL_DIR" && chmod 0750 "$CONTROL_DIR" && setfacl -b "$CONTROL_DIR" 2>/dev/null
CONTROL="$CONTROL_DIR/control"; CANARY="$CANARY_SUB/canary"
echo control > "$CONTROL" && chgrp loomai "$CONTROL" && chmod 0640 "$CONTROL"
echo canary > "$CANARY" && chmod 0600 "$CANARY"
{
    for p in "$WORK"/.loomai/* "$WORK"/.loomai/.[!.]*; do
        case "$(basename "$p")" in users|harness-defaults) ;; *) [ -e "$p" ] && echo "noread $p" ;; esac
    done
    for S in "$WORK" "$WORK"/.loomai/users/*; do
        [ -d "$S" ] && [ ! -L "$S" ] || continue
        echo "sticky $S"
        for d in fabric_config .loomai .slice-keys .boot_info .monitoring .tmp .artifacts; do
            # WORK's own .loomai is checked entry by entry above (harness-defaults is shared)
            [ "$S" = "$WORK" ] && [ "$d" = .loomai ] && continue
            [ -e "$S/$d" ] && [ ! -L "$S/$d" ] && echo "noread $S/$d"
        done
        for d in .runs .boot-config .provisions .artifact-originals .all_slices my_slices .git; do
            [ -e "$S/$d" ] && [ ! -L "$S/$d" ] && echo "nowrite $S/$d"
        done
    done
    for d in "$WORK/.ai-tools" "$WORK/.cache"; do echo "nowrite $d"; done
    for p in "$WORK/.ssh" "${FABRIC_CONFIG_DIR:-}" /etc/loomai /home/fabric/.bashrc; do
        [ -n "$p" ] && [ -e "$p" ] && [ ! -L "$p" ] && echo "noread $p"
    done
} > "$CHECK" || { echo "agent_boundary: cannot verify (list)" >&2; exit 1; }
grep -q '^noread ' "$CHECK" || { echo "agent_boundary: cannot verify (nothing to check)" >&2; exit 1; }
# Every file and directory under a locked path, not only the top
while read -r kind p; do
    if [ "$kind" = noread ] && [ -d "$p" ]; then
        find -P "$p" -xdev ! -type l 2>/dev/null | sed 's/^/noread1 /'
    elif [ "$kind" = nowrite ] && [ -d "$p" ]; then
        find -P "$p" -xdev -type d 2>/dev/null | sed 's/^/nowrite1 /'
    fi
done < "$CHECK" >> "$ALL"
cat "$CHECK" >> "$ALL"
chmod 644 "$ALL"
GAPS="$(runuser -u "$AGENT_USER" -- bash -c '
    [ "$(id -u)" = "$1" ] || { echo "verifier not running as the agent"; exit 3; }
    head -c1 "$2" >/dev/null 2>&1 || echo "control: the agent cannot read $2, so the check proves nothing"
    head -c1 "$3" >/dev/null 2>&1 && echo "agent can read the canary $3"
    while read -r kind p; do
        case "$kind" in
            noread|noread1) if [ -d "$p" ]; then ls "$p" >/dev/null 2>&1 && echo "agent can list $p"
                            elif [ -e "$p" ]; then head -c1 "$p" >/dev/null 2>&1 && echo "agent can read $p"; fi ;;
            nowrite|nowrite1) [ -d "$p" ] && [ -w "$p" ] && echo "agent can write $p" ;;
        esac
    done
    echo "verified-as-$(id -u)"' _ "$AGENT_UID" "$CONTROL" "$CANARY" < <(sort -u "$ALL"))"
RC=$?
rm -rf "$CONTROL_DIR" "$CANARY_SUB"
if [ "$RC" != 0 ] || ! echo "$GAPS" | grep -qx "verified-as-$AGENT_UID"; then
    echo "agent_boundary: verification did not run as $AGENT_USER (rc=$RC)" >&2
    rm -f "$CHECK" "$ALL"; exit 1
fi
GAPS="$(echo "$GAPS" | grep -vx "verified-as-$AGENT_UID")"
while read -r kind p; do
    [ "$kind" = sticky ] && [ ! -k "$p" ] && GAPS="$GAPS
sticky bit missing on $p"
done < "$CHECK"
rm -f "$CHECK" "$ALL"
if [ -n "$(echo "$GAPS" | tr -d '[:space:]')" ]; then
    echo "agent_boundary: NOT separated:" >&2
    echo "$GAPS" | sed '/^$/d; s/^/  /' >&2
    exit 1
fi
echo "agent_boundary: $AGENT_USER separated from the token, keys, settings and record under $WORK and from /home/fabric"
