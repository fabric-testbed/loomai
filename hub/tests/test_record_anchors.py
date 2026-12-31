"""Anchors for LoomAI's audit record: append-only, chained, per user (app/routes/record_anchors.py)."""

from __future__ import annotations

import hashlib

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.auth.pod_token import (
    create_pod_activity_token,
    create_pod_record_token,
    username_from_pod_activity_token,
    username_from_pod_record_token,
)
from app.auth.session import COOKIE_NAME, create_session_cookie
from app.config import settings
from app.db.session import get_db
from app.routes import record_anchors as R

URL = "/hub/api/record/anchors"


@pytest.fixture(autouse=True)
def stable_cookie_secret(monkeypatch):
    monkeypatch.setattr(settings, "COOKIE_SECRET", "test-cookie-secret")


@pytest.fixture
def client(db_maker):
    app = FastAPI()
    app.include_router(R.router)

    async def _override():
        async with db_maker() as db:
            yield db

    app.dependency_overrides[get_db] = _override
    with TestClient(app) as c:
        yield c


def h(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode()).hexdigest()


def chain(n: int, session: str = "conv-1", tag: str = "a") -> list[dict]:
    rows, prev = [], R.GENESIS
    for seq in range(1, n + 1):
        row_hash = h(f"{tag}-{session}-{seq}")
        rows.append({"session": session, "seq": seq, "prev": prev, "row_hash": row_hash, "ts": 1.0 * seq})
        prev = row_hash
    return rows


def pod(username: str = "alice") -> dict:
    return {"Authorization": f"Bearer {create_pod_record_token(username)}"}


def post(client, rows, username="alice"):
    return client.post(URL, json={"rows": rows}, headers=pod(username))


# --- the token ------------------------------------------------------------------------

def test_the_record_token_and_the_activity_token_are_not_interchangeable():
    assert username_from_pod_record_token(create_pod_record_token("alice")) == "alice"
    assert username_from_pod_record_token(create_pod_activity_token("alice")) is None
    assert username_from_pod_activity_token(create_pod_record_token("alice")) is None


def test_without_a_valid_record_token_nothing_is_stored(client):
    rows = chain(1)
    assert client.post(URL, json={"rows": rows}).status_code == 401
    bad = {"Authorization": f"Bearer {create_pod_activity_token('alice')}"}
    assert client.post(URL, json={"rows": rows}, headers=bad).status_code == 401
    assert client.get("/hub/api/record/anchors", cookies={COOKIE_NAME: create_session_cookie("alice")})\
        .json()["rows"] == []


# --- appending ------------------------------------------------------------------------

def test_a_chain_is_stored_and_a_resend_is_accepted(client):
    rows = chain(3)
    assert post(client, rows[:2]).json() == {"added": 2, "repeated": 0}
    # After a pod restart everything is sent again, plus what is new
    assert post(client, rows).json() == {"added": 1, "repeated": 2}
    mine = client.get("/hub/api/record/anchors", params={"session": "conv-1"},
                      cookies={COOKIE_NAME: create_session_cookie("alice")}).json()
    assert [(r["seq"], r["row_hash"]) for r in mine["rows"]] == [(r["seq"], r["row_hash"]) for r in rows]
    assert all(r["received_at"] for r in mine["rows"])


def test_a_rewritten_row_is_refused_and_nothing_is_overwritten(client):
    post(client, chain(3))
    rewritten = chain(3, tag="b")                      # a consistent rewrite of the same chain
    response = post(client, rewritten)
    assert response.status_code == 409
    assert response.json()["detail"] == {"code": "record_conflict", "session": "conv-1", "seq": 1,
                                         "reason": "a different row is already anchored at this seq"}
    held = client.get("/hub/api/record/anchors", cookies={COOKIE_NAME: create_session_cookie("alice")}).json()
    assert [r["row_hash"] for r in held["rows"]] == [r["row_hash"] for r in chain(3)]


def test_a_row_that_does_not_follow_is_refused(client):
    rows = chain(4)
    assert post(client, [rows[0], rows[2]]).status_code == 409          # gap: seq 2 missing
    assert post(client, [dict(rows[0], prev=h("not genesis"))]).status_code == 409
    post(client, rows[:2])
    forked = dict(rows[2], prev=h("something else"))
    assert post(client, [forked]).json()["detail"]["reason"] == "does not follow the row before it"


def test_a_refused_batch_stores_nothing_from_it(client):
    rows = chain(3)
    bad = dict(rows[2], prev=h("x"))
    assert post(client, [rows[0], rows[1], bad]).status_code == 409
    held = client.get("/hub/api/record/anchors", cookies={COOKIE_NAME: create_session_cookie("alice")}).json()
    assert held["rows"] == []


def test_users_and_sessions_are_separate(client):
    assert post(client, chain(2), username="alice").status_code == 201
    assert post(client, chain(2, tag="bob"), username="bob").status_code == 201        # same session id
    assert post(client, chain(2, session="conv-2")).status_code == 201
    alice = client.get("/hub/api/record/anchors", cookies={COOKIE_NAME: create_session_cookie("alice")}).json()
    assert len(alice["rows"]) == 4 and alice["username"] == "alice"


@pytest.mark.parametrize("field,value", [("session", "../x"), ("row_hash", "md5:abc"), ("prev", "sha256:XYZ")])
def test_malformed_rows_are_rejected(client, field, value):
    row = dict(chain(1)[0], **{field: value})
    assert post(client, [row]).status_code == 422


def test_a_batch_is_capped(client):
    assert post(client, chain(R.MAX_ROWS + 1)).status_code == 422


# --- reading -----------------------------------------------------------------------------

def test_only_the_user_or_an_admin_reads_rows(client, monkeypatch):
    post(client, chain(2))
    assert client.get("/hub/api/record/anchors").status_code == 401
    assert client.get("/hub/api/record/anchors", headers=pod()).status_code == 401   # the pod token cannot read
    assert client.get("/hub/api/admin/record/alice",
                      cookies={COOKIE_NAME: create_session_cookie("bob")}).status_code == 403
    from app.routes import record_anchors
    monkeypatch.setattr(record_anchors, "get_current_user", lambda request: {"username": "root", "admin": True})
    assert len(client.get("/hub/api/admin/record/alice").json()["rows"]) == 2


def test_there_is_no_way_to_change_or_delete_a_row(client):
    post(client, chain(1))
    for method in ("put", "patch", "delete"):
        assert getattr(client, method)(URL, headers=pod()).status_code == 405


def test_the_spawned_pod_gets_its_own_record_token(monkeypatch):
    from tests.test_pod_extra_env import _build, _env
    env = _env(_build())
    assert username_from_pod_record_token(env["LOOMAI_HUB_RECORD_TOKEN"]) == "7aebde88-4bf6-4fa0-aadd-b703ab5dacfd"
    assert username_from_pod_record_token(env["LOOMAI_HUB_ACTIVITY_TOKEN"]) is None
