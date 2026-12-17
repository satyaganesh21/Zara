"""Allowlisted desktop tools used by Zara's Flask orchestration layer."""

import os
import re
import shutil
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCREENSHOT_DIR = Path(os.getenv("ZARA_SCREENSHOT_DIR", str(Path(__file__).resolve().parent / "screenshots")))


def _result(tool, data=None, error=None):
    return {"success": error is None, "tool": tool, "data": data, "error": error}


def _sample_top_cpu_processes(psutil):
    candidates = []
    for process in psutil.process_iter(["pid", "name"]):
        try:
            process.cpu_percent(interval=None)
            candidates.append(process)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue

    time.sleep(0.15)
    processes = []
    for process in candidates:
        try:
            info = process.info
            processes.append({
                "pid": info.get("pid"),
                "name": info.get("name") or "unknown",
                "cpu_percent": round(float(process.cpu_percent(interval=None)), 1),
            })
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return sorted(processes, key=lambda item: item["cpu_percent"], reverse=True)[:5]


def system_status(_args=None):
    try:
        import psutil

        memory = psutil.virtual_memory()
        disk = psutil.disk_usage(str(Path.home().anchor or PROJECT_ROOT))
        battery = psutil.sensors_battery()
        network = psutil.net_io_counters()
        return _result("system_status", {
            "cpu_percent": round(float(psutil.cpu_percent(interval=0.1)), 1),
            "memory_percent": float(memory.percent),
            "memory_used_bytes": int(memory.used),
            "memory_available_bytes": int(memory.available),
            "memory_total_bytes": int(memory.total),
            "disk_percent": float(disk.percent),
            "disk_free_bytes": int(disk.free),
            "battery": _battery_data(battery),
            "network": {
                "bytes_sent": int(network.bytes_sent),
                "bytes_received": int(network.bytes_recv),
            },
            "top_cpu_processes": _sample_top_cpu_processes(psutil),
        })
    except Exception as exc:
        return _result("system_status", error=f"System telemetry is unavailable: {exc}")


def _battery_data(battery):
    if battery is None:
        return {"available": False, "percent": None, "charging": None}
    return {
        "available": True,
        "percent": round(float(battery.percent), 1),
        "charging": bool(battery.power_plugged),
    }


def battery_status(_args=None):
    try:
        import psutil

        return _result("battery_status", _battery_data(psutil.sensors_battery()))
    except Exception as exc:
        return _result("battery_status", error=f"Battery status is unavailable: {exc}")


def process_cpu_status(_args=None):
    try:
        import psutil

        top_processes = _sample_top_cpu_processes(psutil)
        return _result("process_cpu_status", {
            "cpu_percent": round(float(psutil.cpu_percent(interval=None)), 1),
            "top_processes": top_processes,
        })
    except Exception as exc:
        return _result("process_cpu_status", error=f"Process information is unavailable: {exc}")


def take_screenshot(_args=None):
    try:
        import pyautogui

        SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
        path = SCREENSHOT_DIR / f"zara-screenshot-{timestamp}.png"
        pyautogui.screenshot().save(str(path))
        return _result("screenshot", {
            "path": str(path),
            "captured_at": datetime.now(timezone.utc).isoformat(),
            "visual_analysis_available": False,
        })
    except Exception as exc:
        return _result("screenshot", error=f"I could not capture the screen: {exc}")


_AUDIO_LOCK = threading.Lock()


