"""Standalone Docker password authentication.

Provides session-cookie auth for standalone Docker deployments.
Disabled in K8s mode (LOOMAI_BASE_PATH set) and dev mode (LOOMAI_NO_AUTH=1).
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
import logging
import os
import time

import bcrypt
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/auth", tags=["auth"])

# Session cookie config
_COOKIE_NAME = "loomai_session"
_SESSION_MAX_AGE = 7 * 24 * 3600  # 7 days


# ---------------------------------------------------------------------------
# Mode detection
# ---------------------------------------------------------------------------

def is_auth_enabled() -> bool:
    """Return True if password auth should be enforced."""
    # K8s mode — Hub handles auth
    if os.environ.get("LOOMAI_BASE_PATH"):
        return False
    # Explicit opt-out
    if os.environ.get("LOOMAI_NO_AUTH", "").strip() == "1":
        return False
    # Standalone mode flag set by entrypoint.sh
    return os.environ.get("LOOMAI_AUTH_ENABLED", "").strip() == "1"


# ---------------------------------------------------------------------------
# Password hash storage
# ---------------------------------------------------------------------------

def _hash_file_path() -> str:
    storage = os.environ.get("FABRIC_STORAGE_DIR", "/home/fabric/work")
    return os.path.join(storage, ".loomai", "password_hash")


def _get_password_hash() -> bytes | None:
    path = _hash_file_path()
    try:
        with open(path, "rb") as f:
            return f.read().strip()
    except FileNotFoundError:
        return None


def write_password_hash(password: str) -> None:
    """Hash *password* with bcrypt and persist to disk."""
    path = _hash_file_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    hashed = bcrypt.hashpw(password.encode(), bcrypt.gensalt())
    with open(path, "wb") as f:
        f.write(hashed)
    os.chmod(path, 0o600)


def verify_password(password: str) -> bool:
    stored = _get_password_hash()
    if not stored:
        return False
    try:
        return bcrypt.checkpw(password.encode(), stored)
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Stateless session tokens (HMAC-signed timestamp)
# ---------------------------------------------------------------------------

_session_secret: bytes | None = None


def _secret_file_path() -> str:
    storage = os.environ.get("FABRIC_STORAGE_DIR", "/home/fabric/work")
    return os.path.join(storage, ".loomai", "session_secret")


def _get_session_secret() -> bytes:
    """Return the server signing secret, persisted across restarts.

    Stored at ``{STORAGE_DIR}/.loomai/session_secret`` (0600) so login
    sessions and terminal attach tickets survive a backend restart. Falls
    back to an in-memory secret only if the file can't be created.
    """
    global _session_secret  # noqa: PLW0603
    if _session_secret is not None:
        return _session_secret

    path = _secret_file_path()
    try:
        with open(path, "rb") as f:
            # Raw 32 random bytes — never strip(), it can corrupt a secret that
            # happens to start/end with a whitespace byte.
            data = f.read()
        if len(data) >= 32:
            _session_secret = data
            return _session_secret
    except FileNotFoundError:
        pass
    except OSError as e:
        logger.warning("Could not read session secret (%s); using ephemeral secret", e)
        _session_secret = os.urandom(32)
        return _session_secret

    # Generate and persist a new secret
    secret = os.urandom(32)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        # Write atomically-ish, then lock down perms
        with open(path, "wb") as f:
            f.write(secret)
        os.chmod(path, 0o600)
        _session_secret = secret
    except OSError as e:
        logger.warning("Could not persist session secret (%s); using ephemeral secret", e)
        _session_secret = secret
    return _session_secret


def get_server_secret() -> bytes:
    """Public accessor for the persistent server signing secret.

    Shared by the login session cookie and terminal attach tickets.
    """
    return _get_session_secret()


def _revocation_file_path() -> str:
    storage = os.environ.get("FABRIC_STORAGE_DIR", "/home/fabric/work")
    return os.path.join(storage, ".loomai", "session_revocation")


_revocation_cache: str | None = None


def _revocation_marker() -> str:
    """Opaque marker rewritten on every logout; tokens minted under an older
    marker are dead. A random value rather than a timestamp: two logouts
    within the same second must still produce two different generations, or
    a token minted between them would survive the second logout."""
    global _revocation_cache
    if _revocation_cache is None:
        try:
            with open(_revocation_file_path()) as f:
                _revocation_cache = f.read().strip() or "0"
        except OSError:
            _revocation_cache = "0"
    return _revocation_cache


def revoke_all_sessions() -> None:
    """Invalidate every session token issued so far (logout, password change)."""
    global _revocation_cache
    marker = secrets.token_hex(16)
    try:
        path = _revocation_file_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(marker)
        os.chmod(path, 0o600)
    except OSError as e:
        logger.warning("Could not persist session revocation (%s); in-memory only", e)
    _revocation_cache = marker


def _session_generation() -> str:
    """Identifies the set of sessions that are currently valid.

    It changes when the password hash changes or revoke_all_sessions() runs,
    so a token minted earlier stops validating. Before this, a session token
    was HMAC(timestamp) alone: changing the password or logging out did not
    invalidate a captured cookie for the remaining 7 days.
    """
    digest = hashlib.sha256()
    digest.update(_get_password_hash() or b"")
    digest.update(b"|")
    digest.update(_revocation_marker().encode())
    return digest.hexdigest()[:16]


def _make_session_token() -> str:
    ts = str(int(time.time()))
    gen = _session_generation()
    sig = hmac.new(_get_session_secret(), f"{ts}.{gen}".encode(), hashlib.sha256).hexdigest()
    return f"{ts}.{gen}.{sig}"


def _validate_session_token(token: str) -> bool:
    try:
        ts_str, gen, sig = token.split(".", 2)
        ts = int(ts_str)
    except (ValueError, AttributeError):
        return False
    if time.time() - ts > _SESSION_MAX_AGE:
        return False
    if not hmac.compare_digest(gen, _session_generation()):
        return False
    expected = hmac.new(_get_session_secret(), f"{ts_str}.{gen}".encode(), hashlib.sha256).hexdigest()
    return hmac.compare_digest(sig, expected)


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@router.get("/status")
def auth_status():
    """Tell the frontend whether auth is enabled."""
    return {"auth_enabled": is_auth_enabled()}


@router.get("/check")
def auth_check():
    """Lightweight gate for nginx ``auth_request`` on the embedded-tool proxies
    (Jupyter/Aider/OpenCode/web tunnels).

    Returns 200 only when the request is authenticated. ``AuthMiddleware``
    handles the rejection: this path is not in ``_PUBLIC_PATHS``, so an
    unauthenticated caller is turned away with 401 before reaching here, while
    an authenticated caller (or any request when auth is disabled) gets 200.

    A coding agent's request is refused in every auth mode, ``LOOMAI_NO_AUTH``
    included (WARP spec 05 A2.6): nginx adds the JupyterLab token to what it
    proxies, so passing this check would hand an agent a kernel as the
    backend's user. nginx sends ``X-LoomAI-Peer`` on the subrequest, so an
    agent behind nginx is recognised (:mod:`app.peer_identity`).
    """
    from app.request_actor import is_agent_request

    if is_agent_request():
        logger.warning("Refused an agent's request through an embedded-tool proxy")
        return JSONResponse(status_code=403, content={"detail": "agents cannot use the embedded-tool proxies"})
    return {"ok": True}


# ---------------------------------------------------------------------------
# Login brute-force protection (per client IP, escalating lockout)
# ---------------------------------------------------------------------------

_LOGIN_MAX_FAILS = 5
_LOGIN_LOCKOUT_BASE = 30      # seconds; doubles past the threshold, capped at 1h
_login_fails: dict[str, dict] = {}


_LOOPBACK_PEERS = frozenset({"127.0.0.1", "::1", "localhost"})


def _client_ip(request: Request) -> str:
    """Client address for the login lockout.

    ``X-Forwarded-For`` is attacker-controlled, and keying the lockout on
    its first entry let a brute force rotate it freely. Trust the header
    only when the immediate peer is our own nginx (loopback) or the
    deployment opts in with ``LOOMAI_TRUST_PROXY=1``, and then take the
    *last* entry: a proxy appends the real client to whatever the client
    sent, so the last entry is the one the proxy added.
    """
    peer = request.client.host if request.client else "unknown"
    xff = request.headers.get("x-forwarded-for", "")
    trusted = os.environ.get("LOOMAI_TRUST_PROXY") == "1" or peer in _LOOPBACK_PEERS
    if xff and trusted:
        return xff.split(",")[-1].strip() or peer
    return peer


def _login_lockout_remaining(ip: str) -> float:
    rec = _login_fails.get(ip)
    if rec:
        return max(0.0, rec["until"] - time.time())
    return 0.0


def _login_record_fail(ip: str) -> None:
    if len(_login_fails) > 1024:                       # bound memory
        now = time.time()
        for k in [k for k, v in _login_fails.items() if v["until"] < now]:
            _login_fails.pop(k, None)
    rec = _login_fails.setdefault(ip, {"count": 0, "until": 0.0})
    rec["count"] += 1
    if rec["count"] >= _LOGIN_MAX_FAILS:
        over = rec["count"] - _LOGIN_MAX_FAILS
        rec["until"] = time.time() + min(_LOGIN_LOCKOUT_BASE * (2 ** over), 3600)


@router.post("/login")
async def auth_login(request: Request):
    """Validate password and set session cookie (rate-limited per IP)."""
    ip = _client_ip(request)
    wait = _login_lockout_remaining(ip)
    if wait > 0:
        return JSONResponse(
            {"error": "Too many failed attempts. Try again later."},
            status_code=429,
            headers={"Retry-After": str(int(wait) + 1)},
        )

    body = await request.json()
    password = body.get("password", "")

    if not verify_password(password):
        _login_record_fail(ip)
        return JSONResponse({"error": "Invalid password"}, status_code=401)

    _login_fails.pop(ip, None)                          # reset on success
    token = _make_session_token()
    resp = JSONResponse({"ok": True})
    resp.set_cookie(
        key=_COOKIE_NAME,
        value=token,
        httponly=True,
        samesite="lax",
        max_age=_SESSION_MAX_AGE,
        path="/",
    )
    return resp


@router.post("/logout")
def auth_logout():
    """Clear the session cookie and invalidate every issued session token.

    Single-user container: logging out from one browser logs out all of
    them, which is what "log out" should mean for a captured cookie too.
    """
    revoke_all_sessions()
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(key=_COOKIE_NAME, path="/")
    return resp


# ---------------------------------------------------------------------------
# Middleware
# ---------------------------------------------------------------------------

# Paths that never require auth
_PUBLIC_PATHS = frozenset({
    "/api/auth/login",
    "/api/auth/status",
    "/api/auth/logout",
    "/api/health",
})


class AuthMiddleware(BaseHTTPMiddleware):
    """Check session cookie on every request when auth is enabled."""

    async def dispatch(self, request: Request, call_next):
        if not is_auth_enabled():
            return await call_next(request)

        path = request.url.path

        # Allow public paths
        if path in _PUBLIC_PATHS:
            return await call_next(request)

        # Allow static files (frontend assets)
        if not path.startswith("/api/") and not path.startswith("/ws/"):
            return await call_next(request)

        # Check session cookie
        token = request.cookies.get(_COOKIE_NAME)
        if token and _validate_session_token(token):
            return await call_next(request)

        return JSONResponse(
            {"detail": "Authentication required"},
            status_code=401,
        )
