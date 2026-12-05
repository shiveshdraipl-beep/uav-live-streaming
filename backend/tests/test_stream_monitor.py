from types import SimpleNamespace

import app.stream_monitor as monitor_module
from app.config import get_settings
from app.stream_monitor import StreamMonitor, extract_quick_tunnel_url, media_path_ready


def _settings(monkeypatch, tmp_path, **values):
    defaults = {
        "APP_SECRET": "test-only-secret-that-is-more-than-32-characters",
        "VIDEO_WHEP_URL": "",
        "MEDIAMTX_HEALTH_URL": "http://127.0.0.1:9997/v3/paths/list",
        "CLOUDFLARED_LOG_FILE": str(tmp_path / "cloudflared.log"),
        "PUBLIC_URL_FILE": str(tmp_path / "run" / "public-url.txt"),
        "NOTIFICATION_STATE_FILE": str(tmp_path / "state" / "notifications.json"),
    }
    for key, value in {**defaults, **values}.items():
        monkeypatch.setenv(key, value)
    return get_settings()


def test_extract_quick_tunnel_url_uses_latest_valid_url():
    logs = (
        "https://first.trycloudflare.com\n"
        "https://attacker.trycloudflare.com.example.org\n"
        "https://latest-1.trycloudflare.com\n"
    )
    assert extract_quick_tunnel_url(logs) == "https://latest-1.trycloudflare.com"
    assert extract_quick_tunnel_url("cloudflared has not printed a URL yet") is None


def test_media_path_must_be_ready_and_publish_h264():
    payload = {
        "items": [
            {"name": "other", "ready": True, "tracks": ["H264"]},
            {"name": "siyi_h264", "ready": True, "tracks": ["H264/90000"], "source": {"id": "source-1"}},
        ]
    }
    assert media_path_ready(payload, "siyi_h264") == (True, "source-1")
    payload["items"][1]["tracks"] = ["H265/90000"]
    assert media_path_ready(payload, "siyi_h264") == (False, "source-1")


def test_monitor_marks_confirmed_outage_offline_after_connecting(monkeypatch, tmp_path):
    settings = _settings(monkeypatch, tmp_path)
    monitor = StreamMonitor()
    monitor._state["stream_status"] = "connecting"
    monitor._persistent.update(
        was_online=True,
        last_notified_url="https://uav.trycloudflare.com",
        unhealthy_since=100,
    )
    monkeypatch.setattr(monitor_module, "time", SimpleNamespace(time=lambda: 140))
    monkeypatch.setattr(monitor, "_read_public_url", lambda _path: "https://uav.trycloudflare.com")
    monkeypatch.setattr(monitor, "_update_public_url_file", lambda _path, _url: None)
    monkeypatch.setattr(monitor, "_http_ok", lambda _url: False)
    monkeypatch.setattr(monitor, "_media_ready", lambda _settings: (False, None))
    monkeypatch.setattr(monitor, "_dashboard_page_ready", lambda _url: False)
    monkeypatch.setattr(monitor, "_video_page_ready", lambda _url, _path: False)
    monkeypatch.setattr(monitor, "_save_state", lambda _path: None)

    monitor._poll(settings)

    assert monitor.snapshot()["stream_status"] == "offline"


def test_online_health_polls_only_persist_state_changes(monkeypatch, tmp_path):
    settings = _settings(monkeypatch, tmp_path)
    monitor = StreamMonitor()
    saved = []
    monkeypatch.setattr(monitor_module, "time", SimpleNamespace(time=lambda: 100))
    monkeypatch.setattr(monitor, "_read_public_url", lambda _path: "https://uav.trycloudflare.com")
    monkeypatch.setattr(monitor, "_update_public_url_file", lambda _path, _url: None)
    monkeypatch.setattr(monitor, "_http_ok", lambda _url: True)
    monkeypatch.setattr(monitor, "_media_ready", lambda _settings: (True, "source-1"))
    monkeypatch.setattr(monitor, "_dashboard_page_ready", lambda _url: True)
    monkeypatch.setattr(monitor, "_video_page_ready", lambda _url, _path: True)
    monkeypatch.setattr(monitor, "_save_state", lambda _path: saved.append(True))

    monitor._poll(settings)
    assert monitor.snapshot()["stream_status"] == "online"
    assert len(saved) == 1

    saved.clear()
    monitor._poll(settings)
    assert saved == []


