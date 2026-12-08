"""Cull policy and the activity / session-status endpoints."""

from __future__ import annotations

import datetime
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.auth.pod_token import create_pod_activity_token, username_from_pod_activity_token
from app.auth.session import COOKIE_NAME, create_session_cookie
from app.config import settings
from app.culler import idle_culler
from app.culler.policy import CullPolicy, cull_deadline as _cull_deadline, effective_activity
from app.db.models import Server
from app.routes import activity

H = 3600
POLICY = CullPolicy(idle_timeout=2 * H, max_age=24 * H, max_age_idle_grace=900, busy_max=12 * H, legacy_timeout=8 * H)
T0 = datetime.datetime(2026, 12, 8, 9, 0, 0)


def cull_deadline(started, last_activity, last_busy, policy, activity_reported=True):
    return _cull_deadline(started, last_activity, last_busy, policy, activity_reported=activity_reported)


def at(hours: float) -> datetime.datetime:
    return T0 + datetime.timedelta(hours=hours)


@pytest.fixture(autouse=True)
def stable_cookie_secret(monkeypatch):
    # Without COOKIE_SECRET the hub generates a new secret on every read.
    monkeypatch.setattr(settings, "COOKIE_SECRET", "test-cookie-secret")


class FakeRequest:
    def __init__(self, username: str | None = None, bearer: str | None = None):
        self.cookies = {COOKIE_NAME: create_session_cookie(username)} if username else {}
        self.headers = {"Authorization": f"Bearer {bearer}"} if bearer else {}


class TestPolicy:
    def test_a_server_that_never_reported_keeps_the_legacy_lifetime(self):
        # Old image: the hub upgrade must not cut it off at the new 2 h.
        d = cull_deadline(T0, T0, None, POLICY, activity_reported=False)
        assert (d.at, d.reason) == (at(8), "legacy")

    def test_a_report_seconds_after_spawn_is_still_a_report(self):
        # The page of a new image can load right after the pod starts.
        soon = T0 + datetime.timedelta(seconds=3)
        d = cull_deadline(T0, soon, None, POLICY, activity_reported=True)
        assert (d.at, d.reason) == (soon + datetime.timedelta(hours=2), "idle")

    def test_idle_deadline_is_two_hours_after_the_last_user_activity(self):
        d = cull_deadline(T0, at(3), None, POLICY)
        assert (d.at, d.reason) == (at(5), "idle")

    def test_activity_keeps_moving_the_deadline(self):
        assert cull_deadline(T0, at(7.5), None, POLICY).at == at(9.5)

    def test_an_old_server_in_use_is_not_stopped_for_its_age(self):
        # 30 h old, user active 5 minutes ago: only the short lull applies.
        d = cull_deadline(T0, at(30), None, POLICY)
        assert d.reason == "max_age"
        assert d.at == at(30) + datetime.timedelta(seconds=900)

    def test_max_age_never_stops_a_server_before_24_hours(self):
        d = cull_deadline(T0, at(23), None, POLICY)
        # Idle would be 25 h; max age applies first, at 24 h (lull already met).
        assert (d.at, d.reason) == (at(24), "max_age")

    def test_a_running_job_keeps_the_server_alive_with_no_user(self):
        # User last active at 1 h, job still reporting at 6 h.
        assert effective_activity(T0, at(1), at(6), POLICY) == at(6)
        assert cull_deadline(T0, at(1), at(6), POLICY).at == at(8)

    def test_a_running_job_only_counts_up_to_the_cap(self):
        # Job reporting 20 h after the user left: capped at 12 h past the user.
        assert effective_activity(T0, at(1), at(21), POLICY) == at(13)
        assert cull_deadline(T0, at(1), at(21), POLICY).at == at(15)

    def test_user_activity_resets_the_job_cap(self):
        assert effective_activity(T0, at(20), at(21), POLICY) == at(21)

    def test_nothing_known_means_no_deadline(self):
        assert cull_deadline(None, None, None, POLICY) is None


class TestPodToken:
    def test_round_trip(self):
        assert username_from_pod_activity_token(create_pod_activity_token("alice")) == "alice"

    def test_a_session_cookie_is_not_a_pod_token(self):
        assert username_from_pod_activity_token(create_session_cookie("alice")) is None

    def test_garbage_is_rejected(self):
        assert username_from_pod_activity_token("not-a-token") is None


