"""Build Kubernetes pod manifests for single-user LoomAI pods."""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from kubernetes_asyncio.client import (
    V1Affinity,
    V1Container,
    V1ContainerPort,
    V1EnvVar,
    V1EnvVarSource,
    V1HTTPGetAction,
    V1NodeAffinity,
    V1NodeSelector,
    V1NodeSelectorRequirement,
    V1NodeSelectorTerm,
    V1ObjectMeta,
    V1Pod,
    V1PodSpec,
    V1PreferredSchedulingTerm,
    V1Probe,
    V1ResourceRequirements,
    V1SecretKeySelector,
    V1SecurityContext,
    V1Toleration,
    V1Volume,
    V1VolumeMount,
    V1PersistentVolumeClaimVolumeSource,
)

from app.auth.pod_token import create_pod_activity_token, create_pod_record_token
from app.config import settings

logger = logging.getLogger(__name__)


def configured_extra_env() -> dict[str, str]:
    """Parse SINGLEUSER_EXTRA_ENV (a JSON object) into string env vars.

    A malformed value is logged and ignored rather than breaking every spawn.
    """
    raw = (settings.SINGLEUSER_EXTRA_ENV or "").strip()
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        logger.warning("SINGLEUSER_EXTRA_ENV is not valid JSON; ignoring it")
        return {}
    if not isinstance(data, dict):
        logger.warning("SINGLEUSER_EXTRA_ENV is not a JSON object; ignoring it")
        return {}
    return {str(k): ("" if v is None else str(v)) for k, v in data.items()}


def sanitize_username(username: str) -> str:
    """Sanitize a username for use in K8s resource names.

    K8s names must be lowercase alphanumeric, hyphens, dots — max 63 chars.
    """
    safe = re.sub(r"[^a-z0-9\-]", "-", username.lower())
    safe = re.sub(r"-+", "-", safe).strip("-")
    return safe[:63]


def bare_host(value: str) -> str:
    """``https://cm.example/`` -> ``cm.example``: the form fabric_rc and FABlib use."""
    value = (value or "").strip()
    for scheme in ("https://", "http://"):
        if value.lower().startswith(scheme):
            value = value[len(scheme):]
    return value.rstrip("/")


