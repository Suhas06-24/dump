import csv
import io
import json
import re
import secrets
import sqlite3
from datetime import date, datetime, timedelta, timezone
from functools import wraps
from urllib.parse import urlencode

from flask import (
    Flask,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)

from config import (
    ADMIN_PASSWORD,
    ADMIN_USERNAME,
    CONTENT_SECURITY_POLICY,
    DB_PATH,
    DEBUG_MODE,
    DEFAULT_CITY,
    DEFAULT_STATE,
    ENFORCE_STRONG_DEFAULTS,
    ELECTION_TYPE_POSTS,
    HSTS_ENABLED,
    HSTS_MAX_AGE,
    IDENTIFIER_PEPPER,
    LOGIN_LOCKOUT_MINUTES,
    LOGIN_MAX_ATTEMPTS,
    LOGIN_TRACKING_MAX_KEYS,
    LOGIN_WINDOW_MINUTES,
    PASSWORD_MIN_LENGTH,
    PARTY_IMAGE_FILES,
    SECURITY_HEADERS_ENABLED,
    SEED_DEMO_VOTES,
    SEED_DEMO_VOTERS,
    SECRET_KEY,
    SESSION_COOKIE_HTTPONLY,
    SESSION_COOKIE_SAMESITE,
    SESSION_COOKIE_SECURE,
    TRUST_PROXY_HEADERS,
    TRUSTED_PROXY_IPS,
)
from database.init_db import init_database
from utils.hash_generator import generate_vote_hash
from utils.security import (
    dummy_verify_password,
    hash_identifier,
    hash_identifier_legacy,
    hash_password,
    verify_password,
)

app = Flask(__name__)
app.config.update(
    SECRET_KEY=SECRET_KEY,
    SESSION_COOKIE_HTTPONLY=SESSION_COOKIE_HTTPONLY,
    SESSION_COOKIE_SAMESITE=SESSION_COOKIE_SAMESITE,
    SESSION_COOKIE_SECURE=SESSION_COOKIE_SECURE,
)

if ENFORCE_STRONG_DEFAULTS:
    if SECRET_KEY == "dev-secret-key-change-this":
        raise RuntimeError("FLASK_SECRET_KEY must be set when ENFORCE_STRONG_DEFAULTS=1.")
    if ADMIN_USERNAME == "admin" and ADMIN_PASSWORD == "admin123":
        raise RuntimeError("Admin credentials must be changed when ENFORCE_STRONG_DEFAULTS=1.")
    if not IDENTIFIER_PEPPER:
        raise RuntimeError(
            "IDENTIFIER_PEPPER (or AADHAAR_PEPPER) must be set when "
            "ENFORCE_STRONG_DEFAULTS=1. This value peppers the Aadhaar hash "
            "used for at-rest storage and duplicate detection."
        )
    if DEBUG_MODE:
        raise RuntimeError("FLASK_DEBUG must be disabled when ENFORCE_STRONG_DEFAULTS=1.")
    if not SESSION_COOKIE_SECURE:
        raise RuntimeError(
            "SESSION_COOKIE_SECURE must be enabled when ENFORCE_STRONG_DEFAULTS=1 "
            "so the session cookie is only sent over HTTPS."
        )

init_database(
    reset=False,
    seed_demo_votes_enabled=SEED_DEMO_VOTES,
    seed_demo_voters_enabled=SEED_DEMO_VOTERS,
)

_CSRF_SESSION_KEY = "csrf_token"
_FAILED_LOGIN_ATTEMPTS: dict[str, list[datetime]] = {}
_LOCKED_LOGIN_UNTIL: dict[str, datetime] = {}


