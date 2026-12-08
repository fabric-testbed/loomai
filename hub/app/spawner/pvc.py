"""Kubernetes PVC management for user storage."""

from __future__ import annotations

import logging

from kubernetes_asyncio import client as k8s_client
from kubernetes_asyncio.client import ApiException

from app.config import settings
from app.spawner.kubespawner import _ensure_k8s_client, core_v1_api
from app.spawner.pod_template import sanitize_username
from app.spawner.restore import (
    RESTORE_ANNOTATION,
    RESTORE_PENDING,
    StatusCallback,
    listed_as_archived,
    read_pvc,
    restore_home,
    wait_for_fence,
)

logger = logging.getLogger(__name__)


def user_pvc_name(username: str) -> str:
    """Name of the home PVC for a hub user."""
    return f"loomai-user-{sanitize_username(username)}"


async def ensure_user_pvc(
    username: str,
    capacity: str | None = None,
    storage_class: str | None = None,
    on_status: StatusCallback | None = None,
) -> str:
    """Create a PVC for the user if it doesn't already exist.

    When home archiving is enabled this also guarantees the volume is ready
    to mount: it waits while the archiver holds the PVC, and a PVC the
    archiver listed as archived (or one whose earlier restore never finished)
    is restored from the user's archive before returning, so the pod always
    starts on the user's old files. ``on_status`` receives progress messages
    for the spawn page.

    Args:
        username: Hub username (FABRIC UUID).
        capacity: Storage capacity (e.g. "10Gi"). Defaults to settings.
        storage_class: K8s storage class name. Defaults to settings.
        on_status: Optional callback for user-facing progress messages.

    Returns:
        The PVC name.
    """
    await _ensure_k8s_client()

    safe_name = sanitize_username(username)
    pvc_name = user_pvc_name(username)
    namespace = settings.K8S_NAMESPACE
    capacity = capacity or settings.SINGLEUSER_STORAGE_CAPACITY
    storage_class = storage_class or settings.SINGLEUSER_STORAGE_CLASS or None
    archive = settings.HOME_ARCHIVE_ENABLED

    core_v1 = core_v1_api()

    pvc_manifest = k8s_client.V1PersistentVolumeClaim(
        api_version="v1",
        kind="PersistentVolumeClaim",
        metadata=k8s_client.V1ObjectMeta(
            name=pvc_name,
            namespace=namespace,
            labels={
                "app": "loomai",
                "component": "user-storage",
                "hub.loomai.io/username": safe_name,
            },
            # Set to pending below when this PVC is to be restored.
            annotations=None,
        ),
        spec=k8s_client.V1PersistentVolumeClaimSpec(
            access_modes=["ReadWriteOnce"],
            resources=k8s_client.V1VolumeResourceRequirements(
                requests={"storage": capacity},
            ),
            storage_class_name=storage_class,
        ),
    )

    # Normally one pass; a create conflict (a concurrent spawn) goes round
    # again so this spawn also waits for that PVC's restore.
    for _ in range(3):
        if archive:
            existing = await wait_for_fence(
                core_v1, pvc_name, settings.SINGLEUSER_START_TIMEOUT, on_status
            )
        else:
            existing = await read_pvc(core_v1, pvc_name)

        if existing is not None:
            logger.info("PVC %s already exists", pvc_name)
            annotations = existing.metadata.annotations or {}
            if archive and annotations.get(RESTORE_ANNOTATION) == RESTORE_PENDING:
                logger.info("Waiting for unfinished home restore of %s", pvc_name)
                await restore_home(username, pvc_name, existing.metadata.uid,
                                   on_status=on_status)
            return pvc_name

        restore = archive and await listed_as_archived(core_v1, pvc_name)
        # Created as pending so a hub crash before the restore finishes still
        # leads to a retry on the next spawn.
        pvc_manifest.metadata.annotations = (
            {RESTORE_ANNOTATION: RESTORE_PENDING} if restore else None
        )
        try:
            created = await core_v1.create_namespaced_persistent_volume_claim(
                namespace=namespace, body=pvc_manifest
            )
            logger.info("Created PVC %s (%s, class=%s)", pvc_name, capacity, storage_class)
        except ApiException as e:
            if e.status == 409:
                logger.info("PVC %s was created concurrently", pvc_name)
                continue
            logger.error("Failed to create PVC %s: %s", pvc_name, e)
            raise

        if restore:
            await restore_home(username, pvc_name, created.metadata.uid, on_status=on_status)
        return pvc_name

    raise RuntimeError(f"Could not create or find PVC {pvc_name}")
