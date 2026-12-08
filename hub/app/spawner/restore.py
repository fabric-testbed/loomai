"""Restore an archived home volume before the user's pod starts.

The home-archiver CronJob tars idle home volumes into GCS and deletes the
PVC. When such a user spawns again, ``ensure_user_pvc`` creates a fresh PVC
and calls :func:`restore_home`, which runs the archiver image in a short-lived
pod to unpack the archive into the volume. Only PVCs the archiver listed in the
``home-archive-index`` ConfigMap are restored, so brand-new users skip it.
See docs/HOME_ARCHIVE.md.

User pods never get bucket credentials; only the restore pod mounts the
``home-archiver-gcp-key`` Secret.
"""

from __future__ import annotations

import asyncio
import datetime
import hashlib
import logging
import time
from typing import Callable

from kubernetes_asyncio import client as k8s_client
from kubernetes_asyncio.client import ApiException

from app.config import settings
from app.spawner.kubespawner import _ensure_k8s_client, core_v1_api
from app.spawner.pod_template import sanitize_username

logger = logging.getLogger(__name__)

# PVC annotation recording restore progress. "pending" means the PVC was
# created but the restore has not finished, so the next spawn must retry it
# rather than hand the user an empty home.
RESTORE_ANNOTATION = "hub.loomai.io/home-restore"
RESTORE_PENDING = "pending"
RESTORE_DONE = "done"

# Set by the archiver while it archives a PVC; the hub must not mount it.
# A fence older than the TTL is treated as left over from a crashed run.
ARCHIVING_ANNOTATION = "home-archiver/archiving"
ARCHIVING_TTL = datetime.timedelta(hours=2)

# UID of the PVC a restore pod was started for. The pod name is fixed per PVC
# name, so a pod left over from an earlier PVC of the same name (hub restarted
# before cleaning it up, PVC since archived and recreated) must never vouch
# for the new, empty volume.
PVC_UID_ANNOTATION = "home-archiver/pvc-uid"

# ConfigMap of archived PVCs ({pvc name: archived-at}), written by the archiver
# before it deletes a PVC. Only listed PVCs are restored, so a brand-new user
# never waits for a restore pod; the entry is removed once restored.
INDEX_CONFIGMAP = "home-archive-index"

# Messages for the spawn progress stream.
STATUS_WAIT_FENCE = "Your home directory is being archived; waiting for that to finish..."
STATUS_RESTORING = "Restoring your home directory from the archive. This can take a few minutes..."
STATUS_RESTORED = "Your home directory has been restored."

StatusCallback = Callable[[str], None]

_POLL_INTERVAL = 2

_KEY_DIR = "/var/run/secrets/home-archiver"


class RestoreError(RuntimeError):
    """The archived home could not be restored."""


def restore_pod_name(pvc_name: str) -> str:
    """One fixed restore pod name per PVC, so concurrent or retried spawns
    share a single worker instead of racing on the same volume."""
    return f"loomai-restore-{hashlib.sha256(pvc_name.encode()).hexdigest()[:16]}"


