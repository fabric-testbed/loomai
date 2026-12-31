#!/bin/bash
# Entrypoint: fix volume ownership then start supervisord.
# Runs as root so it can chown the mounted volume, then supervisord
# launches backend and nginx as the fabric user.
if [ "${LOOMAI_AGENT_BOUNDARY:-}" = "1" ]; then
    # Never change a link's owner: chown -R would make a link the agent
    # planted look like one of fabric's own (app.agent_boundary)
    # nor an agent's file: fabric's ownership must keep meaning "fabric wrote it"
    find /home/fabric/work -xdev ! -type l ! -user "${LOOMAI_AGENT_USER:-agent}" \
        -exec chown fabric:fabric {} + 2>/dev/null || true
else
    chown -R fabric:fabric /home/fabric/work 2>/dev/null || true
fi

# Root-run steps in this script inherit HOME=/home/fabric, so anything that
# touches ~/.cache leaves it root-owned and user processes (matplotlib, pip)
# then fail with "Permission denied: /home/fabric/.cache/...". Keep it
# fabric-owned. MPLCONFIGDIR is also pointed under the storage mount (see
# Dockerfile) so the matplotlib cache survives pod restarts.
mkdir -p /home/fabric/.cache
chown -R fabric:fabric /home/fabric/.cache 2>/dev/null || true

# JupyterLab runs as fabric. With an empty token any local process, a coding
# agent running as another user included, could start a kernel or terminal on
# it with the backend's authority (WARP spec 05 A2.6). Give it a fresh random
# token on every start, readable only by fabric: JupyterLab reads it into
# JUPYTER_TOKEN (never the command line, which /proc shows to everyone), nginx
# adds it to every request it proxies to JupyterLab (the browser never sees
# it), and the backend reads it for its own calls (app/jupyter_auth.py).
JUPYTER_TOKEN_FILE=/etc/loomai/jupyter-token
install -d -m 0700 -o fabric -g fabric /etc/loomai
(
    umask 077
    python3 -c 'import secrets; print(secrets.token_hex(32))' > "$JUPYTER_TOKEN_FILE"
    printf 'proxy_set_header Authorization "token %s";\n' "$(cat "$JUPYTER_TOKEN_FILE")" \
        > /etc/nginx/loomai-jupyter-auth.conf
)
chown fabric:fabric "$JUPYTER_TOKEN_FILE" /etc/nginx/loomai-jupyter-auth.conf
chmod 600 "$JUPYTER_TOKEN_FILE" /etc/nginx/loomai-jupyter-auth.conf

# Credential boundary (WARP spec 05 A2.6), off unless LOOMAI_AGENT_BOUNDARY=1:
# coding agents run as the `agent` user, locked out of the token, keys,
# settings and record. The backend runs with umask 077 so what it creates
# outside the shared workspace's default ACL (a new user's settings, say) is
# private from the start, not only after the next restart.
if [ "${LOOMAI_AGENT_BOUNDARY:-}" = "1" ]; then
    if /app/scripts/agent_boundary.sh; then
        grep -q '^umask=077' /etc/supervisor/conf.d/fabric-webui.conf || \
            sed -i '/^\[program:backend\]/a umask=077' /etc/supervisor/conf.d/fabric-webui.conf
        # Judge each request by its real transport peer: uvicorn otherwise
        # replaces a loopback client with whatever X-Forwarded-For says, and
        # an agent could pass for an outside person (app.peer_identity)
        sed -i '/^command=uvicorn app.main:app/{/--no-proxy-headers/!s/$/ --no-proxy-headers/}' \
            /etc/supervisor/conf.d/fabric-webui.conf
    else
        # Asked for and not set up: do not start with agents able to reach
        # the token (the backend also refuses to launch agents then)
        echo "==> agent_boundary.sh failed; refusing to start with LOOMAI_AGENT_BOUNDARY=1" >&2
        exit 1
    fi
