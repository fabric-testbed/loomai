"""Home volume archive: candidate API and restore-on-spawn.

An archived user's PVC no longer exists; recreating it must restore their
files before the pod starts, and a failed restore must be retried rather than
leaving the user on an empty home. See docs/HOME_ARCHIVE.md.
"""

from __future__ import annotations

import asyncio
import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException
from kubernetes_asyncio.client import ApiException

from app.config import settings
from app.db.models import Server, User
from app.routes import archive_api as A
from app.spawner import pvc as P
from app.spawner import restore as R

NOW = datetime.datetime.utcnow()
OLD = NOW - datetime.timedelta(days=400)
RECENT = NOW - datetime.timedelta(days=10)


@pytest.fixture
def archive_on(monkeypatch):
    monkeypatch.setattr(settings, "HOME_ARCHIVE_ENABLED", True)
    monkeypatch.setattr(settings, "HOME_ARCHIVE_BUCKET", "test-bucket")
    monkeypatch.setattr(settings, "ARCHIVER_API_TOKEN", "s3cret")


def _request(auth: str | None):
    headers = {"Authorization": auth} if auth is not None else {}
    return SimpleNamespace(headers=headers)


# ---------------------------------------------------------------- auth


class TestArchiverAuth:
    def test_disabled_without_token(self, monkeypatch):
        monkeypatch.setattr(settings, "ARCHIVER_API_TOKEN", "")
        with pytest.raises(HTTPException) as e:
            A._require_archiver(_request("Bearer anything"))
        assert e.value.status_code == 404

    @pytest.mark.parametrize("auth", [None, "Bearer wrong", "s3cret", "Basic s3cret"])
    def test_rejects_bad_credentials(self, archive_on, auth):
        with pytest.raises(HTTPException) as e:
            A._require_archiver(_request(auth))
        assert e.value.status_code == 401

    def test_accepts_token(self, archive_on):
        A._require_archiver(_request("Bearer s3cret"))


# ---------------------------------------------------------------- candidates


async def _add(db_maker, n, username, *, login, created=OLD, state="stopped", activity=None):
    async with db_maker() as db:
        db.add(User(id=n, username=username, sub=f"sub-{n}", created_at=created, last_login=login))
        db.add(Server(user_id=n, name="", state=state, last_activity=activity))
        await db.commit()


class TestCandidates:
    async def test_selects_only_idle_stopped_users(self, db_maker):
        await _add(db_maker, 1, "idle", login=OLD, activity=OLD)
        await _add(db_maker, 2, "recent-login", login=RECENT)
        await _add(db_maker, 3, "recent-server", login=OLD, activity=RECENT)
        await _add(db_maker, 4, "running", login=OLD, state="ready")
        await _add(db_maker, 5, "pending", login=OLD, state="pending")

        async with db_maker() as db:
            body = await A.archive_candidates(days=365, db=db)

        assert [c["username"] for c in body["candidates"]] == ["idle"]
        c = body["candidates"][0]
        assert c["pvc_name"] == P.user_pvc_name("idle")
        assert c["last_activity"].endswith("Z")

    async def test_user_without_server_record(self, db_maker):
        async with db_maker() as db:
            db.add(User(id=1, username="never-spawned", sub="s1", created_at=OLD, last_login=OLD))
            await db.commit()
        async with db_maker() as db:
            body = await A.archive_candidates(days=365, db=db)
        assert [c["username"] for c in body["candidates"]] == ["never-spawned"]

    async def test_threshold_is_respected(self, db_maker):
        await _add(db_maker, 1, "u", login=NOW - datetime.timedelta(days=100))
        async with db_maker() as db:
            assert (await A.archive_candidates(days=365, db=db))["candidates"] == []
            assert len((await A.archive_candidates(days=90, db=db))["candidates"]) == 1


# ---------------------------------------------------------------- ensure_user_pvc

UID = "pvc-uid-new"
PVC_NAME = "loomai-user-alice"


def _pvc(annotations=None, uid=UID):
    return SimpleNamespace(metadata=SimpleNamespace(annotations=annotations, uid=uid))


NOT_FOUND = ApiException(status=404)


def _index(*names):
    return SimpleNamespace(data={n: "2026-01-01T00:00:00+00:00" for n in names})


