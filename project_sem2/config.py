import os

BASE_DIR = os.path.abspath(os.path.dirname(__file__))
DB_PATH = os.path.join(BASE_DIR, "database", "evm_voting.db")

def _env_bool(name: str, default: bool = False) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _env_csv(name: str) -> set[str]:
    raw = os.environ.get(name, "")
    if not raw.strip():
        return set()
    return {item.strip() for item in raw.split(",") if item.strip()}


DEMO_MODE = _env_bool("DEMO_MODE", False)
SEED_DEMO_VOTES = _env_bool("SEED_DEMO_VOTES", DEMO_MODE)
SEED_DEMO_VOTERS = _env_bool("SEED_DEMO_VOTERS", DEMO_MODE)

ALLOW_INSECURE_DEFAULTS = _env_bool("ALLOW_INSECURE_DEFAULTS", DEMO_MODE)
ENFORCE_STRONG_DEFAULTS = _env_bool("ENFORCE_STRONG_DEFAULTS", not ALLOW_INSECURE_DEFAULTS)

SECRET_KEY = os.environ.get("FLASK_SECRET_KEY", "dev-secret-key-change-this")
ADMIN_USERNAME = os.environ.get("ADMIN_USERNAME", "admin")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "admin123")

IDENTIFIER_PEPPER = (
    os.environ.get("IDENTIFIER_PEPPER")
    or os.environ.get("AADHAAR_PEPPER")
    or ""
)

DEBUG_MODE = _env_bool("FLASK_DEBUG", False)
HSTS_ENABLED = _env_bool("HSTS_ENABLED", False)
HSTS_MAX_AGE = _env_int("HSTS_MAX_AGE", 31536000)

SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = os.environ.get("SESSION_COOKIE_SAMESITE", "Lax")
SESSION_COOKIE_SECURE = _env_bool("SESSION_COOKIE_SECURE", False)

LOGIN_MAX_ATTEMPTS = _env_int("LOGIN_MAX_ATTEMPTS", 5)
LOGIN_WINDOW_MINUTES = _env_int("LOGIN_WINDOW_MINUTES", 10)
LOGIN_LOCKOUT_MINUTES = _env_int("LOGIN_LOCKOUT_MINUTES", 15)
LOGIN_TRACKING_MAX_KEYS = _env_int("LOGIN_TRACKING_MAX_KEYS", 10000)

PASSWORD_MIN_LENGTH = _env_int("PASSWORD_MIN_LENGTH", 10)

TRUST_PROXY_HEADERS = _env_bool("TRUST_PROXY_HEADERS", False)
TRUSTED_PROXY_IPS = _env_csv("TRUSTED_PROXY_IPS")

SECURITY_HEADERS_ENABLED = _env_bool("SECURITY_HEADERS_ENABLED", True)
CONTENT_SECURITY_POLICY = os.environ.get(
    "CONTENT_SECURITY_POLICY",
    "default-src 'self'; "
    "script-src 'self' https://cdn.jsdelivr.net; "
    "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
    "img-src 'self' data:; "
    "font-src 'self' https://cdn.jsdelivr.net; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "frame-ancestors 'none'; "
    "form-action 'self'",
)

ELECTION_TYPE_POSTS = {
    "Lok Sabha": "MP / Khasdar",
    "Vidhan Sabha": "MLA / Amdar",
    "Municipal Corporation": "Nagar Sevak",
}

STATE_CITY_MAP = {
    "Maharashtra": ["Pune", "Mumbai"],
    "Delhi": ["New Delhi"],
}

PARTY_IMAGE_FILES = {
    "BJP": "bjp.svg",
    "INC": "inc.svg",
    "NCP": "ncp.svg",
    "Shiv Sena": "shiv_sena.svg",
    "AAP": "aap.svg",
    "Independent": "independent.svg",
}

DEFAULT_STATE = "Maharashtra"
DEFAULT_CITY = "Pune"