def build_restore_pod(username: str, pvc_name: str, pvc_uid: str) -> k8s_client.V1Pod:
    """Build the restore pod manifest for a user's PVC (by its UID)."""
    safe_name = sanitize_username(username)
    return k8s_client.V1Pod(
        api_version="v1",
        kind="Pod",
        metadata=k8s_client.V1ObjectMeta(
            name=restore_pod_name(pvc_name),
            namespace=settings.K8S_NAMESPACE,
            labels={
                "app": "loomai",
                "component": "home-restore",
                "hub.loomai.io/username": safe_name,
            },
            annotations={PVC_UID_ANNOTATION: pvc_uid},
        ),
        spec=k8s_client.V1PodSpec(
            restart_policy="Never",
            service_account_name=settings.HOME_ARCHIVE_SERVICE_ACCOUNT,
            # Root so tar can restore the original file ownership.
            security_context=k8s_client.V1PodSecurityContext(run_as_user=0),
            containers=[
                k8s_client.V1Container(
                    name="restore",
                    image=settings.HOME_ARCHIVE_IMAGE,
                    args=[
                        "restore",
                        "--hub", "loomai",
                        "--pvc", pvc_name,
                        "--mount", "/data",
                    ],
                    env=[
                        k8s_client.V1EnvVar(
                            name="ARCHIVE_BUCKET", value=settings.HOME_ARCHIVE_BUCKET
                        ),
                        k8s_client.V1EnvVar(name="NAMESPACE", value=settings.K8S_NAMESPACE),
                        k8s_client.V1EnvVar(
                            name="GOOGLE_APPLICATION_CREDENTIALS", value=f"{_KEY_DIR}/key.json"
                        ),
                    ],
                    volume_mounts=[
                        k8s_client.V1VolumeMount(name="home", mount_path="/data"),
                        k8s_client.V1VolumeMount(
                            name="gcp-key", mount_path=_KEY_DIR, read_only=True
                        ),
                    ],
                    resources=k8s_client.V1ResourceRequirements(
                        requests={"cpu": "100m", "memory": "128Mi"},
                        limits={"cpu": "1", "memory": "512Mi"},
                    ),
                )
            ],
            volumes=[
                k8s_client.V1Volume(
                    name="home",
                    persistent_volume_claim=k8s_client.V1PersistentVolumeClaimVolumeSource(
                        claim_name=pvc_name
                    ),
                ),
                k8s_client.V1Volume(
                    name="gcp-key",
                    secret=k8s_client.V1SecretVolumeSource(
                        secret_name=settings.HOME_ARCHIVE_KEY_SECRET
                    ),
                ),
            ],
        ),
    )


def fence_active(annotations: dict | None, now: datetime.datetime | None = None) -> bool:
    """True if the archiver is currently archiving this PVC."""
    stamp = (annotations or {}).get(ARCHIVING_ANNOTATION)
    if not stamp:
        return False
    try:
        fenced_at = datetime.datetime.fromisoformat(stamp)
    except ValueError:
        return False
    if fenced_at.tzinfo is None:
        fenced_at = fenced_at.replace(tzinfo=datetime.timezone.utc)
    now = now or datetime.datetime.now(datetime.timezone.utc)
    return now - fenced_at < ARCHIVING_TTL


async def read_pvc(core_v1, pvc_name: str):
    """The PVC, or None if it does not exist."""
    try:
        return await core_v1.read_namespaced_persistent_volume_claim(
            name=pvc_name, namespace=settings.K8S_NAMESPACE
        )
    except ApiException as e:
        if e.status == 404:
            return None
        raise


async def wait_for_fence(core_v1, pvc_name: str, timeout: int,
                         on_status: StatusCallback | None = None):
    """Wait while the archiver holds the PVC. Returns the PVC (or None if the
    archiver deleted it); raises RestoreError if the fence outlasts timeout."""
    deadline = time.monotonic() + timeout
    told = False
    while True:
        pvc = await read_pvc(core_v1, pvc_name)
        if pvc is None or not fence_active(pvc.metadata.annotations):
            return pvc
        if on_status and not told:
            on_status(STATUS_WAIT_FENCE)
            told = True
        if time.monotonic() >= deadline:
            raise RestoreError(
                "Your home directory is being archived right now. "
                "Please try again in a few minutes."
            )
        await asyncio.sleep(_POLL_INTERVAL)


async def listed_as_archived(core_v1, pvc_name: str) -> bool:
    """True if the archiver listed this PVC in the archive index.

    An unreadable index (anything but 404) counts as listed: the restore pod
    is a no-op without an archive, so being unsure costs only time, whereas
    skipping a real restore would hand the user an empty home.
    """
    try:
        cm = await core_v1.read_namespaced_config_map(
            name=INDEX_CONFIGMAP, namespace=settings.K8S_NAMESPACE
        )
    except ApiException as e:
        if e.status == 404:
            return False  # nothing has been archived yet
        logger.warning("Cannot read %s (%s); checking for an archive", INDEX_CONFIGMAP, e.status)
        return True
    return pvc_name in (cm.data or {})


async def _unlist(core_v1, pvc_name: str) -> None:
    try:
        await core_v1.patch_namespaced_config_map(
            name=INDEX_CONFIGMAP,
            namespace=settings.K8S_NAMESPACE,
            body={"data": {pvc_name: None}},
        )
    except ApiException as e:
        if e.status != 404:
            logger.warning("Could not unlist %s from %s: %s", pvc_name, INDEX_CONFIGMAP, e.status)


