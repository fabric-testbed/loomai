"""FABRIC token failures must tell the user what to do, not "internal error"."""
from __future__ import annotations

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import error_handler
from app.token_errors import explain_token_failure, no_token_message

PID = "5ae95333-17bd-49aa-adbc-be756344f453"


class CredMgrHTTPError(Exception):
    """Same shape as fabrictestbed.external_api.credmgr_client.CredMgrHTTPError."""

    def __init__(self, status_code, message, body_preview=""):
        super().__init__(f"{status_code}: {message}\n{body_preview}")
        self.status_code = status_code
        self.body_preview = body_preview


class FabricManagerException(Exception):
    pass


def cm_body(details):
    return json.dumps({"errors": [{"details": details, "message": "x"}], "size": 1, "type": "error"})


def refresh_failure(status, details):
    """What FABlib raises: the CM error wrapped, its body not in the message."""
    try:
        try:
            raise CredMgrHTTPError(status, "HTTP request failed", cm_body(details))
        except CredMgrHTTPError as e:
            raise FabricManagerException(f"Token refresh failed: {status}: HTTP request failed") from e
    except FabricManagerException as wrapped:
        return wrapped


# 500 is what the CM returns today, 403 what it returns once fixed.
@pytest.mark.parametrize("status", [500, 403])
def test_inactive_project_names_the_project_and_the_remedy(status):
    msg = explain_token_failure(
        refresh_failure(status, "error: Project CESNET-cloud-test is not active!"), PID)
    assert msg == (f"FABRIC did not issue a token for project {PID}: "
                   "Project CESNET-cloud-test is not active. Choose another project in Settings.")


def test_not_a_member_is_explained():
    msg = explain_token_failure(refresh_failure(403, f"User is not a member of Project: {PID}"), PID)
    assert "not a member of Project" in msg and "Choose another project" in msg


@pytest.mark.parametrize("status,details", [
    (401, "The refresh token was not accepted by the identity provider (server_error). "
          "It is expired or has already been used; log in again to get a new token."),
    (500, "error: Specified refresh token is expired and can not be found in the database."),
])
def test_dead_refresh_token_says_sign_in_again(status, details):
    msg = explain_token_failure(refresh_failure(status, details), PID)
    assert msg.startswith("Your FABRIC login has expired")
    assert "sign in again" in msg


def test_no_id_token_is_explained():
    exc = FabricManagerException("No id_token available. Provide id_token parameter, ...")
    assert explain_token_failure(exc, PID) == no_token_message(PID)
    assert PID in no_token_message(PID)
    assert "the selected project" in no_token_message("")


@pytest.mark.parametrize("exc", [
    ValueError("boom"),
    FabricManagerException("Slice not found"),
    CredMgrHTTPError(500, "HTTP request failed", "<html>502 Bad Gateway</html>"),
    CredMgrHTTPError(500, "HTTP request failed", cm_body("An internal error occurred. Quote reference ab12")),
])
def test_other_failures_are_left_alone(exc):
    assert explain_token_failure(exc, PID) is None


def test_only_the_short_reason_is_passed_on():
    secret = "eyJhbGciOiJSUzI1NiJ9." + "A" * 400
    msg = explain_token_failure(refresh_failure(500, f"Project X is not active! token={secret}"), PID)
    assert len(msg) < 400
    assert secret not in msg


def test_a_cyclic_exception_chain_terminates():
    a, b = FabricManagerException("a"), FabricManagerException("b")
    a.__context__, b.__context__ = b, a
    assert explain_token_failure(a) is None


@pytest.fixture
def client(monkeypatch):
    app = FastAPI()
    error_handler.install_error_handlers(app)
    monkeypatch.setattr("app.settings_manager.get_project_id", lambda: PID)

    @app.get("/inactive")
    async def inactive():
        raise refresh_failure(500, "error: Project CESNET-cloud-test is not active!")

    @app.get("/bug")
    async def bug():
        raise RuntimeError("secret internals")

    return TestClient(app, raise_server_exceptions=False)


def test_route_hitting_an_inactive_project_gets_403_with_the_reason(client):
    r = client.get("/inactive")
    assert r.status_code == 403  # not 401: the frontend reads that as "session expired"
    assert "is not active" in r.json()["detail"] and PID in r.json()["detail"]


def test_real_bugs_stay_generic(client):
    r = client.get("/bug")
    assert r.status_code == 500
    assert "secret internals" not in r.text
