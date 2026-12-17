"""Background health checks and notifications for Zara's desktop client."""

import json
import logging
import os
import threading
import time
from collections import deque
from datetime import datetime, timezone
from uuid import uuid4


logger = logging.getLogger(__name__)


def _env_number(name, default, cast):
    try:
        return cast(os.getenv(name, default))
    except (TypeError, ValueError):
        return cast(default)


BATTERY_THRESHOLD = _env_number("BATTERY_THRESHOLD", 20, float)
CPU_THRESHOLD = _env_number("CPU_THRESHOLD", 90, float)
MONITOR_INTERVAL = max(1, _env_number("MONITOR_INTERVAL", 30, int))
CPU_PERSISTENCE_CHECKS = max(2, _env_number("CPU_PERSISTENCE_CHECKS", 3, int))

_notifications = deque(maxlen=50)
_notification_lock = threading.Lock()
_monitor_lock = threading.Lock()
_monitor_thread = None
_ALERT_KEYS = set()
_ALERT_KEYS_LOCK = threading.Lock()


def emit_proactive_alert(kind, message, data=None, severity="warning"):
    payload = {
        "id": str(uuid4()),
        "type": kind,
        "severity": severity,
        "message": message,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "data": data or {},
    }
    payload_key = json.dumps({"type": kind, "severity": severity, "data": payload["data"]}, sort_keys=True, default=str)
    with _ALERT_KEYS_LOCK:
        if payload_key in _ALERT_KEYS:
            return None
        _ALERT_KEYS.add(payload_key)
    with _notification_lock:
        _notifications.append(payload)
    logger.warning("Proactive alert (%s): %s", kind, message)
    return payload


def _notify(kind, message, **data):
    severity = "warning"
    if kind == "cpu":
        severity = "critical" if data.get("cpu_percent", 0) >= CPU_THRESHOLD else "warning"
    event = emit_proactive_alert(kind, message, data, severity=severity)
    if event is None:
        return None
    return event


def drain_notifications():
    with _notification_lock:
        pending = list(_notifications)
        _notifications.clear()
    with _ALERT_KEYS_LOCK:
        _ALERT_KEYS.clear()
    return pending


class HealthMonitorState:
    """Debounce repeated low-battery and sustained high-CPU alerts."""

    def __init__(self):
        self.battery_alerted = False
        self.cpu_high_checks = 0
        self.cpu_alerted = False

    def update(self, battery, cpu_percent):
        events = []
        if battery is None:
            self.battery_alerted = False
        elif battery.power_plugged or battery.percent > BATTERY_THRESHOLD:
            self.battery_alerted = False
        elif not self.battery_alerted:
            self.battery_alerted = True
            events.append((
                "battery",
                "Warning: Your battery is below 20%. Please connect your charger."
                if BATTERY_THRESHOLD == 20
                else f"Warning: Your battery is below {BATTERY_THRESHOLD:g}%. Please connect your charger.",
            ))

        if cpu_percent > CPU_THRESHOLD:
            self.cpu_high_checks += 1
            if self.cpu_high_checks >= CPU_PERSISTENCE_CHECKS and not self.cpu_alerted:
                self.cpu_alerted = True
                events.append((
                    "cpu",
                    f"CPU usage has remained above {CPU_THRESHOLD:g}% for multiple checks.",
                ))
        else:
            self.cpu_high_checks = 0
            self.cpu_alerted = False
        return events


def proactive_health_daemon(stop_event=None):
    """Monitor health without sharing work with Flask request threads."""
    stop_event = stop_event or threading.Event()
    state = HealthMonitorState()
    while not stop_event.is_set():
        try:
            import psutil

            battery = psutil.sensors_battery()
            cpu_percent = psutil.cpu_percent(interval=1)
            for kind, message in state.update(battery, cpu_percent):
                extra = {"cpu_percent": round(cpu_percent, 1)}
                if battery is not None:
                    extra.update({
                        "battery_percent": round(float(battery.percent), 1),
                        "charging": bool(battery.power_plugged),
                    })
                _notify(kind, message, **extra)
        except Exception:
            logger.exception("Proactive health check failed; monitoring will continue")
        stop_event.wait(MONITOR_INTERVAL)


def start_proactive_monitor():
    """Start at most one daemon worker per backend process."""
    global _monitor_thread
    with _monitor_lock:
        if _monitor_thread and _monitor_thread.is_alive():
            return _monitor_thread
        _monitor_thread = threading.Thread(
            target=proactive_health_daemon,
            name="zara-proactive-health",
            daemon=True,
        )
        _monitor_thread.start()
        logger.info("Proactive health monitor started (interval=%ss)", MONITOR_INTERVAL)
        return _monitor_thread