def test_normal_online_polls_do_not_resend_gmail_notification(monkeypatch, tmp_path):
    settings = _settings(
        monkeypatch,
        tmp_path,
        GMAIL_SENDER="sender@gmail.com",
        GMAIL_RECIPIENTS="one@example.com",
        GMAIL_APP_PASSWORD="smtp-secret",
    )
    sent = []

    class FakeSMTP:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def login(self, _sender, _password):
            return None

        def send_message(self, message, **_kwargs):
            sent.append(message)

    monitor = StreamMonitor()
    monkeypatch.setattr(monitor_module, "time", SimpleNamespace(time=lambda: 100))
    monkeypatch.setattr(monitor_module.smtplib, "SMTP_SSL", lambda *_args, **_kwargs: FakeSMTP())
    monkeypatch.setattr(monitor, "_read_public_url", lambda _path: "https://uav.trycloudflare.com")
    monkeypatch.setattr(monitor, "_update_public_url_file", lambda _path, _url: None)
    monkeypatch.setattr(monitor, "_http_ok", lambda _url: True)
    monkeypatch.setattr(monitor, "_media_ready", lambda _settings: (True, "source-1"))
    monkeypatch.setattr(monitor, "_dashboard_page_ready", lambda _url: True)
    monkeypatch.setattr(monitor, "_video_page_ready", lambda _url, _path: True)

    monitor._poll(settings)
    monitor._poll(settings)

    assert len(sent) == 1


def test_email_contains_public_links_without_smtp_secret(monkeypatch, tmp_path):
    settings = _settings(
        monkeypatch,
        tmp_path,
        GMAIL_SENDER="sender@gmail.com",
        GMAIL_RECIPIENTS="one@example.com,two@example.com",
        GMAIL_APP_PASSWORD="never-include-this-secret",
        UAV_NAME="Aircraft 7",
    )

    message = StreamMonitor._build_email(
        settings,
        "https://current.trycloudflare.com",
        "siyi_h264",
        1_700_000_000,
        "The public dashboard address is current.",
    )
    body = message.get_content()

    assert "https://current.trycloudflare.com/" in body
    assert "https://current.trycloudflare.com/siyi_h264/" in body
    assert "Aircraft 7" in body
    assert settings.gmail_app_password not in body
    assert "one@example.com, two@example.com" in message["Bcc"]


def test_new_stream_session_sends_one_email_even_when_url_is_unchanged(monkeypatch, tmp_path):
    settings = _settings(
        monkeypatch,
        tmp_path,
        GMAIL_SENDER="sender@gmail.com",
        GMAIL_RECIPIENTS="one@example.com",
        GMAIL_APP_PASSWORD="smtp-secret",
    )
    sent = []

    class FakeSMTP:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def login(self, _sender, _password):
            return None

        def send_message(self, message, **_kwargs):
            sent.append(message)

    monkeypatch.setattr(monitor_module.smtplib, "SMTP_SSL", lambda *_args, **_kwargs: FakeSMTP())
    monitor = StreamMonitor()
    monitor._persistent.update(
        last_notified_url="https://uav.trycloudflare.com",
        last_stream_started_at=1_700_000_000,
        last_stream_identity="old-source",
        was_online=True,
    )

    monitor._notify_if_needed(
        settings,
        "https://uav.trycloudflare.com",
        "new-source",
        1_700_000_100,
        is_recovery=False,
        is_new_session=True,
    )

    assert len(sent) == 1
    assert "A new UAV streaming session has started." in sent[0].get_content()
    assert monitor._persistent["last_notification_at"] == 1_700_000_100