async def _server(db_maker) -> Server:
    async with db_maker() as db:
        return (await db.execute(select(Server))).scalars().first()


async def _set(db_maker, **values):
    async with db_maker() as db:
        server = (await db.execute(select(Server))).scalars().first()
        for k, v in values.items():
            setattr(server, k, v)
        await db.commit()


class TestEndpoints:
    async def test_user_activity_updates_the_server_and_returns_the_deadline(self, db_maker, add_user):
        await add_user("alice")
        started = datetime.datetime.utcnow() - datetime.timedelta(hours=1)
        await _set(db_maker, started_at=started, last_activity=started)

        async with db_maker() as db:
            out = await activity.report_activity(FakeRequest("alice"), db)

        server = await _server(db_maker)
        assert server.last_activity > started
        assert out["running"] is True
        assert out["reports_activity"] is True
        assert out["cull_reason"] == "idle"
        assert settings.CULL_TIMEOUT - 5 <= out["seconds_remaining"] <= settings.CULL_TIMEOUT

    async def test_a_page_that_loads_right_after_spawn_switches_to_the_idle_rule(self, db_maker, add_user):
        await add_user("alice")
        started = datetime.datetime.utcnow() - datetime.timedelta(seconds=2)
        await _set(db_maker, started_at=started, last_activity=started, activity_reported=False)

        async with db_maker() as db:
            out = await activity.report_activity(FakeRequest("alice"), db)

        assert out["reports_activity"] is True
        assert out["cull_reason"] == "idle"
        assert (await _server(db_maker)).activity_reported is True

    async def test_a_busy_report_alone_marks_a_current_image(self, db_maker, add_user):
        await add_user("alice")
        started = datetime.datetime.utcnow() - datetime.timedelta(seconds=2)
        await _set(db_maker, started_at=started, last_activity=started)

        async with db_maker() as db:
            await activity.report_busy(FakeRequest(bearer=create_pod_activity_token("alice")), db)

        assert (await _server(db_maker)).activity_reported is True

    async def test_activity_requires_a_session(self, db_maker, add_user):
        await add_user("alice")
        async with db_maker() as db:
            with pytest.raises(HTTPException) as exc:
                await activity.report_activity(FakeRequest(), db)
        assert exc.value.status_code == 401

    async def test_activity_only_touches_the_callers_server(self, db_maker, add_user):
        await add_user("alice")
        await add_user("bob")
        async with db_maker() as db:
            await activity.report_activity(FakeRequest("bob"), db)
        async with db_maker() as db:
            rows = (await db.execute(select(Server).order_by(Server.user_id))).scalars().all()
        assert rows[0].last_activity is None
        assert rows[1].last_activity is not None

    async def test_activity_without_a_running_server_reports_not_running(self, db_maker, add_user):
        await add_user("alice", state="stopped")
        async with db_maker() as db:
            out = await activity.report_activity(FakeRequest("alice"), db)
        assert out["running"] is False
        assert (await _server(db_maker)).last_activity is None

    async def test_busy_report_sets_last_busy_not_user_activity(self, db_maker, add_user):
        await add_user("alice")
        started = datetime.datetime.utcnow() - datetime.timedelta(hours=1)
        await _set(db_maker, started_at=started, last_activity=started)

        async with db_maker() as db:
            out = await activity.report_busy(FakeRequest(bearer=create_pod_activity_token("alice")), db)

        server = await _server(db_maker)
        assert server.last_busy is not None
        assert server.last_activity == started
        assert out["running"] is True and out["seconds_remaining"] > 0

    async def test_busy_report_rejects_a_bad_token_and_a_session_cookie(self, db_maker, add_user):
        await add_user("alice")
        for bearer in ("nope", create_session_cookie("alice")):
            async with db_maker() as db:
                with pytest.raises(HTTPException) as exc:
                    await activity.report_busy(FakeRequest(bearer=bearer), db)
            assert exc.value.status_code == 401
        assert (await _server(db_maker)).last_busy is None

    async def test_session_status_for_a_legacy_server(self, db_maker, add_user):
        await add_user("alice")
        started = datetime.datetime.utcnow() - datetime.timedelta(hours=7)
        await _set(db_maker, started_at=started, last_activity=started)
        async with db_maker() as db:
            out = await activity.get_session(FakeRequest("alice"), db)
        assert out["reports_activity"] is False
        assert out["cull_reason"] == "legacy"
        assert 0 < out["seconds_remaining"] <= settings.CULL_LEGACY_TIMEOUT - 7 * H

    async def test_session_status_has_no_deadline_when_culling_is_off(self, db_maker, add_user, monkeypatch):
        monkeypatch.setattr(settings, "CULL_ENABLED", False)
        await add_user("alice")
        await _set(db_maker, started_at=datetime.datetime.utcnow())
        async with db_maker() as db:
            out = await activity.get_session(FakeRequest("alice"), db)
        assert out["cull_at"] is None and out["seconds_remaining"] is None