def volume_control(args):
    operation = str((args or {}).get("operation", "")).strip().lower()
    percentage = (args or {}).get("percentage")
    if operation not in {"get", "increase", "decrease", "set", "mute", "unmute"}:
        return _result("volume_control", error="That volume operation is not supported.")
    if operation == "set":
        if isinstance(percentage, bool) or not isinstance(percentage, (int, float)):
            return _result("volume_control", error="Volume must be a number from 0 to 100.")
        if not 0 <= percentage <= 100:
            return _result("volume_control", error="Volume must be between 0 and 100.")

    initialized_com = False
    try:
        import comtypes
        from pycaw.pycaw import AudioUtilities

        with _AUDIO_LOCK:
            try:
                comtypes.CoInitialize()
                initialized_com = True
            except Exception as exc:
                if "CO_E_NOTINITIALIZED" in str(exc) or getattr(exc, "hresult", None) == 0x800401F0:
                    return _result("volume_control", error=f"Windows audio COM is not initialized: {exc}")
                return _result("volume_control", error=f"Windows volume control is unavailable: {exc}")

            try:
                endpoint = AudioUtilities.GetSpeakers().EndpointVolume
                if operation == "set":
                    endpoint.SetMasterVolumeLevelScalar(float(percentage) / 100.0, None)
                elif operation == "increase":
                    endpoint.SetMasterVolumeLevelScalar(min(1.0, endpoint.GetMasterVolumeLevelScalar() + 0.1), None)
                elif operation == "decrease":
                    endpoint.SetMasterVolumeLevelScalar(max(0.0, endpoint.GetMasterVolumeLevelScalar() - 0.1), None)
                elif operation == "mute":
                    endpoint.SetMute(1, None)
                elif operation == "unmute":
                    endpoint.SetMute(0, None)

                return _result("volume_control", {
                    "operation": operation,
                    "percentage": round(endpoint.GetMasterVolumeLevelScalar() * 100),
                    "muted": bool(endpoint.GetMute()),
                })
            finally:
                try:
                    comtypes.CoUninitialize()
                except Exception:
                    pass
    except Exception as exc:
        return _result("volume_control", error=f"Windows volume control is unavailable: {exc}")


def _application_registry():
    local_app_data = os.getenv("LOCALAPPDATA", "")
    app_data = os.getenv("APPDATA", "")
    program_files = os.getenv("PROGRAMFILES", r"C:\Program Files")
    program_files_x86 = os.getenv("PROGRAMFILES(X86)", r"C:\Program Files (x86)")
    return {
        "vscode": [
            os.getenv("ZARA_VSCODE_PATH", ""),
            os.path.join(local_app_data, "Programs", "Microsoft VS Code", "Code.exe"),
            shutil.which("code.exe") or "",
        ],
        "spotify": [
            os.getenv("ZARA_SPOTIFY_PATH", ""),
            os.path.join(app_data, "Spotify", "Spotify.exe"),
            os.path.join(program_files, "Spotify", "Spotify.exe"),
        ],
        "chrome": [
            os.getenv("ZARA_CHROME_PATH", ""),
            os.path.join(program_files, "Google", "Chrome", "Application", "chrome.exe"),
            os.path.join(program_files_x86, "Google", "Chrome", "Application", "chrome.exe"),
            shutil.which("chrome.exe") or "",
        ],
        "edge": [
            os.getenv("ZARA_EDGE_PATH", ""),
            os.path.join(program_files_x86, "Microsoft", "Edge", "Application", "msedge.exe"),
            os.path.join(program_files, "Microsoft", "Edge", "Application", "msedge.exe"),
            shutil.which("msedge.exe") or "",
        ],
        "cmd": [shutil.which("cmd.exe") or "cmd.exe"],
        "explorer": [shutil.which("explorer.exe") or "explorer.exe"],
        "notepad": [shutil.which("notepad.exe") or "notepad.exe"],
        "calculator": [shutil.which("calc.exe") or "calc.exe"],
        "task_manager": [shutil.which("taskmgr.exe") or "taskmgr.exe"],
    }


APP_ALIASES = {
    "visual studio code": "vscode",
    "vs code": "vscode",
    "vscode": "vscode",
    "spotify": "spotify",
    "google chrome": "chrome",
    "chrome": "chrome",
    "microsoft edge": "edge",
    "edge": "edge",
    "file explorer": "explorer",
    "explorer": "explorer",
    "command prompt": "cmd",
    "cmd": "cmd",
    "notepad": "notepad",
    "calculator": "calculator",
    "calc": "calculator",
    "task manager": "task_manager",
    "whatsapp": "whatsapp",
    "microsoft store": "microsoft_store",
    "store": "microsoft_store",
    "project": "project",
    "my project": "project",
    "project folder": "project",
    "workspace": "project",
}