def _core(*reads, index=None):
    """reads: successive results of reading the PVC (NOT_FOUND for missing).
    index: the archive index ConfigMap (default: lists alice's PVC)."""
    core = MagicMock()
    core.read_namespaced_persistent_volume_claim = AsyncMock(side_effect=list(reads))
    core.create_namespaced_persistent_volume_claim = AsyncMock(return_value=_pvc())
    core.read_namespaced_config_map = AsyncMock(
        return_value=index if index is not None else _index(PVC_NAME))
    return core


async def _ensure(core, restore, on_status=None):
    with patch.object(P, "_ensure_k8s_client", AsyncMock()), \
         patch.object(P, "core_v1_api", return_value=core), \
         patch.object(P, "restore_home", restore), \
         patch.object(R, "_POLL_INTERVAL", 0):
        return await P.ensure_user_pvc("alice", on_status=on_status)


def _fence(minutes_ago):
    t = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(minutes=minutes_ago)
    return {R.ARCHIVING_ANNOTATION: t.isoformat()}


class TestEnsurePvc:
    async def test_archived_pvc_is_created_pending_and_restored(self, archive_on):
        core, restore = _core(NOT_FOUND), AsyncMock()
        name = await _ensure(core, restore)
        assert name == PVC_NAME
        assert restore.await_args.args == ("alice", name, UID)
        body = core.create_namespaced_persistent_volume_claim.await_args.kwargs["body"]
        assert body.metadata.annotations == {R.RESTORE_ANNOTATION: R.RESTORE_PENDING}

    async def test_never_archived_user_gets_plain_pvc(self, archive_on):
        core, restore = _core(NOT_FOUND, index=_index("loomai-user-bob")), AsyncMock()
        await _ensure(core, restore)
        restore.assert_not_awaited()
        body = core.create_namespaced_persistent_volume_claim.await_args.kwargs["body"]
        assert body.metadata.annotations is None

    async def test_missing_index_means_nothing_archived(self, archive_on):
        core, restore = _core(NOT_FOUND), AsyncMock()
        core.read_namespaced_config_map.side_effect = ApiException(status=404)
        await _ensure(core, restore)
        restore.assert_not_awaited()

    async def test_unreadable_index_falls_back_to_restore(self, archive_on):
        core, restore = _core(NOT_FOUND), AsyncMock()
        core.read_namespaced_config_map.side_effect = ApiException(status=500)
        await _ensure(core, restore)
        restore.assert_awaited_once()

    async def test_existing_pvc_skips_restore_and_index(self, archive_on):
        restore = AsyncMock()
        for core in (_core(_pvc({R.RESTORE_ANNOTATION: R.RESTORE_DONE})), _core(_pvc(None))):
            await _ensure(core, restore)
            core.read_namespaced_config_map.assert_not_awaited()
        restore.assert_not_awaited()

    async def test_pending_restore_is_retried_with_pvc_uid(self, archive_on):
        restore = AsyncMock()
        await _ensure(_core(_pvc({R.RESTORE_ANNOTATION: R.RESTORE_PENDING}, uid="u-9")), restore)
        assert restore.await_args.args == ("alice", PVC_NAME, "u-9")

    async def test_disabled_never_restores(self, monkeypatch):
        monkeypatch.setattr(settings, "HOME_ARCHIVE_ENABLED", False)
        core, restore = _core(NOT_FOUND), AsyncMock()
        await _ensure(core, restore)
        restore.assert_not_awaited()
        core.read_namespaced_config_map.assert_not_awaited()
        body = core.create_namespaced_persistent_volume_claim.await_args.kwargs["body"]
        assert body.metadata.annotations is None

    async def test_concurrent_create_still_waits_for_restore(self, archive_on):
        # Lost the create race: the PVC now exists and is pending, so this
        # spawn must wait for the restore too rather than start the pod.
        core = _core(NOT_FOUND, _pvc({R.RESTORE_ANNOTATION: R.RESTORE_PENDING}))
        core.create_namespaced_persistent_volume_claim.side_effect = ApiException(status=409)
        restore = AsyncMock()
        await _ensure(core, restore)
        restore.assert_awaited_once()

    async def test_waits_out_archive_fence(self, archive_on):
        # Fenced, then the archiver deletes the PVC: recreate and restore.
        core = _core(_pvc(_fence(1)), NOT_FOUND)
        restore, seen = AsyncMock(), []
        await _ensure(core, restore, on_status=seen.append)
        core.create_namespaced_persistent_volume_claim.assert_awaited_once()
        restore.assert_awaited_once()
        assert seen == [R.STATUS_WAIT_FENCE]

    async def test_stale_fence_is_ignored(self, archive_on):
        restore = AsyncMock()
        await _ensure(_core(_pvc(_fence(300))), restore)
        restore.assert_not_awaited()

    async def test_fence_that_never_lifts_fails_spawn(self, archive_on, monkeypatch):
        monkeypatch.setattr(settings, "SINGLEUSER_START_TIMEOUT", 0)
        core = _core(*[_pvc(_fence(1))] * 5)
        with pytest.raises(R.RestoreError, match="being archived"):
            await _ensure(core, AsyncMock())
        core.create_namespaced_persistent_volume_claim.assert_not_awaited()