class TestCuller:
    async def _run(self, db_maker):
        with patch.object(idle_culler, "stop_user_pod", AsyncMock()) as stop, \
             patch.object(idle_culler, "delete_route", AsyncMock()):
            await idle_culler._cull_once(db_maker)
        return stop

    async def test_an_active_server_is_not_culled_however_old(self, db_maker, add_user):
        await add_user("alice")
        now = datetime.datetime.utcnow()
        await _set(db_maker, started_at=now - datetime.timedelta(hours=40),
                   last_activity=now - datetime.timedelta(minutes=2), activity_reported=True)
        stop = await self._run(db_maker)
        stop.assert_not_awaited()
        assert (await _server(db_maker)).state == "ready"

    async def test_an_idle_server_is_culled_after_the_timeout(self, db_maker, add_user):
        await add_user("alice")
        now = datetime.datetime.utcnow()
        await _set(db_maker, started_at=now - datetime.timedelta(hours=5),
                   last_activity=now - datetime.timedelta(hours=3), activity_reported=True)
        stop = await self._run(db_maker)
        stop.assert_awaited_once_with("alice")
        assert (await _server(db_maker)).state == "stopped"

    async def test_a_job_keeps_an_unattended_server_alive(self, db_maker, add_user):
        await add_user("alice")
        now = datetime.datetime.utcnow()
        await _set(db_maker, started_at=now - datetime.timedelta(hours=6),
                   last_activity=now - datetime.timedelta(hours=5),
                   last_busy=now - datetime.timedelta(minutes=3), activity_reported=True)
        stop = await self._run(db_maker)
        stop.assert_not_awaited()

    async def test_a_legacy_server_is_not_culled_at_the_new_timeout(self, db_maker, add_user):
        await add_user("alice")
        started = datetime.datetime.utcnow() - datetime.timedelta(hours=3)
        await _set(db_maker, started_at=started, last_activity=started)
        stop = await self._run(db_maker)
        stop.assert_not_awaited()


