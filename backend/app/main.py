import asyncio
import json
import secrets
import sqlite3
import subprocess
import time
import uuid
from contextlib import asynccontextmanager
from typing import Any
from urllib.error import URLError
from urllib.error import HTTPError
from urllib.request import Request as UrlRequest, urlopen

from fastapi import Depends, FastAPI, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware

from app.config import Settings, get_settings
from app.database import connect, init_db, log_event, purge_expired, token_hash
from app.schemas import DashboardConfigRequest, LoginRequest, PasswordResetRequest, UserCreateRequest, UserUpdateRequest
from app.security import (
    LOGIN_WINDOW_SECONDS,
    clear_login_failures,
    get_session,
    hash_password,
    login_rate_limit_keys,
    new_session,
    record_login_failure,
    reserve_login_attempt,
    revoke_session,
    verify_password,
)
from app.stream_monitor import StreamMonitor
from app.telemetry import TelemetryService

VIEWER_LIMIT = 5
VIEWER_LEASE_SECONDS = 90
PLAYBACK_TOKEN_SECONDS = 120
COOKIE_NAME = "uav_session"
telemetry = TelemetryService()
stream_monitor = StreamMonitor()


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    settings = get_settings()
    telemetry.start(settings.mavlink_connection_uri)
    stream_monitor.start(settings)
    try:
        yield
    finally:
        stream_monitor.stop()
        telemetry.stop()


app = FastAPI(title="UAV Live Dashboard API", version="1.0.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=list(get_settings().app_origins),
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    allow_headers=["Content-Type", "X-CSRF-Token"],
)


def _public_user(session: dict[str, Any]) -> dict[str, str]:
    return {"id": session["user_id"], "username": session["username"], "role": session["role"]}


def _session_from_request(request: Request) -> dict[str, Any]:
    token = request.cookies.get(COOKIE_NAME)
    session = get_session(token) if token else None
    if session is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    return session


def current_session(request: Request) -> dict[str, Any]:
    return _session_from_request(request)


def require_roles(*roles: str):
    def dependency(session: dict[str, Any] = Depends(current_session)) -> dict[str, Any]:
        if session["role"] not in roles:
            raise HTTPException(status_code=403, detail="Insufficient permissions")
        return session

    return dependency


def require_csrf(request: Request, session: dict[str, Any] = Depends(current_session)) -> dict[str, Any]:
    supplied = request.headers.get("X-CSRF-Token", "")
    if not supplied or not secrets.compare_digest(supplied, session["csrf_token"]):
        raise HTTPException(status_code=403, detail="CSRF token missing or invalid")
    _validate_origin(request)
    return session


def _validate_origin(request: Request) -> None:
    origin = request.headers.get("origin")
    settings = get_settings()
    allowed_origins = set(settings.app_origins)
    public_dashboard_url = stream_monitor.snapshot()["public_dashboard_url"]
    if public_dashboard_url:
        allowed_origins.add(public_dashboard_url.rstrip("/"))
    if origin and allowed_origins and origin.rstrip("/") not in allowed_origins:
        raise HTTPException(status_code=403, detail="Origin is not allowed")


@app.get("/api/healthz")
def healthz():
    try:
        with connect() as db:
            db.execute("SELECT 1").fetchone()
    except sqlite3.Error:
        raise HTTPException(status_code=503, detail="Database unavailable")
    return {"status": "ok"}


@app.post("/api/auth/login")
def login(body: LoginRequest, request: Request, response: Response):
    _validate_origin(request)
    ip = request.client.host if request.client else "unknown"
    rate_limit_keys = login_rate_limit_keys(ip, body.username)
    if not reserve_login_attempt(rate_limit_keys):
        raise HTTPException(
            status_code=429,
            detail=f"Too many failed sign-in attempts. Try again after {LOGIN_WINDOW_SECONDS} seconds.",
            headers={"Retry-After": str(LOGIN_WINDOW_SECONDS)},
        )
    with connect() as db:
        user = db.execute(
            "SELECT id, username, password_hash, role, disabled FROM users WHERE username = ? COLLATE NOCASE",
            (body.username.strip(),),
        ).fetchone()
    password_valid = verify_password(user["password_hash"] if user else _DUMMY_PASSWORD_HASH, body.password)
    if user is None or user["disabled"] or not password_valid:
        record_login_failure(body.username)
        raise HTTPException(status_code=401, detail="Invalid username or password")
    clear_login_failures(rate_limit_keys)
    purge_expired()
    settings = get_settings()
    raw_token, csrf_token, expires_at = new_session(user["id"], settings.session_ttl_seconds)
    response.set_cookie(
        COOKIE_NAME,
        raw_token,
        max_age=settings.session_ttl_seconds,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="strict",
        path="/",
    )
    log_event(user["id"], "login_succeeded")
    return {"user": {"id": user["id"], "username": user["username"], "role": user["role"]}, "csrf_token": csrf_token, "expires_at": expires_at}