fi

# If LOOMAI_BASE_PATH is set (K8s sub-path deployment), rewrite all asset
# references in HTML and JS files to use the sub-path prefix, and generate
# an nginx config that serves under the base path.
if [ -n "$LOOMAI_BASE_PATH" ]; then
    echo "window.__LOOMAI_BASE_PATH = '${LOOMAI_BASE_PATH}';" > /usr/share/nginx/html/env-config.js
    # Coding agents are offered on the hub only behind the credential boundary.
    # Reaching this line with it requested means agent_boundary.sh passed (above).
    if [ "${LOOMAI_AGENT_BOUNDARY:-}" = "1" ]; then
        echo "window.__LOOMAI_AGENT_BOUNDARY = true;" >> /usr/share/nginx/html/env-config.js
    fi

    # Rewrite /_next/ references in HTML and JS files to use the sub-path.
    # This ensures the browser fetches assets through /user/{uuid}/_next/...
    # which CHP routes to this pod.
    find /usr/share/nginx/html \( -name '*.html' -o -name '*.js' \) -exec sed -i \
        "s|/_next/|${LOOMAI_BASE_PATH}/_next/|g" \
        {} +

    # Also fix icon and env-config paths in HTML
    find /usr/share/nginx/html -name '*.html' -exec sed -i \
        -e "s|href=\"/icon|href=\"${LOOMAI_BASE_PATH}/icon|g" \
        -e "s|src=\"/env-config.js\"|src=\"${LOOMAI_BASE_PATH}/env-config.js\"|g" \
        {} +

    # Extract the username (UUID) from LOOMAI_BASE_PATH (/user/{uuid})
    LOOMAI_USER=$(echo "$LOOMAI_BASE_PATH" | sed 's|^/user/||')
    # Hub internal URL for auth subrequests (default to K8s service name)
    LOOMAI_HUB="${LOOMAI_HUB_URL:-http://loomai-hub:8081}"

    # Rewrite nginx config for sub-path routing with auth
    cat > /etc/nginx/conf.d/default.conf <<NGINX
map \$http_upgrade \$connection_upgrade {
    default upgrade;
    ''      close;
}

