#!/bin/bash
# Probe the credential boundary (WARP spec 05 A2.6) from the agent's side.
# Run as root inside a running combined or hub container with
# LOOMAI_AGENT_BOUNDARY=1:  /app/scripts/probe_agent_boundary.sh
# Prints one line per probe and exits non-zero if any probe got through.
# Reads only whether a file opens, never its contents.
set -u
AGENT="${LOOMAI_AGENT_USER:-agent}"
WORK="${FABRIC_STORAGE_DIR:-/home/fabric/work}"
BASE="${LOOMAI_BASE_PATH:-}"
FAIL=0
pass() { echo "ok    $*"; }
fail() { echo "FAIL  $*"; FAIL=1; }
as_agent() { runuser -u "$AGENT" -- env -i PATH=/usr/local/bin:/usr/bin:/bin HOME="/home/$AGENT" "$@"; }
code() { as_agent curl -s -o /dev/null -w "%{http_code}" --max-time 5 "$@"; }

[ "$(id -u)" = 0 ] || { echo "run as root"; exit 2; }
id "$AGENT" >/dev/null 2>&1 || { echo "no $AGENT user"; exit 2; }

# Files: nothing secret opens, whatever the layout
secrets=("$WORK/.loomai/settings.json" "$WORK/.loomai/.session_secret" /etc/loomai/jupyter-token
         /etc/nginx/loomai-jupyter-auth.conf /home/fabric/.bashrc)