_DUMMY_PASSWORD_HASH = hash_password("placeholder-password-used-only-for-timing")


@app.post("/api/auth/logout")
def logout(request: Request, response: Response, session: dict[str, Any] = Depends(require_csrf)):
    raw_token = request.cookies.get(COOKIE_NAME)
    if raw_token:
        revoke_session(raw_token)
    log_event(session["user_id"], "logout")
    response.delete_cookie(COOKIE_NAME, path="/", httponly=True, secure=get_settings().cookie_secure, samesite="strict")
    return {"ok": True}


@app.get("/api/auth/me")
def me(session: dict[str, Any] = Depends(current_session)):
    return {"user": _public_user(session), "csrf_token": session["csrf_token"], "expires_at": session["expires_at"]}


@app.get("/api/config")
def public_config(session: dict[str, Any] = Depends(current_session)):
    settings = get_settings()
    with connect() as db:
        values = {row["key"]: json.loads(row["value"]) for row in db.execute("SELECT key, value FROM app_config")}
    return {
        "title": values.get("title", "UAV Live Monitor"),
        "city": values.get("city", ""),
        "state": values.get("state", ""),
        "video_configured": bool(stream_monitor.whep_base_url(settings.video_whep_url)),
        "viewer_limit": VIEWER_LIMIT,
        "viewer_count": _active_viewer_count(),
    }


@app.get("/api/stream-status")
def stream_status(session: dict[str, Any] = Depends(current_session)):
    return stream_monitor.snapshot()


@app.get("/api/status")
def status(session: dict[str, Any] = Depends(current_session)):
    settings = get_settings()
    state = telemetry.snapshot()
    return {
        "backend": "ok",
        "video": "configured" if stream_monitor.whep_base_url(settings.video_whep_url) else "not_configured",
        "mediamtx": _mediamtx_health(settings),
        "systemd_services": _systemd_service_status(settings),
        "telemetry": state["connection"],
        "stream_status": stream_monitor.snapshot()["stream_status"],
        "active_viewers": _active_viewer_count(),
        "viewer_limit": VIEWER_LIMIT,
        "checked_at": int(time.time()),
    }


def _systemd_service_status(settings: Settings) -> dict[str, str]:
    states: dict[str, str] = {}
    for service in settings.monitored_systemd_services:
        try:
            result = subprocess.run(
                ["systemctl", "is-active", "--", service],
                capture_output=True,
                text=True,
                timeout=1.5,
                check=False,
            )
        except FileNotFoundError:
            states[service] = "unknown"
            continue
        except subprocess.TimeoutExpired:
            states[service] = "timeout"
            continue
        reported_state = result.stdout.strip()
        states[service] = reported_state if reported_state else "unknown"
    return states


def _mediamtx_health(settings: Settings) -> str:
    if not settings.mediamtx_health_url:
        return "not_configured"
    request = UrlRequest(settings.mediamtx_health_url, method="GET")
    if settings.mediamtx_health_username or settings.mediamtx_health_password:
        import base64

        credentials = base64.b64encode(
            f"{settings.mediamtx_health_username}:{settings.mediamtx_health_password}".encode("utf-8")
        ).decode("ascii")
        request.add_header("Authorization", f"Basic {credentials}")
    try:
        with urlopen(request, timeout=1.5) as response:
            return "connected" if 200 <= response.status < 300 else "unhealthy"
    except HTTPError:
        return "unhealthy"
    except (OSError, URLError, TimeoutError):
        return "unreachable"