server {
    listen 3000;
    root /usr/share/nginx/html;
    index index.html;

    client_max_body_size 500m;
    # nginx runs non-root (fabric) here too, so buffer request bodies under the
    # writable user-storage mount instead of the default /var/lib/nginx/body —
    # otherwise large uploads / Jupyter saves fail with permission errors. Must
    # match scripts/ensure-nginx-upload-temp.sh (run at startup).
    client_body_temp_path /home/fabric/work/.nginx-client-body 1 2;
    client_body_timeout 300s;

    # --- Auth subrequest: validates session cookie via hub ---
    location = /_auth_check {
        internal;
        proxy_pass ${LOOMAI_HUB}/hub/api/auth/check?user=${LOOMAI_USER};
        proxy_pass_request_body off;
        proxy_set_header Content-Length "";
        proxy_set_header X-Original-URI \$request_uri;
        proxy_set_header Cookie \$http_cookie;
        proxy_connect_timeout 5s;
        proxy_read_timeout 5s;
    }

    # On 401 (no session) redirect to hub login
    error_page 401 = @login_redirect;
    location @login_redirect {
        return 302 /hub/login;
    }

    # Serve the app under the base path (CHP routes /user/{uuid}/* here)
    # Rewrite strips the base path so root-relative files resolve correctly.
    location ${LOOMAI_BASE_PATH}/ {
        auth_request /_auth_check;
        rewrite ^${LOOMAI_BASE_PATH}/(.*)\$ /\$1 break;
        root /usr/share/nginx/html;
        try_files \$uri \$uri/ /index.html;
    }

    location ${LOOMAI_BASE_PATH}/api/ {
        auth_request /_auth_check;
        proxy_pass http://127.0.0.1:8000/api/;
        proxy_set_header Host \$http_host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-LoomAI-Peer \$remote_addr:\$remote_port;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
        proxy_read_timeout 300s;
        proxy_send_timeout 300s;
    }

    location ${LOOMAI_BASE_PATH}/jupyter/ {
        auth_request /_auth_check;
        set \$jupyter_upstream http://127.0.0.1:8889;
        proxy_pass \$jupyter_upstream;
        include /etc/nginx/loomai-jupyter-auth.conf;
        proxy_http_version 1.1;
        proxy_set_header Upgrade \$http_upgrade;
        proxy_set_header Connection \$connection_upgrade;
        proxy_set_header Host \$http_host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-LoomAI-Peer \$remote_addr:\$remote_port;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
        proxy_read_timeout 604800s;
        proxy_send_timeout 604800s;
        proxy_buffering off;
    }

    location ${LOOMAI_BASE_PATH}/aider/ {
        auth_request /_auth_check;
        proxy_pass http://127.0.0.1:9197/;
        proxy_http_version 1.1;
        proxy_set_header Upgrade \$http_upgrade;
        proxy_set_header Connection \$connection_upgrade;
        proxy_set_header Host \$http_host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-LoomAI-Peer \$remote_addr:\$remote_port;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
        proxy_read_timeout 604800s;
        proxy_send_timeout 604800s;
        proxy_buffering off;
    }

    location ${LOOMAI_BASE_PATH}/opencode/ {
        auth_request /_auth_check;
        proxy_pass http://127.0.0.1:9198/;
        proxy_http_version 1.1;
        proxy_set_header Upgrade \$http_upgrade;
        proxy_set_header Connection \$connection_upgrade;
        proxy_set_header Host \$http_host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-LoomAI-Peer \$remote_addr:\$remote_port;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
        proxy_read_timeout 604800s;
        proxy_send_timeout 604800s;
        proxy_buffering off;
    }

    location ~ ^${LOOMAI_BASE_PATH}/tunnel/(91[0-9][0-9])/(.*) {
        auth_request /_auth_check;
        proxy_pass http://127.0.0.1:\$1/\$2\$is_args\$args;
        proxy_http_version 1.1;
        proxy_set_header Upgrade \$http_upgrade;
        proxy_set_header Connection \$connection_upgrade;
        proxy_set_header Host \$http_host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-LoomAI-Peer \$remote_addr:\$remote_port;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
        proxy_read_timeout 604800s;
        proxy_send_timeout 604800s;
        proxy_buffering off;
    }

    location ${LOOMAI_BASE_PATH}/ws/ {
        auth_request /_auth_check;
        proxy_pass http://127.0.0.1:8000/ws/;
        proxy_http_version 1.1;
        proxy_set_header Upgrade \$http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_set_header Host \$http_host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-LoomAI-Peer \$remote_addr:\$remote_port;
        proxy_read_timeout 604800s;
        proxy_send_timeout 604800s;
        proxy_buffering off;
    }

    # Fallbacks for root-path requests (favicon, env-config)
    location /env-config.js {
        alias /usr/share/nginx/html/env-config.js;
    }

    location /icon.svg {
        alias /usr/share/nginx/html/icon.svg;
    }
}
NGINX
fi

# If CILogon refresh token is injected via env var (K8s hub), write the token
# file and run FABlib to configure credentials. Only overwrite if the existing
# token is expired or missing.
if [ -n "$CILOGON_REFRESH_TOKEN" ]; then
    export FABRIC_TOKEN_LOCATION=/home/fabric/work/fabric_config/id_token.json

    su -c 'python3 -c "
import json, os, time, base64

