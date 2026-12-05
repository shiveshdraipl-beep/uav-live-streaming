import asyncio
import logging
import threading
import time
from collections import deque
from typing import Any

logger = logging.getLogger(__name__)


class TelemetryService:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._state: dict[str, Any] = {
            "connection": "not_configured",
            "last_error": None,
            "last_message_at": None,
            "latitude": None,
            "longitude": None,
            "altitude_m": None,
            "relative_altitude_m": None,
            "ground_speed_mps": None,
            "heading_deg": None,
            "battery_percent": None,
            "flight_mode": None,
            "armed": None,
            "gps_fix": None,
            "satellites": None,
            "trail": [],
        }
        self._trail: deque[dict[str, float]] = deque(maxlen=500)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._uri = ""

    def start(self, uri: str) -> None:
        self._uri = uri
        if not uri:
            return
        with self._lock:
            self._state["connection"] = "connecting"
        self._thread = threading.Thread(target=self._run, name="mavlink-reader", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=3)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            state = dict(self._state)
            state["trail"] = list(self._trail)
        if state["last_message_at"] is not None and time.time() - state["last_message_at"] > 10:
            state["connection"] = "stale"
        return state

    def _run(self) -> None:
        from pymavlink import mavutil

        backoff_seconds = 1
        while not self._stop.is_set():
            try:
                connection = mavutil.mavlink_connection(self._uri, autoreconnect=False)
                heartbeat = connection.wait_heartbeat(timeout=10)
                if heartbeat is None:
                    raise TimeoutError("MAVLink heartbeat not received")
                with self._lock:
                    self._state["connection"] = "connected"
                    self._state["flight_mode"] = mavutil.mode_string_v10(heartbeat)
                    self._state["armed"] = bool(
                        heartbeat.base_mode & mavutil.mavlink.MAV_MODE_FLAG_SAFETY_ARMED
                    )
                backoff_seconds = 1
                while not self._stop.is_set():
                    message = connection.recv_match(blocking=True, timeout=1)
                    if message is not None:
                        self._consume(message)
                connection.close()
            except Exception as error:
                with self._lock:
                    self._state["connection"] = "disconnected"
                    self._state["last_error"] = type(error).__name__
                logger.warning("MAVLink connection failed (%s); retrying", type(error).__name__)
                self._stop.wait(backoff_seconds)
                backoff_seconds = min(backoff_seconds * 2, 30)

    def _consume(self, message: Any) -> None:
        kind = message.get_type()
        now = time.time()
        updates: dict[str, Any] = {"last_message_at": now, "connection": "connected"}
        if kind == "GLOBAL_POSITION_INT":
            updates.update(
                latitude=message.lat / 1e7,
                longitude=message.lon / 1e7,
                altitude_m=message.alt / 1000,
                relative_altitude_m=message.relative_alt / 1000,
                heading_deg=None if message.hdg == 65535 else message.hdg / 100,
            )
            point = {"latitude": updates["latitude"], "longitude": updates["longitude"]}
            with self._lock:
                if not self._trail or (
                    self._trail[-1]["latitude"] != point["latitude"]
                    or self._trail[-1]["longitude"] != point["longitude"]
                ):
                    self._trail.append(point)
        elif kind == "VFR_HUD":
            updates.update(ground_speed_mps=message.groundspeed, heading_deg=message.heading)
        elif kind == "SYS_STATUS":
            updates["battery_percent"] = None if message.battery_remaining < 0 else message.battery_remaining
        elif kind == "GPS_RAW_INT":
            updates.update(
                gps_fix=message.fix_type,
                satellites=None if message.satellites_visible == 255 else message.satellites_visible,
            )
        elif kind == "HEARTBEAT":
            from pymavlink import mavutil

            updates.update(
                flight_mode=mavutil.mode_string_v10(message),
                armed=bool(message.base_mode & mavutil.mavlink.MAV_MODE_FLAG_SAFETY_ARMED),
            )
        with self._lock:
            self._state.update(updates)