def launch_application(args):
    application = str((args or {}).get("application", "")).strip().lower()
    if application == "project":
        target = str(PROJECT_ROOT)
        command = ["explorer.exe", target] if os.name == "nt" else ["xdg-open", target]
    elif application in {"whatsapp", "microsoft_store"}:
        if os.name != "nt":
            return _result("launch_application", error=f"{application} is only available on Windows.")
        target = "whatsapp:" if application == "whatsapp" else "ms-windows-store:"
        try:
            os.startfile(target)
            return _result("launch_application", {"application": application, "started": True})
        except Exception as exc:
            return _result("launch_application", error=f"I could not open {application}: {exc}")
    else:
        candidates = _application_registry().get(application)
        if not candidates:
            return _result("launch_application", error="That application is not in Zara's allowlist.")
        executable = next((path for path in candidates if path and (os.path.isabs(path) and os.path.isfile(path) or shutil.which(path))), None)
        if not executable:
            return _result("launch_application", error=f"{application} was not found on this computer.")
        command = [executable]

    try:
        subprocess.Popen(command, shell=False, close_fds=True)
        return _result("launch_application", {"application": application, "started": True})
    except Exception as exc:
        return _result("launch_application", error=f"I could not open {application}: {exc}")


TOOLS = {
    "system_status": system_status,
    "battery_status": battery_status,
    "process_cpu_status": process_cpu_status,
    "screenshot": take_screenshot,
    "volume_control": volume_control,
    "launch_application": launch_application,
}


def dispatch_tool(name, args=None):
    tool = TOOLS.get(name)
    if tool is None:
        return _result(name, error="That tool is not available.")
    try:
        return tool(args or {})
    except Exception as exc:
        return _result(name, error=f"The requested tool failed: {exc}")


def classify_desktop_intent(text):
    lower = (text or "").strip().lower()
    if not lower:
        return None

    if any(phrase in lower for phrase in (
        "what's on my screen", "what is on my screen", "what am i currently doing",
        "what am i doing", "take a screenshot", "capture my screen", "capture screen",
        "screenshot", "screen capture",
    )):
        return "screenshot", {}

    if "volume" in lower or "mute" in lower or "unmute" in lower:
        match = re.search(r"\b(?:set|change)\s+(?:the\s+)?volume\s+(?:to\s+)?(\d{1,3})\s*%?", lower)
        if match:
            return "volume_control", {"operation": "set", "percentage": int(match.group(1))}
        if "unmute" in lower:
            return "volume_control", {"operation": "unmute"}
        if re.search(r"\bmute\b", lower):
            return "volume_control", {"operation": "mute"}
        if any(word in lower for word in ("increase", "raise", "turn up", "louder", "up")):
            return "volume_control", {"operation": "increase"}
        if any(word in lower for word in ("decrease", "lower", "turn down", "quieter", "down")):
            return "volume_control", {"operation": "decrease"}
        return "volume_control", {"operation": "get"}

    if any(phrase in lower for phrase in ("battery", "charging", "charge level")):
        return "battery_status", {}
    if any(phrase in lower for phrase in ("which process", "what process", "what's using my cpu", "what is using my cpu", "process using the most cpu")):
        return "process_cpu_status", {}
    if any(phrase in lower for phrase in (
        "system status", "system health", "computer status", "computer health",
        "how is my computer doing", "how is the system doing", "check my pc",
        "cpu usage", "cpu utilization", "ram usage", "memory usage", "disk usage",
        "network usage", "system resources",
    )):
        return "system_status", {}

    if re.match(r"^(?:open|launch|start)\s+", lower):
        requested = re.sub(r"^(?:open|launch|start)\s+", "", lower).strip(" .!?'")
        requested = re.sub(r"^(?:the|my)\s+", "", requested)
        if requested in {"project", "project folder", "workspace"}:
            return "launch_application", {"application": "project"}
        for alias in sorted(APP_ALIASES, key=len, reverse=True):
            if requested == alias or requested.startswith(alias + " "):
                return "launch_application", {"application": APP_ALIASES[alias]}

    return None