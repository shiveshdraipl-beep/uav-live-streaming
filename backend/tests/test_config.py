import pytest

from app.config import get_settings
from app.security import hash_password


@pytest.mark.parametrize(
    "url",
    [
        "http://198.51.100.20:8889",
        "https://user:password@stream.example.com",
        "https://stream.example.com?token=secret",
    ],
)
def test_video_endpoint_rejects_private_addresses_and_embedded_secrets(monkeypatch, url):
    monkeypatch.setenv("APP_SECRET", "test-only-secret-that-is-more-than-32-characters")
    monkeypatch.setenv("VIDEO_WHEP_URL", url)
    with pytest.raises(RuntimeError):
        get_settings()


def test_mediamtx_health_endpoint_is_loopback_only(monkeypatch):
    monkeypatch.setenv("APP_SECRET", "test-only-secret-that-is-more-than-32-characters")
    monkeypatch.setenv("VIDEO_WHEP_URL", "")
    monkeypatch.setenv("MEDIAMTX_HEALTH_URL", "http://health.example.com:9997/v3/paths/list")
    with pytest.raises(RuntimeError):
        get_settings()


def test_systemd_service_names_cannot_contain_shell_arguments(monkeypatch):
    monkeypatch.setenv("APP_SECRET", "test-only-secret-that-is-more-than-32-characters")
    monkeypatch.setenv("MONITORED_SYSTEMD_SERVICES", "mediamtx.service;whoami")
    with pytest.raises(RuntimeError):
        get_settings()


def test_short_password_opt_in_is_limited_to_local_development(monkeypatch):
    monkeypatch.setenv("APP_SECRET", "test-only-secret-that-is-more-than-32-characters")
    monkeypatch.setenv("COOKIE_SECURE", "false")
    monkeypatch.setenv("APP_ORIGINS", "http://localhost:5173")
    monkeypatch.setenv("VIDEO_WHEP_URL", "")
    monkeypatch.setenv("MAVLINK_CONNECTION_URI", "")
    monkeypatch.setenv("MEDIAMTX_HEALTH_URL", "")
    monkeypatch.setenv("MONITORED_SYSTEMD_SERVICES", "")
    hashed = hash_password("tiny-pass", allow_local_short=True)
    assert hashed
    with pytest.raises(ValueError, match="12 characters"):
        hash_password("tiny-pass")


def test_short_password_opt_in_refuses_production_origins(monkeypatch):
    monkeypatch.setenv("APP_SECRET", "test-only-secret-that-is-more-than-32-characters")
    monkeypatch.setenv("COOKIE_SECURE", "true")
    monkeypatch.setenv("APP_ORIGINS", "https://dashboard.example.com")
    with pytest.raises(ValueError, match="local development"):
        hash_password("tiny-pass", allow_local_short=True)