async def restore_home(
    username: str,
    pvc_name: str,
    pvc_uid: str,
    timeout: int | None = None,
    on_status: StatusCallback | None = None,
) -> None:
    """Make sure the restore of this PVC (identified by its UID) has finished,
    running it if needed.

    Joins the restore pod for this PVC if one is already running (another
    spawn, or one left behind by a hub restart) and starts one otherwise. A
    pod started for an earlier PVC of the same name is deleted, never trusted.
    Marks the PVC ``done`` and unlists it from the archive index on success.
    On failure the PVC stays ``pending`` so the next spawn retries, and
    :class:`RestoreError` is raised.
    """
    await _ensure_k8s_client()
    core_v1 = core_v1_api()
    namespace = settings.K8S_NAMESPACE
    timeout = timeout or settings.SINGLEUSER_START_TIMEOUT
    pod_name = restore_pod_name(pvc_name)
    deadline = time.monotonic() + timeout
    if on_status:
        on_status(STATUS_RESTORING)

    while time.monotonic() < deadline:
        try:
            pod = await core_v1.read_namespaced_pod(name=pod_name, namespace=namespace)
        except ApiException as e:
            if e.status != 404:
                raise
            pod = None

        if pod is not None and (pod.metadata.annotations or {}).get(PVC_UID_ANNOTATION) != pvc_uid:
            # Left over from an earlier PVC of the same name: its result says
            # nothing about this volume. Remove that exact pod and start afresh.
            logger.warning("Deleting stale restore pod %s for %s", pod_name, pvc_name)
            await _delete_pod(core_v1, pod)
            await asyncio.sleep(_POLL_INTERVAL)
            continue

        if pod is None:
            # No worker: a concurrent spawn may already have finished the
            # restore; otherwise start one.
            pvc = await read_pvc(core_v1, pvc_name)
            annotations = (pvc.metadata.annotations or {}) if pvc else {}
            if annotations.get(RESTORE_ANNOTATION) == RESTORE_DONE:
                return
            try:
                await core_v1.create_namespaced_pod(
                    namespace=namespace, body=build_restore_pod(username, pvc_name, pvc_uid)
                )
                logger.info("Started home restore pod %s for %s", pod_name, pvc_name)
            except ApiException as e:
                if e.status != 409:
                    raise
            await asyncio.sleep(_POLL_INTERVAL)
            continue

        phase = pod.status.phase if pod.status else None
        if phase == "Succeeded":
            # metadata.uid makes the patch conditional on the same PVC.
            await core_v1.patch_namespaced_persistent_volume_claim(
                name=pvc_name,
                namespace=namespace,
                body={"metadata": {"uid": pvc_uid,
                                   "annotations": {RESTORE_ANNOTATION: RESTORE_DONE}}},
            )
            await _delete_pod(core_v1, pod)
            await _unlist(core_v1, pvc_name)
            logger.info("Home restore finished for %s", pvc_name)
            if on_status:
                on_status(STATUS_RESTORED)
            return
        if phase == "Failed":
            await _delete_pod(core_v1, pod)
            raise RestoreError(
                f"Restoring the home volume for {username} failed "
                f"(restore pod {pod_name}); it will be retried on the next start"
            )
        await asyncio.sleep(_POLL_INTERVAL)

    # A still-running worker is left in place; the next spawn adopts it.
    raise RestoreError(
        f"Restoring the home volume for {username} timed out after {timeout}s "
        f"(restore pod {pod_name}); it will be retried on the next start"
    )


async def _delete_pod(core_v1, pod) -> None:
    """Delete exactly this pod (UID precondition), never a newer worker that a
    concurrent spawn has since created under the same name."""
    try:
        await core_v1.delete_namespaced_pod(
            name=pod.metadata.name,
            namespace=settings.K8S_NAMESPACE,
            body=k8s_client.V1DeleteOptions(
                preconditions=k8s_client.V1Preconditions(uid=pod.metadata.uid)
            ),
        )
    except ApiException as e:
        if e.status not in (404, 409):
            logger.warning("Could not delete restore pod %s: %s", pod.metadata.name, e)