def _active_viewer_count() -> int:
    now = int(time.time())
    with connect() as db:
        db.execute("DELETE FROM viewers WHERE expires_at <= ?", (now,))
        return int(db.execute("SELECT COUNT(*) FROM viewers WHERE expires_at > ?", (now,)).fetchone()[0])


def _get_viewer(viewer_id: str, session: dict[str, Any]) -> Any:
    now = int(time.time())
    with connect() as db:
        viewer = db.execute(
            "SELECT * FROM viewers WHERE id = ? AND user_id = ? AND session_hash = ? AND expires_at > ?",
            (viewer_id, session["user_id"], session["token_hash"], now),
        ).fetchone()
    if viewer is None:
        raise HTTPException(status_code=404, detail="Viewer lease not found or expired")
    return viewer


def _issue_playback_token(viewer_id: str) -> str:
    now = int(time.time())
    raw_token = secrets.token_urlsafe(32)
    with connect() as db:
        db.execute("DELETE FROM playback_tokens WHERE viewer_id = ?", (viewer_id,))
        db.execute(
            "INSERT INTO playback_tokens (token_hash, viewer_id, expires_at) VALUES (?, ?, ?)",
            (token_hash(raw_token), viewer_id, now + PLAYBACK_TOKEN_SECONDS),
        )
    return raw_token


def _viewer_response(viewer_id: str, playback_token: str) -> dict[str, Any]:
    settings = get_settings()
    return {
        "viewer_id": viewer_id,
        "playback_token": playback_token,
        "token_expires_in": PLAYBACK_TOKEN_SECONDS,
        "whep_url": stream_monitor.whep_base_url(settings.video_whep_url),
        "video_path": settings.video_path,
        "lease_seconds": VIEWER_LEASE_SECONDS,
    }


@app.post("/api/viewers")
def create_viewer(session: dict[str, Any] = Depends(require_csrf)):
    settings = get_settings()
    if not stream_monitor.whep_base_url(settings.video_whep_url):
        raise HTTPException(status_code=503, detail="Video source is not configured")
    purge_expired()
    now = int(time.time())
    viewer_id = str(uuid.uuid4())
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        count = db.execute("SELECT COUNT(*) FROM viewers WHERE expires_at > ?", (now,)).fetchone()[0]
        if count >= VIEWER_LIMIT:
            raise HTTPException(status_code=429, detail="All five video viewer slots are in use")
        db.execute(
            "INSERT INTO viewers (id, user_id, session_hash, created_at, expires_at) VALUES (?, ?, ?, ?, ?)",
            (viewer_id, session["user_id"], session["token_hash"], now, now + VIEWER_LEASE_SECONDS),
        )
    playback_token = _issue_playback_token(viewer_id)
    return _viewer_response(viewer_id, playback_token)


@app.post("/api/viewers/{viewer_id}/heartbeat")
def heartbeat(viewer_id: str, session: dict[str, Any] = Depends(require_csrf)):
    _get_viewer(viewer_id, session)
    now = int(time.time())
    with connect() as db:
        db.execute("UPDATE viewers SET expires_at = ? WHERE id = ?", (now + VIEWER_LEASE_SECONDS, viewer_id))
    playback_token = _issue_playback_token(viewer_id)
    return _viewer_response(viewer_id, playback_token)


@app.delete("/api/viewers/{viewer_id}")
def delete_viewer(viewer_id: str, session: dict[str, Any] = Depends(require_csrf)):
    with connect() as db:
        db.execute(
            "DELETE FROM viewers WHERE id = ? AND user_id = ? AND session_hash = ?",
            (viewer_id, session["user_id"], session["token_hash"]),
        )
    return {"ok": True}


@app.post("/api/mediamtx/auth")
async def mediamtx_auth(request: Request):
    try:
        payload = await request.json()
    except json.JSONDecodeError:
        raise HTTPException(status_code=400, detail="Invalid MediaMTX auth payload")
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="MediaMTX auth payload must be an object")
    settings = get_settings()
    if (
        payload.get("action") != "read"
        or payload.get("path") != settings.video_path
        or payload.get("user") != "uav_dashboard"
        or not isinstance(payload.get("password"), str)
    ):
        raise HTTPException(status_code=403, detail="Media read is not authorized")
    now = int(time.time())
    with connect() as db:
        valid = db.execute(
            """
            SELECT 1 FROM playback_tokens t
            JOIN viewers v ON v.id = t.viewer_id
            JOIN sessions s ON s.token_hash = v.session_hash
            JOIN users u ON u.id = v.user_id
            WHERE t.token_hash = ? AND t.expires_at > ? AND v.expires_at > ?
              AND s.expires_at > ? AND u.disabled = 0
            """,
            (token_hash(payload["password"]), now, now, now),
        ).fetchone()
    if valid is None:
        raise HTTPException(status_code=403, detail="Playback credential is invalid or expired")
    return Response(status_code=200)


