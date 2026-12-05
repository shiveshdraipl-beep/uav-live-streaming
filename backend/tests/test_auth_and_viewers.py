import time
from types import SimpleNamespace

from app.database import connect
import app.main as main
from app.main import _create_admin_user
from app.security import IP_LOGIN_MAX_ATTEMPTS, login_rate_limit_keys, new_session, reserve_login_attempt
from conftest import create_account


def test_login_requires_authentication_and_csrf_for_mutations(client):
    assert client.get("/api/status").status_code == 401
    create_account(client)
    assert client.post("/api/viewers").status_code == 403


def test_mutations_reject_untrusted_origins(admin_client):
    response = admin_client.post(
        "/api/viewers",
        headers={"Origin": "https://attacker.example"},
    )
    assert response.status_code == 403


def test_login_accepts_the_current_detected_quick_tunnel_origin(client, monkeypatch):
    _create_admin_user("admin", "correct-horse-battery-staple", "admin")
    monkeypatch.setattr(
        main.stream_monitor,
        "snapshot",
        lambda: {"public_dashboard_url": "https://current.trycloudflare.com/"},
    )
    response = client.post(
        "/api/auth/login",
        headers={"Origin": "https://current.trycloudflare.com"},
        json={"username": "admin", "password": "correct-horse-battery-staple"},
    )
    assert response.status_code == 200


def test_login_throttles_repeated_invalid_passwords(client):
    login = create_account(client)
    set_cookie = login.headers["set-cookie"].lower()
    assert "httponly" in set_cookie
    assert "samesite=strict" in set_cookie
    for _ in range(5):
        response = client.post("/api/auth/login", json={"username": "admin", "password": "wrong-password"})
        assert response.status_code == 401
    response = client.post("/api/auth/login", json={"username": "admin", "password": "wrong-password"})
    assert response.status_code == 429


def test_login_rate_limit_also_caps_username_rotation(client):
    ip = "203.0.113.17"
    for index in range(IP_LOGIN_MAX_ATTEMPTS):
        assert reserve_login_attempt(login_rate_limit_keys(ip, f"guest-{index}"))
    assert not reserve_login_attempt(login_rate_limit_keys(ip, "new-username"))


def test_global_viewer_cap_and_playback_authorization(admin_client):
    leases = []
    for _ in range(5):
        response = admin_client.post("/api/viewers")
        assert response.status_code == 200
        assert response.json()["video_path"] == "siyi_h264"
        leases.append(response.json())
    assert admin_client.post("/api/viewers").status_code == 429
    valid = admin_client.post(
        "/api/mediamtx/auth",
        json={
            "action": "read",
            "path": "siyi_h264",
            "user": "uav_dashboard",
            "password": leases[0]["playback_token"],
        },
    )
    assert valid.status_code == 200


def test_viewer_whep_url_uses_the_detected_quick_tunnel_origin(admin_client, monkeypatch):
    monkeypatch.setitem(
        main.stream_monitor._state,
        "public_dashboard_url",
        "https://current.trycloudflare.com/",
    )

    response = admin_client.post("/api/viewers")

    assert response.status_code == 200
    assert response.json()["whep_url"] == "https://current.trycloudflare.com"


def test_video_viewer_lease_is_unavailable_without_a_configured_source(admin_client, monkeypatch):
    monkeypatch.setenv("VIDEO_WHEP_URL", "")
    response = admin_client.post("/api/viewers")
    assert response.status_code == 503


def test_media_auth_rejects_expired_or_invalid_playback_token(admin_client):
    response = admin_client.post(
        "/api/mediamtx/auth",
        json={"action": "read", "path": "siyi_h264", "user": "uav_dashboard", "password": "not-a-token"},
    )
    assert response.status_code == 403