def get_db_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def login_required(role: str):
    def decorator(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            if session.get("role") != role:
                flash("Please log in to continue.", "warning")
                return redirect(url_for("login"))
            return fn(*args, **kwargs)

        return wrapper

    return decorator


def is_valid_epic(voter_id: str) -> bool:
    return bool(re.fullmatch(r"[A-Z]{2}[0-9]{2}[A-Z]{2}[0-9]{6}", voter_id))


def is_valid_aadhaar(aadhaar: str) -> bool:
    return bool(re.fullmatch(r"[0-9]{12}", aadhaar))


def _client_ip() -> str:
    remote_ip = (request.remote_addr or "").strip() or "unknown"
    if TRUST_PROXY_HEADERS and remote_ip in TRUSTED_PROXY_IPS:
        forwarded = request.headers.get("X-Forwarded-For", "")
        if forwarded:
            forwarded_ip = forwarded.split(",")[0].strip()
            if forwarded_ip:
                return forwarded_ip
    return remote_ip


def _login_attempt_key(role: str, identifier: str) -> str:
    normalized_identifier = (identifier or "unknown").strip().lower()
    return f"{role}:{normalized_identifier}:{_client_ip()}"


def _login_identifier_key(role: str, identifier: str) -> str:
    """Lockout key scoped only to (role, identifier).

    Complements :func:`_login_attempt_key` which additionally scopes by IP,
    so a distributed / botnet credential-stuffing attack against a single
    account is still rate-limited across source addresses.
    """
    normalized_identifier = (identifier or "unknown").strip().lower()
    return f"id:{role}:{normalized_identifier}"


def _is_login_locked(key: str) -> tuple[bool, int]:
    now = datetime.now(timezone.utc)
    _prune_login_tracking(now)
    locked_until = _LOCKED_LOGIN_UNTIL.get(key)
    if not locked_until:
        return False, 0
    if locked_until <= now:
        _LOCKED_LOGIN_UNTIL.pop(key, None)
        return False, 0
    wait_seconds = int((locked_until - now).total_seconds())
    return True, max(wait_seconds, 1)


def _record_failed_login(key: str) -> None:
    now = datetime.now(timezone.utc)
    _prune_login_tracking(now)
    cutoff = now - timedelta(minutes=LOGIN_WINDOW_MINUTES)
    attempts = [ts for ts in _FAILED_LOGIN_ATTEMPTS.get(key, []) if ts > cutoff]
    attempts.append(now)
    _FAILED_LOGIN_ATTEMPTS[key] = attempts

    if len(attempts) >= LOGIN_MAX_ATTEMPTS:
        _FAILED_LOGIN_ATTEMPTS.pop(key, None)
        _LOCKED_LOGIN_UNTIL[key] = now + timedelta(minutes=LOGIN_LOCKOUT_MINUTES)


def _clear_login_failures(key: str) -> None:
    _FAILED_LOGIN_ATTEMPTS.pop(key, None)
    _LOCKED_LOGIN_UNTIL.pop(key, None)


def _prune_login_tracking(now: datetime) -> None:
    cutoff = now - timedelta(minutes=LOGIN_WINDOW_MINUTES)

    for key, attempts in list(_FAILED_LOGIN_ATTEMPTS.items()):
        recent_attempts = [ts for ts in attempts if ts > cutoff]
        if recent_attempts:
            _FAILED_LOGIN_ATTEMPTS[key] = recent_attempts
        else:
            _FAILED_LOGIN_ATTEMPTS.pop(key, None)

    for key, locked_until in list(_LOCKED_LOGIN_UNTIL.items()):
        if locked_until <= now:
            _LOCKED_LOGIN_UNTIL.pop(key, None)

    if len(_FAILED_LOGIN_ATTEMPTS) > LOGIN_TRACKING_MAX_KEYS:
        _FAILED_LOGIN_ATTEMPTS.clear()
    if len(_LOCKED_LOGIN_UNTIL) > LOGIN_TRACKING_MAX_KEYS:
        _LOCKED_LOGIN_UNTIL.clear()


def _is_strong_password(password: str) -> bool:
    if len(password) < PASSWORD_MIN_LENGTH:
        return False
    has_letter = bool(re.search(r"[A-Za-z]", password))
    has_digit = bool(re.search(r"[0-9]", password))
    return has_letter and has_digit


def _get_csrf_token() -> str:
    token = session.get(_CSRF_SESSION_KEY)
    if not token:
        token = secrets.token_urlsafe(32)
        session[_CSRF_SESSION_KEY] = token
    return token


def _is_valid_csrf() -> bool:
    submitted_token = request.form.get("csrf_token", "")
    session_token = session.get(_CSRF_SESSION_KEY, "")
    if not submitted_token or not session_token:
        return False
    return secrets.compare_digest(submitted_token, session_token)


@app.context_processor
def inject_csrf_token():
    return {"csrf_token": _get_csrf_token()}


@app.before_request
def enforce_csrf():
    if request.method not in {"POST", "PUT", "PATCH", "DELETE"}:
        return None
    if request.endpoint == "static":
        return None
    if _is_valid_csrf():
        return None
    flash("Your session form token is invalid or expired. Please try again.", "danger")
    return redirect(url_for("login"))


@app.after_request
def set_security_headers(response):
    if not SECURITY_HEADERS_ENABLED:
        return response

    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    response.headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
    response.headers.setdefault("Cross-Origin-Resource-Policy", "same-origin")
    if CONTENT_SECURITY_POLICY:
        response.headers.setdefault("Content-Security-Policy", CONTENT_SECURITY_POLICY)
    if HSTS_ENABLED:
        response.headers.setdefault(
            "Strict-Transport-Security",
            f"max-age={HSTS_MAX_AGE}; includeSubDomains",
        )

    if session.get("role") in {"admin", "voter"}:
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, private"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"

    return response


def _pick_or_default(selected: str | None, options: list[str], fallback: str = "") -> str:
    if selected and selected in options:
        return selected
    if options:
        return options[0]
    return fallback


def get_filter_options(
    conn: sqlite3.Connection,
    state: str | None = None,
    city: str | None = None,
    election_type: str | None = None,
) -> dict[str, list[str]]:
    states = [row[0] for row in conn.execute("SELECT DISTINCT state FROM Elections ORDER BY state").fetchall()]

    cities: list[str] = []
    if state:
        cities = [
            row[0]
            for row in conn.execute(
                "SELECT DISTINCT city FROM Elections WHERE state = ? ORDER BY city",
                (state,),
            ).fetchall()
        ]

    election_types: list[str] = []
    if state and city:
        election_types = [
            row[0]
            for row in conn.execute(
                """
                SELECT DISTINCT election_type
                FROM Elections
                WHERE state = ? AND city = ?
                ORDER BY election_type
                """,
                (state, city),
            ).fetchall()
        ]

    constituencies: list[str] = []
    if state and city and election_type:
        constituencies = [
            row[0]
            for row in conn.execute(
                """
                SELECT DISTINCT constituency
                FROM Elections
                WHERE state = ? AND city = ? AND election_type = ?
                ORDER BY constituency
                """,
                (state, city, election_type),
            ).fetchall()
        ]

    return {
        "states": states,
        "cities": cities,
        "election_types": election_types,
        "constituencies": constituencies,
    }


def get_all_constituencies(
    conn: sqlite3.Connection,
    state: str | None = None,
    city: str | None = None,
) -> list[str]:
    if state and city:
        rows = conn.execute(
            """
            SELECT DISTINCT constituency
            FROM Elections
            WHERE state = ? AND city = ?
            ORDER BY constituency
            """,
            (state, city),
        ).fetchall()
        return [row[0] for row in rows]
    return []


def get_selected_election(
    conn: sqlite3.Connection,
    state: str,
    city: str,
    election_type: str,
    constituency: str,
) -> sqlite3.Row | None:
    return conn.execute(
        """
        SELECT id, state, city, constituency, post, election_type
        FROM Elections
        WHERE state = ? AND city = ? AND election_type = ? AND constituency = ?
        """,
        (state, city, election_type, constituency),
    ).fetchone()


def get_voter_allowed_constituencies(
    conn: sqlite3.Connection,
    voter: sqlite3.Row,
    election_type: str,
) -> list[str]:
    voter_state = (voter["state"] or "").strip()
    voter_city = (voter["city"] or "").strip()
    voter_constituency = (voter["constituency"] or "").strip()

    rows = conn.execute(
        """
        SELECT constituency
        FROM Elections
        WHERE state = ? AND city = ? AND election_type = ?
        ORDER BY constituency
        """,
        (voter_state, voter_city, election_type),
    ).fetchall()
    available_constituencies = [row["constituency"] for row in rows]

    if election_type == "Lok Sabha":
        return available_constituencies

    if not voter_constituency:
        return []

    if voter_constituency.lower().endswith(" ward"):
        base_constituency = voter_constituency[:-5].strip()
    else:
        base_constituency = voter_constituency

    allowed_names: set[str] = set()
    if election_type == "Vidhan Sabha":
        if base_constituency:
            allowed_names.add(base_constituency)
    elif election_type == "Municipal Corporation":
        if base_constituency:
            allowed_names.add(f"{base_constituency} Ward")
        allowed_names.add(voter_constituency)
    else:
        allowed_names.add(voter_constituency)

    return [name for name in available_constituencies if name in allowed_names]


def is_voter_eligible_for_election(
    conn: sqlite3.Connection,
    voter: sqlite3.Row,
    election: sqlite3.Row,
) -> bool:
    voter_state = (voter["state"] or "").strip()
    voter_city = (voter["city"] or "").strip()
    election_state = (election["state"] or "").strip()
    election_city = (election["city"] or "").strip()

    if voter_state != election_state or voter_city != election_city:
        return False

    allowed_constituencies = get_voter_allowed_constituencies(
        conn,
        voter,
        election["election_type"],
    )
    return election["constituency"] in allowed_constituencies


@app.route("/api/election-options")
def election_options():
    selected_state = request.args.get("state", "").strip()
    selected_city = request.args.get("city", "").strip()
    selected_election_type = request.args.get("election_type", "").strip()

    conn = get_db_connection()
    try:
        options = get_filter_options(
            conn,
            selected_state or None,
            selected_city or None,
            selected_election_type or None,
        )
        all_constituencies = get_all_constituencies(
            conn,
            selected_state or None,
            selected_city or None,
        )
    finally:
        conn.close()

    return jsonify(
        {
            "states": options["states"],
            "cities": options["cities"],
            "election_types": options["election_types"],
            "constituencies": options["constituencies"],
            "all_constituencies": all_constituencies,
        }
    )


def fetch_dashboard_data(
    conn: sqlite3.Connection,
    selected_state: str,
    selected_city: str,
    selected_election_type: str,
    selected_constituency: str,
) -> dict:
    options = get_filter_options(conn, selected_state, selected_city, selected_election_type)

    selected_state = _pick_or_default(selected_state, options["states"], DEFAULT_STATE)
    options = get_filter_options(conn, selected_state)
    selected_city = _pick_or_default(selected_city, options["cities"], DEFAULT_CITY)
    options = get_filter_options(conn, selected_state, selected_city)
    selected_election_type = _pick_or_default(selected_election_type, options["election_types"], "Lok Sabha")
    options = get_filter_options(conn, selected_state, selected_city, selected_election_type)
    if selected_constituency and selected_constituency in options["constituencies"]:
        selected_constituency = selected_constituency
    else:
        selected_constituency = ""

    clauses = ["e.state = ?", "e.city = ?", "e.election_type = ?"]
    params: list[str] = [selected_state, selected_city, selected_election_type]
    if selected_constituency:
        clauses.append("e.constituency = ?")
        params.append(selected_constituency)
    where_sql = " AND ".join(clauses)

    candidate_rows = conn.execute(
        f"""
        SELECT c.id,
               c.name AS candidate_name,
               p.party_name,
               p.symbol,
               e.constituency,
               e.post,
               e.election_type,
               COUNT(v.id) AS vote_count
        FROM Candidates c
        JOIN Parties p ON p.id = c.party_id
        JOIN Elections e ON e.id = c.election_id
        LEFT JOIN Votes v ON v.candidate_id = c.id
        WHERE {where_sql}
        GROUP BY c.id
        ORDER BY vote_count DESC, c.name
        """,
        tuple(params),
    ).fetchall()

    party_rows = conn.execute(
        f"""
        SELECT p.party_name,
               COUNT(v.id) AS vote_count
        FROM Parties p
        JOIN Candidates c ON c.party_id = p.id
        JOIN Elections e ON e.id = c.election_id
        LEFT JOIN Votes v ON v.candidate_id = c.id
        WHERE {where_sql}
        GROUP BY p.party_name
        ORDER BY vote_count DESC, p.party_name
        """,
        tuple(params),
    ).fetchall()

    constituency_rows = conn.execute(
        f"""
        SELECT e.constituency,
               COUNT(v.id) AS vote_count
        FROM Elections e
        JOIN Candidates c ON c.election_id = e.id
        LEFT JOIN Votes v ON v.candidate_id = c.id
        WHERE {where_sql}
        GROUP BY e.constituency
        ORDER BY vote_count DESC, e.constituency
        """,
        tuple(params),
    ).fetchall()

    total_votes_all = conn.execute("SELECT COUNT(*) FROM Votes").fetchone()[0]
    total_voters = conn.execute("SELECT COUNT(*) FROM Voters").fetchone()[0]
    total_votes_scope = sum(row["vote_count"] for row in candidate_rows)

    candidate_data = [
        {
            "candidate_name": row["candidate_name"],
            "party_name": row["party_name"],
            "symbol": row["symbol"],
            "constituency": row["constituency"],
            "post": row["post"],
            "election_type": row["election_type"],
            "vote_count": row["vote_count"],
            "party_image": PARTY_IMAGE_FILES.get(row["party_name"], "independent.svg"),
        }
        for row in candidate_rows
    ]

    party_data = [
        {"party_name": row["party_name"], "vote_count": row["vote_count"]}
        for row in party_rows
    ]

    constituency_data = [
        {"constituency": row["constituency"], "vote_count": row["vote_count"]}
        for row in constituency_rows
    ]

    return {
        "selected": {
            "state": selected_state,
            "city": selected_city,
            "election_type": selected_election_type,
            "constituency": selected_constituency,
        },
        "options": {
            "states": options["states"],
            "cities": get_filter_options(conn, selected_state)["cities"],
            "election_types": get_filter_options(conn, selected_state, selected_city)["election_types"],
            "constituencies": get_filter_options(conn, selected_state, selected_city, selected_election_type)["constituencies"],
        },
        "totals": {
            "total_votes_all": total_votes_all,
            "total_votes_scope": total_votes_scope,
            "total_voters": total_voters,
        },
        "candidate_rows": candidate_data,
        "party_rows": party_data,
        "constituency_rows": constituency_data,
        "chart": {
            "candidate_labels": [f"{row['candidate_name']} ({row['party_name']})" for row in candidate_data],
            "candidate_values": [row["vote_count"] for row in candidate_data],
            "party_labels": [row["party_name"] for row in party_data],
            "party_values": [row["vote_count"] for row in party_data],
            "constituency_labels": [row["constituency"] for row in constituency_data],
            "constituency_values": [row["vote_count"] for row in constituency_data],
        },
    }


@app.route("/")
def index():
    return redirect(url_for("login"))


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        role = request.form.get("role", "voter")

        if role == "admin":
            username = request.form.get("username", "").strip()
            password = request.form.get("password", "")
            attempt_key = _login_attempt_key("admin", username)
            identifier_key = _login_identifier_key("admin", username)
            for key in (attempt_key, identifier_key):
                is_locked, wait_seconds = _is_login_locked(key)
                if is_locked:
                    wait_minutes = max(1, (wait_seconds + 59) // 60)
                    flash(
                        f"Too many failed admin login attempts. Try again in {wait_minutes} minute(s).",
                        "danger",
                    )
                    return redirect(url_for("login"))

            username_matches = secrets.compare_digest(username, ADMIN_USERNAME)
            password_matches = secrets.compare_digest(password, ADMIN_PASSWORD)
            if username_matches and password_matches:
                _clear_login_failures(attempt_key)
                _clear_login_failures(identifier_key)
                session.clear()
                session["role"] = "admin"
                session["admin_username"] = username
                return redirect(url_for("admin_dashboard"))

            _record_failed_login(attempt_key)
            _record_failed_login(identifier_key)
            flash("Invalid admin credentials.", "danger")
            return redirect(url_for("login"))

        voter_id = request.form.get("voter_id", "").strip().upper()
        password = request.form.get("password", "")
        attempt_key = _login_attempt_key("voter", voter_id)
        identifier_key = _login_identifier_key("voter", voter_id)
        for key in (attempt_key, identifier_key):
            is_locked, wait_seconds = _is_login_locked(key)
            if is_locked:
                wait_minutes = max(1, (wait_seconds + 59) // 60)
                flash(
                    f"Too many failed voter login attempts. Try again in {wait_minutes} minute(s).",
                    "danger",
                )
                return redirect(url_for("login"))

        conn = get_db_connection()
        voter = conn.execute(
            "SELECT id, voter_id, password_hash FROM Voters WHERE voter_id = ?",
            (voter_id,),
        ).fetchone()
        conn.close()

        if voter is None:
            dummy_verify_password(password)
            password_ok = False
        else:
            password_ok = verify_password(password, voter["password_hash"])

        if voter and password_ok:
            _clear_login_failures(attempt_key)
            _clear_login_failures(identifier_key)
            session.clear()
            session["role"] = "voter"
            session["voter_db_id"] = voter["id"]
            session["voter_id"] = voter["voter_id"]
            return redirect(url_for("vote"))

        _record_failed_login(attempt_key)
        _record_failed_login(identifier_key)
        flash("Invalid voter ID or password.", "danger")
        return redirect(url_for("login"))

    return render_template("login.html")


@app.route("/register", methods=["GET", "POST"])
def register():
    conn = get_db_connection()
    election_options = conn.execute(
        "SELECT DISTINCT state, city, constituency FROM Elections ORDER BY state, city, constituency"
    ).fetchall()

    state_options = sorted({row["state"] for row in election_options})
    city_options = sorted({row["city"] for row in election_options})
    constituency_options = sorted({row["constituency"] for row in election_options})

    if request.method == "POST":
        voter_id = request.form.get("voter_id", "").strip().upper()
        name = request.form.get("name", "").strip()
        aadhaar = request.form.get("aadhaar", "").strip()
        dob = request.form.get("dob", "").strip()
        state = request.form.get("state", "").strip()
        city = request.form.get("city", "").strip()
        constituency = request.form.get("constituency", "").strip()
        password = request.form.get("password", "")

        if not all([voter_id, name, aadhaar, dob, state, city, constituency, password]):
            conn.close()
            flash("All fields are required.", "warning")
            return redirect(url_for("register"))

        if not is_valid_epic(voter_id):
            conn.close()
            flash("EPIC format must be like MH12AB100001.", "warning")
            return redirect(url_for("register"))

        if not is_valid_aadhaar(aadhaar):
            conn.close()
            flash("Aadhaar must be exactly 12 digits.", "warning")
            return redirect(url_for("register"))
        aadhaar_hash = hash_identifier(aadhaar)
        aadhaar_hash_legacy = hash_identifier_legacy(aadhaar)

        try:
            dob_date = date.fromisoformat(dob)
            if dob_date >= date.today():
                conn.close()
                flash("Date of birth must be in the past.", "warning")
                return redirect(url_for("register"))
        except ValueError:
            conn.close()
            flash("Invalid date of birth.", "warning")
            return redirect(url_for("register"))

        if not _is_strong_password(password):
            conn.close()
            flash(
                f"Password must be at least {PASSWORD_MIN_LENGTH} characters and include letters and numbers.",
                "warning",
            )
            return redirect(url_for("register"))

        valid_area = conn.execute(
            "SELECT 1 FROM Elections WHERE state = ? AND city = ? AND constituency = ? LIMIT 1",
            (state, city, constituency),
        ).fetchone()
        if not valid_area:
            conn.close()
            flash("Selected state/city/constituency combination is not valid.", "warning")
            return redirect(url_for("register"))

        duplicate_fields: list[str] = []
        if conn.execute("SELECT 1 FROM Voters WHERE voter_id = ?", (voter_id,)).fetchone():
            duplicate_fields.append("Voter ID")
        if conn.execute(
            "SELECT 1 FROM Voters WHERE aadhaar IN (?, ?)",
            (aadhaar_hash, aadhaar_hash_legacy),
        ).fetchone():
            duplicate_fields.append("Aadhaar")

        if duplicate_fields:
            conn.close()
            if len(duplicate_fields) == 2:
                flash("Voter ID and Aadhaar already exist. Please use new values.", "danger")
            else:
                flash(f"{duplicate_fields[0]} already exists. Please use a different value.", "danger")
            return redirect(url_for("register"))

        try:
            conn.execute(
                """
                INSERT INTO Voters (voter_id, name, aadhaar, dob, state, city, constituency, password_hash, has_voted)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0)
                """,
                (voter_id, name, aadhaar_hash, dob, state, city, constituency, hash_password(password)),
            )
            conn.commit()
            flash("Registration successful. Please log in.", "success")
            return redirect(url_for("login"))
        except sqlite3.IntegrityError:
            flash("Registration failed due to duplicate data. Please try with new Voter ID and Aadhaar.", "danger")
            return redirect(url_for("register"))
        finally:
            conn.close()

    conn.close()
    return render_template(
        "register.html",
        states=state_options,
        cities=city_options,
        constituencies=constituency_options,
    )


@app.route("/vote", methods=["GET", "POST"])
@login_required("voter")
def vote():
    voter_db_id = session.get("voter_db_id")
    conn = get_db_connection()

    voter = conn.execute(
        "SELECT id, voter_id, name, state, city, constituency, has_voted FROM Voters WHERE id = ?",
        (voter_db_id,),
    ).fetchone()

    if not voter:
        conn.close()
        session.clear()
        flash("Session expired. Please log in again.", "warning")
        return redirect(url_for("login"))

    selected_state = (voter["state"] or DEFAULT_STATE).strip()
    selected_city = (voter["city"] or DEFAULT_CITY).strip()
    selected_election_type = request.values.get("election_type", "Lok Sabha").strip()
    selected_constituency = request.values.get("constituency", "").strip()

    options = get_filter_options(conn, selected_state, selected_city)
    selected_election_type = _pick_or_default(selected_election_type, options["election_types"], "Lok Sabha")

    allowed_constituencies = get_voter_allowed_constituencies(conn, voter, selected_election_type)
    selected_constituency = _pick_or_default(selected_constituency, allowed_constituencies, "")

    selected_election = None
    if selected_constituency:
        selected_election = get_selected_election(
            conn,
            selected_state,
            selected_city,
            selected_election_type,
            selected_constituency,
        )

    candidates = []
    has_voted_for_selected = False

    if selected_election:
        candidates = conn.execute(
            """
            SELECT c.id,
                   c.name AS candidate_name,
                   p.party_name,
                   p.symbol,
                   e.constituency,
                   e.post,
                   e.election_type
            FROM Candidates c
            JOIN Parties p ON p.id = c.party_id
            JOIN Elections e ON e.id = c.election_id
            WHERE c.election_id = ?
            ORDER BY c.name
            """,
            (selected_election["id"],),
        ).fetchall()

        has_voted_for_selected = bool(
            conn.execute(
                "SELECT 1 FROM VoterElectionStatus WHERE voter_id = ? AND election_id = ?",
                (voter["id"], selected_election["id"]),
            ).fetchone()
        )

    vote_hash = session.pop("last_vote_hash", None)

    if request.method == "POST":
        candidate_id = request.form.get("candidate_id", "").strip()
        election_id = request.form.get("election_id", "").strip()

        if not candidate_id.isdigit() or not election_id.isdigit():
            conn.close()
            flash("Invalid vote request.", "danger")
            return redirect(
                url_for(
                    "vote",
                    state=selected_state,
                    city=selected_city,
                    election_type=selected_election_type,
                    constituency=selected_constituency,)
            )

        election_id_int = int(election_id)
        candidate_id_int = int(candidate_id)

        election_row = conn.execute(
            "SELECT id, state, city, constituency, election_type FROM Elections WHERE id = ?",
            (election_id_int,),
        ).fetchone()
        if not election_row:
            conn.close()
            flash("Election not found.", "danger")
            return redirect(url_for("vote"))

        if not is_voter_eligible_for_election(conn, voter, election_row):
            conn.close()
            flash("You are not eligible to vote in the selected election area.", "danger")
            return redirect(
                url_for(
                    "vote",
                    election_type=selected_election_type,
                    constituency=selected_constituency,
                )
            )

        candidate = conn.execute(
            "SELECT id FROM Candidates WHERE id = ? AND election_id = ?",
            (candidate_id_int, election_id_int),
        ).fetchone()

        if not candidate:
            conn.close()
            flash("Selected candidate does not belong to this election.", "danger")
            return redirect(url_for("vote"))

        if conn.execute(
            "SELECT 1 FROM VoterElectionStatus WHERE voter_id = ? AND election_id = ?",
            (voter["id"], election_id_int),
        ).fetchone():
            conn.close()
            flash("You have already voted in this election.", "warning")
            return redirect(
                url_for(
                    "vote",
                    state=selected_state,
                    city=selected_city,
                    election_type=selected_election_type,
                    constituency=selected_constituency,
                )
            )

        now_utc = datetime.now(timezone.utc)
        status_timestamp = now_utc.isoformat(timespec="seconds")
        vote_day = now_utc.date().isoformat()
        generated_hash, vote_timestamp = generate_vote_hash(
            candidate_id_int,
            election_row["constituency"],
            timestamp=vote_day,
        )

        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "INSERT INTO VoterElectionStatus (voter_id, election_id, voted_at) VALUES (?, ?, ?)",
                (voter["id"], election_id_int, status_timestamp),
            )
            conn.execute(
                "INSERT INTO Votes (candidate_id, vote_hash, timestamp) VALUES (?, ?, ?)",
                (candidate_id_int, generated_hash, vote_timestamp),
            )
            conn.execute("UPDATE Voters SET has_voted = 1 WHERE id = ?", (voter["id"],))
            conn.commit()
        except sqlite3.IntegrityError:
            conn.rollback()
            conn.close()
            flash("You have already voted in this election.", "warning")
            return redirect(url_for("vote"))

        conn.close()
        session["last_vote_hash"] = generated_hash
        flash("Vote cast successfully. Save your vote hash for audit verification.", "success")
        return redirect(
            url_for(
                "vote",
                election_type=selected_election_type,
                constituency=selected_constituency,
            )
        )

    conn.close()
    return render_template(
        "evm_vote.html",
        voter=voter,
        vote_hash=vote_hash,
        selected_state=selected_state,
        selected_city=selected_city,
        selected_election_type=selected_election_type,
        selected_constituency=selected_constituency,
        states=[selected_state],
        cities=[selected_city],
        election_types=options["election_types"],
        constituencies=allowed_constituencies,
        selected_election=selected_election,
        candidates=candidates,
        has_voted_for_selected=has_voted_for_selected,
        party_image_files=PARTY_IMAGE_FILES,
    )


_AUDIT_HASH_PATTERN = re.compile(r"^[0-9a-f]{64}$")


@app.route("/audit", methods=["GET", "POST"])
def audit():
    submitted_hash = ""
    result = None

    if request.method == "POST":
        submitted_hash = request.form.get("vote_hash", "").strip().lower()

        if _AUDIT_HASH_PATTERN.fullmatch(submitted_hash):
            conn = get_db_connection()
            row = conn.execute(
                "SELECT 1 FROM Votes WHERE vote_hash = ?",
                (submitted_hash,),
            ).fetchone()
            conn.close()
            result = {"exists": row is not None}
        else:
            result = {"exists": False, "malformed": True}

    return render_template("audit.html", submitted_hash=submitted_hash, result=result)


@app.route("/admin/dashboard")
@login_required("admin")
def admin_dashboard():
    selected_state = request.args.get("state", DEFAULT_STATE)
    selected_city = request.args.get("city", DEFAULT_CITY)
    selected_election_type = request.args.get("election_type", "Lok Sabha")
    selected_constituency = request.args.get("constituency", "")

    conn = get_db_connection()
    dashboard_data = fetch_dashboard_data(
        conn,
        selected_state,
        selected_city,
        selected_election_type,
        selected_constituency,
    )
    conn.close()

    selected = dashboard_data["selected"]
    live_url = f"{url_for('admin_live_results')}?{urlencode(selected)}"

    return render_template(
        "admin_dashboard.html",
        dashboard_data=dashboard_data,
        live_url=live_url,
        selected=selected,
        election_type_posts=ELECTION_TYPE_POSTS,
    )


@app.route("/admin/live-results")
@login_required("admin")
def admin_live_results():
    selected_state = request.args.get("state", DEFAULT_STATE)
    selected_city = request.args.get("city", DEFAULT_CITY)
    selected_election_type = request.args.get("election_type", "Lok Sabha")
    selected_constituency = request.args.get("constituency", "")

    conn = get_db_connection()
    payload = fetch_dashboard_data(
        conn,
        selected_state,
        selected_city,
        selected_election_type,
        selected_constituency,
    )
    conn.close()
    return jsonify(payload)


@app.route("/admin/export")
@login_required("admin")
def admin_export():
    selected_state = request.args.get("state", DEFAULT_STATE)
    selected_city = request.args.get("city", DEFAULT_CITY)
    selected_election_type = request.args.get("election_type", "Lok Sabha")
    selected_constituency = request.args.get("constituency", "")

    conn = get_db_connection()
    data = fetch_dashboard_data(
        conn,
        selected_state,
        selected_city,
        selected_election_type,
        selected_constituency,
    )
    conn.close()

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["State", "City", "Election Type", "Constituency", "Post", "Candidate", "Party", "Votes"])

    for row in data["candidate_rows"]:
        writer.writerow(
            [
                data["selected"]["state"],
                data["selected"]["city"],
                row["election_type"],
                row["constituency"],
                row["post"],
                row["candidate_name"],
                row["party_name"],
                row["vote_count"],
            ]
        )

    mem = io.BytesIO()
    mem.write(output.getvalue().encode("utf-8"))
    mem.seek(0)
    output.close()

    return send_file(
        mem,
        as_attachment=True,
        download_name="live_election_results.csv",
        mimetype="text/csv",
    )


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    flash("Logged out successfully.", "info")
    return redirect(url_for("login"))


if __name__ == "__main__":
    app.run(debug=DEBUG_MODE)