@app.websocket("/ws/telemetry")
async def telemetry_websocket(websocket: WebSocket):
    origin = websocket.headers.get("origin")
    settings = get_settings()
    allowed_origins = set(settings.app_origins)
    public_dashboard_url = stream_monitor.snapshot()["public_dashboard_url"]
    if public_dashboard_url:
        allowed_origins.add(public_dashboard_url.rstrip("/"))
    if origin and allowed_origins and origin.rstrip("/") not in allowed_origins:
        await websocket.close(code=1008)
        return
    raw_token = websocket.cookies.get(COOKIE_NAME)
    session = get_session(raw_token) if raw_token else None
    if session is None or session["role"] not in {"admin", "operator", "viewer"}:
        await websocket.close(code=1008)
        return
    await websocket.accept()
    try:
        while True:
            await websocket.send_json(telemetry.snapshot())
            await asyncio.sleep(1)
    except (WebSocketDisconnect, asyncio.CancelledError):
        return


@app.get("/api/admin/users")
def list_users(session: dict[str, Any] = Depends(require_roles("admin"))):
    with connect() as db:
        rows = db.execute(
            "SELECT id, username, role, disabled, created_at FROM users ORDER BY username COLLATE NOCASE"
        ).fetchall()
    return {"users": [dict(row) for row in rows]}


@app.post("/api/admin/users", status_code=201)
def add_user(body: UserCreateRequest, session: dict[str, Any] = Depends(require_csrf)):
    if session["role"] != "admin":
        raise HTTPException(status_code=403, detail="Administrator role required")
    try:
        user_id = _create_admin_user(body.username, body.password, body.role)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    except Exception as exc:
        if "UNIQUE constraint failed" in str(exc):
            raise HTTPException(status_code=409, detail="Username already exists")
        raise
    log_event(session["user_id"], "user_created", f"username={body.username};role={body.role}")
    return {"id": user_id, "username": body.username, "role": body.role, "disabled": False}


def _create_admin_user(username: str, password: str, role: str) -> str:
    import time

    user_id = str(uuid.uuid4())
    with connect() as db:
        db.execute(
            "INSERT INTO users (id, username, password_hash, role, created_at) VALUES (?, ?, ?, ?, ?)",
            (user_id, username, hash_password(password), role, int(time.time())),
        )
    return user_id


@app.patch("/api/admin/users/{user_id}")
def update_user(user_id: str, body: UserUpdateRequest, session: dict[str, Any] = Depends(require_csrf)):
    if session["role"] != "admin":
        raise HTTPException(status_code=403, detail="Administrator role required")
    if body.role is None and body.disabled is None:
        raise HTTPException(status_code=422, detail="Provide role or disabled")
    with connect() as db:
        user = db.execute("SELECT id, username, role, disabled FROM users WHERE id = ?", (user_id,)).fetchone()
        if user is None:
            raise HTTPException(status_code=404, detail="User not found")
        if user_id == session["user_id"] and body.disabled:
            raise HTTPException(status_code=409, detail="You cannot disable your own account")
        if user["role"] == "admin" and not user["disabled"]:
            active_admins = db.execute(
                "SELECT COUNT(*) FROM users WHERE role = 'admin' AND disabled = 0"
            ).fetchone()[0]
            would_remove_admin = body.disabled is True or (body.role is not None and body.role != "admin")
            if active_admins <= 1 and would_remove_admin:
                raise HTTPException(status_code=409, detail="Cannot demote the last active administrator")
        if body.role is not None:
            db.execute("UPDATE users SET role = ? WHERE id = ?", (body.role, user_id))
        if body.disabled is not None:
            db.execute("UPDATE users SET disabled = ? WHERE id = ?", (int(body.disabled), user_id))
            if body.disabled:
                db.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
    log_event(session["user_id"], "user_updated", f"user_id={user_id}")
    return {"ok": True}


