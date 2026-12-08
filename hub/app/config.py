"""Hub configuration via environment variables."""

from __future__ import annotations

import secrets
from typing import List

from pydantic_settings import BaseSettings


class HubSettings(BaseSettings):
    """LoomAI Hub settings, read from environment variables."""

    # ---------- Hub core ----------
    HUB_BASE_URL: str = "http://localhost:8081"
    HUB_PREFIX: str = "/hub"

    # ---------- CILogon OIDC ----------
    CILOGON_CLIENT_ID: str
    CILOGON_CLIENT_SECRET: str
    CILOGON_CALLBACK_URL: str = ""
    CILOGON_SCOPES: str = "openid email profile org.cilogon.userinfo"
    CILOGON_SKIN: str = "FABRIC"

    # ---------- FABRIC APIs ----------
    FABRIC_CORE_API_HOST: str = "https://uis.fabric-testbed.net"
    FABRIC_CORE_API_BEARER_TOKEN: str
    FABRIC_CM_HOST: str = "cm.fabric-testbed.net"
    FABRIC_CM_TOKEN_LIFETIME: int = 4
    FABRIC_CM_SCOPE: str = "all"
    FABRIC_REQUIRED_ROLE: str = "Jupyterhub"
    FABRIC_BASTION_HOST: str = "bastion.fabric-testbed.net"
    FABRIC_ORCHESTRATOR_HOST: str = "orchestrator.fabric-testbed.net"

    # ---------- Session / cookies ----------
    COOKIE_SECRET: str = ""
    COOKIE_MAX_AGE: int = 86400  # 24 h
    COOKIE_SECURE: bool = True  # Set to false for HTTP-only deployments

    # ---------- Configurable HTTP Proxy ----------
    PROXY_API_URL: str = "http://localhost:8001"
    PROXY_AUTH_TOKEN: str

    # ---------- Database ----------
    DATABASE_URL: str = "sqlite+aiosqlite:///./hub.db"

    # ---------- Single-user pod ----------
    SINGLEUSER_IMAGE: str = "fabrictestbed/loomai:latest"
    SINGLEUSER_CPU_LIMIT: str = "4"
    SINGLEUSER_MEM_LIMIT: str = "2G"
    SINGLEUSER_CPU_REQUEST: str = "50m"
    SINGLEUSER_MEM_REQUEST: str = "512M"
    SINGLEUSER_STORAGE_CAPACITY: str = "1Gi"
    SINGLEUSER_STORAGE_CLASS: str = ""
    SINGLEUSER_START_TIMEOUT: int = 300
    SINGLEUSER_ALLOW_PRIVILEGE_ESCALATION: bool = True
    # JSON object of extra env vars for every user pod, rendered by the chart from
    # singleuser.extraEnv (+ OTEL_* when observability.enabled). Hub-managed
    # variables and per-spawn values take precedence over these.
    SINGLEUSER_EXTRA_ENV: str = "{}"
    # At-rest encryption master secret for settings.json secrets in user pods
    # (backend/app/secretbox.py). When SINGLEUSER_SECRET_KEY_SECRET names a
    # Kubernetes Secret, every user pod gets LOOMAI_SECRET_KEY from it via
    # secretKeyRef, so the value never lands on the user PVC or in this config.
    SINGLEUSER_SECRET_KEY_SECRET: str = ""
    SINGLEUSER_SECRET_KEY_SECRET_KEY: str = "LOOMAI_SECRET_KEY"

    # ---------- Kubernetes ----------
    K8S_NAMESPACE: str = "default"
    LOOMAI_USER_SCHEDULER: str = ""

    # Optional bearer token for GET /hub/metrics (Prometheus). Empty = no auth; rely on NetworkPolicy.
    HUB_METRICS_TOKEN: str = ""  # Custom scheduler name (set by helm when userScheduler is enabled)
    LOOMAI_NODE_PURPOSE_MATCH: str = "prefer"  # "prefer" (soft) or "require" (hard) affinity to hub.loomai.net/node-purpose=user (set by helm)

    # ---------- Idle culler ----------
    # See app/culler/policy.py for what each value means.
    CULL_ENABLED: bool = True
    # Stop a server after this long without user activity (or a running job).
    CULL_TIMEOUT: int = 7200  # 2 h
    # How often the culler looks; also how late a stop can be after its deadline.
    CULL_EVERY: int = 120
    # A server older than this is stopped at its next lull, never while in use.
    CULL_MAX_AGE: int = 86400  # 24 h
    CULL_MAX_AGE_IDLE_GRACE: int = 900  # 15 min without activity counts as a lull
    # A running job keeps a server alive at most this long past the last user activity.
    CULL_BUSY_MAX: int = 43200  # 12 h
    # Fixed lifetime for servers whose image predates activity reporting.
    CULL_LEGACY_TIMEOUT: int = 28800  # 8 h

    # ---------- Proxy route reconciler ----------
    # CHP keeps its routing table in memory, so a proxy restart drops every
    # user route while the DB still says those servers are ready. The
    # reconciler re-adds routes for running pods so the loss self-heals.
    ROUTE_RECONCILE_ENABLED: bool = True
    ROUTE_RECONCILE_EVERY: int = 60

    # ---------- Admin ----------
    ADMIN_USERS: str = ""

    # ---------- Home volume archive ----------
    # Idle homes are archived to GCS by the home-archiver CronJob and the PVC
    # deleted; when such a user spawns again the hub restores the volume
    # before starting their pod. See docs/HOME_ARCHIVE.md.
    HOME_ARCHIVE_ENABLED: bool = False
    HOME_ARCHIVE_BUCKET: str = ""
    HOME_ARCHIVE_IMAGE: str = "kthare10/loomai-home-archiver:0.1.2"
    HOME_ARCHIVE_SERVICE_ACCOUNT: str = "home-archiver"
    # Secret with the GCP service-account key (key.json) for the bucket.
    # Mounted only into restore pods, never into user pods.
    HOME_ARCHIVE_KEY_SECRET: str = "home-archiver-gcp-key"
    # Bearer token the archiver uses for /hub/api/archive/candidates.
    # The endpoint is disabled (404) while this is empty.
    ARCHIVER_API_TOKEN: str = ""

    # ------------------------------------------------------------------
    # Derived helpers
    # ------------------------------------------------------------------

    @property
    def cookie_secret_bytes(self) -> str:
        """Return cookie secret, auto-generating one if not set."""
        if self.COOKIE_SECRET:
            return self.COOKIE_SECRET
        return secrets.token_hex(32)

    @property
    def cull_policy(self):
        from app.culler.policy import CullPolicy
        return CullPolicy(
            idle_timeout=self.CULL_TIMEOUT,
            max_age=self.CULL_MAX_AGE,
            max_age_idle_grace=self.CULL_MAX_AGE_IDLE_GRACE,
            busy_max=self.CULL_BUSY_MAX,
            legacy_timeout=self.CULL_LEGACY_TIMEOUT,
        )

    @property
    def cilogon_callback_url(self) -> str:
        """Return callback URL, auto-derived from HUB_BASE_URL if empty."""
        if self.CILOGON_CALLBACK_URL:
            return self.CILOGON_CALLBACK_URL
        return f"{self.HUB_BASE_URL}{self.HUB_PREFIX}/oauth_callback"

    @property
    def admin_user_list(self) -> List[str]:
        """Return list of admin usernames."""
        if not self.ADMIN_USERS:
            return []
        return [u.strip() for u in self.ADMIN_USERS.split(",") if u.strip()]

    model_config = {"env_file": ".env", "env_file_encoding": "utf-8"}


# Singleton — imported elsewhere as `from app.config import settings`
settings = HubSettings()  # type: ignore[call-arg]
