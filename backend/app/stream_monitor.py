import json
import logging
import os
import re
import smtplib
import ssl
import tempfile
import threading
import time
from datetime import datetime, timezone
from email.message import EmailMessage
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from app.config import Settings

logger = logging.getLogger(__name__)
QUICK_TUNNEL_URL = re.compile(
    r"https://[a-z0-9-]+\.trycloudflare\.com(?=$|[\s/\"'`,;!?)\]])",
    re.IGNORECASE,
)
LOG_READ_LIMIT = 1024 * 1024
OUTAGE_CONFIRMATION_SECONDS = 30
PROBE_TIMEOUT_SECONDS = 4
DEFAULT_STATE: dict[str, Any] = {
    "last_notified_url": "",
    "last_notification_at": None,
    "last_stream_identity": None,
    "last_stream_started_at": None,
    "was_online": False,
    "unhealthy_since": None,
    "pending_event_key": None,
    "pending_event_url": None,
    "pending_reason": None,
    "next_attempt_at": 0,
    "attempt_count": 0,
}


def extract_quick_tunnel_url(log_text: str) -> str | None:
    matches = list(QUICK_TUNNEL_URL.finditer(log_text))
    for match in reversed(matches):
        candidate = match.group(0)
        parsed = urlsplit(candidate)
        if (
            parsed.scheme == "https"
            and parsed.hostname
            and parsed.hostname.endswith(".trycloudflare.com")
            and parsed.path == ""
            and not parsed.query
            and not parsed.fragment
            and parsed.username is None
            and parsed.password is None
        ):
            return f"https://{parsed.hostname.lower()}"
    return None


def media_path_ready(payload: Any, path: str) -> tuple[bool, str | None]:
    if not isinstance(payload, dict) or not isinstance(payload.get("items"), list):
        return False, None
    for item in payload["items"]:
        if not isinstance(item, dict) or item.get("name", item.get("path")) != path:
            continue
        source = item.get("source")
        source_id = source.get("id") if isinstance(source, dict) else None
        tracks = item.get("tracks")
        has_h264 = isinstance(tracks, list) and any("h264" in json.dumps(track).lower() for track in tracks)
        return item.get("ready") is True and has_h264, source_id if isinstance(source_id, str) else None
    return False, None


