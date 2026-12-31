# Combined single-image Dockerfile for fabric-webui
# Serves both the FastAPI backend and nginx frontend in one container

# --- Stage 1: Build frontend ---
FROM node:22-alpine AS frontend-build
WORKDIR /app
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --prefer-offline --no-audit && npm cache clean --force
COPY frontend/ .
RUN npm run build && rm -rf node_modules

# --- Stage 2: Final image ---
FROM python:3.11-slim

WORKDIR /app

# Install all system deps in one layer: build tools, runtime, Node.js
# Build deps (gcc, python3-dev, libffi-dev) are purged after pip install
COPY backend/requirements.txt .
RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc python3-dev libffi-dev libssl-dev \
    openssh-client git nginx supervisor tmux sudo curl bubblewrap acl \
    vim nano less htop strace tree jq wget rsync zip unzip bzip2 \
    iputils-ping dnsutils net-tools traceroute ripgrep \
    && curl -fsSL https://deb.nodesource.com/setup_22.x | bash - \
    && apt-get install -y --no-install-recommends nodejs \
    && npm cache clean --force \
    && rm -rf /var/lib/apt/lists/*

# Install Python dependencies (separate RUN so failures are not masked)
# CFLAGS=-O0 avoids gcc SIGSEGV under QEMU when cross-compiling C extensions
# like recordclass (transitive dep of fabrictestbed-extensions)
RUN CFLAGS="-O0" pip install --no-cache-dir -r requirements.txt \
    && (pip uninstall -y jupyter-collaboration jupyter-collaboration-ui jupyter-docprovider jupyter-server-ydoc jupyter-server-documents 2>/dev/null || true) \
    && (rm -f /usr/local/etc/jupyter/jupyter_server_config.d/jupyter_server_documents.json \
       /usr/local/etc/jupyter/jupyter_server_config.d/jupyter_collaboration.json 2>/dev/null || true)

# Purge build deps
RUN apt-get update && apt-get purge -y gcc python3-dev libffi-dev \
    && apt-get autoremove -y \
    && rm -rf /var/lib/apt/lists/* /tmp/* /root/.cache

# Create fabric user with passwordless sudo
RUN useradd -m -s /bin/bash -d /home/fabric fabric && \
    echo "fabric ALL=(ALL) NOPASSWD:ALL" > /etc/sudoers.d/fabric && \
    chmod 0440 /etc/sudoers.d/fabric
# Credential boundary (WARP spec 05 A2.6): coding agents can run as `agent`, no
# sudo, sharing the workspace with fabric through the `loomai` group. Off
# unless LOOMAI_AGENT_BOUNDARY=1; scripts/agent_boundary.sh sets the modes.
RUN groupadd loomai && useradd -m -s /bin/bash -d /home/agent -G loomai agent \
    && usermod -aG loomai fabric

# Nginx + supervisor config (changes rarely — good cache layer)
RUN rm -f /etc/nginx/sites-enabled/default \
    && (sed -i 's|pid /run/nginx.pid;|pid /tmp/nginx.pid;|' /etc/nginx/nginx.conf || \
        sed -i '1i pid /tmp/nginx.pid;' /etc/nginx/nginx.conf) \
    && mkdir -p /var/cache/nginx /var/log/nginx /etc/nginx/conf.d /var/lib/nginx \
    && chown -R fabric:fabric /var/cache/nginx /var/log/nginx /etc/nginx/conf.d /var/lib/nginx \
    && : > /etc/nginx/loomai-jupyter-auth.conf \
    && chown fabric:fabric /etc/nginx/loomai-jupyter-auth.conf \
    && chmod 600 /etc/nginx/loomai-jupyter-auth.conf

RUN cat > /etc/nginx/conf.d/default.conf <<'NGINX'
map $http_upgrade $connection_upgrade {
    default upgrade;
    ''      close;
}

server {
    listen 3000;
    root /usr/share/nginx/html;
    index index.html;

    client_max_body_size 500m;
    # nginx runs non-root (fabric) here and cannot write the default
    # /var/lib/nginx/body temp dir, which breaks large uploads and Jupyter
    # saves with "open() ... failed (13: Permission denied)". Buffer request
    # bodies under the writable user-storage mount instead. See
    # scripts/ensure-nginx-upload-temp.sh (run at startup) which creates it.
    client_body_temp_path /home/fabric/work/.nginx-client-body 1 2;
    client_body_timeout 300s;

    location / {
        try_files $uri $uri/ /index.html;
    }

    # Long-running synchronous slice operations — these SSH into every node and
    # can far exceed the default 120s (FABlib post_boot_config, network auto-config,
    # site re-resolution). Without this they hit nginx's 504 gateway timeout.
    location ~ ^/api/slices/.+/(post-boot-config|auto-configure-networks|resolve-sites)$ {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-LoomAI-Peer $remote_addr:$remote_port;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 1800s;
    }

    # Server-sent-event streams: LoomAI chat, weave runs and logs, boot-config
    # and recipe execution, AI-tool installs. These need the response flushed
    # as it is produced (no buffering) and can legitimately run far longer
    # than the 300s below; without this block a long tool-calling turn dies at
    # 300s and streamed output sits in nginx's buffer. frontend/nginx.conf
    # (split deployment) has the same block; keep the two in step.
    location ~ ^/api/(ai/chat/stream|ai/tools/[^/]+/install-stream|files/boot-config/[^/]+/(execute-all-stream|log)|recipes/.+/execute/|templates/[^/]+/(run-script/|weave-log)) {
        proxy_pass http://127.0.0.1:8000;
        proxy_http_version 1.1;
        proxy_set_header Connection '';
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-LoomAI-Peer $remote_addr:$remote_port;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 1800s;
        proxy_send_timeout 1800s;
        proxy_buffering off;
        proxy_cache off;
    }

    location /api/ {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-LoomAI-Peer $remote_addr:$remote_port;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 300s;
        proxy_send_timeout 300s;
    }

    # Internal auth gate for the embedded-tool proxies below (nginx auth_request).
    # Proxies to the backend, which returns 200 when the loomai_session cookie is
    # valid (or 200 unconditionally when auth is disabled, via AuthMiddleware) and
    # 401 otherwise. Without this, JupyterLab/Aider/OpenCode/tunnels are reachable
    # unauthenticated when the standalone container is exposed remotely.
    location = /_auth_check {
        internal;
        proxy_pass http://127.0.0.1:8000/api/auth/check;
        proxy_pass_request_body off;
        proxy_set_header Content-Length "";
        proxy_set_header Host $host;
        proxy_set_header Cookie $http_cookie;
        proxy_set_header X-LoomAI-Peer $remote_addr:$remote_port;
        proxy_connect_timeout 5s;
        proxy_read_timeout 5s;
    }

    location ^~ /jupyter/ {
        auth_request /_auth_check;
        proxy_pass http://127.0.0.1:8889;
        # Authorization: token ... for JupyterLab, written by entrypoint.sh
        include /etc/nginx/loomai-jupyter-auth.conf;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection $connection_upgrade;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-LoomAI-Peer $remote_addr:$remote_port;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 604800s;
        proxy_send_timeout 604800s;
        proxy_buffering off;
    }

    location ^~ /aider/ {
        auth_request /_auth_check;
        proxy_pass http://127.0.0.1:9197;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection $connection_upgrade;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-LoomAI-Peer $remote_addr:$remote_port;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 604800s;
        proxy_send_timeout 604800s;
        proxy_buffering off;
    }

    location ^~ /opencode/ {
        auth_request /_auth_check;
        proxy_pass http://127.0.0.1:9198;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection $connection_upgrade;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-LoomAI-Peer $remote_addr:$remote_port;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 604800s;
        proxy_send_timeout 604800s;
        proxy_buffering off;
    }

    location ~ ^/tunnel/(91[0-9][0-9])/(.*) {
        auth_request /_auth_check;
        proxy_pass http://127.0.0.1:$1/$2$is_args$args;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection $connection_upgrade;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-LoomAI-Peer $remote_addr:$remote_port;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 604800s;
        proxy_send_timeout 604800s;
        proxy_buffering off;
    }

    location /ws/ {
        proxy_pass http://127.0.0.1:8000;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-LoomAI-Peer $remote_addr:$remote_port;
        proxy_read_timeout 604800s;
        proxy_send_timeout 604800s;
        proxy_buffering off;
    }
}
NGINX

RUN cat > /etc/supervisor/conf.d/fabric-webui.conf <<'CONF'
[supervisord]
nodaemon=true
user=root
logfile=/dev/stdout
logfile_maxbytes=0

[program:backend]
command=uvicorn app.main:app --host 0.0.0.0 --port 8000
directory=/app
user=fabric
autostart=true
autorestart=true
stdout_logfile=/dev/stdout
stdout_logfile_maxbytes=0
stderr_logfile=/dev/stderr
stderr_logfile_maxbytes=0

[program:nginx]
command=nginx -g "daemon off;"
user=fabric
autostart=true
autorestart=true
stdout_logfile=/dev/stdout
stdout_logfile_maxbytes=0
stderr_logfile=/dev/stderr
stderr_logfile_maxbytes=0
CONF

# Copy static assets that change occasionally
COPY ai-tools/ ai-tools/

# Install loomai CLI (pure Python — no compiled deps). backend/cli/ is the
# only CLI source tree; backend/Dockerfile installs the same directory.
COPY backend/cli/ /app/cli/
RUN pip install --no-cache-dir /app/cli/ && rm -rf /app/cli/

# Copy built frontend (changes on frontend builds)
COPY --from=frontend-build /app/dist /usr/share/nginx/html

# Copy backend code (changes most often — last for best cache)
COPY backend/app/ app/
COPY backend/scripts/ scripts/
COPY backend/default_artifacts/ default_artifacts/
COPY frontend/src/version.ts /app/VERSION

# Set up fabric user home and storage
RUN mkdir -p /home/fabric/work/fabric_config && chown -R fabric:fabric /home/fabric
ENV FABRIC_CONFIG_DIR=/home/fabric/work/fabric_config
ENV FABRIC_STORAGE_DIR=/home/fabric/work
ENV HOME=/home/fabric
RUN python3 -m app.harness_config --workspace /home/fabric/work --home /home/fabric --quiet \
    && python3 -m app.harness_config --workspace /home/fabric/work --home /home/agent --quiet \
    && chown -R fabric:fabric /home/fabric \
    && chown -R agent:agent /home/agent
# Keep the matplotlib cache on the storage mount: always writable (the
# entrypoint chowns /home/fabric/work on every start) and persistent across
# pod restarts, unlike the default ~/.cache which can end up root-owned.
ENV MPLCONFIGDIR=/home/fabric/work/.cache/matplotlib
# Marker: this combined image runs nginx in the same container as JupyterLab,
# so the entrypoint binds JupyterLab to loopback (only the in-container nginx,
# which enforces the loomai_session gate, can reach it). The split source build
# (backend/Dockerfile) leaves this unset so its separate nginx container can
# still reach JupyterLab over the Docker network.
ENV LOOMAI_COMBINED_IMAGE=1

# Copy entrypoint script
COPY entrypoint.sh /app/entrypoint.sh
RUN chmod +x /app/entrypoint.sh

# Frontend on 3000, backend on 8000, 8889 for JupyterLab, 9100-9199 for SSH tunnel proxies
EXPOSE 3000 8000 8889 9100-9199

ENTRYPOINT ["/app/entrypoint.sh"]