class TestCullerRaces:
    """Activity that arrives while the culler is working must win."""

    async def test_activity_reported_just_before_the_stop_saves_the_session(self, db_maker, add_user):
        await add_user("alice")
        now = datetime.datetime.utcnow()
        await _set(db_maker, started_at=now - datetime.timedelta(hours=5),
                   last_activity=now - datetime.timedelta(hours=3), activity_reported=True)

        async def user_returns():
            async with db_maker() as db:
                await activity.report_activity(FakeRequest("alice"), db)

        # The culler opens one DB session to read the servers and a second to
        # claim the one it wants to stop. The user comes back in between.
        uses = {"n": 0}

        def interleaving_maker():
            uses["n"] += 1
            return _Interleaved(db_maker(), uses["n"], user_returns)

        with patch.object(idle_culler, "stop_user_pod", AsyncMock()) as stop, \
             patch.object(idle_culler, "delete_route", AsyncMock()):
            await idle_culler._cull_once(interleaving_maker)

        assert uses["n"] >= 2  # the claim was attempted, and lost
        stop.assert_not_awaited()
        assert (await _server(db_maker)).state == "ready"

    async def test_a_report_after_the_claim_is_told_the_session_is_not_running(self, db_maker, add_user):
        await add_user("alice")
        await _set(db_maker, state="stopping")
        async with db_maker() as db:
            out = await activity.report_activity(FakeRequest("alice"), db)
        assert out["running"] is False

    async def test_a_report_that_loses_to_the_claim_does_not_claim_to_have_saved_it(self, db_maker, add_user):
        """The culler claims the server between the report's read and its write."""
        await add_user("alice")
        now = datetime.datetime.utcnow()
        await _set(db_maker, started_at=now - datetime.timedelta(hours=5),
                   last_activity=now - datetime.timedelta(hours=3), activity_reported=True)
        stale = (await _server(db_maker)).last_activity

        real_running_server = activity._running_server

        async def read_then_culler_claims(db, username):
            server = await real_running_server(db, username)
            async with db_maker() as other:
                srv = (await other.execute(select(Server))).scalars().first()
                srv.state = "stopping"
                await other.commit()
            return server

        with patch.object(activity, "_running_server", read_then_culler_claims):
            async with db_maker() as db:
                out = await activity.report_activity(FakeRequest("alice"), db)

        assert out["running"] is False
        server = await _server(db_maker)
        assert server.state == "stopping"
        assert server.last_activity == stale  # the late report changed nothing

    async def test_a_failed_stop_releases_the_claim(self, db_maker, add_user):
        await add_user("alice")
        now = datetime.datetime.utcnow()
        await _set(db_maker, started_at=now - datetime.timedelta(hours=5),
                   last_activity=now - datetime.timedelta(hours=3), activity_reported=True)
        with patch.object(idle_culler, "stop_user_pod", AsyncMock(side_effect=RuntimeError("k8s down"))), \
             patch.object(idle_culler, "delete_route", AsyncMock()):
            await idle_culler._cull_once(db_maker)
        # Still eligible on the next pass, not stuck in "stopping".
        assert (await _server(db_maker)).state == "ready"


class _Interleaved:
    """Session context manager that lets a report land before the 2nd use."""

    def __init__(self, inner, use_number, report):
        self._inner = inner
        self._use = use_number
        self._report = report

    async def __aenter__(self):
        if self._use == 2:
            await self._report()
        return await self._inner.__aenter__()

    async def __aexit__(self, *exc):
        return await self._inner.__aexit__(*exc)


class TestSchemaMigration:
    """New columns must reach a database created by an older hub."""

    OLD_SERVERS = (
        "CREATE TABLE servers (id INTEGER PRIMARY KEY, user_id INTEGER, name VARCHAR(255), "
        "state VARCHAR(32), started_at DATETIME, last_activity DATETIME, pod_name VARCHAR(255))"
    )

    async def _init(self, monkeypatch, tmp_path, statements):
        import sqlite3

        from sqlalchemy import text
        from sqlalchemy.ext.asyncio import create_async_engine

        from app.db import session as S

        path = tmp_path / "hub.db"
        con = sqlite3.connect(path)
        for stmt in statements:
            con.execute(stmt)
        con.commit()
        con.close()
        engine = create_async_engine(f"sqlite+aiosqlite:///{path}")
        monkeypatch.setattr(S, "engine", engine)
        executed: list[str] = []

        await S.init_db()
        await S.init_db()  # a restart must be a no-op
        async with engine.connect() as conn:
            cols = {row[1] for row in (await conn.execute(text("PRAGMA table_info(servers)"))).all()}
        await engine.dispose()
        return cols, executed

    async def test_adds_the_activity_columns_to_an_old_servers_table(self, monkeypatch, tmp_path):
        cols, _ = await self._init(monkeypatch, tmp_path, [self.OLD_SERVERS])
        assert {"last_busy", "activity_reported"} <= cols

    async def test_only_missing_columns_are_altered(self, monkeypatch, tmp_path, caplog):
        # One column already there: no ALTER may be attempted for it, because
        # on PostgreSQL a failed ALTER aborts the transaction and the columns
        # after it would be skipped.
        import logging

        with caplog.at_level(logging.INFO, logger="app.db.session"):
            cols, _ = await self._init(
                monkeypatch, tmp_path,
                [self.OLD_SERVERS, "ALTER TABLE servers ADD COLUMN last_busy TIMESTAMP"],
            )
        assert {"last_busy", "activity_reported"} <= cols
        added = [r.getMessage() for r in caplog.records if "Migrated" in r.getMessage()]
        assert not any("last_busy" in m for m in added)
        assert sum("activity_reported" in m for m in added) == 1