def build_pod_manifest(
    username: str,
    image: str,
    resources: dict[str, str],
    token_secret_name: str,
    storage_pvc: str,
    extra_env: dict[str, str] | None = None,
) -> V1Pod:
    """Build a V1Pod manifest for a single-user LoomAI instance.

    Args:
        username: Hub username (FABRIC UUID).
        image: Container image to run.
        resources: Dict with cpu_limit, mem_limit, cpu_request, mem_request.
        token_secret_name: Name of the K8s Secret holding CILogon tokens.
        storage_pvc: Name of the PVC for user storage.
        extra_env: Additional environment variables.

    Returns:
        V1Pod object ready to create.
    """
    safe_name = sanitize_username(username)
    pod_name = f"loomai-{safe_name}"

    labels = {
        "app": "loomai",
        "component": "singleuser",
        "hub.loomai.io/username": safe_name,
    }

    # Base path for sub-path routing (CHP routes /user/{username}/ to this pod)
    base_path = f"/user/{safe_name}"

    # Environment variables
    env_vars = [
        # Bare host names, as in fabric_rc: FABlib adds the scheme itself
        V1EnvVar(name="FABRIC_CREDMGR_HOST", value=bare_host(settings.FABRIC_CM_HOST)),
        V1EnvVar(name="FABRIC_ORCHESTRATOR_HOST", value=bare_host(settings.FABRIC_ORCHESTRATOR_HOST)),
        V1EnvVar(name="FABRIC_CORE_API_HOST", value=bare_host(settings.FABRIC_CORE_API_HOST)),
        V1EnvVar(name="FABRIC_BASTION_HOST", value=bare_host(settings.FABRIC_BASTION_HOST)),
        V1EnvVar(name="FABRIC_CONFIG_DIR", value="/home/fabric/work/fabric_config"),
        V1EnvVar(name="FABRIC_TOKEN_LOCATION", value="/home/fabric/work/fabric_config/id_token.json"),
        V1EnvVar(name="LOOMAI_BASE_PATH", value=base_path),
        V1EnvVar(name="LOOMAI_HUB_URL", value=settings.HUB_BASE_URL),
        # Lets the backend tell the hub it is running a job, so the idle
        # culler does not stop the pod mid-run (app/routes/activity.py).
        V1EnvVar(name="LOOMAI_HUB_ACTIVITY_TOKEN", value=create_pod_activity_token(username)),
        # Lets the backend append its audit-record hashes to the hub, and
        # nothing else (app/routes/record_anchors.py).
        V1EnvVar(name="LOOMAI_HUB_RECORD_TOKEN", value=create_pod_record_token(username)),
        # CILogon tokens injected from K8s Secret
        V1EnvVar(
            name="CILOGON_ID_TOKEN",
            value_from=V1EnvVarSource(
                secret_key_ref=V1SecretKeySelector(
                    name=token_secret_name,
                    key="CILOGON_ID_TOKEN",
                    optional=True,
                ),
            ),
        ),
        V1EnvVar(
            name="CILOGON_REFRESH_TOKEN",
            value_from=V1EnvVarSource(
                secret_key_ref=V1SecretKeySelector(
                    name=token_secret_name,
                    key="CILOGON_REFRESH_TOKEN",
                    optional=True,
                ),
            ),
        ),
    ]
    # At-rest encryption master secret (secrets.atRest in the chart). Added
    # ahead of extra_env; neither per-spawn nor chart extras may shadow it. It is
    # not optional: a missing Secret should fail the spawn loudly rather than
    # silently start a pod that cannot read the user's encrypted settings.
    if settings.SINGLEUSER_SECRET_KEY_SECRET:
        env_vars.append(
            V1EnvVar(
                name="LOOMAI_SECRET_KEY",
                value_from=V1EnvVarSource(
                    secret_key_ref=V1SecretKeySelector(
                        name=settings.SINGLEUSER_SECRET_KEY_SECRET,
                        key=settings.SINGLEUSER_SECRET_KEY_SECRET_KEY or "LOOMAI_SECRET_KEY",
                        optional=False,
                    ),
                ),
            )
        )
    if extra_env:
        for k, v in extra_env.items():
            if k == "LOOMAI_SECRET_KEY" and settings.SINGLEUSER_SECRET_KEY_SECRET:
                continue
            env_vars.append(V1EnvVar(name=k, value=v))
    # Chart-level extras (e.g. OTEL_*) fill in only names nothing above has set:
    # hub-managed variables and per-spawn values always win.
    already = {e.name for e in env_vars}
    for k, v in configured_extra_env().items():
        if k not in already:
            env_vars.append(V1EnvVar(name=k, value=v))

    # Volume mounts — only the user storage PVC
    volume_mounts = [
        V1VolumeMount(
            name="user-storage",
            mount_path="/home/fabric/work",
        ),
    ]

    # Volumes
    volumes = [
        V1Volume(
            name="user-storage",
            persistent_volume_claim=V1PersistentVolumeClaimVolumeSource(
                claim_name=storage_pvc,
            ),
        ),
    ]

    # Readiness probe — check backend directly on port 8000
    readiness_probe = V1Probe(
        http_get=V1HTTPGetAction(
            path="/api/health",
            port=8000,
        ),
        initial_delay_seconds=10,
        period_seconds=5,
        timeout_seconds=3,
        failure_threshold=30,
    )

    # Container — expose port 3000 (nginx serves frontend + proxies /api to backend)
    container = V1Container(
        name="loomai",
        image=image,
        ports=[V1ContainerPort(container_port=3000, name="http")],
        env=env_vars,
        volume_mounts=volume_mounts,
        readiness_probe=readiness_probe,
        security_context=V1SecurityContext(
            allow_privilege_escalation=settings.SINGLEUSER_ALLOW_PRIVILEGE_ESCALATION,
        ),
        resources=V1ResourceRequirements(
            requests={
                "cpu": resources.get("cpu_request", settings.SINGLEUSER_CPU_REQUEST),
                "memory": resources.get("mem_request", settings.SINGLEUSER_MEM_REQUEST),
            },
            limits={
                "cpu": resources.get("cpu_limit", settings.SINGLEUSER_CPU_LIMIT),
                "memory": resources.get("mem_limit", settings.SINGLEUSER_MEM_LIMIT),
            },
        ),
    )

    # Use custom scheduler if configured (user-scheduler packs pods for autoscaling)
    scheduler_name = settings.LOOMAI_USER_SCHEDULER or None

    # Tolerate the user-pool taint so pods can land on dedicated user nodes
    tolerations = [
        V1Toleration(
            key="hub.loomai.net/dedicated",
            operator="Equal",
            value="user",
            effect="NoSchedule",
        ),
    ]

    # Schedule on nodes labeled for user workloads. "require" (hard) keeps user
    # pods only on the dedicated loomai-pool and triggers its autoscaler; "prefer"
    # (soft) allows spillover to other untainted nodes when no such node exists.
    node_purpose_term = V1NodeSelectorTerm(
        match_expressions=[
            V1NodeSelectorRequirement(
                key="hub.loomai.net/node-purpose",
                operator="In",
                values=["user"],
            ),
        ],
    )
    if settings.LOOMAI_NODE_PURPOSE_MATCH == "require":
        node_affinity = V1NodeAffinity(
            required_during_scheduling_ignored_during_execution=V1NodeSelector(
                node_selector_terms=[node_purpose_term],
            ),
        )
    else:
        node_affinity = V1NodeAffinity(
            preferred_during_scheduling_ignored_during_execution=[
                V1PreferredSchedulingTerm(weight=100, preference=node_purpose_term),
            ],
        )
    affinity = V1Affinity(node_affinity=node_affinity)

    pod = V1Pod(
        api_version="v1",
        kind="Pod",
        metadata=V1ObjectMeta(
            name=pod_name,
            namespace=settings.K8S_NAMESPACE,
            labels=labels,
        ),
        spec=V1PodSpec(
            containers=[container],
            volumes=volumes,
            restart_policy="Never",
            automount_service_account_token=False,
            scheduler_name=scheduler_name,
            tolerations=tolerations,
            affinity=affinity,
        ),
    )

    return pod
