"""The projects routes when LoomAI holds no usable FABRIC token.

Seen on a hub test pod (2026-12-22): only a refresh token was on file and its
exchange failed, so the Settings page showed "An internal error occurred".
``GET /api/config/projects`` raised a NameError (``settings_manager`` was not
imported), and ``GET /api/projects`` turned the token failure into a 500.
Both now answer 400 with the message that says what to do.
"""

from __future__ import annotations

from app.routes import config as config_routes

PROJECT = "b9847fa1-13ef-49f9-9e07-ae6ad06cda3f"


def test_config_projects_with_only_a_refresh_token_says_what_to_do(client, monkeypatch):
    monkeypatch.setattr(config_routes, "_read_token", lambda: {"refresh_token": "r"})
    from app import settings_manager
    monkeypatch.setattr(settings_manager, "get_project_id", lambda: PROJECT)
    response = client.get("/api/config/projects")
    assert response.status_code == 400
    detail = response.json()["detail"]
    assert "could not obtain a FABRIC token" in str(detail) and PROJECT in str(detail)


def test_config_projects_with_no_token_at_all(client, monkeypatch):
    monkeypatch.setattr(config_routes, "_read_token", lambda: None)
    response = client.get("/api/config/projects")
    assert response.status_code == 400
    assert "No token available" in str(response.json()["detail"])


def test_projects_without_a_token_is_a_400_with_the_reason(client, monkeypatch):
    class FabricManagerException(Exception):
        pass

    class Manager:
        def get_project_info(self):
            raise FabricManagerException("No id_token available. Provide id_token parameter, set token_location, "
                                         "or pass tokens during init.")

    class Fablib:
        def get_manager(self):
            return Manager()

    monkeypatch.setattr(config_routes, "_read_token", lambda: {"refresh_token": "r"})
    monkeypatch.setattr(config_routes, "_read_project_id_from_rc", lambda: PROJECT)
    monkeypatch.setattr(config_routes, "get_fablib", lambda: Fablib())
    response = client.get("/api/projects")
    assert response.status_code == 400
    assert "could not obtain a FABRIC token" in str(response.json()["detail"])


def test_projects_other_failures_are_still_500(client, monkeypatch):
    class Manager:
        def get_project_info(self):
            raise ValueError("unexpected")

    class Fablib:
        def get_manager(self):
            return Manager()

    monkeypatch.setattr(config_routes, "_read_token", lambda: None)
    monkeypatch.setattr(config_routes, "get_fablib", lambda: Fablib())
    assert client.get("/api/projects").status_code == 500
