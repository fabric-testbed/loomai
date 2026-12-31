# LoomAI Kubernetes Deployment

Deploy LoomAI as a multi-user service on Kubernetes using the included Helm chart. Each authenticated user gets a dedicated LoomAI container with persistent storage, FABRIC tokens, and full access to the LoomAI GUI, CLI, and AI tools.

## Architecture

```
Browser ──HTTPS──► LoadBalancer ──► configurable-http-proxy (CHP)
                                       │
                         ┌─────────────┼─────────────┐
                         ▼             ▼             ▼
                    LoomAI Hub    User Pod:alice  User Pod:bob
                    (FastAPI)     (loomai:latest)  (loomai:latest)
                    port 8081     PVC: 2Gi        PVC: 2Gi

Each user pod runs:
  ┌─────────────────────────────────────────────┐
  │  supervisord                                 │
  │  ├── nginx (port 3000)                       │
  │  │   ├── / → static frontend                 │
  │  │   ├── /api/ → backend:8000                │
  │  │   ├── /ws/ → backend:8000 (WebSocket)     │
  │  │   ├── /jupyter/ → JupyterLab:8889         │
  │  │   ├── /aider/ → Streamlit:9197            │
  │  │   ├── /opencode/ → OpenCode:9198          │
  │  │   └── /tunnel/{port}/ → localhost:{port}  │
  │  └── uvicorn (port 8000) — FastAPI backend   │
  └─────────────────────────────────────────────┘
```

### Components

| Component | Image | Purpose |
|-----------|-------|---------|
| **Hub** | `fabrictestbed/loomai-hub` | CILogon OIDC auth, FABRIC authorization, K8s pod spawning, idle culling |
| **Proxy** | `quay.io/jupyterhub/configurable-http-proxy` | Dynamic HTTP routing to hub and user pods |
| **User pods** | `fabrictestbed/loomai` | Per-user LoomAI instances with persistent storage |

### Authentication Flow

1. User visits the site → CHP routes to Hub → Hub redirects to CILogon
2. CILogon OIDC authorization code flow (with PKCE) → Hub gets `id_token` + `refresh_token`
3. Hub calls FABRIC Core API (`/people/services-auth?sub={sub}`) to verify the user has the required role (default: `Jupyterhub`) — same check as `FabricAuthenticator`
4. Hub calls FABRIC Credential Manager to provision FABRIC tokens
5. Hub stores user + tokens in DB, sets signed session cookie
6. Hub spawns a user pod (if not running), creates a K8s Secret with FABRIC tokens, and adds a CHP proxy route
7. Hub redirects browser to `/user/{username}/` → CHP routes to the user pod

### Sub-Path Routing

User pods are accessed at `/user/{uuid}/`. The entrypoint script:
1. Writes `window.__LOOMAI_BASE_PATH = '/user/{uuid}'` to `env-config.js`
2. Rewrites `/_next/` asset paths in HTML/JS files to include the sub-path prefix
3. Generates an nginx config with location blocks prefixed by the base path
4. JupyterLab is started with `--ServerApp.base_url=/user/{uuid}/jupyter/` so its internal redirects work through CHP

## Prerequisites

