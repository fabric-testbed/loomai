"""_fetch_uis_person must request the self view of the person record.

Without ``as_self=true`` UIS returns the public view, whose ``roles`` omit
memberships in private projects — the project picker (``GET /api/projects``)
then silently drops every private project the user belongs to.
"""

from unittest.mock import MagicMock, patch

from app.routes import config as config_routes


def test_fetch_uis_person_requests_as_self():
    resp = MagicMock()
    resp.json.return_value = {"results": []}
    with patch.object(config_routes.httpx, "get", return_value=resp) as mock_get:
        config_routes._fetch_uis_person("tok", "user-uuid")

    args, kwargs = mock_get.call_args
    assert args[0].endswith("/people/user-uuid")
    assert kwargs.get("params", {}).get("as_self") == "true"
    assert kwargs["headers"]["Authorization"] == "Bearer tok"