@app.put("/api/admin/users/{user_id}/password")
def reset_user_password(
    user_id: str,
    body: PasswordResetRequest,
    session: dict[str, Any] = Depends(require_csrf),
):
    if session["role"] != "admin":
        raise HTTPException(status_code=403, detail="Administrator role required")
    with connect() as db:
        user = db.execute("SELECT id FROM users WHERE id = ?", (user_id,)).fetchone()
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")
    if user_id == session["user_id"]:
        raise HTTPException(status_code=409, detail="Use another administrator to reset your own password")
    password_hash = hash_password(body.password)
    with connect() as db:
        db.execute("UPDATE users SET password_hash = ? WHERE id = ?", (password_hash, user_id))
        db.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
    log_event(session["user_id"], "user_password_reset", f"user_id={user_id}")
    return {"ok": True}


@app.get("/api/admin/history")
def history(session: dict[str, Any] = Depends(require_roles("admin"))):
    with connect() as db:
        rows = db.execute(
            """
            SELECT e.id, e.event, e.detail, e.created_at, u.username
            FROM audit_events e LEFT JOIN users u ON u.id = e.user_id
            ORDER BY e.created_at DESC LIMIT 200
            """
        ).fetchall()
    return {"events": [dict(row) for row in rows]}


@app.get("/api/admin/sessions")
def list_sessions(session: dict[str, Any] = Depends(require_roles("admin"))):
    now = int(time.time())
    with connect() as db:
        rows = db.execute(
            """
            SELECT s.id, s.user_id, u.username, u.role, s.created_at, s.expires_at,
                   COUNT(v.id) AS active_viewers
            FROM sessions s
            JOIN users u ON u.id = s.user_id
            LEFT JOIN viewers v ON v.session_hash = s.token_hash AND v.expires_at > ?
            WHERE s.expires_at > ? AND u.disabled = 0
            GROUP BY s.token_hash
            ORDER BY s.created_at DESC LIMIT 200
            """,
            (now, now),
        ).fetchall()
    return {"sessions": [dict(row) for row in rows]}


@app.delete("/api/admin/sessions/{session_id}")
def revoke_admin_session(session_id: str, session: dict[str, Any] = Depends(require_csrf)):
    if session["role"] != "admin":
        raise HTTPException(status_code=403, detail="Administrator role required")
    with connect() as db:
        target = db.execute("SELECT token_hash, user_id FROM sessions WHERE id = ?", (session_id,)).fetchone()
        if target is None:
            raise HTTPException(status_code=404, detail="Session not found")
        if target["token_hash"] == session["token_hash"]:
            raise HTTPException(status_code=409, detail="Use sign out to end your current session")
        db.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
    log_event(session["user_id"], "session_revoked", f"user_id={target['user_id']}")
    return {"ok": True}


@app.get("/api/admin/config")
def admin_config(session: dict[str, Any] = Depends(require_roles("admin"))):
    settings = get_settings()
    with connect() as db:
        values = {row["key"]: json.loads(row["value"]) for row in db.execute("SELECT key, value FROM app_config")}
    return {
        "title": values.get("title", "UAV Live Monitor"),
        "city": values.get("city", ""),
        "state": values.get("state", ""),
        "video_path": settings.video_path,
        "video_configured": bool(stream_monitor.whep_base_url(settings.video_whep_url)),
        "mediamtx_health_configured": bool(settings.mediamtx_health_url),
        "mavlink_configured": bool(settings.mavlink_connection_uri),
        "notifications_configured": bool(settings.gmail_sender),
        "viewer_limit": VIEWER_LIMIT,
    }


@app.put("/api/admin/config")
def update_admin_config(body: DashboardConfigRequest, session: dict[str, Any] = Depends(require_csrf)):
    if session["role"] != "admin":
        raise HTTPException(status_code=403, detail="Administrator role required")
    values = {
        "title": body.title,
        "city": body.city.strip(),
        "state": body.state.strip(),
    }
    with connect() as db:
        for key, value in values.items():
            db.execute(
                "INSERT INTO app_config (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, json.dumps(value)),
            )
    log_event(session["user_id"], "dashboard_config_updated")
    return values