# ---------------------------------------------------------------- restore_home


def _pod(phase, uid=UID, pod_uid="pod-uid"):
    return SimpleNamespace(
        status=SimpleNamespace(phase=phase),
        metadata=SimpleNamespace(name=R.restore_pod_name(PVC_NAME), uid=pod_uid,
                                 annotations={R.PVC_UID_ANNOTATION: uid}),
    )


def _restore_core(pods, pvc_annotations=None):
    """pods: successive read_namespaced_pod results (NOT_FOUND for none)."""
    core = MagicMock()
    core.read_namespaced_pod = AsyncMock(side_effect=list(pods))
    core.read_namespaced_persistent_volume_claim = AsyncMock(return_value=_pvc(pvc_annotations))
    core.create_namespaced_pod = AsyncMock()
    core.delete_namespaced_pod = AsyncMock()
    core.patch_namespaced_persistent_volume_claim = AsyncMock()
    core.patch_namespaced_config_map = AsyncMock()
    return core


async def _restore(core, timeout=None, on_status=None):
    with patch.object(R, "_ensure_k8s_client", AsyncMock()), \
         patch.object(R, "core_v1_api", return_value=core), \
         patch.object(R, "_POLL_INTERVAL", 0):
        await R.restore_home("alice", PVC_NAME, UID, timeout=timeout, on_status=on_status)


def _done(core):
    body = core.patch_namespaced_persistent_volume_claim.await_args.kwargs["body"]
    return (body["metadata"]["annotations"][R.RESTORE_ANNOTATION] == R.RESTORE_DONE
            and body["metadata"]["uid"] == UID)