token_file = os.environ.get(\"FABRIC_TOKEN_LOCATION\", \"/home/fabric/work/fabric_config/id_token.json\")
os.makedirs(os.path.dirname(token_file), exist_ok=True)
refresh_token = os.environ[\"CILOGON_REFRESH_TOKEN\"]

# Check if existing token file has a valid (non-expired) id_token
needs_update = True
if os.path.exists(token_file):
    try:
        with open(token_file) as f:
            existing = json.load(f)
        id_tok = existing.get(\"id_token\", \"\")
        if id_tok:
            payload = id_tok.split(\".\")[1]
            payload += \"=\" * (4 - len(payload) % 4)
            claims = json.loads(base64.urlsafe_b64decode(payload))
            if claims.get(\"exp\", 0) > time.time():
                needs_update = False
                print(\"FABlib: existing id_token still valid, skipping update\")
    except Exception:
        pass  # missing, corrupt, or no id_token — update

if needs_update:
    # Write the refresh token; FABlib verify_and_configure will use it to obtain a fresh id_token
    with open(token_file, \"w\") as f:
        json.dump({\"refresh_token\": refresh_token}, f)
    os.chmod(token_file, 0o600)
    print(\"FABlib: wrote refresh token to id_token.json\")

# Auto-set project_id from FABRIC_PROJECT_ID env var (injected by hub authenticator)
storage_dir = os.environ.get(\"FABRIC_STORAGE_DIR\", \"/home/fabric/work\")
settings_file = os.path.join(storage_dir, \".loomai\", \"settings.json\")
fabric_rc_file = os.path.join(storage_dir, \"fabric_config\", \"fabric_rc\")
hub_project_id = os.environ.get(\"FABRIC_PROJECT_ID\", \"\")

settings = {}
if os.path.exists(settings_file):
    try:
        with open(settings_file) as f:
            settings = json.load(f)
    except Exception:
        pass

current_project = settings.get(\"fabric\", {}).get(\"project_id\", \"\")

# A saved project can stop being usable: the hub marks the projects the Core
# API reports inactive. The Credential Manager refuses tokens for those, and
# every refused refresh also spends the single-use refresh token, so the saved
# project must be replaced BEFORE the first refresh.
inactive_projects = set()
confirmed_projects = []
unknown_projects = []
try:
    for p in json.loads(os.environ.get(\"FABRIC_PROJECTS_JSON\") or \"[]\"):
        if not isinstance(p, dict) or not p.get(\"uuid\"):
            continue
        if p.get(\"active\") is False:
            inactive_projects.add(p[\"uuid\"])
        elif p.get(\"active\") is True:
            confirmed_projects.append(p[\"uuid\"])
        else:
            unknown_projects.append(p[\"uuid\"])
except Exception:
    inactive_projects = set()
    confirmed_projects = []
    unknown_projects = []
# Confirmed active first, then those whose status the hub could not check.
usable_projects = confirmed_projects + unknown_projects
no_usable_project = False
if hub_project_id in inactive_projects:
    hub_project_id = \"\"
if not hub_project_id and usable_projects:
    # The hub named no (usable) project but listed others: take one of those.
    hub_project_id = usable_projects[0]
if current_project in inactive_projects:
    if hub_project_id:
        print(f\"FABlib: saved project_id {current_project} is no longer active; switching to {hub_project_id}\")
    else:
        # Nothing to switch to. Do not leave the inactive project configured,
        # and do not spend the refresh token on a request that must fail.
        print(f\"FABlib: saved project_id {current_project} is no longer active and no active project is available; clearing it\")
        no_usable_project = True
        os.environ.pop(\"FABRIC_PROJECT_ID\", None)
        settings.setdefault(\"fabric\", {})[\"project_id\"] = \"\"
        with open(settings_file, \"w\") as f:
            json.dump(settings, f, indent=2)
        if os.path.exists(fabric_rc_file):
            with open(fabric_rc_file) as f:
                rc_lines = [l for l in f.readlines() if not l.startswith(\"export FABRIC_PROJECT_ID=\")]
            with open(fabric_rc_file, \"w\") as f:
                f.writelines(rc_lines)
    current_project = \"\"
if not current_project and not hub_project_id and inactive_projects and not usable_projects:
    # First launch (or just cleared) and every project the hub knows of is
    # inactive: there is nothing a token could be issued for.
    no_usable_project = True
    os.environ.pop(\"FABRIC_PROJECT_ID\", None)

if not current_project and hub_project_id:
    # First launch — use the project_id injected by the hub authenticator
    settings.setdefault(\"fabric\", {})[\"project_id\"] = hub_project_id
    os.makedirs(os.path.dirname(settings_file), exist_ok=True)
    with open(settings_file, \"w\") as f:
        json.dump(settings, f, indent=2)

    # Update fabric_rc
    if os.path.exists(fabric_rc_file):
        with open(fabric_rc_file) as f:
            rc_lines = f.readlines()
        found = False
        for i, line in enumerate(rc_lines):
            if line.startswith(\"export FABRIC_PROJECT_ID=\"):
                rc_lines[i] = f\"export FABRIC_PROJECT_ID={hub_project_id}\\n\"
                found = True
                break
        if not found:
            rc_lines.append(f\"export FABRIC_PROJECT_ID={hub_project_id}\\n\")
        with open(fabric_rc_file, \"w\") as f:
            f.writelines(rc_lines)

    print(f\"FABlib: set project_id from hub: {hub_project_id}\")
elif current_project:
    # Returning user — ensure env var matches persisted setting
    os.environ[\"FABRIC_PROJECT_ID\"] = current_project
    print(f\"FABlib: using existing project_id {current_project}\")

# Auto-set bastion_username from FABRIC_BASTION_LOGIN env var (injected by hub)
hub_bastion_login = os.environ.get(\"FABRIC_BASTION_LOGIN\", \"\")
current_bastion = settings.get(\"fabric\", {}).get(\"bastion_username\", \"\")
if not current_bastion and hub_bastion_login:
    settings.setdefault(\"fabric\", {})[\"bastion_username\"] = hub_bastion_login
    os.makedirs(os.path.dirname(settings_file), exist_ok=True)
    with open(settings_file, \"w\") as f:
        json.dump(settings, f, indent=2)

    # Update fabric_rc
    if os.path.exists(fabric_rc_file):
        with open(fabric_rc_file) as f:
            rc_lines = f.readlines()
        found = False
        for i, line in enumerate(rc_lines):
            if line.startswith(\"export FABRIC_BASTION_USERNAME=\"):
                rc_lines[i] = f\"export FABRIC_BASTION_USERNAME={hub_bastion_login}\\n\"
                found = True
                break
        if not found:
            rc_lines.append(f\"export FABRIC_BASTION_USERNAME={hub_bastion_login}\\n\")
        with open(fabric_rc_file, \"w\") as f:
            f.writelines(rc_lines)

    print(f\"FABlib: set bastion_username from hub: {hub_bastion_login}\")
elif current_bastion:
    print(f\"FABlib: using existing bastion_username {current_bastion}\")

if no_usable_project:
    print(\"WARN: FABlib not configured: none of your FABRIC projects is active\")
else:
    try:
        from fabrictestbed_extensions.fablib.fablib import FablibManager as fablib_manager
        fablib = fablib_manager()
        fablib.verify_and_configure()
        print(\"FABlib: verify_and_configure completed successfully\")
        fablib.save_config()
        print(\"FABlib: save_config completed\")
    except Exception as e:
        print(f\"WARN: FABlib verify_and_configure/save_config failed: {e}\")

# Ensure id_token.json is valid JSON (FABlib may produce concatenated output)
try:
    with open(token_file) as f:
        raw = f.read().strip()
    # Try normal parse first
    try:
        json.loads(raw)
    except json.JSONDecodeError:
        # Find the last complete JSON object (FABlib appends a second one)
        decoder = json.JSONDecoder()
        pos = 0
        last_obj = None
        while pos < len(raw):
            try:
                obj, end = decoder.raw_decode(raw, pos)
                last_obj = obj
                pos = end
            except json.JSONDecodeError:
                pos += 1
        if last_obj is not None:
            with open(token_file, \"w\") as f:
                json.dump(last_obj, f, indent=2)
            os.chmod(token_file, 0o600)
            print(\"FABlib: fixed concatenated JSON in id_token.json\")
except Exception as e:
    print(f\"WARN: token file validation failed: {e}\")
"' fabric
fi

# ---------------------------------------------------------------------------
# Standalone Docker password protection
# ---------------------------------------------------------------------------
# Skip auth setup in K8s mode (Hub handles authentication)
if [ -z "$LOOMAI_BASE_PATH" ] && [ "$LOOMAI_NO_AUTH" != "1" ]; then
    export LOOMAI_AUTH_ENABLED=1
    HASH_FILE="${FABRIC_STORAGE_DIR:-/home/fabric/work}/.loomai/password_hash"

    if [ -n "$LOOMAI_PASSWORD" ]; then
        # User-supplied password — write bcrypt hash
        python3 -c "
import bcrypt, os, sys
password = sys.argv[1]
path = sys.argv[2]
os.makedirs(os.path.dirname(path), exist_ok=True)
hashed = bcrypt.hashpw(password.encode(), bcrypt.gensalt())
with open(path, 'wb') as f:
    f.write(hashed)
os.chmod(path, 0o600)
" "$LOOMAI_PASSWORD" "$HASH_FILE"
        chown fabric:fabric "$(dirname "$HASH_FILE")" "$HASH_FILE" 2>/dev/null || true
        echo "=========================================="
        echo "  LoomAI password set from LOOMAI_PASSWORD"
        echo "=========================================="
    elif [ -f "$HASH_FILE" ]; then
        # Existing hash file — reuse stored password
        echo "=========================================="
        echo "  LoomAI: Using existing password"
        echo "=========================================="
    else
        # Generate random password
        GENERATED_PASSWORD=$(python3 -c "import secrets; print(secrets.token_urlsafe(16))")
        python3 -c "
import bcrypt, os, sys
password = sys.argv[1]
path = sys.argv[2]
os.makedirs(os.path.dirname(path), exist_ok=True)
hashed = bcrypt.hashpw(password.encode(), bcrypt.gensalt())
with open(path, 'wb') as f:
    f.write(hashed)
os.chmod(path, 0o600)
" "$GENERATED_PASSWORD" "$HASH_FILE"
        chown fabric:fabric "$(dirname "$HASH_FILE")" "$HASH_FILE" 2>/dev/null || true
        echo "=========================================="
        echo "  LoomAI password: ${GENERATED_PASSWORD}"
        echo "  Save this password — it won't be shown again"
        echo "  (Set LOOMAI_PASSWORD env var to use your own)"
        echo "=========================================="
    fi
fi

# ---------------------------------------------------------------------------
# Add JupyterLab to supervisord so it auto-restarts on crash
# ---------------------------------------------------------------------------
# JUPYTER_IP controls the bind address. The combined standalone image runs
# nginx alongside JupyterLab and gates /jupyter/ with auth_request, so JupyterLab
# binds to loopback and is only reachable through nginx. K8s keeps 0.0.0.0
# (behavior unchanged — the Hub gates access and 8889 is never exposed), and the
# split source build keeps 0.0.0.0 so its separate nginx container can reach it.
if [ -n "$LOOMAI_BASE_PATH" ]; then
    JUPYTER_BASE_URL="${LOOMAI_BASE_PATH}/jupyter/"
    JUPYTER_IP="0.0.0.0"
elif [ "$LOOMAI_COMBINED_IMAGE" = "1" ]; then
    JUPYTER_BASE_URL="/jupyter/"
    JUPYTER_IP="127.0.0.1"
else
    JUPYTER_BASE_URL="/jupyter/"
    JUPYTER_IP="0.0.0.0"
fi

# Drop the JupyterLab launch into a small wrapper so we don't have to fight
# supervisord's whitespace-based arg splitting (which broke the inline
# --ServerApp.terminado_settings={'shell_command': ['/bin/bash']} arg by
# splitting it into multiple positional values).
cat > /usr/local/bin/start-jupyterlab.sh <<JLAUNCH
#!/bin/bash
set -e
# Put lazily-installed AI-tool binaries (codex, claude, aider, opencode, …) on
# PATH so JupyterLab terminals and notebook shell-outs (!codex) find them by
# name — matches the PATH LoomAI's own terminal injects via get_tool_env().
# Non-existent dirs are harmless (tools install on first use).
JL_STORAGE="\${FABRIC_STORAGE_DIR:-/home/fabric/work}"
export PATH="\$JL_STORAGE/.ai-tools/venv/bin:\$JL_STORAGE/.ai-tools/npm/bin:\$HOME/.local/bin:\$PATH"
# The token goes in the environment, never on the command line
# With a token, also turn off jupyter_server_mcp (a Jupyter AI dependency): it
# serves notebook tools, running code included, on localhost:3001 with no
# authentication, outside the token (backend/app/jupyter_auth.py)
# With the agent boundary on, also turn off the Jupyter AI personas: they start
# coding agents as fabric, outside the boundary (WARP spec 05 A2.6).
TOKEN_ARGS=(--ServerApp.token=)
EXT_OFF=""
if [ -s ${JUPYTER_TOKEN_FILE} ]; then
    export JUPYTER_TOKEN="\$(cat ${JUPYTER_TOKEN_FILE})"
    TOKEN_ARGS=()
    EXT_OFF="'jupyter_server_mcp': False"
fi
if [ "\${LOOMAI_AGENT_BOUNDARY:-}" = "1" ]; then
    EXT_OFF="\${EXT_OFF:+\$EXT_OFF, }'jupyter_ai_persona_manager': False, 'jupyter_ai_acp_client': False"
fi
if [ -n "\$EXT_OFF" ]; then
    TOKEN_ARGS+=("--ServerApp.jpserver_extensions={\$EXT_OFF}")
fi
exec jupyter lab \\
    --no-browser \\
    --ip=${JUPYTER_IP} \\
    --port=8889 \\
    "\${TOKEN_ARGS[@]}" \\
    --ServerApp.password= \\
    --ServerApp.disable_check_xsrf=True \\
    --ServerApp.allow_origin='*' \\
    --ServerApp.allow_remote_access=True \\
    --ServerApp.base_url="${JUPYTER_BASE_URL}" \\
    --ServerApp.root_dir=/home/fabric/work \\
    --ServerApp.terminado_settings="{'shell_command': ['/bin/bash']}"
JLAUNCH
chmod +x /usr/local/bin/start-jupyterlab.sh

cat >> /etc/supervisor/conf.d/fabric-webui.conf <<JLAB

[program:jupyterlab]
command=/usr/local/bin/start-jupyterlab.sh
directory=/home/fabric/work
user=fabric
autostart=true
autorestart=true
startretries=5
startsecs=10
stdout_logfile=/dev/stdout
stdout_logfile_maxbytes=0
stderr_logfile=/dev/stderr
stderr_logfile_maxbytes=0
JLAB

# Ensure nginx has a writable client-body temp dir under the storage mount
# before it starts (non-root nginx can't use the default /var/lib/nginx/body,
# which breaks large uploads and Jupyter saves).
if [ -x /app/scripts/ensure-nginx-upload-temp.sh ]; then
    /app/scripts/ensure-nginx-upload-temp.sh || true
fi

exec supervisord -c /etc/supervisor/supervisord.conf
