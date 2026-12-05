import ipaddress
import os
import re
from dataclasses import dataclass
from email.utils import parseaddr
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[1] / ".env")


@dataclass(frozen=True)
class Settings:
    app_secret: str
    database_path: Path
    session_ttl_seconds: int
    cookie_secure: bool
    app_origins: tuple[str, ...]
    video_whep_url: str
    video_path: str
    mavlink_connection_uri: str
    mediamtx_health_url: str
    mediamtx_health_username: str
    mediamtx_health_password: str
    dashboard_health_url: str
    monitored_systemd_services: tuple[str, ...]
    cloudflared_log_file: Path | None
    public_url_file: Path
    notification_state_file: Path
    stream_monitor_interval_seconds: int
    uav_name: str
    gmail_sender: str
    gmail_recipients: tuple[str, ...]
    gmail_app_password: str
    notify_on_recovery: bool


def get_settings() -> Settings:
    app_secret = os.getenv("APP_SECRET", "")
    if len(app_secret) < 32:
        raise RuntimeError("APP_SECRET must contain at least 32 characters")

    session_ttl_seconds = int(os.getenv("SESSION_TTL_SECONDS", "43200"))
    if session_ttl_seconds < 300:
        raise RuntimeError("SESSION_TTL_SECONDS must be at least 300")

    video_path = os.getenv("VIDEO_PATH", "siyi_h264").strip("/")
    if re.fullmatch(r"[A-Za-z0-9_-]{1,128}", video_path) is None:
        raise RuntimeError("VIDEO_PATH must be a valid MediaMTX path")

    video_whep_url = os.getenv("VIDEO_WHEP_URL", "").rstrip("/")
    if video_whep_url:
        parsed_video_url = urlsplit(video_whep_url)
        if (
            parsed_video_url.username is not None
            or parsed_video_url.password is not None
            or parsed_video_url.query
            or parsed_video_url.fragment
            or not parsed_video_url.hostname
        ):
            raise RuntimeError("VIDEO_WHEP_URL must not contain credentials, query parameters, or a fragment")
        local_http = parsed_video_url.scheme == "http" and parsed_video_url.hostname in {"localhost", "127.0.0.1", "::1"}
        if parsed_video_url.scheme != "https" and not local_http:
            raise RuntimeError("VIDEO_WHEP_URL must use HTTPS, except for localhost development")
        try:
            address = ipaddress.ip_address(parsed_video_url.hostname)
        except ValueError:
            address = None
        if address is not None and not address.is_global and not local_http:
            raise RuntimeError("VIDEO_WHEP_URL must not expose a private or non-public IP address")

    mediamtx_health_url = os.getenv("MEDIAMTX_HEALTH_URL", "").strip()
    if mediamtx_health_url:
        parsed_health_url = urlsplit(mediamtx_health_url)
        if (
            parsed_health_url.scheme != "http"
            or parsed_health_url.hostname not in {"localhost", "127.0.0.1", "::1"}
            or parsed_health_url.username is not None
            or parsed_health_url.password is not None
        ):
            raise RuntimeError("MEDIAMTX_HEALTH_URL must use HTTP on loopback only")
    health_username = os.getenv("MEDIAMTX_HEALTH_USERNAME", "")
    health_password = os.getenv("MEDIAMTX_HEALTH_PASSWORD", "")
    if bool(health_username) != bool(health_password):
        raise RuntimeError("Set both MediaMTX health credentials or neither")

    dashboard_health_url = os.getenv("DASHBOARD_HEALTH_URL", "http://127.0.0.1:8000/api/healthz").strip()
    parsed_dashboard_health_url = urlsplit(dashboard_health_url)
    if (
        parsed_dashboard_health_url.scheme != "http"
        or parsed_dashboard_health_url.hostname not in {"localhost", "127.0.0.1", "::1"}
        or parsed_dashboard_health_url.username is not None
        or parsed_dashboard_health_url.password is not None
    ):
        raise RuntimeError("DASHBOARD_HEALTH_URL must use HTTP on loopback only")

    monitored_systemd_services = tuple(
        service.strip()
        for service in os.getenv("MONITORED_SYSTEMD_SERVICES", "").split(",")
        if service.strip()
    )
    if len(monitored_systemd_services) > 10 or any(
        re.fullmatch(r"[A-Za-z0-9_.@-]{1,128}\.service", service) is None
        for service in monitored_systemd_services
    ):
        raise RuntimeError("MONITORED_SYSTEMD_SERVICES must contain up to 10 systemd service names")

    gmail_sender = os.getenv("GMAIL_SENDER", "").strip()
    gmail_recipients = tuple(
        recipient.strip()
        for recipient in os.getenv("GMAIL_RECIPIENTS", "").split(",")
        if recipient.strip()
    )
    gmail_app_password = "".join(os.getenv("GMAIL_APP_PASSWORD", "").split())
    email_settings = (gmail_sender, gmail_recipients, gmail_app_password)
    if any(email_settings) and not all(email_settings):
        raise RuntimeError("Set GMAIL_SENDER, GMAIL_RECIPIENTS, and GMAIL_APP_PASSWORD together")
    email_addresses = (gmail_sender, *gmail_recipients) if gmail_sender else ()
    for address in email_addresses:
        if parseaddr(address)[1] != address or re.fullmatch(r"[^@\s,]+@[^@\s,]+\.[^@\s,]+", address) is None:
            raise RuntimeError("GMAIL_SENDER and GMAIL_RECIPIENTS must contain valid email addresses")
    stream_monitor_interval_seconds = int(os.getenv("STREAM_MONITOR_INTERVAL_SECONDS", "10"))
    if not 5 <= stream_monitor_interval_seconds <= 300:
        raise RuntimeError("STREAM_MONITOR_INTERVAL_SECONDS must be between 5 and 300")
    cloudflared_log_value = os.getenv("CLOUDFLARED_LOG_FILE", "").strip()

    return Settings(
        app_secret=app_secret,
        database_path=Path(os.getenv("DATABASE_PATH", "./data/uav-dashboard.sqlite3")).expanduser(),
        session_ttl_seconds=session_ttl_seconds,
        cookie_secure=os.getenv("COOKIE_SECURE", "true").lower() in {"1", "true", "yes"},
        app_origins=tuple(
            origin.strip().rstrip("/")
            for origin in os.getenv("APP_ORIGINS", "").split(",")
            if origin.strip()
        ),
        video_whep_url=video_whep_url,
        video_path=video_path,
        mavlink_connection_uri=os.getenv("MAVLINK_CONNECTION_URI", "").strip(),
        mediamtx_health_url=mediamtx_health_url,
        mediamtx_health_username=health_username,
        mediamtx_health_password=health_password,
        dashboard_health_url=dashboard_health_url,
        monitored_systemd_services=monitored_systemd_services,
        cloudflared_log_file=Path(cloudflared_log_value).expanduser() if cloudflared_log_value else None,
        public_url_file=Path(os.getenv("PUBLIC_URL_FILE", "/run/uav-dashboard/public-url.txt")).expanduser(),
        notification_state_file=Path(
            os.getenv("NOTIFICATION_STATE_FILE", "/var/lib/uav-dashboard/notification-state.json")
        ).expanduser(),
        stream_monitor_interval_seconds=stream_monitor_interval_seconds,
        uav_name=os.getenv("UAV_NAME", "UAV").strip() or "UAV",
        gmail_sender=gmail_sender,
        gmail_recipients=gmail_recipients,
        gmail_app_password=gmail_app_password,
        notify_on_recovery=os.getenv("NOTIFY_ON_RECOVERY", "false").lower() in {"1", "true", "yes"},
    )