class TestRestoreHome:
    async def test_starts_worker_marks_done_and_unlists(self, archive_on):
        seen = []
        core = _restore_core([NOT_FOUND, _pod("Pending"), _pod("Running"), _pod("Succeeded")],
                             {R.RESTORE_ANNOTATION: R.RESTORE_PENDING})
        await _restore(core, on_status=seen.append)
        pod = core.create_namespaced_pod.await_args.kwargs["body"]
        assert pod.metadata.name == R.restore_pod_name(PVC_NAME)
        assert pod.metadata.annotations == {R.PVC_UID_ANNOTATION: UID}
        assert _done(core)
        core.delete_namespaced_pod.assert_awaited_once()
        kw = core.patch_namespaced_config_map.await_args.kwargs
        assert kw["name"] == R.INDEX_CONFIGMAP and kw["body"] == {"data": {PVC_NAME: None}}
        assert seen == [R.STATUS_RESTORING, R.STATUS_RESTORED]

    async def test_adopts_running_worker(self, archive_on):
        # e.g. left behind by a hub restart: never start a second one.
        core = _restore_core([_pod("Running"), _pod("Succeeded")])
        await _restore(core)
        core.create_namespaced_pod.assert_not_awaited()
        assert _done(core)

    async def test_stale_worker_from_earlier_pvc_is_not_trusted(self, archive_on):
        # A Succeeded pod left over from a previous PVC of the same name must
        # not mark the recreated (empty) PVC as restored.
        core = _restore_core([_pod("Succeeded", uid="pvc-uid-old", pod_uid="stale"),
                              NOT_FOUND, _pod("Succeeded")],
                             {R.RESTORE_ANNOTATION: R.RESTORE_PENDING})
        await _restore(core)
        first = core.delete_namespaced_pod.await_args_list[0].kwargs
        assert first["body"].preconditions.uid == "stale"
        core.create_namespaced_pod.assert_awaited_once()
        assert _done(core)

    async def test_stale_worker_already_replaced_is_kept(self, archive_on):
        # Another spawn replaced the stale pod between our read and delete:
        # the UID-conditional delete gets 409 and we adopt the live worker.
        core = _restore_core([_pod("Succeeded", uid="pvc-uid-old", pod_uid="stale"),
                              _pod("Running", pod_uid="fresh"), _pod("Succeeded", pod_uid="fresh")])
        core.delete_namespaced_pod.side_effect = [ApiException(status=409), None]
        await _restore(core)
        core.create_namespaced_pod.assert_not_awaited()
        assert _done(core)

    async def test_create_conflict_joins_the_other_worker(self, archive_on):
        core = _restore_core([NOT_FOUND, _pod("Succeeded")],
                             {R.RESTORE_ANNOTATION: R.RESTORE_PENDING})
        core.create_namespaced_pod.side_effect = ApiException(status=409)
        await _restore(core)
        assert _done(core)

    async def test_worker_already_finished_by_other_spawn(self, archive_on):
        core = _restore_core([NOT_FOUND], {R.RESTORE_ANNOTATION: R.RESTORE_DONE})
        await _restore(core)
        core.create_namespaced_pod.assert_not_awaited()
        core.patch_namespaced_persistent_volume_claim.assert_not_awaited()

    async def test_failure_keeps_pending_and_raises(self, archive_on):
        core = _restore_core([_pod("Running"), _pod("Failed")])
        with pytest.raises(R.RestoreError, match="failed"):
            await _restore(core)
        core.patch_namespaced_persistent_volume_claim.assert_not_awaited()
        core.patch_namespaced_config_map.assert_not_awaited()
        core.delete_namespaced_pod.assert_awaited_once()

    async def test_timeout_leaves_worker_for_next_spawn(self, archive_on):
        core = _restore_core([_pod("Running")] * 1000)
        with patch.object(R.time, "monotonic", side_effect=[0, 0, 5, 10]):
            with pytest.raises(R.RestoreError, match="timed out after 8s"):
                await _restore(core, timeout=8)
        core.delete_namespaced_pod.assert_not_awaited()
        core.patch_namespaced_persistent_volume_claim.assert_not_awaited()

    def test_pod_runs_restore_as_archiver(self, archive_on):
        pod = R.build_restore_pod("alice", PVC_NAME, UID)
        c = pod.spec.containers[0]
        assert pod.spec.service_account_name == settings.HOME_ARCHIVE_SERVICE_ACCOUNT
        assert pod.spec.restart_policy == "Never"
        assert c.args == ["restore", "--hub", "loomai", "--pvc", PVC_NAME, "--mount", "/data"]
        env = {e.name: e.value for e in c.env}
        assert env["ARCHIVE_BUCKET"] == "test-bucket" and env["NAMESPACE"] == settings.K8S_NAMESPACE
        assert pod.spec.volumes[0].persistent_volume_claim.claim_name == PVC_NAME
        assert pod.spec.volumes[1].secret.secret_name == settings.HOME_ARCHIVE_KEY_SECRET
        assert env["GOOGLE_APPLICATION_CREDENTIALS"] == "/var/run/secrets/home-archiver/key.json"
        assert pod.metadata.annotations == {R.PVC_UID_ANNOTATION: UID}
        assert len(pod.metadata.name) <= 63


# ---------------------------------------------------------------- spawn progress


class TestSpawnStatus:
    async def test_restore_messages_stream_before_pvc_name(self, monkeypatch):
        from app.routes import spawn as S

        async def fake_ensure(username, on_status=None):
            on_status(R.STATUS_RESTORING)
            await asyncio.sleep(0.01)
            on_status(R.STATUS_RESTORED)
            return "loomai-user-" + username

        monkeypatch.setattr(S, "ensure_user_pvc", fake_ensure)
        out = [x async for x in S._ensure_pvc_with_status("alice")]
        assert out == [("status", R.STATUS_RESTORING), ("status", R.STATUS_RESTORED),
                       ("pvc", "loomai-user-alice")]

    async def test_errors_propagate(self, monkeypatch):
        from app.routes import spawn as S

        async def failing(username, on_status=None):
            raise R.RestoreError("Restoring failed")

        monkeypatch.setattr(S, "ensure_user_pvc", failing)
        with pytest.raises(R.RestoreError):
            [x async for x in S._ensure_pvc_with_status("alice")]
