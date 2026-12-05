import hashlib
import secrets
import time
import uuid

from argon2 import PasswordHasher
from argon2.exceptions import VerificationError, VerifyMismatchError

from app.config import get_settings
from app.database import connect, log_event, token_hash

password_hasher = PasswordHasher(time_cost=3, memory_cost=65536, parallelism=2)
LOGIN_WINDOW_SECONDS = 900
LOGIN_MAX_ATTEMPTS = 5
IP_LOGIN_MAX_ATTEMPTS = 60


def hash_password(password: str, *, allow_local_short: bool = False) -> str:
    minimum_length = 12
    if allow_local_short:
        settings = get_settings()
        local_origins = settings.app_origins and all(
            origin.startswith("http://")
            and origin.removeprefix("http://").split(":", 1)[0].strip("[]") in {"localhost", "127.0.0.1", "::1"}
            for origin in settings.app_origins
        )
        if (
            settings.cookie_secure
            or not local_origins
            or settings.video_whep_url
            or settings.mavlink_connection_uri
            or settings.mediamtx_health_url
            or settings.monitored_systemd_services
        ):
            raise ValueError("Short passwords are allowed only for a loopback-only local development setup")
        minimum_length = 8
    if len(password) < minimum_length:
        raise ValueError(f"Password must contain at least {minimum_length} characters")
    return password_hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return password_hasher.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError):
        return False


def new_session(user_id: str, ttl_seconds: int) -> tuple[str, str, int]:
    now = int(time.time())
    token = secrets.token_urlsafe(32)
    csrf_token = secrets.token_urlsafe(32)
    session_id = str(uuid.uuid4())
    expires_at = now + ttl_seconds
    with connect() as db:
        db.execute(
            "INSERT INTO sessions (id, token_hash, user_id, csrf_token, expires_at, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (session_id, token_hash(token), user_id, csrf_token, expires_at, now),
        )
    return token, csrf_token, expires_at


def get_session(token: str) -> dict | None:
    with connect() as db:
        row = db.execute(
            """
            SELECT s.token_hash, s.user_id, s.csrf_token, s.expires_at,
                   u.username, u.role, u.disabled
            FROM sessions s JOIN users u ON u.id = s.user_id
            WHERE s.token_hash = ? AND s.expires_at > ?
            """,
            (token_hash(token), int(time.time())),
        ).fetchone()
    if row is None or row["disabled"]:
        return None
    return dict(row)


def revoke_session(token: str) -> None:
    with connect() as db:
        db.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash(token),))


def login_rate_limit_keys(ip: str, username: str) -> tuple[tuple[str, int], ...]:
    pair_key = hashlib.sha256(f"pair:{ip.lower()}:{username.strip().lower()}".encode("utf-8")).hexdigest()
    ip_key = hashlib.sha256(f"ip:{ip.lower()}".encode("utf-8")).hexdigest()
    return ((pair_key, LOGIN_MAX_ATTEMPTS), (ip_key, IP_LOGIN_MAX_ATTEMPTS))


def reserve_login_attempt(keys: tuple[tuple[str, int], ...]) -> bool:
    now = int(time.time())
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        current_attempts = []
        for key, limit in keys:
            row = db.execute("SELECT * FROM rate_limits WHERE key_hash = ?", (key,)).fetchone()
            attempts = 0 if row is None or row["window_started_at"] + LOGIN_WINDOW_SECONDS <= now else row["attempts"]
            if attempts >= limit:
                return False
            window_started_at = now if attempts == 0 else row["window_started_at"]
            current_attempts.append((key, window_started_at, attempts + 1))
        for key, window_started_at, attempts in current_attempts:
            db.execute(
                """
                INSERT INTO rate_limits (key_hash, window_started_at, attempts) VALUES (?, ?, ?)
                ON CONFLICT(key_hash) DO UPDATE SET window_started_at = excluded.window_started_at, attempts = excluded.attempts
                """,
                (key, window_started_at, attempts),
            )
        return True


def clear_login_failures(keys: tuple[tuple[str, int], ...]) -> None:
    with connect() as db:
        db.executemany("DELETE FROM rate_limits WHERE key_hash = ?", ((key,) for key, _ in keys))


def record_login_failure(username: str) -> None:
    log_event(None, "login_failed", f"username={username[:80]}")
