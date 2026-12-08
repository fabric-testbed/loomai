"""At-rest encryption for secrets stored in ``settings.json``.

LLM API keys, Langfuse/Chameleon/SPHERE credentials and similar values live in
``{STORAGE_DIR}/.loomai/settings.json`` on the user's persistent volume. In
plaintext, a leak of the volume alone (a snapshot, a backup, a copied archive,
another pod that mounts the same export) exposes every key.

This module encrypts those values with a key derived from an operator-provided
master secret: ``LOOMAI_SECRET_KEY``, or the contents of the file named by
``LOOMAI_SECRET_KEY_FILE``. The master secret must live somewhere the volume
does not (in the hub, an env var injected from a Kubernetes Secret); keeping it
next to the data it protects buys nothing.

What this does NOT protect against: code running inside the user's container.
That process has the master secret in its environment and holds the decrypted
values in memory, by design, so the backend and harnesses can use them.

Behaviour (ported from PegasusAI Studio's ``secretbox``):

* Encrypted values are tagged ``enc:v1:``; untagged values are legacy
  plaintext. Both coexist, and plaintext is encrypted on the next write.
* Fail-open: with no master secret (local dev, docker compose) values are
  stored in plaintext and a one-time warning is logged.
* A tagged value that cannot be decrypted (secret missing, rotated or wrong,
  or a corrupted blob) decrypts to ``""`` and logs an error once. It never
  returns the ciphertext and never raises, so startup cannot crash on it.
"""

from __future__ import annotations

import base64
import logging
import os
import threading

logger = logging.getLogger(__name__)

PREFIX = "enc:v1:"
SECRET_ENV = "LOOMAI_SECRET_KEY"
SECRET_FILE_ENV = "LOOMAI_SECRET_KEY_FILE"
# Domain separation for the derived key, so the same operator secret reused
# elsewhere does not yield the same Fernet key.
_HKDF_INFO = b"loomai settings secretbox v1"

_lock = threading.Lock()
_fernet_cache: tuple[str, object] | None = None
_logged: set[str] = set()


def _log_once(level: int, reason: str, message: str, *args) -> None:
    """Log *message* at most once per process for a given *reason*."""
    with _lock:
        if reason in _logged:
            return
        _logged.add(reason)
    logger.log(level, message, *args)


def _master_secret() -> str | None:
    secret = os.environ.get(SECRET_ENV, "").strip()
    if secret:
        return secret
    path = os.environ.get(SECRET_FILE_ENV, "").strip()
    if path:
        try:
            with open(path, encoding="utf-8") as f:
                secret = f.read().strip()
        except OSError as exc:
            _log_once(
                logging.WARNING,
                "secret_file_unreadable",
                "%s=%s is unreadable (%s); secrets are not encrypted at rest",
                SECRET_FILE_ENV, path, exc,
            )
            return None
    return secret or None


def _fernet():
    """Return a Fernet built from the master secret, or None when unavailable."""
    global _fernet_cache
    secret = _master_secret()
    if not secret:
        return None
    cached = _fernet_cache
    if cached is not None and cached[0] == secret:
        return cached[1]
    try:
        from cryptography.fernet import Fernet
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.kdf.hkdf import HKDF
    except Exception as exc:  # pragma: no cover - cryptography ships in the image
        _log_once(
            logging.WARNING,
            "cryptography_unavailable",
            "cryptography is not importable (%s); secrets are not encrypted at rest",
            exc,
        )
        return None
    raw = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=_HKDF_INFO).derive(
        secret.encode("utf-8")
    )
    fernet = Fernet(base64.urlsafe_b64encode(raw))
    _fernet_cache = (secret, fernet)
    return fernet


def is_active() -> bool:
    """True when new writes will actually be encrypted."""
    return _fernet() is not None


def is_encrypted(value) -> bool:
    return isinstance(value, str) and value.startswith(PREFIX)


def encrypt(value):
    """Encrypt *value* for storage.

    Empty/None and non-strings pass through, as do values already tagged. With
    no master secret the plaintext is returned and a one-time warning logged.
    """
    if not value or not isinstance(value, str) or value.startswith(PREFIX):
        return value
    fernet = _fernet()
    if fernet is None:
        _log_once(
            logging.WARNING,
            "plaintext",
            "%s is not set: API keys and other secrets in settings.json are stored "
            "unencrypted at rest. Set %s (or %s) to enable encryption.",
            SECRET_ENV, SECRET_ENV, SECRET_FILE_ENV,
        )
        return value
    return PREFIX + fernet.encrypt(value.encode("utf-8")).decode("ascii")


def try_decrypt(value) -> tuple[object, bool]:
    """Return ``(plaintext, ok)``. ``ok`` is False only for a tagged value that
    could not be decrypted, in which case plaintext is ``""``."""
    if not is_encrypted(value):
        return value, True
    fernet = _fernet()
    if fernet is None:
        _log_once(
            logging.ERROR,
            "no_key",
            "settings.json holds encrypted secrets but %s is not set; they read "
            "as empty until the master secret is provided",
            SECRET_ENV,
        )
        return "", False
    try:
        return fernet.decrypt(value[len(PREFIX):].encode("ascii")).decode("utf-8"), True
    except Exception as exc:
        _log_once(
            logging.ERROR,
            "decrypt_failed",
            "Could not decrypt a secret in settings.json (%s): wrong or rotated %s, "
            "or a corrupted value. It reads as empty; the stored value is kept.",
            type(exc).__name__, SECRET_ENV,
        )
        return "", False


def decrypt(value):
    """Decrypt a stored value. Untagged values pass through; an undecryptable
    tagged value returns ``""`` (never the ciphertext)."""
    return try_decrypt(value)[0]


def _reset_for_tests() -> None:
    """Forget the cached key and the once-only log state."""
    global _fernet_cache
    with _lock:
        _fernet_cache = None
        _logged.clear()
