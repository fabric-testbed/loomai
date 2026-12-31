"""Token a user's pod presents to the hub to report that it is running a job.

Signed with the hub's cookie secret, so nothing is stored. It only lets the
holder mark *that user's* server busy, which the cull policy caps
(``CULL_BUSY_MAX``); it grants no access to anything. The user can read it in
their own pod, which is fine for the same reason.
"""

from __future__ import annotations

from itsdangerous import BadSignature, URLSafeSerializer

from app.config import settings

_SALT = "loomai-pod-activity"


def _serializer() -> URLSafeSerializer:
    return URLSafeSerializer(settings.cookie_secret_bytes, salt=_SALT)


def create_pod_activity_token(username: str) -> str:
    return _serializer().dumps({"username": username})


def username_from_pod_activity_token(token: str) -> str | None:
    """The username the token was issued for, or None if it is not valid."""
    try:
        data = _serializer().loads(token)
    except BadSignature:
        return None
    username = data.get("username") if isinstance(data, dict) else None
    return str(username) if username else None


# --- the audit record's anchor (app/routes/record_anchors.py) ---------------------------
#
# A separate salt, so this token only lets the holder append *that user's*
# audit-row hashes, and the activity token cannot be used for it, nor this
# one to mark the server busy.

_RECORD_SALT = "loomai-pod-record-anchor"


def create_pod_record_token(username: str) -> str:
    return URLSafeSerializer(settings.cookie_secret_bytes, salt=_RECORD_SALT).dumps({"username": username})


def username_from_pod_record_token(token: str) -> str | None:
    try:
        data = URLSafeSerializer(settings.cookie_secret_bytes, salt=_RECORD_SALT).loads(token)
    except BadSignature:
        return None
    username = data.get("username") if isinstance(data, dict) else None
    return str(username) if username else None