def test_media_auth_rejects_token_after_viewer_lease_expires(admin_client):
    lease = admin_client.post("/api/viewers").json()
    with connect() as db:
        db.execute("UPDATE viewers SET expires_at = ? WHERE id = ?", (int(time.time()) - 1, lease["viewer_id"]))
    response = admin_client.post(
        "/api/mediamtx/auth",
        json={"action": "read", "path": "siyi_h264", "user": "uav_dashboard", "password": lease["playback_token"]},
    )
    assert response.status_code == 403


def test_admin_session_view_never_exposes_session_credentials(admin_client):
    response = admin_client.get("/api/admin/sessions")
    assert response.status_code == 200
    session = response.json()["sessions"][0]
    assert session["username"] == "admin"
    assert session["id"]
    assert "token_hash" not in session
    assert "csrf_token" not in session


def test_admin_can_configure_city_and_state_for_dashboard(admin_client):
    response = admin_client.put(
        "/api/admin/config",
        json={
            "title": "UAV Live Monitor",
            "city": "  Mysuru  ",
            "state": "  Karnataka  ",
        },
    )
    assert response.status_code == 200
    assert response.json()["city"] == "Mysuru"
    assert response.json()["state"] == "Karnataka"

    dashboard = admin_client.get("/api/config")
    assert dashboard.status_code == 200
    assert dashboard.json()["city"] == "Mysuru"
    assert dashboard.json()["state"] == "Karnataka"


def test_systemd_health_uses_only_configured_service_names(admin_client, monkeypatch):
    monkeypatch.setenv("MONITORED_SYSTEMD_SERVICES", "uav-dashboard.service")
    monkeypatch.setattr(
        main.subprocess,
        "run",
        lambda *args, **kwargs: SimpleNamespace(stdout="active\n"),
    )
    response = admin_client.get("/api/status")
    assert response.status_code == 200
    assert response.json()["systemd_services"] == {"uav-dashboard.service": "active"}


def test_authenticated_telemetry_websocket_receives_live_state(client):
    create_account(client)
    with client.websocket_connect("/ws/telemetry") as socket:
        assert socket.receive_json()["connection"] == "not_configured"


def test_non_admin_cannot_read_user_admin_api(client):
    login = create_account(client, username="viewer", role="viewer")
    client.headers.update({"X-CSRF-Token": login.json()["csrf_token"]})
    assert client.get("/api/admin/users").status_code == 403


def test_last_admin_cannot_be_disabled_or_demoted(admin_client):
    users = admin_client.get("/api/admin/users").json()["users"]
    admin_id = users[0]["id"]
    assert admin_client.patch(f"/api/admin/users/{admin_id}", json={"disabled": True}).status_code == 409
    assert admin_client.patch(f"/api/admin/users/{admin_id}", json={"role": "operator"}).status_code == 409


def test_admin_can_revoke_another_session_but_not_current_session(admin_client):
    user_id = _create_admin_user("another", "correct-horse-battery-staple", "viewer")
    new_session(user_id, 3600)
    sessions = admin_client.get("/api/admin/sessions").json()["sessions"]
    own_session = next(item for item in sessions if item["username"] == "admin")
    other_session = next(item for item in sessions if item["username"] == "another")
    assert admin_client.delete(f"/api/admin/sessions/{own_session['id']}").status_code == 409
    assert admin_client.delete(f"/api/admin/sessions/{other_session['id']}").status_code == 200
    sessions_after_revoke = admin_client.get("/api/admin/sessions").json()["sessions"]
    assert all(item["username"] != "another" for item in sessions_after_revoke)


def test_admin_password_reset_revokes_existing_sessions(admin_client):
    user_id = _create_admin_user("reset-target", "correct-horse-battery-staple", "viewer")
    new_session(user_id, 3600)
    response = admin_client.put(
        f"/api/admin/users/{user_id}/password",
        json={"password": "new-correct-horse-battery"},
    )
    assert response.status_code == 200
    sessions = admin_client.get("/api/admin/sessions").json()["sessions"]
    assert all(item["username"] != "reset-target" for item in sessions)
    login = admin_client.post(
        "/api/auth/login",
        json={"username": "reset-target", "password": "new-correct-horse-battery"},
    )
    assert login.status_code == 200