- Kubernetes cluster (GKE, EKS, AKS, or similar)
- Helm 3.x
- `kubectl` configured for your cluster
- CILogon OIDC client credentials (register at https://cilogon.org/oauth2/register)
- FABRIC Core API service bearer token
- TLS certificate for your domain (see Step 3 below)
- DNS A record pointing to the LoadBalancer IP

## Step-by-Step Deployment Guide

### 1. Register a CILogon OIDC Client

Go to https://cilogon.org/oauth2/register and create a client:
- **Client Name**: LoomAI
- **Scopes**: `openid email profile org.cilogon.userinfo`
- **Callback URL**: `https://your-domain.example.com/hub/oauth_callback`
  (or `http://LOADBALANCER_IP/hub/oauth_callback` for HTTP testing)
- **Skin**: `FABRIC`

Save the `client_id` and `client_secret`.

### 2. Obtain a FABRIC Core API Bearer Token

Request a service bearer token from the FABRIC team for the UIS API (`https://uis.fabric-testbed.net`). This token is used to verify that users have the required FABRIC role.

### 3. Prepare TLS Certificates

HTTPS is required for production. The proxy (CHP) terminates TLS directly — no ingress controller needed.

#### Obtain a certificate

Get a TLS certificate for your domain from your institution's CA (e.g., Sectigo/InCommon) or another provider. You need:
- **Private key** (PEM format, e.g., `loomai.key`)
- **Certificate** (PEM format, e.g., `loomai.cer`)

The certificate must cover your hub's hostname, either as the CN or as a SAN. FABRIC's production deployment uses a shared multi-SAN certificate (`fabric-cf-services.fabric-testbed.net`) that lists `loomai.fabric-testbed.net` among its SANs. Confirm your hostname is covered:

```bash
openssl x509 -in loomai.cer -noout -text | grep -A4 "Subject Alternative Name"
```

#### Build the full certificate chain

Most CAs issue leaf certificates without the intermediate CA bundled. Browsers need the full chain. Check your cert:

```bash
# Count certificates in the file (should be ≥2 for a full chain)
grep -c "BEGIN CERTIFICATE" loomai.cer
```

If only 1, download the intermediate and build the chain:

```bash
# Example for Sectigo Public Server Authentication CA OV R36
curl -sO http://crt.sectigo.com/SectigoPublicServerAuthenticationCAOVR36.crt
openssl x509 -inform DER -in SectigoPublicServerAuthenticationCAOVR36.crt -out intermediate.pem

# Build full chain: leaf + intermediate
cat loomai.cer intermediate.pem > fullchain.pem

# Verify the key matches the certificate
openssl x509 -in fullchain.pem -noout -modulus | md5
openssl rsa  -in loomai.key    -noout -modulus | md5
# Both hashes must match

# Verify the chain links up (a "unable to get issuer certificate" error at the
# top-level root is expected here — browsers ship that root in their trust store)
openssl verify -untrusted intermediate.pem fullchain.pem
```

Certificates issued before mid-2026 were signed by **InCommon RSA Server CA 2**; newer ones use the Sectigo OV R36 chain above. Check your leaf's issuer with `openssl x509 -in loomai.cer -noout -issuer` and download the matching intermediate.

#### Create the K8s TLS secret

```bash
kubectl create namespace loomai  # if not already created

kubectl create secret tls loomai-proxy-manual-tls \
  --cert=fullchain.pem \
  --key=loomai.key \
  -n loomai
```

The Helm chart expects this secret name. If you also provide `proxy.https.manual.cert` and `proxy.https.manual.key` in your values file, the chart will create the secret for you instead — but creating it manually avoids putting private keys in a values file.

Because the production values file leaves `proxy.https.manual.cert`/`.key` empty, `templates/proxy/tls-secret.yaml` renders nothing and the secret stays hand-managed: `helm upgrade` will never clobber it, but it will also never recreate it if the secret is lost. Keep the cert and key somewhere you can re-run the command from.

### 4. Create Your Values File

Create a `my-values.yaml` (this file contains secrets — **do not commit it to git**):

```yaml
hub:
  image:
    name: fabrictestbed/loomai-hub
    tag: "0.1.4"
    pullPolicy: Always
  cookie:
    secure: true       # Required for HTTPS
  admin:
    users:
      - your-email@example.com

auth:
  cilogon:
    clientId: "cilogon:/client_id/YOUR_CLIENT_ID"
    clientSecret: "YOUR_CLIENT_SECRET"
    callbackUrl: "https://your-domain.example.com/hub/oauth_callback"
  fabricCoreAPI:
    bearerToken: "YOUR_SERVICE_BEARER_TOKEN"

proxy:
  service:
    type: LoadBalancer
    port: 80          # HTTP port (unused when HTTPS enabled)
  https:
    enabled: true
    type: manual
    # Cert/key loaded from pre-created K8s secret (see Step 3).
    # Alternatively, embed PEM content here and the chart creates
    # the secret for you:
    #   manual:
    #     key: |
    #       -----BEGIN PRIVATE KEY-----
    #       ...
    #       -----END PRIVATE KEY-----
    #     cert: |
    #       -----BEGIN CERTIFICATE-----
    #       ...full chain...
    #       -----END CERTIFICATE-----

singleuser:
  image:
    name: fabrictestbed/loomai
    tag: "0.4.0"
    pullPolicy: Always
  resources:
    requests:
      cpu: 50m
      memory: 512M
    limits:
      cpu: "4"
      memory: 2G
  storage:
    capacity: 2Gi    # AI tools disabled in hub mode; 2Gi sufficient for user data

cull:
  timeout: 7200      # 2 hours without activity → stop pod
  every: 120         # Check every 2 minutes
  maxAge: 86400      # After 24 hours, stop at the next lull (never while in use)

scheduling:
  imagePuller:
    enabled: true    # Pre-pull LoomAI image on all nodes
```

**Important**: Add your values file to `.gitignore` — it contains CILogon secrets and the Core API token.

### 5. Deploy with Helm

```bash
# Create namespace (if not done in Step 3)
kubectl create namespace loomai

# Install
cd helm
helm install loomai ./loomai -f my-values.yaml --namespace loomai

# Check status
kubectl get pods -n loomai
```

Expected output:
```
NAME                            READY   STATUS    RESTARTS   AGE
loomai-hub-xxxxx                1/1     Running   0          30s
loomai-image-puller-xxxxx       1/1     Running   0          30s
loomai-proxy-xxxxx              1/1     Running   0          30s
```

### 6. Get the External IP and Configure DNS

```bash
kubectl get svc loomai-proxy-public -n loomai
```

The `EXTERNAL-IP` column shows the LoadBalancer IP. Create a DNS A record for your domain pointing to this IP.

With HTTPS enabled, the service exposes only port 443. Verify:
```bash
kubectl get svc loomai-proxy-public -n loomai
# Should show: 443:xxxxx/TCP (no port 80)
```

### 7. Verify

```bash
# Test TLS handshake and certificate
curl -v https://your-domain.example.com/hub/health 2>&1 | grep "SSL certificate verify"
# Should show: SSL certificate verify ok.

# Test login page
curl -s -o /dev/null -w "%{http_code}" https://your-domain.example.com/hub/login
# Should return: 200
```

Visit `https://your-domain.example.com`. You should see the Hub login page with a CILogon redirect.

## Configuration Reference

### Authentication (`auth`)

```yaml
auth:
  cilogon:
    clientId: ""              # REQUIRED: CILogon OIDC client ID
    clientSecret: ""          # REQUIRED: CILogon OIDC client secret
    callbackUrl: ""           # Auto-derived from ingress if empty
    scopes: "openid email profile org.cilogon.userinfo"
    skin: "FABRIC"
  fabricCoreAPI:
    host: "https://uis.fabric-testbed.net"
    bearerToken: ""           # REQUIRED: Service token for Core API
    requiredRole: Jupyterhub  # Role users must have
  fabricCM:
    host: cm.fabric-testbed.net
    tokenLifetime: 4          # Token lifetime in hours
    scope: all
  fabricOrchestrator:
    host: orchestrator.fabric-testbed.net
  fabricBastion:
    host: bastion.fabric-testbed.net
  allowedUsers: []            # Whitelist (empty = allow all authorized)
  blockedUsers: []            # Blacklist
```

The hub hands the Credential Manager, orchestrator, Core API and bastion
hosts to each user pod as bare host names, and a new user's LoomAI settings
(and `fabric_rc`) start from them. To run a test hub against beta, set all
four, for example `fabricCM.host: beta-2.fabric-testbed.net`,
`fabricOrchestrator.host: beta-7.fabric-testbed.net` and
`fabricCoreAPI.host: https://beta-3.fabric-testbed.net`. The Core API bearer
token must be one that host accepts, and users' FABRIC tokens must come from
the same environment. Settings saved before the change keep their hosts.

### Hub (`hub`)

```yaml
hub:
  image:
    name: fabrictestbed/loomai-hub
    tag: latest
  resources:
    requests: { cpu: 200m, memory: 256Mi }
    limits: { cpu: "1", memory: 512Mi }
  admin:
    users:
      - admin@email.unc.edu
  cookie:
    maxAge: 86400      # Session lifetime (24h)
    secure: true       # Set to false for HTTP testing
  db:
    type: sqlite       # or postgres
    pvc:
      capacity: 1Gi
```

### User Pods (`singleuser`)

```yaml
singleuser:
  image:
    name: fabrictestbed/loomai
    tag: "0.4.0"
    pullPolicy: Always
  allowPrivilegeEscalation: true  # Needed for SSH tunnels
  resources:
    requests: { cpu: 500m, memory: 1Gi }
    limits: { cpu: "4", memory: 4Gi }
  storage:
    capacity: 2Gi          # AI tools disabled in hub mode; 2Gi sufficient
    storageClass: ""       # Use cluster default
    homeMountPath: /home/fabric/work
  extraEnv:
    FABRIC_CREDMGR_HOST: cm.fabric-testbed.net
    FABRIC_ORCHESTRATOR_HOST: orchestrator.fabric-testbed.net
    FABRIC_CORE_API_HOST: uis.fabric-testbed.net
    FABRIC_BASTION_HOST: bastion.fabric-testbed.net
  startTimeout: 300        # Seconds to wait for pod readiness
```

**Storage sizing**: The persistent volume stores user data, FABRIC credentials, and notebooks. AI tools are disabled in hub mode, so 2Gi is sufficient. For standalone Docker with all AI tools enabled, ≥5Gi is recommended.

### Secrets at rest (`secrets.atRest`)

Off by default. When enabled, the secret fields of each user's
`.loomai/settings.json` (LLM API keys, custom provider keys, the Langfuse
secret key, Chameleon and SPHERE credentials) are written encrypted
(`enc:v1:` prefix, Fernet with a key derived from the master secret) instead of
in plaintext. The master secret comes from a Kubernetes Secret you create; the
hub adds a `secretKeyRef` for `LOOMAI_SECRET_KEY` to every user pod, so the
value is never stored on the user PVC, in the hub ConfigMap, or in the pod spec.

```bash
# Once, in the release namespace (keep a copy somewhere safe):
kubectl -n <namespace> create secret generic loomai-secret-at-rest \
  --from-literal=LOOMAI_SECRET_KEY="$(openssl rand -base64 48)"
```

```yaml
secrets:
  atRest:
    enabled: true
    existingSecret: loomai-secret-at-rest
    key: LOOMAI_SECRET_KEY   # default
```

User pods pick it up on their next spawn. Existing plaintext values keep
working and are encrypted the next time that user's settings are saved. The
Secret reference is not optional: if the Secret is missing, user pods fail with
`CreateContainerConfigError` rather than start without the key.

**Do not lose or change the value.** The same secret serves every user. If it
is lost or changed, encrypted values read as empty (an error is logged once, the
pod still starts) and users must re-enter their keys. The stored ciphertext is
kept, so restoring the original value brings the keys back. There is no
rotation support yet.

**What it protects and what it does not.** It protects against a leak of the
volume on its own: a PVC snapshot, a backup, a copied archive, another pod that
mounts the same storage. It does not protect against code running inside the
user's container (the backend, terminals, AI harnesses), because that process has
`LOOMAI_SECRET_KEY` in its environment and holds the decrypted values in memory
by design. It covers `settings.json` only: other files on the volume still hold
credentials in plaintext, notably `fabric_config/fabric_rc` (exports the LLM API
keys for FABlib and shells), `fabric_config/id_token.json`, the bastion and slice
SSH keys, and harness configs that embed keys (for example Crush's
`.crush.json` and the Jupyter AI config).

### Proxy (`proxy`)

```yaml
proxy:
  secretToken: ""            # Auto-generated if empty
  service:
    type: LoadBalancer       # or ClusterIP/NodePort
    port: 80                 # HTTP port (only exposed when HTTPS is disabled)
  https:
    enabled: true            # REQUIRED for production
    type: manual             # manual, letsencrypt, or offload
    manual:
      key: ""                # TLS private key (PEM) — optional if K8s secret created manually
      cert: ""               # TLS certificate chain (PEM) — optional if K8s secret created manually
```

**HTTPS types**:
- **`manual`**: You provide TLS cert/key, either as values or as a pre-created K8s secret named `loomai-proxy-manual-tls`. CHP terminates TLS directly.
- **`offload`**: TLS is terminated at the load balancer or ingress level. CHP receives plain HTTP. Use when your cloud provider handles TLS (e.g., AWS ALB, GCP HTTPS LB).
- **`letsencrypt`**: (Not yet implemented) Automatic cert provisioning via Let's Encrypt.

When HTTPS is enabled, the LoadBalancer service exposes only port 443. When disabled, it exposes the configured HTTP port (default 80).

### Idle Culling (`cull`)

```yaml
cull:
  enabled: true
  timeout: 7200         # 2 h without activity → stop pod
  every: 120            # check interval; a stop can be this late after its deadline
  maxAge: 86400         # after 24 h, stop at the next lull; never while in use
  maxAgeIdleGrace: 900  # 15 min without activity counts as a lull
  busyMax: 43200        # a running job counts as activity for at most 12 h past the last user activity
  legacyTimeout: 28800  # fixed 8 h lifetime for sessions on an image that predates activity reporting
```

A session counts as in use from two signals (`hub/app/culler/policy.py`):

- **User activity.** The page reports real interaction (pointer, keyboard) to
  `POST /hub/api/activity` every few minutes. Background polling from an open
  tab is not reported, so an unattended tab goes idle.
- **Running jobs.** The pod reports a running weave, slice submit or assistant
  job to `POST /hub/api/activity/busy` (authenticated with
  `LOOMAI_HUB_ACTIVITY_TOKEN`, injected at spawn), so a job survives a closed
  tab, up to `busyMax`.

The page reads `GET /hub/api/session` and shows a countdown for the last ten
minutes before a stop, with a "Keep working" button; any activity also keeps
the session.

**Upgrading:** a session that has never reported activity is running an image
from before this feature. It keeps the old fixed `legacyTimeout` since start,
so a hub upgrade does not cut active users off at the new, shorter timeout.
The hub must have a fixed `COOKIE_SECRET`: the pod token is signed with it.

### Pre-upgrade cull (`hub.cullOnUpgrade`)

Every `helm upgrade` runs a `pre-upgrade` hook Job (`templates/hub/pre-upgrade-cull.yaml`) that deletes all running singleuser pods, so users pick up the new singleuser image on their next login. It is idle-blind: active sessions are ended too, and it fires on hub-only or values-only upgrades as well.

```yaml
hub:
  cullOnUpgrade: true            # only an explicit false disables the hook
  cullImage: registry.k8s.io/kubectl:v1.31.4
```

For an upgrade that does not change the singleuser image:

```bash
helm upgrade loomai ./helm/loomai -n loomai --reuse-values --set hub.cullOnUpgrade=false
```

Check `kubectl get pods -n loomai -l component=singleuser` before a culling upgrade and warn users.

### Ingress (alternative to LoadBalancer)

```yaml
ingress:
  enabled: true
  className: nginx
  hosts:
    - host: loomai.fabric-testbed.net
      paths:
        - path: /
          pathType: Prefix
  tls:
    - secretName: loomai-tls
      hosts:
        - loomai.fabric-testbed.net
```

### Scheduling

```yaml
scheduling:
  imagePuller:
    enabled: true          # DaemonSet pre-pulls LoomAI image on all nodes
  placeholders:
    enabled: false
    replicas: 3            # Placeholder pods for faster startup
  userPods:
    nodeAffinity:
      matchNodePurpose: prefer   # prefer or require
```

## Hub Service

The Hub is a FastAPI application at `hub/`. It handles:

- **CILogon OIDC** (`hub/app/auth/cilogon.py`): Authorization code flow with PKCE
- **FABRIC authorization** (`hub/app/auth/fabric_auth.py`): Core API role check + CM token provisioning
- **Pod spawning** (`hub/app/spawner/`): K8s pod/service/PVC/secret lifecycle via `kubernetes_asyncio`
- **Proxy management** (`hub/app/proxy/chp_client.py`): Dynamic route management via CHP REST API
- **Idle culling** (`hub/app/culler/idle_culler.py`): Background task to stop idle/expired pods
- **Session management** (`hub/app/auth/session.py`): Signed cookie sessions via `itsdangerous`
- **Error pages** (`hub/app/routes/health.py`): User-friendly error pages for CHP 503/500/404 errors

### Building the Hub Image

```bash
cd hub
docker build -t fabrictestbed/loomai-hub:latest .
docker push fabrictestbed/loomai-hub:latest

# For GKE (amd64):
docker buildx build --platform linux/amd64 -t fabrictestbed/loomai-hub:latest --push .
```

### Hub Routes

| Route | Method | Purpose |
|-------|--------|---------|
| `/hub/login` | GET | Login page with CILogon redirect |
| `/hub/oauth_callback` | GET | CILogon OIDC callback |
| `/hub/logout` | GET | Stop user pod, clear session, redirect to login |
| `/hub/spawn` | GET | Spawn user pod or redirect if running |
| `/hub/admin` | GET | Admin dashboard (admin users only) |
| `/hub/health` | GET | Health check (liveness probe) |
| `/hub/ready` | GET | Readiness check (DB connectivity) |
| `/hub/error/{code}` | GET | Error page shown by CHP when target is unreachable |
| `/hub/api/users/{user}/server` | POST/DELETE | Start/stop user server |
| `/hub/api/users/{user}/server/progress` | GET | SSE spawn progress stream |

### Token Injection

The Hub creates a K8s Secret `loomai-tokens-{username}` containing the CILogon refresh token. This is injected into the user pod as the `CILOGON_REFRESH_TOKEN` environment variable. The entrypoint script uses it to:

1. Write the refresh token to `fabric_config/id_token.json`
2. Run FABlib `verify_and_configure()` to obtain a fresh id_token and set up SSH keys
3. Save the FABlib configuration

### Database

By default, the Hub uses SQLite stored on a small PVC. For production with many users, configure PostgreSQL:

```yaml
hub:
  db:
    type: postgres
    url: "postgresql+asyncpg://user:pass@host:5432/loomai_hub"
```

## Building and Pushing Images

### Single-User Image (LoomAI)

```bash
cd /path/to/loomai

# For amd64 (GKE, most cloud providers):
docker buildx build --platform linux/amd64 \
  -t fabrictestbed/loomai:0.4.0 \
  -t fabrictestbed/loomai:latest \
  -f Dockerfile --push .

# Multi-platform (amd64 + arm64):
docker buildx build --platform linux/amd64,linux/arm64 \
  -t fabrictestbed/loomai:0.4.0 \
  -f Dockerfile --push .

# Or use the build script (includes security audit):
./build/build-multiplatform.sh --push --tag v0.4.0
```

### Hub Image

```bash
cd hub
docker buildx build --platform linux/amd64 \
  -t fabrictestbed/loomai-hub:0.1.4 \
  -t fabrictestbed/loomai-hub:latest \
  -f Dockerfile --push .
```

**Important**: Always use versioned tags (e.g., `0.3.1`) for the singleuser image instead of `latest`. The `latest` tag causes issues:
- Kubernetes caches the image digest and won't pull a new image even with `pullPolicy: Always` if the digest hasn't changed in the registry
- Rollout restarts don't trigger when the pod spec hasn't changed (same tag)
- Version tags ensure every `helm upgrade` deploys the exact image you built

## Operations

### Upgrading

```bash
# Update image tag in values, then:
helm upgrade loomai ./helm/loomai -f my-values.yaml --namespace loomai

# If using 'latest' tag and need to force a new pull:
kubectl rollout restart deployment loomai-hub -n loomai
kubectl delete pod <user-pod-name> -n loomai  # User pods must be deleted manually
```

### Scaling

The Hub is a single-replica service (it manages state in a local DB). User pods scale horizontally — each user gets their own pod.

### Monitoring

```bash
# Check all pods
kubectl get pods -n loomai

# Hub logs
kubectl logs -l app.kubernetes.io/component=hub -n loomai -f

# Proxy logs
kubectl logs -l app.kubernetes.io/component=proxy -n loomai -f

# User pod logs (nginx + backend)
kubectl logs loomai-<username-uuid> -n loomai -f

# Check nginx status inside user pod
kubectl exec loomai-<uuid> -n loomai -- supervisorctl status

# Check disk usage
kubectl exec loomai-<uuid> -n loomai -- df -h /home/fabric/work
```

### Expanding User PVC

If a user's persistent volume runs out of space:

```bash
# Check if storage class supports expansion
kubectl get sc -o jsonpath='{range .items[*]}{.metadata.name}: {.allowVolumeExpansion}{"\n"}{end}'

# Expand the PVC (no data loss)
kubectl patch pvc loomai-user-<uuid> -n loomai \
  --type merge -p '{"spec":{"resources":{"requests":{"storage":"10Gi"}}}}'

# Delete the pod so it remounts with the expanded volume
kubectl delete pod loomai-<uuid> -n loomai
```

### Shutting Down

```bash
# Scale down (preserves PVCs and secrets)
kubectl scale deployment loomai-hub -n loomai --replicas=0
kubectl scale deployment loomai-proxy -n loomai --replicas=0
kubectl delete daemonset loomai-image-puller -n loomai

# Full teardown (WARNING: deletes PVCs and user data)
helm uninstall loomai -n loomai
kubectl delete pvc --all -n loomai
kubectl delete namespace loomai
```

### Starting Back Up

```bash
# If scaled down:
helm upgrade loomai ./helm/loomai -f my-values.yaml --namespace loomai
# This restores the deployments to their configured replica counts
```

## Troubleshooting

### Common Issues

| Issue | Cause | Fix |
|-------|-------|-----|
| `{"detail":"Not Found"}` after login | Hub has stale pod state from previous run | Restart hub: `kubectl rollout restart deployment loomai-hub -n loomai` |
| 503 "Server Starting..." loops | Pod is running but nginx failed inside it | Check `kubectl exec <pod> -- supervisorctl status` and nginx logs |
| `ImagePullBackOff` | Wrong platform (arm64 image on amd64 node) | Build with `--platform linux/amd64` and use a new version tag |
| `no match for platform in manifest` | Same as above; node cached old manifest | Push with a new tag (not `latest`) |
| "being installed by another process" | Stale lock files from previous container | Fixed in v0.4.0+; or manually: `kubectl exec <pod> -- rm -rf /home/fabric/work/.ai-tools/.locks/` |
| JupyterLab "Not Found" | JupyterLab base_url doesn't include sub-path | Fixed in v0.4.0+; JupyterLab base_url now reads `LOOMAI_BASE_PATH` |
| Nginx fails with "pcre2_compile" error | Regex `\d{2}` in nginx config — `{` treated as block delimiter | Fixed in v0.4.0+; uses `[0-9][0-9]` instead |
| Disk full / "No space left on device" | PVC too small for user data | Expand PVC to ≥2Gi (see Expanding User PVC above); AI tools are disabled in hub mode |
| CHP crash "Cannot read properties of null" | Empty proxy route target (HUB_BASE_URL empty) | Fixed in chart; ensure `_helpers.tpl` defaults to `http://loomai-hub:8081` |
| Login redirects to non-existent pod | Hub DB still has "ready" state from previous pod | Restart hub to clear stale state |
| HTTPS connection refused | TLS secret missing or proxy not restarted | Verify: `kubectl get secret loomai-proxy-manual-tls -n loomai` and check proxy logs |
| Certificate not trusted by browser | Missing intermediate CA in cert chain | Build full chain: `cat leaf.cer intermediate.pem > fullchain.pem` and recreate the secret |
| Browser shows the *old* cert after updating the secret | Proxy not restarted — the TLS secret has no `checksum/secret` annotation | `kubectl rollout restart deployment loomai-proxy -n loomai` |
| `ERR_CERT_COMMON_NAME_INVALID` | Hub hostname missing from the cert's SANs | `openssl x509 -in fullchain.pem -noout -text \| grep -A4 "Subject Alternative Name"` |
| Login fails after switching to HTTPS | CILogon callback URL still uses HTTP | Update callback to `https://...` in both CILogon registration and values file |
| Cookies not persisting (login loop) | `cookie.secure: true` but using HTTP | Set `cookie.secure: false` for HTTP testing, or enable HTTPS |

### Checking Inside a User Pod

```bash
# Shell into the pod
kubectl exec -it loomai-<uuid> -n loomai -- bash

# Check services
supervisorctl status

# Test nginx config
nginx -t

# Check nginx config content
cat /etc/nginx/conf.d/default.conf

# Check env-config.js
cat /usr/share/nginx/html/env-config.js

# Check LOOMAI_BASE_PATH
echo $LOOMAI_BASE_PATH

# Check disk usage
df -h /home/fabric/work
du -sh /home/fabric/work/.ai-tools/*

# Test backend health
curl http://127.0.0.1:8000/api/health

# Test nginx proxy
curl http://127.0.0.1:3000/user/$(echo $LOOMAI_BASE_PATH | cut -d/ -f3)/api/health
```

## TLS Certificate Renewal

When your TLS certificate expires, update it without downtime:

```bash
# 1. Build the new full chain (leaf + intermediate), or use a CA-supplied bundle
cat new-cert.cer intermediate.pem > fullchain.pem

# 2. Confirm your hostname is still covered and check the new validity window
openssl x509 -in fullchain.pem -noout -dates
openssl x509 -in fullchain.pem -noout -text | grep -A4 "Subject Alternative Name"

# 3. Verify the key still matches the cert (hashes must be identical)
openssl x509 -in fullchain.pem -noout -modulus | md5
openssl rsa  -in loomai.key    -noout -modulus | md5

# 4. Replace the K8s secret in place
kubectl create secret tls loomai-proxy-manual-tls \
  --cert=fullchain.pem \
  --key=loomai.key \
  -n loomai --dry-run=client -o yaml | kubectl apply -f -

# 5. Restart the proxy to pick up the new cert
kubectl rollout restart deployment loomai-proxy -n loomai
kubectl rollout status  deployment loomai-proxy -n loomai --timeout=180s

# 6. Verify what is actually served
echo | openssl s_client -connect your-domain.example.com:443 \
  -servername your-domain.example.com 2>/dev/null | openssl x509 -noout -subject -issuer -dates
curl -s -o /dev/null -w "http %{http_code}  ssl_verify=%{ssl_verify_result}\n" \
  https://your-domain.example.com/hub/health
```

**Use `apply`, not `delete` + `create`.** The `--dry-run=client -o yaml | kubectl apply -f -` form swaps the secret's contents atomically; deleting first leaves a window in which the secret is absent, and any proxy pod that restarts during that window will fail to mount it.

**The restart in step 5 is mandatory.** The proxy Deployment carries a `checksum/secret` annotation for the *hub* secret only, not for the TLS secret — so replacing `loomai-proxy-manual-tls` does not trigger a rollout on its own. The rollout uses `maxUnavailable: 0`, so the restart itself is zero-downtime.

If using a new key (not just a renewed cert), also update `proxy.https.manual.key` in your values file if you embedded it there.

## AI Tools in Hub Mode

In hub mode (K8s), each user gets a container with limited persistent storage (default 2Gi PVC). Installing all AI tools would exceed this budget:

| Tool | Install Size | Hub Mode |
|------|-------------|----------|
| **LoomAI** | Built-in (0 MB) | Available |
| **Antigravity** | Installed CLI + account cache | Disabled |
| **Codex** | Installed CLI + account/cache config | Disabled |
| **Aider** | ~900 MB | Disabled |
| **Claude Code** | ~1 GB | Disabled |
| **OpenCode** | ~200 MB | Disabled |
| **Crush** | ~150 MB | Disabled |
| **Deep Agents** | ~500 MB | Disabled |

In hub mode, installable AI tools are greyed out in the AI Companion view with a "Local Install Only" badge. LoomAI (the built-in chat assistant) remains fully available since it requires no installation.

**How hub mode is detected**: The frontend checks for `window.__LOOMAI_BASE_PATH`, which is set by the hub spawner when running in K8s. This variable is absent in standalone Docker deployments, where all tools are available.

To use the full set of AI tools, users should run LoomAI locally via Docker:
```bash
curl -fsSL https://raw.githubusercontent.com/fabric-testbed/loomai/main/install.sh | bash
```

## Security Notes

- **HTTPS**: Always use HTTPS in production. Set `proxy.https.enabled: true` with TLS certificates (see Step 3). When enabled, the service exposes only port 443.
- **Cookie security**: Set `hub.cookie.secure: true` (default) when using HTTPS. Set to `false` only for HTTP testing. Secure cookies will not work over plain HTTP.
- **Values file**: Never commit your values file to git — it contains CILogon secrets and the Core API bearer token.
- **Tunnel ports**: The nginx proxy restricts web tunnel access to ports 9100-9199 only (`[0-9][0-9]` regex), preventing users from proxying to arbitrary internal services.
- **Token injection**: FABRIC tokens are stored in K8s Secrets (base64 encoded, not encrypted). Consider enabling K8s secret encryption at rest.
- **Network policies**: The chart includes a NetworkPolicy template for user pods. Review and enable in production.

## File Structure

```
hub/                              # Hub service
├── Dockerfile
├── requirements.txt
├── app/
│   ├── main.py                   # FastAPI app, lifespan
│   ├── config.py                 # Pydantic Settings
│   ├── auth/
│   │   ├── cilogon.py            # CILogon OIDC client
│   │   ├── fabric_auth.py        # FABRIC Core API + CM
│   │   └── session.py            # Signed cookie sessions
│   ├── spawner/
│   │   ├── kubespawner.py        # K8s pod lifecycle
│   │   ├── pod_template.py       # Pod manifest builder
│   │   └── pvc.py                # PVC management
│   ├── proxy/
│   │   └── chp_client.py         # CHP REST client
│   ├── culler/
│   │   └── idle_culler.py        # Idle pod culler
│   ├── db/
│   │   ├── models.py             # SQLAlchemy models
│   │   └── session.py            # Async DB session
│   ├── routes/
│   │   ├── login.py              # Auth routes (login, logout)
│   │   ├── spawn.py              # Spawn routes
│   │   ├── admin.py              # Admin routes
│   │   └── health.py             # Health + error pages
│   └── templates/                # Jinja2 HTML
│       ├── base.html
│       ├── login.html
│       ├── spawn.html
│       └── admin.html
helm/loomai/                      # Helm chart
├── Chart.yaml
├── values.yaml                   # Default configuration
├── values.schema.json            # Values validation
└── templates/
    ├── _helpers.tpl              # Template helpers
    ├── NOTES.txt                 # Post-install instructions
    ├── ingress.yaml
    ├── hub/                      # Hub K8s manifests
    ├── proxy/                    # CHP K8s manifests
    ├── singleuser/               # User pod policies
    └── scheduling/               # Image puller, priority classes
```

## Observability

Set `observability.enabled: true` to deploy an OpenTelemetry Collector in the release namespace; singleuser backends export OTLP to it and the collector enforces the attribute allowlist before forwarding traces to `observability.collector.tracesBackend`. See [`OBSERVABILITY.md`](OBSERVABILITY.md).