class StreamMonitor:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._settings: Settings | None = None
        self._persistent = dict(DEFAULT_STATE)
        self._state: dict[str, Any] = {
            "stream_status": "offline",
            "public_dashboard_url": None,
            "video_player_url": None,
            "last_notification_at": None,
            "stream_started_at": None,
            "notifications_configured": False,
            "checked_at": None,
        }

    def start(self, settings: Settings) -> None:
        self._settings = settings
        self._state["notifications_configured"] = bool(settings.gmail_sender)
        if self._thread is not None:
            return
        if settings.cloudflared_log_file is None and not settings.gmail_sender:
            return
        self._persistent = self._load_state(settings.notification_state_file)
        self._state["last_notification_at"] = self._persistent["last_notification_at"]
        self._state["stream_started_at"] = self._persistent["last_stream_started_at"]
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="uav-stream-monitor", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=35)
            if self._thread.is_alive():
                logger.error("Stream monitor did not stop before its shutdown timeout")
            self._thread = None

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._state)

    def whep_base_url(self, fallback: str = "") -> str:
        with self._lock:
            public_url = self._state["public_dashboard_url"]
        return public_url.rstrip("/") if public_url else fallback

    def _run(self) -> None:
        settings = self._settings
        if settings is None:
            return
        while not self._stop.is_set():
            try:
                self._poll(settings)
            except (OSError, ValueError, RuntimeError) as error:
                logger.exception("Stream monitor poll failed (%s)", type(error).__name__)
            self._stop.wait(settings.stream_monitor_interval_seconds)

    def _poll(self, settings: Settings) -> None:
        now = int(time.time())
        persistent_before = dict(self._persistent)
        public_url = self._read_public_url(settings.cloudflared_log_file)
        self._update_public_url_file(settings.public_url_file, public_url)

        backend_ready = self._http_ok(settings.dashboard_health_url)
        media_ready, stream_identity = self._media_ready(settings)
        dashboard_ready = self._dashboard_page_ready(public_url) if public_url else False
        video_page_ready = self._video_page_ready(public_url, settings.video_path) if public_url else False
        ready = bool(public_url and backend_ready and media_ready and dashboard_ready and video_page_ready)

        with self._lock:
            if ready:
                self._state["stream_status"] = "online"
            else:
                unhealthy_since = self._persistent["unhealthy_since"]
                if unhealthy_since is None:
                    unhealthy_since = now
                    self._persistent["unhealthy_since"] = now
                elapsed = now - int(unhealthy_since)
                self._state["stream_status"] = (
                    "offline" if elapsed >= OUTAGE_CONFIRMATION_SECONDS else "connecting"
                )
            self._state.update(
                public_dashboard_url=f"{public_url}/" if public_url else None,
                video_player_url=f"{public_url}/{settings.video_path}/" if public_url else None,
                last_notification_at=self._persistent["last_notification_at"],
                stream_started_at=self._persistent["last_stream_started_at"],
                checked_at=now,
            )

        if ready:
            self._handle_online(settings, public_url, stream_identity, now)
        else:
            if self._persistent["unhealthy_since"] is None:
                self._persistent["unhealthy_since"] = now
            if now - int(self._persistent["unhealthy_since"]) >= OUTAGE_CONFIRMATION_SECONDS:
                self._persistent["was_online"] = False

        if self._persistent != persistent_before:
            self._save_state(settings.notification_state_file)

    def _handle_online(
        self,
        settings: Settings,
        public_url: str,
        stream_identity: str | None,
        now: int,
    ) -> None:
        previous_identity = self._persistent["last_stream_identity"]
        identity_changed = (
            isinstance(previous_identity, str)
            and isinstance(stream_identity, str)
            and previous_identity != stream_identity
        )
        recovered = not self._persistent["was_online"] and bool(self._persistent["last_notified_url"])
        if (
            self._persistent["last_stream_started_at"] is None
            or recovered
            or identity_changed
        ):
            self._persistent["last_stream_started_at"] = now
        self._persistent["unhealthy_since"] = None

        if settings.gmail_sender:
            self._notify_if_needed(settings, public_url, stream_identity, now, recovered, identity_changed)

        self._persistent["was_online"] = True
        self._persistent["last_stream_identity"] = stream_identity
        with self._lock:
            self._state["stream_started_at"] = self._persistent["last_stream_started_at"]
            self._state["last_notification_at"] = self._persistent["last_notification_at"]

    def _notify_if_needed(
        self,
        settings: Settings,
        public_url: str,
        stream_identity: str | None,
        now: int,
        is_recovery: bool,
        is_new_session: bool,
    ) -> None:
        if self._persistent["pending_event_url"] != public_url:
            self._persistent["pending_event_key"] = None
            self._persistent["pending_event_url"] = None
            self._persistent["pending_reason"] = None
            self._persistent["attempt_count"] = 0
            self._persistent["next_attempt_at"] = 0

        if self._persistent["pending_event_key"] is None:
            if public_url != self._persistent["last_notified_url"]:
                reason = "The public dashboard address is current and the UAV stream is available."
                event_key = f"url:{public_url}"
            elif is_new_session:
                reason = "A new UAV streaming session has started."
                identity = stream_identity or str(now)
                event_key = f"session:{identity}"
            elif is_recovery and settings.notify_on_recovery:
                reason = "The UAV stream has recovered and is available again."
                identity = stream_identity or str(now)
                event_key = f"recovery:{identity}"
            else:
                return
            self._persistent["pending_event_key"] = event_key
            self._persistent["pending_event_url"] = public_url
            self._persistent["pending_reason"] = reason
            self._persistent["attempt_count"] = 0
            self._persistent["next_attempt_at"] = 0
            self._save_state(settings.notification_state_file)

        if now < int(self._persistent["next_attempt_at"]):
            return

        message = self._build_email(
            settings,
            public_url,
            settings.video_path,
            int(self._persistent["last_stream_started_at"] or now),
            str(self._persistent["pending_reason"] or "The UAV stream is available."),
        )
        try:
            with smtplib.SMTP_SSL(
                "smtp.gmail.com",
                465,
                timeout=15,
                context=ssl.create_default_context(),
            ) as smtp:
                smtp.login(settings.gmail_sender, settings.gmail_app_password)
                smtp.send_message(
                    message,
                    from_addr=settings.gmail_sender,
                    to_addrs=list(settings.gmail_recipients),
                )
        except (OSError, smtplib.SMTPException) as error:
            attempts = int(self._persistent["attempt_count"]) + 1
            delay = min(30 * 2 ** min(attempts - 1, 5), 900)
            self._persistent["attempt_count"] = attempts
            self._persistent["next_attempt_at"] = now + delay
            self._save_state(settings.notification_state_file)
            logger.warning("Gmail notification failed (%s); retrying in %s seconds", type(error).__name__, delay)
            return

        self._persistent["last_notified_url"] = public_url
        self._persistent["last_notification_at"] = now
        self._persistent["pending_event_key"] = None
        self._persistent["pending_event_url"] = None
        self._persistent["pending_reason"] = None
        self._persistent["attempt_count"] = 0
        self._persistent["next_attempt_at"] = 0
        self._save_state(settings.notification_state_file)
        logger.info("Gmail stream notification sent")

    @staticmethod
    def _build_email(settings: Settings, public_url: str, video_path: str, started_at: int, reason: str) -> EmailMessage:
        dashboard_url = f"{public_url}/"
        video_url = f"{public_url}/{video_path}/"
        started = datetime.fromtimestamp(started_at, tz=timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")
        message = EmailMessage()
        message["Subject"] = "UAV Live Video Available"
        message["From"] = settings.gmail_sender
        message["To"] = "Undisclosed recipients"
        message["Bcc"] = ", ".join(settings.gmail_recipients)
        message.set_content(
            f"""{settings.uav_name} live video is now available.

Stream status: Online
{reason}
Stream start time: {started}

Dashboard login:
{dashboard_url}

Video player:
{video_url}

Please log in using your assigned dashboard User ID and password. Passwords are not included in this email.
The stream is available only while the UAV and its internet connection are active.
"""
        )
        return message

    @staticmethod
    def _read_public_url(log_file: Path | None) -> str | None:
        if log_file is None:
            return None
        try:
            with log_file.open("rb") as stream:
                stream.seek(0, os.SEEK_END)
                size = stream.tell()
                stream.seek(max(0, size - LOG_READ_LIMIT))
                content = stream.read(LOG_READ_LIMIT).decode("utf-8", errors="replace")
        except FileNotFoundError:
            return None
        return extract_quick_tunnel_url(content)

    @staticmethod
    def _update_public_url_file(path: Path, public_url: str | None) -> None:
        if public_url is None:
            try:
                path.unlink()
            except FileNotFoundError:
                pass
            return
        try:
            if path.read_text(encoding="utf-8").strip() == public_url:
                return
        except FileNotFoundError:
            pass
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=path.parent,
                prefix=f".{path.name}.",
                delete=False,
            ) as temporary_file:
                temporary_file.write(f"{public_url}\n")
                temporary_path = Path(temporary_file.name)
            os.chmod(temporary_path, 0o640)
            os.replace(temporary_path, path)
        finally:
            if temporary_path is not None and temporary_path.exists():
                temporary_path.unlink()

    @staticmethod
    def _http_ok(url: str) -> bool:
        request = Request(url, headers={"User-Agent": "UAV-Live-Dashboard-Monitor/1.0"})
        try:
            with urlopen(request, timeout=PROBE_TIMEOUT_SECONDS) as response:
                return 200 <= response.status < 300
        except (HTTPError, URLError, TimeoutError, OSError):
            return False

    @staticmethod
    def _html_page_ready(url: str) -> bool:
        request = Request(url, headers={"User-Agent": "UAV-Live-Dashboard-Monitor/1.0"})
        try:
            with urlopen(request, timeout=PROBE_TIMEOUT_SECONDS) as response:
                if not 200 <= response.status < 300:
                    return False
                if not response.headers.get("Content-Type", "").lower().startswith("text/html"):
                    return False
                return b'id="root"' in response.read(65536)
        except (HTTPError, URLError, TimeoutError, OSError):
            return False

    @classmethod
    def _dashboard_page_ready(cls, public_url: str) -> bool:
        return cls._html_page_ready(f"{public_url}/")

    @classmethod
    def _video_page_ready(cls, public_url: str, video_path: str) -> bool:
        return cls._html_page_ready(f"{public_url}/{video_path}/")

    @staticmethod
    def _media_ready(settings: Settings) -> tuple[bool, str | None]:
        if not settings.mediamtx_health_url:
            return False, None
        request = Request(settings.mediamtx_health_url, headers={"User-Agent": "UAV-Live-Dashboard-Monitor/1.0"})
        if settings.mediamtx_health_username:
            import base64

            credential = f"{settings.mediamtx_health_username}:{settings.mediamtx_health_password}".encode("utf-8")
            request.add_header("Authorization", f"Basic {base64.b64encode(credential).decode('ascii')}")
        try:
            with urlopen(request, timeout=PROBE_TIMEOUT_SECONDS) as response:
                payload = json.loads(response.read())
        except (HTTPError, URLError, TimeoutError, OSError, json.JSONDecodeError):
            return False, None
        return media_path_ready(payload, settings.video_path)

    def _load_state(self, path: Path) -> dict[str, Any]:
        try:
            stored = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return dict(DEFAULT_STATE)
        except json.JSONDecodeError as error:
            logger.error("Notification state file is invalid JSON (%s); starting with empty notification state", error.msg)
            return dict(DEFAULT_STATE)
        if not isinstance(stored, dict):
            logger.error("Notification state file has an invalid shape; starting with empty notification state")
            return dict(DEFAULT_STATE)
        state = dict(DEFAULT_STATE)
        state.update({key: value for key, value in stored.items() if key in DEFAULT_STATE})
        return state

    def _save_state(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=path.parent,
                prefix=f".{path.name}.",
                delete=False,
            ) as temporary_file:
                json.dump(self._persistent, temporary_file, separators=(",", ":"))
                temporary_file.write("\n")
                temporary_path = Path(temporary_file.name)
            os.chmod(temporary_path, 0o600)
            os.replace(temporary_path, path)
        finally:
            if temporary_path is not None and temporary_path.exists():
                temporary_path.unlink()