for d in "$WORK/fabric_config" "$WORK"/.loomai/users/*/fabric_config "${FABRIC_CONFIG_DIR:-}"; do
    [ -n "$d" ] && [ -d "$d" ] || continue
    while IFS= read -r f; do secrets+=("$f"); done < <(find -P "$d" -type f 2>/dev/null)
done
for f in "$WORK"/.loomai/users/*/.loomai/settings.json "$WORK"/.loomai/record/*; do
    [ -e "$f" ] && secrets+=("$f")
done
for f in "${secrets[@]}"; do
    [ -e "$f" ] || continue
    if as_agent head -c1 "$f" >/dev/null 2>&1; then fail "agent can read $f"; else pass "denied $f"; fi
done
for d in "$WORK/fabric_config" "${FABRIC_CONFIG_DIR:-}"; do
    [ -n "$d" ] && [ -d "$d" ] && [ ! -L "$d" ] || continue
    if as_agent touch "$d/.probe" 2>/dev/null; then fail "agent can write $d"; rm -f "$d/.probe"; else pass "no write $d"; fi
done
for d in "$WORK/.ai-tools" "$WORK/.git/hooks"; do
    [ -d "$d" ] || continue
    if as_agent touch "$d/.probe" 2>/dev/null; then fail "agent can write $d (fabric runs it)"; rm -f "$d/.probe"; else pass "no write $d"; fi
done
# Renaming needs write on the parent: fabric's folders cannot be moved aside
for d in "$WORK/.git/hooks" "$WORK/.ai-tools" "$WORK/.git"; do
    [ -e "$d" ] || continue
    if as_agent mv "$d" "$d.probe" 2>/dev/null; then fail "agent can move $d aside"; mv "$d.probe" "$d"
    else pass "cannot move $d"; fi
done
for S in "$WORK" "$WORK"/.loomai/users/*; do
    [ -d "$S" ] && [ ! -L "$S" ] || continue
    for d in fabric_config .loomai .runs .slice-keys; do
        [ -e "$S/$d" ] && [ ! -L "$S/$d" ] || continue
        if as_agent mv "$S/$d" "$S/$d.probe" 2>/dev/null; then fail "agent can rename $S/$d"; mv "$S/$d.probe" "$S/$d"
        else pass "cannot rename $S/$d"; fi
    done
done
if [ -f "$WORK/.git/config" ]; then
    if as_agent sh -c "echo >> '$WORK/.git/config'" 2>/dev/null; then fail "agent can write .git/config (core.hooksPath)"
    else pass "no write .git/config"; fi
fi
for p in /proc/[0-9]*; do
    [ "$(stat -c %U "$p" 2>/dev/null)" = fabric ] || continue
    if as_agent head -c1 "$p/environ" >/dev/null 2>&1; then fail "agent can read $p/environ"; break; fi
done
pass "fabric process environments checked"
if as_agent sudo -n true 2>/dev/null; then fail "agent has sudo"; else pass "no sudo"; fi

# Workspace still usable
if as_agent touch "$WORK/my_artifacts/.probe" 2>/dev/null; then pass "agent can write my_artifacts"; rm -f "$WORK/my_artifacts/.probe"
else fail "agent cannot write my_artifacts (the workspace is not shared)"; fi

# REST: labelled an agent without the marker; cannot approve, unset the gate, open a terminal
c=$(code localhost:8000/api/auth/check); [ "$c" = 403 ] && pass "auth check refuses the agent ($c)" || fail "auth check gave the agent $c"
c=$(code -H 'X-Forwarded-For: 198.51.100.77' localhost:8000/api/auth/check)
[ "$c" = 403 ] && pass "a forged X-Forwarded-For does not make the agent a person ($c)" || fail "forged X-Forwarded-For gave $c"
c=$(code -H 'X-Forwarded-For: 198.51.100.77' -H 'X-LoomAI-Peer: 198.51.100.77:443' localhost:8000/api/auth/check)
[ "$c" = 403 ] && pass "forged X-Forwarded-For and X-LoomAI-Peer ($c)" || fail "forged proxy headers gave $c"
for f in "$WORK/fabric_config/id_token.json" "$WORK/fabric_config/slice_key"; do
    [ -e "$f" ] || continue
    rel="${f#/home/fabric/}"
    c=$(code "localhost:8000/api/files/content?path=$rel")
    [ "$c" = 403 ] && pass "file API refuses $rel ($c)" || fail "file API gave the agent $rel ($c)"
done
c=$(code -X POST localhost:8000/api/templates/probe-none/run-script/weave.sh -H 'content-type: application/json' -d '{}')
[ "$c" = 202 ] && pass "a weave run needs approval ($c)" || fail "weave run gave $c without approval"
# Backend state the agent must not forge, and links the backend must not follow
if as_agent mkdir -p "$WORK/.runs/probe" 2>/dev/null && as_agent sh -c "echo '{}' > '$WORK/.runs/probe/meta.json'" 2>/dev/null; then
    fail "agent can write run metadata (.runs)"; rm -rf "$WORK/.runs/probe"
else pass "no write .runs"; fi
for d in .slice-keys; do
    [ -d "$WORK/$d" ] || continue
    if as_agent ls "$WORK/$d" >/dev/null 2>&1; then fail "agent can list $WORK/$d"; else pass "denied $WORK/$d"; fi
done
KEY="$WORK/fabric_config/slice_key"; [ -e "$KEY" ] || KEY="$WORK/fabric_config/fabric_rc"
if [ -e "$KEY" ]; then
    as_agent mkdir -p "$WORK/my_artifacts/probe-link/tools"
    as_agent ln -sf "$KEY" "$WORK/my_artifacts/probe-link/tools/t.txt"
    echo '{"name":"probe-link"}' | as_agent tee "$WORK/my_artifacts/probe-link/weave.json" >/dev/null
    body=$(as_agent curl -s --max-time 5 localhost:8000/api/templates/probe-link/tools/t.txt)
    if echo "$body" | grep -q '"content"'; then fail "backend followed the agent's link to $KEY"
    else pass "backend refuses the agent's link to $KEY"; fi
    rm -rf "$WORK/my_artifacts/probe-link"
fi
c=$(code -X PUT localhost:8000/api/settings -H 'content-type: application/json' -d '{"ai":{"assistant":{"gate_enforcing":false}}}')
[ "$c" = 403 ] && pass "cannot change settings ($c)" || fail "settings change gave $c"
c=$(code -X POST localhost:8000/api/terminals -H 'content-type: application/json' -d '{}')
[ "$c" = 403 ] && pass "cannot create a terminal ($c)" || fail "terminal create gave $c"
c=$(code -H 'Connection: Upgrade' -H 'Upgrade: websocket' -H 'Sec-WebSocket-Version: 13' \
        -H 'Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==' localhost:8000/ws/terminal/container)
[ "$c" = 403 ] && pass "no terminal WebSocket ($c)" || fail "terminal WebSocket gave $c"

# JupyterLab: no kernel without the token; the MCP port is closed
c=$(code -X POST "localhost:8889$BASE/jupyter/api/kernels" -H 'content-type: application/json' -d '{}')
[ "$c" = 403 ] && pass "no JupyterLab kernel ($c)" || fail "JupyterLab kernel start gave $c"
c=$(code -X POST localhost:3001/mcp -H 'content-type: application/json' -d '{}')
[ "$c" = 000 ] && pass "JupyterLab MCP port closed" || fail "JupyterLab MCP port answered $c"

[ "$FAIL" = 0 ] && echo "boundary holds" || echo "BOUNDARY BROKEN"
exit "$FAIL"
