import hashlib
import hmac
import os

import bcrypt

_DUMMY_BCRYPT_HASH = (
    b"$2b$12$CwTycUXWue0Thq9StjUM0uJ8e0J8z.NS5oY8kq3Vj9d8f8S0gqS0u"
)


def hash_password(plain_password: str) -> str:
    """Hash a password using bcrypt."""
    return bcrypt.hashpw(plain_password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Validate a plaintext password against a bcrypt hash.

    Returns False on malformed / empty hashes instead of raising, so it is
    safe to call with a placeholder hash when you want to equalise timing
    between user-exists and user-missing branches.
    """
    try:
        return bcrypt.checkpw(
            plain_password.encode("utf-8"),
            hashed_password.encode("utf-8"),
        )
    except (ValueError, TypeError):
        return False


def dummy_verify_password(plain_password: str) -> None:
    """Perform a bcrypt compare against a fixed dummy hash.

    Used to equalise response time when the looked-up user does not exist,
    preventing user enumeration via timing side-channel on the login route.
    The result is intentionally discarded.
    """
    try:
        bcrypt.checkpw(plain_password.encode("utf-8"), _DUMMY_BCRYPT_HASH)
    except (ValueError, TypeError):
        pass


def _identifier_pepper() -> bytes:
    """Server-side secret used to HMAC sensitive identifiers (e.g. Aadhaar).

    Resolved lazily from the environment so tests / callers can override at
    runtime. Falls back to FLASK_SECRET_KEY and finally to a well-known
    development value — but production enforcement lives in ``config.py``.
    """
    pepper = os.environ.get("IDENTIFIER_PEPPER") or os.environ.get("AADHAAR_PEPPER")
    if not pepper:
        pepper = os.environ.get("FLASK_SECRET_KEY", "dev-identifier-pepper-change-this")
    return pepper.encode("utf-8")


def hash_identifier(value: str) -> str:
    """Hash sensitive identifiers (e.g. Aadhaar) for at-rest storage.

    Uses HMAC-SHA256 with a server-side pepper rather than plain SHA-256.
    Unpeppered SHA-256 of a 12-digit Aadhaar is brute-forceable within
    minutes on commodity GPUs if the database leaks; HMAC with a secret
    pepper forces the attacker to additionally compromise application
    memory / env, substantially raising the bar.
    """
    normalised = (value or "").strip().encode("utf-8")
    return hmac.new(_identifier_pepper(), normalised, hashlib.sha256).hexdigest()


def hash_identifier_legacy(value: str) -> str:
    """Legacy unpeppered SHA-256 identifier hash.

    Retained only for backwards-compatible duplicate lookups against rows
    that were created before the HMAC migration. New writes MUST use
    :func:`hash_identifier`.
    """
    return hashlib.sha256((value or "").strip().encode("utf-8")).hexdigest()
