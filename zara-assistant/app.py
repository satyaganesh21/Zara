import os
import re
import io
import json
import logging
import sys
import tempfile
import time
import asyncio
import datetime
import subprocess
import threading
import queue
import concurrent.futures
import requests
import sqlite3
import edge_tts
from dotenv import load_dotenv
from flask import Flask, render_template, jsonify, request, Response, send_from_directory

APP_DIR = os.path.dirname(os.path.abspath(__file__))
if APP_DIR not in sys.path:
    sys.path.insert(0, APP_DIR)

load_dotenv()

from text_to_image_generation import generate_image_result
from desktop_tools import classify_desktop_intent, dispatch_tool
from proactive_monitor import drain_notifications, start_proactive_monitor

try:
    import psycopg2
    import psycopg2.extensions
    PSYCOPG2_AVAILABLE = True
except ImportError:
    PSYCOPG2_AVAILABLE = False

logging.basicConfig(level=os.getenv("ZARA_LOG_LEVEL", "INFO").upper(), format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("zara")

# --- CONFIGURATION & KEYS ---
GEMINI_KEY = os.getenv("GEMINI_API_KEY", "")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-1.5-flash")

GROQ_KEY = os.getenv("GROQ_API_KEY", "")
GROQ_MODEL = os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile")
OLLAMA_BASE_URL = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434/").rstrip("/")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "llama3.2:3b")
DEFAULT_VOICE = os.getenv("DEFAULT_VOICE", "en-IN-NeerjaNeural")

ELEVEN_KEY = os.getenv("ELEVENLABS_API_KEY", "")
ELEVEN_VOICE_ID = os.getenv("ELEVENLABS_VOICE_ID", "21m00Tcm4TlvDq8ikWAM")
ELEVEN_MODEL = os.getenv("ELEVENLABS_MODEL", "eleven_multilingual_v2")

DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
LOCAL_SQLITE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "zara_memory.db")

CODE_OUTPUT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "generated_code")
os.makedirs(CODE_OUTPUT_DIR, exist_ok=True)
TEXT_IMAGE_DIR = os.path.join(CODE_OUTPUT_DIR, "text_images")
os.makedirs(TEXT_IMAGE_DIR, exist_ok=True)

MAX_HISTORY_TURNS = 12
PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
TAURI_ORIGINS = {
    "tauri://localhost",
    "http://tauri.localhost",
    "https://tauri.localhost",
    "http://127.0.0.1:1430",
}
TAURI_ORIGINS.update(
    origin.strip().rstrip("/")
    for origin in os.getenv("ZARA_ALLOWED_ORIGINS", "").split(",")
    if origin.strip()
)

app = Flask(__name__)

_TTS_QUEUE = queue.Queue(maxsize=12)
_TTS_LOCK = threading.Lock()
_TTS_WORKER_THREAD = None
_TTS_WORKER_LOOP = None
_TTS_PLAYBACK_LOCK = threading.Lock()
_tts_queue = _TTS_QUEUE
_tts_worker_thread = _TTS_WORKER_THREAD
_tts_playback_lock = _TTS_PLAYBACK_LOCK


def _start_tts_worker():
    global _TTS_WORKER_THREAD, _TTS_WORKER_LOOP, _tts_queue, _tts_worker_thread, _tts_playback_lock
    with _TTS_LOCK:
        if _TTS_WORKER_THREAD is not None and _TTS_WORKER_THREAD.is_alive():
            _tts_queue = _TTS_QUEUE
            _tts_worker_thread = _TTS_WORKER_THREAD
            _tts_playback_lock = _TTS_PLAYBACK_LOCK
            return

        _TTS_WORKER_LOOP = asyncio.new_event_loop()
        _tts_queue = _TTS_QUEUE

        def _worker_main():
            asyncio.set_event_loop(_TTS_WORKER_LOOP)
            while True:
                item = _TTS_QUEUE.get()
                if item is None:
                    break
                try:
                    audio_bytes = _TTS_WORKER_LOOP.run_until_complete(
                        _generate_voice_payload(item["text"], item["lang"])
                    )
                    if item.get("future") is not None:
                        item["future"].set_result(audio_bytes)
                except Exception as exc:  # pragma: no cover - defensive worker side handling
                    if item.get("future") is not None:
                        item["future"].set_exception(exc)
                    logger.exception("Background TTS worker failed")

        _TTS_WORKER_THREAD = threading.Thread(target=_worker_main, name="zara-tts-worker", daemon=True)
        _TTS_WORKER_THREAD.start()
        _tts_worker_thread = _TTS_WORKER_THREAD
        _tts_playback_lock = _TTS_PLAYBACK_LOCK


async def _generate_voice_payload(text: str, lang: str) -> bytes:
    voice_config = {
        "en": DEFAULT_VOICE,
        "te": "te-IN-ShrutiNeural",
        "hi": "hi-IN-SwaraNeural",
        "ta": "ta-IN-PallaviNeural",
        "kn": "kn-IN-SapnaNeural",
    }
    voice = voice_config.get(lang.split("-")[0], DEFAULT_VOICE)
    audio_path = None
    try:
        with tempfile.NamedTemporaryFile(prefix="zara-voice-", suffix=".mp3", delete=False) as audio_file:
            audio_path = audio_file.name
        with _TTS_PLAYBACK_LOCK:
            await save_neural_voice(text[:600], voice, audio_path)
        with open(audio_path, "rb") as audio_file:
            payload = audio_file.read()
        return payload
    finally:
        if audio_path and os.path.exists(audio_path):
            try:
                os.remove(audio_path)
            except OSError:
                logger.warning("Could not clean up temporary voice file")


def queue_tts_request(text: str, lang: str):
    _start_tts_worker()
    future = concurrent.futures.Future()
    _TTS_QUEUE.put({"text": text, "lang": lang, "future": future})
    return future


@app.after_request
def add_desktop_client_cors(response):
    origin = request.headers.get("Origin", "").rstrip("/")
    if origin in TAURI_ORIGINS:
        response.headers["Access-Control-Allow-Origin"] = origin
        response.headers["Access-Control-Allow-Methods"] = "GET, POST, DELETE, OPTIONS"
        response.headers["Access-Control-Allow-Headers"] = "Content-Type"
        response.headers["Vary"] = "Origin"
    return response

# --- SAFE PROJECT / FILE ASSISTANCE ---
def resolve_project_path(requested_path: str = "") -> str:
    clean = (requested_path or "").strip().strip('"').strip("'")
    if not clean:
        return PROJECT_ROOT
    base = os.path.realpath(os.path.join(PROJECT_ROOT, clean) if not os.path.isabs(clean) else clean)
    try:
        root = os.path.realpath(PROJECT_ROOT)
        if os.path.commonpath([root, base]) == root:
            return base
    except ValueError:
        pass
    return PROJECT_ROOT


def list_project_files(requested_path: str = "") -> str:
    target = resolve_project_path(requested_path)
    try:
        if not os.path.exists(target):
            return f"I could not find that path: {requested_path or '.'}"
        if os.path.isfile(target):
            return read_project_file(target)
        items = sorted(os.listdir(target))
        preview = items[:20]
        suffix = "\n..." if len(items) > len(preview) else ""
        body = "\n- ".join(preview)
        return f"Project contents for {target}:\n- {body}{suffix}"
    except Exception as exc:
        return f"I could not inspect that directory: {exc}"


def read_project_file(path: str, limit: int = 700) -> str:
    safe_path = resolve_project_path(path)
    try:
        if not os.path.exists(safe_path) or not os.path.isfile(safe_path):
            return f"I could not find a readable file at: {path}"
        with open(safe_path, "r", encoding="utf-8", errors="replace") as f:
            content = f.read()
        snippet = content[:limit].strip()
        if len(content) > limit:
            snippet += "\n\n... (truncated)"
        return f"File: {safe_path}\n\n{snippet}"
    except Exception as exc:
        return f"I could not read that file: {exc}"


def describe_project_status() -> str:
    project_name = os.path.basename(PROJECT_ROOT)
    root_entries = sorted(os.listdir(PROJECT_ROOT))
    return (
        f"Project: {project_name}\n"
        f"Top-level items: {', '.join(root_entries[:12])}\n"
        f"Main app entry: zara-assistant/app.py\n"
        f"Main UI: zara-assistant/templates/index.html\n"
        f"Optional voice listener: wake_listener.py\n"
        f"Optional tray launcher: tray.py"
    )


def summarize_project_briefing() -> str:
    project_name = os.path.basename(PROJECT_ROOT)
    readme_path = os.path.join(PROJECT_ROOT, "README.md")
    app_path = os.path.join(PROJECT_ROOT, "zara-assistant", "app.py")
    ui_path = os.path.join(PROJECT_ROOT, "zara-assistant", "templates", "index.html")
    snapshot = get_system_snapshot()

    readme_text = ""
    try:
        with open(readme_path, "r", encoding="utf-8", errors="replace") as handle:
            readme_text = handle.read()
    except Exception:
        readme_text = ""

    app_text = ""
    try:
        with open(app_path, "r", encoding="utf-8", errors="replace") as handle:
            app_text = handle.read()
    except Exception:
        app_text = ""

    ui_text = ""
    try:
        with open(ui_path, "r", encoding="utf-8", errors="replace") as handle:
            ui_text = handle.read()
    except Exception:
        ui_text = ""

    key_points = []
    if "voice" in readme_text.lower() or "assistant" in readme_text.lower():
        key_points.append("local voice assistant")
    if "flask" in app_text.lower() or "flask" in ui_text.lower():
        key_points.append("Flask web interface")
    if "memory" in app_text.lower() or "remember" in app_text.lower():
        key_points.append("memory and reminders")
    if "weather" in app_text.lower() or "temperature" in app_text.lower():
        key_points.append("weather lookup")
    if not key_points:
        key_points = ["project workspace", "safe local tools", "voice UI"]

    summary = (
        f"Project briefing for {project_name}:\n"
        f"This workspace is a local desktop assistant with a {', '.join(key_points[:3])} setup.\n"
        f"The main runtime is zara-assistant/app.py, the browser UI is zara-assistant/templates/index.html, and the project is designed to work from a local Windows desktop environment.\n"
        f"It can remember notes, track reminders, read project files, search project content, and respond with voice using secure, workspace-scoped tools.\n"
        f"Live desktop status: {snapshot['status_text']} with {snapshot['cpu_percent']}% CPU load and {snapshot['memory_percent']}% RAM in use."
    )
    return summary


def get_system_status() -> str:
    import platform
    memory_count = len(all_facts())
    history_count = len(recent_history())
    snapshot = get_system_snapshot()
    return (
        f"System: {platform.system()} {platform.release()}\n"
        f"CPU: {snapshot['cpu_percent']}%\n"
        f"Memory: {snapshot['memory_percent']}%\n"
        f"Disk: {snapshot['disk_percent']}%\n"
        f"Status: {snapshot['status_text']}\n"
        f"Python: {platform.python_version()}\n"
        f"Workspace: {PROJECT_ROOT}\n"
        f"Saved facts: {memory_count}\n"
        f"Recent turns: {history_count}"
    )


def get_system_snapshot() -> dict:
    import platform
    import shutil

    cpu_percent = 0.0
    memory_total = 0.0
    memory_used = 0.0
    memory_available = 0.0

    try:
        import psutil
        cpu_percent = float(psutil.cpu_percent(interval=None))
        memory = psutil.virtual_memory()
        memory_total = float(memory.total)
        memory_used = float(memory.used)
        memory_available = float(memory.available)
    except Exception:
        pass

    disk_usage = shutil.disk_usage(PROJECT_ROOT)
    disk_total = float(disk_usage.total)
    disk_used = float(disk_usage.used)
    disk_percent = (disk_used / disk_total * 100.0) if disk_total else 0.0
    memory_percent = (memory_used / memory_total * 100.0) if memory_total else 0.0

    if cpu_percent < 40 and memory_percent < 65 and disk_percent < 80:
        status_text = "All systems nominal"
    elif cpu_percent > 85 or memory_percent > 85:
        status_text = "High load detected"
    else:
        status_text = "Monitoring stable"

    return {
        "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "platform": platform.platform(),
        "cpu_percent": round(cpu_percent, 1),
        "memory_percent": round(memory_percent, 1),
        "memory_used_mb": round(memory_used / (1024 * 1024), 1) if memory_total else 0.0,
        "memory_total_mb": round(memory_total / (1024 * 1024), 1) if memory_total else 0.0,
        "memory_available_mb": round(memory_available / (1024 * 1024), 1) if memory_total else 0.0,
        "disk_percent": round(disk_percent, 1),
        "disk_used_gb": round(disk_used / (1024 ** 3), 1) if disk_total else 0.0,
        "disk_total_gb": round(disk_total / (1024 ** 3), 1) if disk_total else 0.0,
        "status_text": status_text,
        "workspace_root": PROJECT_ROOT,
    }


def find_project_file(match_name: str) -> str:
    clean = (match_name or "").strip().strip('"\'').strip()
    if not clean:
        return ""

    direct = resolve_project_path(clean)
    if os.path.isfile(direct):
        return direct

    normalized_input = re.sub(r"[^a-z0-9]+", "", clean.lower())
    for root, _, files in os.walk(PROJECT_ROOT):
        for name in files:
            normalized_name = re.sub(r"[^a-z0-9]+", "", name.lower())
            if normalized_name == normalized_input:
                return os.path.join(root, name)
            if normalized_input in normalized_name or normalized_name in normalized_input:
                return os.path.join(root, name)
    return ""


def open_windows_target(target: str) -> None:
    if os.name == 'nt':
        try:
            os.startfile(target)
            return
        except Exception:
            pass
        try:
            subprocess.Popen(["explorer.exe", target], shell=False)
            return
        except Exception:
            pass
    else:
        try:
            subprocess.Popen(["xdg-open", target], shell=False)
            return
        except Exception:
            pass
    raise RuntimeError(f"Could not open target: {target}")


def open_project_file(requested_name: str = "") -> str:
    target = find_project_file(requested_name)
    if not target:
        return f"I could not find a matching project file for: {requested_name or 'that name'}"
    try:
        open_windows_target(target)
        return f"Opening file: {target}"
    except Exception as exc:
        return f"I could not open that file: {exc}"


def open_workspace_folder(requested_path: str = "") -> str:
    target = resolve_project_path(requested_path)
    try:
        if not os.path.exists(target):
            return f"I could not find that folder: {requested_path or '.'}"
        if os.path.isfile(target):
            return f"This is a file, not a folder: {target}"
        open_windows_target(target)
        return f"Opening folder: {target}"
    except Exception as exc:
        return f"I could not open that folder: {exc}"


def search_project_content(query: str, limit: int = 5) -> str:
    cleaned = (query or '').strip()
    if not cleaned:
        return "Tell me what I should search for inside the project."

    matches = []
    skip_dirs = {'.git', '__pycache__', '.venv', 'venv', 'node_modules'}
    for root, dirs, files in os.walk(PROJECT_ROOT):
        dirs[:] = [d for d in dirs if d not in skip_dirs]
        for name in files:
            if name.startswith('.') and name not in {'.env'}:
                continue
            path = os.path.join(root, name)
            try:
                with open(path, 'r', encoding='utf-8', errors='ignore') as f:
                    text = f.read()
            except Exception:
                continue
            low = text.lower()
            if cleaned.lower() in low:
                idx = low.index(cleaned.lower())
                start = max(0, idx - 120)
                end = min(len(text), idx + 200)
                snippet = text[start:end].replace('\r', ' ').replace('\n', ' ')
                relative = os.path.relpath(path, PROJECT_ROOT)
                matches.append(f"{relative}: {snippet.strip()}")
                if len(matches) >= limit:
                    break
        if len(matches) >= limit:
            break

    if not matches:
        return f"I did not find '{query}' anywhere in the project workspace."
    return "\n\n".join(matches)


def classify_project_command(text: str):
    lower = text.lower().strip()
    if not lower:
        return None

    if any(phrase in lower for phrase in [
        "project status", "workspace status", "show status", "system status",
        "what is the system status", "status of the project", "give me project status"
    ]):
        return ("status", "")

    if any(phrase in lower for phrase in [
        "system health", "check system health", "computer health", "computer status",
        "how is my computer doing", "how is the system doing", "check my pc", "pc status"
    ]):
        return ("status", "system")

    if any(phrase in lower for phrase in [
        "project briefing", "briefing", "project summary", "give me a summary",
        "what is this project", "what does this project do", "project overview",
        "tell me about the project", "give me the project overview"
    ]):
        return ("briefing", "")

    if lower.startswith("open "):
        payload = lower[len("open "):].strip()
        if payload and payload not in {"project", "project folder", "folder", "workspace", "this project"} and not any(d in payload for d in ["project folder", "workspace", "folder"]):
            return ("open_file", payload)

    if any(phrase in lower for phrase in [
        "open project folder", "open project", "open folder", "show project folder",
        "open workspace", "open this project"
    ]):
        return ("open_folder", "")

    if any(phrase in lower for phrase in [
        "show files", "list files", "what files are here", "what files are in the project",
        "list directory", "show project files", "what is inside the project",
        "what files are in this workspace", "show me the files"
    ]):
        return ("list", "")

    if any(phrase in lower for phrase in ["read readme", "read file readme", "show readme", "open readme"]):
        return ("read", "README.md")

    if any(phrase in lower for phrase in ["read file", "open file", "show file", "read "]):
        payload = lower
        for marker in ["read file ", "read ", "open file ", "show file ", "show "]:
            if marker in payload:
                payload = payload.split(marker, 1)[1].strip()
                break
        payload = payload.replace("the ", "").strip()
        payload = payload.strip("`\"")
        if payload:
            if payload.startswith("file "):
                payload = payload[len("file "):].strip()
            if payload and payload not in {"project", "project folder", "workspace"}:
                return ("read", payload)

    if any(phrase in lower for phrase in [
        "search project", "search for", "find in project", "find files with",
        "search files for", "look for", "find ", "grep for"
    ]):
        for marker in [
            "search project ", "search for ", "find in project ", "find files with ",
            "search files for ", "look for ", "grep for "
        ]:
            if marker in lower:
                return ("search", text.split(marker, 1)[1].strip())
        if lower.startswith("find "):
            return ("search", lower[len("find "):].strip())
        if "search for" in lower:
            return ("search", text.split("search for", 1)[1].strip())

    if any(phrase in lower for phrase in [
        "show me the files", "what is in this project", "what is in the project",
        "what's in this project", "project overview", "what is in here"
    ]):
        return ("list", "")

    return None

# --- DATABASE LAYER ---
def get_db_connection():
    if PSYCOPG2_AVAILABLE and DATABASE_URL and DATABASE_URL.startswith("postgres"):
        try:
            return psycopg2.connect(DATABASE_URL)
        except Exception:
            pass
    return sqlite3.connect(LOCAL_SQLITE_PATH)

def is_postgres(conn):
    return PSYCOPG2_AVAILABLE and isinstance(conn, psycopg2.extensions.connection)

def init_db():
    conn = get_db_connection()
    cur = conn.cursor()
    if is_postgres(conn):
        cur.execute("""
            CREATE TABLE IF NOT EXISTS conversations (
                id SERIAL PRIMARY KEY,
                ts TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
                role VARCHAR(20) NOT NULL,
                lang VARCHAR(10),
                text TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS facts (
                id SERIAL PRIMARY KEY,
                ts TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
                fact TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS reminders (
                id SERIAL PRIMARY KEY,
                task TEXT NOT NULL,
                due_time DOUBLE PRECISION NOT NULL,
                is_fired INT DEFAULT 0
            );
        """)
    else:
        cur.execute("""CREATE TABLE IF NOT EXISTS conversations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT NOT NULL,
            role TEXT NOT NULL,
            lang TEXT,
            text TEXT NOT NULL
        )""")
        cur.execute("""CREATE TABLE IF NOT EXISTS facts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT NOT NULL,
            fact TEXT NOT NULL
        )""")
        cur.execute("""CREATE TABLE IF NOT EXISTS reminders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            task TEXT NOT NULL,
            due_time REAL NOT NULL,
            is_fired INTEGER DEFAULT 0
        )""")
    conn.commit()
    cur.close()
    conn.close()

init_db()

def log_turn(role: str, text: str, lang: str = ""):
    conn = get_db_connection()
    cur = conn.cursor()
    if is_postgres(conn):
        cur.execute(
            "INSERT INTO conversations (role, lang, text) VALUES (%s, %s, %s)",
            (role, lang, text)
        )
    else:
        cur.execute(
            "INSERT INTO conversations (ts, role, lang, text) VALUES (?, ?, ?, ?)",
            (datetime.datetime.now(datetime.timezone.utc).isoformat(), role, lang, text)
        )
    conn.commit()
    cur.close()
    conn.close()

def recent_history(limit: int = MAX_HISTORY_TURNS):
    conn = get_db_connection()
    cur = conn.cursor()
    if is_postgres(conn):
        cur.execute("SELECT role, text FROM conversations ORDER BY id DESC LIMIT %s", (limit,))
        rows = cur.fetchall()
        result = [{"role": r[0], "text": r[1]} for r in reversed(rows)]
    else:
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()
        rows = cur.execute("SELECT role, text FROM conversations ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        result = [{"role": r["role"], "text": r["text"]} for r in reversed(rows)]
    cur.close()
    conn.close()
    return result

def add_fact(fact_text: str):
    conn = get_db_connection()
    cur = conn.cursor()
    if is_postgres(conn):
        cur.execute("INSERT INTO facts (fact) VALUES (%s)", (fact_text,))
    else:
        cur.execute(
            "INSERT INTO facts (ts, fact) VALUES (?, ?)",
            (datetime.datetime.now(datetime.timezone.utc).isoformat(), fact_text)
        )
    conn.commit()
    cur.close()
    conn.close()

def all_facts():
    conn = get_db_connection()
    cur = conn.cursor()
    if is_postgres(conn):
        cur.execute("SELECT fact FROM facts ORDER BY id ASC")
        rows = [r[0] for r in cur.fetchall()]
    else:
        cur.execute("SELECT fact FROM facts ORDER BY id ASC")
        rows = [r[0] for r in cur.fetchall()]
    cur.close()
    conn.close()
    return rows

def clear_memory():
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("DELETE FROM conversations")
    cur.execute("DELETE FROM facts")
    conn.commit()
    cur.close()
    conn.close()

# --- REAL-WORLD CODE GENERATION ENGINE ---
def detect_language_and_extension(prompt_text: str) -> tuple:
    t = prompt_text.lower()
    if any(k in t for k in ["sql", "query", "database table", "schema", "postgres", "mysql"]):
        return "sql", ".sql"
    elif any(k in t for k in ["javascript", "js", "node", "typescript", "ts"]):
        return "javascript", ".js"
    elif any(k in t for k in ["powershell", "ps1"]):
        return "powershell", ".ps1"
    elif any(k in t for k in ["bash", "shell", "sh"]):
        return "bash", ".sh"
    elif any(k in t for k in ["c++", "cpp"]):
        return "cpp", ".cpp"
    elif any(k in t for k in ["java"]):
        return "java", ".java"
    elif any(k in t for k in ["html", "css", "web page", "website"]):
        return "html", ".html"
    return "python", ".py"

def generate_real_world_code(user_prompt: str) -> str:
    lang, _ = detect_language_and_extension(user_prompt)
    raw_code = None

    # 1. Primary Engine: Groq
    if GROQ_KEY:
        try:
            payload = {
                "model": GROQ_MODEL,
                "messages": [
                    {
                        "role": "system",
                        "content": (
                            f"You are an expert software engineer. Generate complete, clean, production-ready {lang} code. "
                            "Wrap the entire code inside a single standard markdown code block: ```" + lang + "\n// code\n```. "
                            "Include helpful inline comments. Provide zero introductory or conversational filler."
                        )
                    },
                    {"role": "user", "content": user_prompt}
                ],
                "max_tokens": 1500,
                "temperature": 0.2
            }
            res = requests.post(
                "https://api.groq.com/openai/v1/chat/completions",
                headers={"Authorization": f"Bearer {GROQ_KEY}", "Content-Type": "application/json"},
                json=payload,
                timeout=25
            ).json()
            if "choices" in res:
                raw_code = res["choices"][0]["message"]["content"].strip()
        except Exception as e:
            print(f"[Zara Code] Groq failed: {e}", flush=True)

    # 2. Local Ollama Fallback
    if not raw_code:
        try:
            payload = {
                "model": OLLAMA_MODEL,
                "messages": [
                    {
                        "role": "system",
                        "content": f"Generate clean {lang} code inside markdown fences ```{lang}...``` with no conversational chat."
                    },
                    {"role": "user", "content": user_prompt}
                ],
                "stream": False,
                "options": {"num_predict": 1000, "temperature": 0.2}
            }
            res = requests.post(f"{OLLAMA_BASE_URL}/api/chat", json=payload, timeout=30).json()
            raw_code = res.get("message", {}).get("content", "").strip()
        except Exception as e:
            print(f"[Zara Code] Ollama failed: {e}", flush=True)

    return raw_code or "I could not generate the code right now. Please check your model connection."

# --- SYSTEM AUTOMATION & TOOLS ---
def open_application(app_key: str, lang_code: str = "en") -> str:
    app_key = (app_key or '').lower().strip()
    commands = {
        'calc': ('calc.exe', {'te': 'క్యాలిక్యులేటర్ తెరుస్తున్నాను.', 'hi': 'कैलकुलेटर खोल रहा हूँ।', 'en': 'Opening Calculator.'}),
        'notepad': ('notepad.exe', {'te': 'నోట్‌ప్యాడ్ తెరుస్తున్నాను.', 'hi': 'नोटपैड खोल रहा हूँ।', 'en': 'Opening Notepad.'}),
        'explorer': ('explorer.exe', {'te': 'ఫైల్ ఎక్స్‌ప్లోరర్ తెరుస్తున్నాను.', 'hi': 'फ़ाइल एक्सप्लोరर खोल रहा हूँ।', 'en': 'Opening File Explorer.'}),
        'cmd': ('cmd.exe', {'te': 'టెర్మినల్ తెరుస్తున్నాను.', 'hi': 'टर्मिनल खोल रहा हूँ।', 'en': 'Opening terminal.'}),
        'taskmgr': ('taskmgr.exe', {'te': 'టాస్క్ మేనేజర్ తెరుస్తున్నాను.', 'hi': 'टास्क मैनेजर खोल रहा हूँ।', 'en': 'Opening Task Manager.'}),
        'zara': ('http://127.0.0.1:5000/', {'te': 'జారా ఇన్‌బ్రౌజర్ తెరుస్తోంది.', 'hi': 'ज़ारा ब्राउज़र में खुल रहा है।', 'en': 'Opening Zara in the browser.'}),
        'assistant': ('http://127.0.0.1:5000/', {'te': 'అసిస్టెంట్ తెరుస్తోంది.', 'hi': 'असिस्टेंट खोल रहा हूँ।', 'en': 'Opening the assistant.'}),
        'app': ('http://127.0.0.1:5000/', {'te': 'యాప్ తెరుస్తోంది.', 'hi': 'ऐप खोल रहा हूँ।', 'en': 'Opening the app.'})
    }
    if app_key in commands:
        target, localized = commands[app_key]
        try:
            if target.startswith('http'):
                open_windows_target(target)
            else:
                subprocess.Popen([target], shell=False)
        except Exception:
            try:
                open_windows_target(target)
            except Exception:
                return f"I could not open {app_key} on this PC."
        return localized.get(lang_code, localized['en'])
    return f"I could not open {app_key}; it is not in Zara's application allowlist."

def get_weather(query_str: str) -> str:
    stop_words = {'weather', 'temperature', 'what', 'is', 'the', 'on', 'at', 'in', 'for', 'వాతావరణం', 'मौसम'}
    words = [w for w in query_str.lower().split() if w not in stop_words]
    target_city = ' '.join(words).strip() or 'Bhimavaram'
    try:
        geo_url = f"https://geocoding-api.open-meteo.com/v1/search?name={target_city}&count=1&language=en&format=json"
        geo_data = requests.get(geo_url, timeout=4).json()
        if geo_data.get("results"):
            loc = geo_data["results"][0]
            lat, lon, name = loc["latitude"], loc["longitude"], loc["name"]
        else:
            lat, lon, name = 16.5449, 81.5212, target_city.capitalize()

        w_url = f"https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lon}&current=temperature_2m,relative_humidity_2m&timezone=auto"
        w_data = requests.get(w_url, timeout=4).json()
        temp = w_data["current"]["temperature_2m"]
        return f"The current temperature in {name} is {temp} degrees Celsius."
    except Exception:
        pass

    try:
        url = f"https://wttr.in/{target_city}?format=%C+%t"
        res = requests.get(url, headers={'User-Agent': 'curl/7.68.0'}, timeout=4)
        if res.status_code == 200 and "Unknown" not in res.text:
            return f"{target_city.capitalize()}: {res.text.strip()}."
    except Exception:
        pass

    return f"I could not retrieve the weather for {target_city} right now."

# --- AI BRAIN & CONTEXT PIPELINE ---
SYSTEM_PROMPT = """You are Zara, an intelligent desktop voice assistant.
Rules:
1. Always reply in the exact language the user used in their latest message (English, Telugu, Hindi, etc.).
2. Follow conversation context strictly. Never ask for clarification if the topic is obvious from recent messages.
3. Keep responses natural, direct, and within 1 to 2 sentences. Never terminate sentences mid-thought.
4. Never output markdown asterisks, bold tags, or list markers in general conversation."""

def generate_ai_reply(user_text: str, lang_code: str, tool_result=None) -> str:
    facts = all_facts()
    facts_block = ("Known user facts:\n- " + "\n- ".join(facts)) if facts else "No facts saved."
    history_rows = recent_history(limit=8)
    tool_context = ""
    if tool_result is not None:
        tool_context = (
            "\nA local desktop tool has already handled the user's request. Its JSON result is ground truth. "
            "Never claim an action succeeded when success is false. Do not infer screen contents when "
            "visual_analysis_available is false. Tool result: "
            + json.dumps(tool_result, ensure_ascii=False)
        )

    # 1. Primary: Gemini
    if GEMINI_KEY and GEMINI_KEY.startswith("AIzaSy"):
        try:
            formatted_history = "\n".join([f"{h['role'].capitalize()}: {h['text']}" for h in history_rows])
            prompt = f"{SYSTEM_PROMPT}\n{facts_block}{tool_context}\nRecent Conversation:\n{formatted_history}\nUser: {user_text}\nZara:"
            
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent?key={GEMINI_KEY}"
            payload = {
                "contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": {"maxOutputTokens": 300, "temperature": 0.4}
            }
            res = requests.post(url, json=payload, timeout=10).json()
            if "candidates" in res:
                return res["candidates"][0]["content"]["parts"][0]["text"].strip()
        except Exception:
            logger.warning("Gemini request failed; trying the next configured model")

    # 2. Secondary: Groq Multi-Turn Message Array
    if GROQ_KEY:
        try:
            messages_payload = [
                {"role": "system", "content": f"{SYSTEM_PROMPT}\n{facts_block}{tool_context}"}
            ]
            for turn in history_rows:
                role = "assistant" if turn["role"] == "assistant" else "user"
                messages_payload.append({"role": role, "content": turn["text"]})
            messages_payload.append({"role": "user", "content": user_text})

            headers = {"Authorization": f"Bearer {GROQ_KEY}", "Content-Type": "application/json"}
            payload = {
                "model": GROQ_MODEL,
                "messages": messages_payload,
                "max_tokens": 300,
                "temperature": 0.4
            }
            res = requests.post("https://api.groq.com/openai/v1/chat/completions", headers=headers, json=payload, timeout=8).json()
            if "choices" in res:
                return res["choices"][0]["message"]["content"].strip()
            elif "error" in res:
                logger.warning("Groq API returned an error; trying the local model")
        except Exception:
            logger.warning("Groq request failed; trying the local model")

    # 3. Tertiary: Local Ollama Fallback
    try:
        ollama_messages = [
            {"role": "system", "content": f"{SYSTEM_PROMPT}\n{facts_block}{tool_context}"}
        ]
        for turn in history_rows:
            role = "assistant" if turn["role"] == "assistant" else "user"
            ollama_messages.append({"role": role, "content": turn["text"]})
        ollama_messages.append({"role": "user", "content": user_text})

        ollama_payload = {
            "model": OLLAMA_MODEL,
            "messages": ollama_messages,
            "stream": False,
            "options": {"num_predict": 200, "temperature": 0.3}
        }
        res = requests.post(f"{OLLAMA_BASE_URL}/api/chat", json=ollama_payload, timeout=12).json()
        if "message" in res and "content" in res["message"]:
            return res["message"]["content"].strip()
    except Exception:
        logger.warning("Ollama request failed")

    return "I am currently unable to process that. Please check your connection or local model."

# --- ASYNC NEURAL TTS HELPER (EDGE-TTS) ---
async def generate_neural_voice(text: str, voice: str) -> bytes:
    communicator = edge_tts.Communicate(text, voice)
    buffer = io.BytesIO()
    async for chunk in communicator.stream():
        if chunk["type"] == "audio":
            buffer.write(chunk["data"])
    return buffer.getvalue()


async def save_neural_voice(text: str, voice: str, path: str) -> None:
    await edge_tts.Communicate(text, voice).save(path)


def tool_result_fallback(result) -> str:
    data = result.get("data") or {}
    tool = result.get("tool")
    if tool == "battery_status":
        if not data.get("available"):
            return "Battery status is not available on this device."
        state = "charging" if data["charging"] else "running on battery power"
        return f"You have {data['percent']:g}% battery remaining and are {state}."
    if tool == "screenshot":
        return f"I captured your screen and saved the screenshot at {data['path']}. I cannot visually identify its contents yet."
    if tool == "volume_control":
        if data.get("operation") == "mute":
            return "Your audio is muted."
        if data.get("operation") == "unmute":
            return f"Your audio is unmuted at {data['percentage']}% volume."
        if data.get("operation") == "set":
            return f"Volume is set to {data['percentage']}%."
        return f"Current volume is {data['percentage']}% and it is {'muted' if data['muted'] else 'unmuted'}."
    if tool == "launch_application":
        names = {"vscode": "VS Code", "task_manager": "Task Manager", "cmd": "Command Prompt"}
        name = names.get(data.get("application"), str(data.get("application", "The application")))
        return f"{name} is open."
    if tool == "process_cpu_status":
        processes = data.get("top_processes", [])
        if processes:
            top = processes[0]
            return f"The highest sampled CPU process is {top['name']} at {top['cpu_percent']}%."
        return f"Current CPU usage is {data.get('cpu_percent', 'unknown')}%; process details are unavailable."
    if tool == "system_status":
        return (
            f"CPU is at {data.get('cpu_percent', 'unknown')}%, RAM usage is {data.get('memory_percent', 'unknown')}%, "
            f"and disk usage is {data.get('disk_percent', 'unknown')}%."
        )
    return "The requested desktop action completed."


def generate_tool_reply(user_text: str, lang_code: str, result) -> str:
    if not result.get("success"):
        return f"I couldn't complete that request. {result.get('error') or 'The tool reported a failure.'}"
    response = generate_ai_reply(user_text, lang_code, tool_result=result)
    if response.startswith("I am currently unable to process that."):
        return tool_result_fallback(result)
    return response

# --- FLASK ENDPOINTS ---
@app.route('/')
def index():
    return render_template('index.html')

@app.route('/history', methods=['GET'])
def history_get():
    return jsonify({"history": recent_history(20)})

@app.route('/memory', methods=['GET', 'DELETE'])
def memory_route():
    if request.method == 'DELETE':
        clear_memory()
        return jsonify({"cleared": True})
    return jsonify({"facts": all_facts()})

@app.route('/reminders/due', methods=['GET'])
def reminders_due():
    now = time.time()
    due_items = []
    conn = get_db_connection()
    cur = conn.cursor()
    if is_postgres(conn):
        cur.execute("SELECT id, task FROM reminders WHERE due_time <= %s AND is_fired = 0", (now,))
        for r_id, task in cur.fetchall():
            due_items.append({"id": r_id, "task": task})
            cur.execute("UPDATE reminders SET is_fired = 1 WHERE id = %s", (r_id,))
    else:
        cur.execute("SELECT id, task FROM reminders WHERE due_time <= ? AND is_fired = 0", (now,))
        for r_id, task in cur.fetchall():
            due_items.append({"id": r_id, "task": task})
            cur.execute("UPDATE reminders SET is_fired = 1 WHERE id = ?", (r_id,))
    conn.commit()
    cur.close()
    conn.close()
    return jsonify({"due": due_items})

@app.route('/assistant/status', methods=['GET'])
def assistant_status():
    status = get_system_status()
    parts = status.splitlines()
    result = {}
    for line in parts:
        if ": " in line:
            key, value = line.split(": ", 1)
            result[key.strip()] = value.strip()
    result["facts"] = len(all_facts())
    result["recent_turns"] = len(recent_history())
    result["snapshot"] = get_system_snapshot()
    return jsonify(result)


@app.route('/assistant/monitor', methods=['GET'])
def assistant_monitor():
    return jsonify(get_system_snapshot())


@app.route('/assistant/notifications', methods=['GET'])
def assistant_notifications():
    return jsonify({"notifications": drain_notifications()})


@app.route('/assistant/events')
def assistant_events():
    def event_stream():
        pending = drain_notifications()
        if pending:
            for alert in pending:
                yield f"event: proactive_alert\ndata: {json.dumps(alert, ensure_ascii=False)}\n\n"
        else:
            yield "event: heartbeat\ndata: {\"status\": \"idle\"}\n\n"

    return Response(event_stream(), mimetype='text/event-stream', headers={
        'Cache-Control': 'no-cache, no-transform',
        'Connection': 'keep-alive',
        'X-Accel-Buffering': 'no',
    })


@app.route('/assistant/alerts', methods=['GET'])
def assistant_alerts():
    return jsonify({"alerts": drain_notifications()})


@app.route('/project/briefing', methods=['GET'])
def project_briefing_route():
    return jsonify({"briefing": summarize_project_briefing()})

@app.route('/generated_images/<filename>')
def generated_images(filename):
    return send_from_directory(TEXT_IMAGE_DIR, filename)

@app.route('/generate_image', methods=['POST'])
def generate_image_route():
    data = request.get_json() or {}
    prompt = (data.get('text') or data.get('prompt') or '').strip()
    if not prompt:
        return jsonify({"reply": "Tell me what kind of image to generate."}), 400
    generated = generate_image_result(prompt)
    return jsonify({
        "reply": f"Image created for: {prompt}",
        "image_url": generated["url"],
        "filename": generated["filename"],
    })

@app.route('/speak', methods=['POST'])
def speak():
    data = request.get_json() or {}
    text = (data.get('text') or '').strip()
    lang = data.get('lang', 'en-IN')

    if not text:
        return jsonify({"status": "empty_text"}), 400

    future = queue_tts_request(text, lang)
    try:
        audio_bytes = future.result(timeout=30)
        return Response(audio_bytes, mimetype="audio/mpeg")
    except Exception:
        logger.exception("Edge TTS generation failed")

    # 2. Secondary: ElevenLabs (if key exists)
    if ELEVEN_KEY:
        try:
            url = f"https://api.elevenlabs.io/v1/text-to-speech/{ELEVEN_VOICE_ID}"
            headers = {"xi-api-key": ELEVEN_KEY, "Content-Type": "application/json", "Accept": "audio/mpeg"}
            payload = {"text": text[:500], "model_id": ELEVEN_MODEL}
            res = requests.post(url, headers=headers, json=payload, timeout=10)
            if res.status_code == 200:
                return Response(res.content, mimetype='audio/mpeg')
        except Exception:
            logger.warning("ElevenLabs voice fallback failed")

    # 3. Client-side fallback
    return jsonify({"status": "use_client_tts"}), 200

@app.route('/trigger_zara', methods=['POST'])
def trigger_zara():
    data = request.get_json() or {}
    user_text = data.get('text', '').strip()
    selected_lang = data.get('lang', 'en-IN')
    lang_code = selected_lang.split('-')[0]

    if not user_text:
        return jsonify({"reply": "I did not catch that."}), 400

    lower = user_text.lower()

    # 1. Reminders
    rem_match = re.search(r"remind me to (.+) in (\d+)\s*(second|seconds|minute|minutes|hour|hours)", lower)
    if rem_match:
        task, qty, unit = rem_match.group(1), int(rem_match.group(2)), rem_match.group(3)
        mult = 60 if "minute" in unit else 3600 if "hour" in unit else 1
        conn = get_db_connection()
        cur = conn.cursor()
        due_time = time.time() + (qty * mult)
        if is_postgres(conn):
            cur.execute("INSERT INTO reminders (task, due_time, is_fired) VALUES (%s, %s, 0)", (task, due_time))
        else:
            cur.execute("INSERT INTO reminders (task, due_time, is_fired) VALUES (?, ?, 0)", (task, due_time))
        conn.commit()
        cur.close()
        conn.close()
        
        reply = f"Reminder set for {task} in {qty} {unit}."
        log_turn("user", user_text, lang_code)
        log_turn("assistant", reply, lang_code)
        return jsonify({"reply": reply})

    # 2. Facts/Memory
    if lower.startswith("remember "):
        fact = user_text[9:].replace("that ", "", 1).strip()
        if fact:
            add_fact(fact)
        reply = "Got it, I'll remember that."
        log_turn("user", user_text, lang_code)
        log_turn("assistant", reply, lang_code)
        return jsonify({"reply": reply})

    if "what do you remember" in lower:
        facts = all_facts()
        reply = ("Here is what I remember: " + "; ".join(facts[-5:])) if facts else "I do not have any saved memories yet."
        return jsonify({"reply": reply})

    # 3. Assistant capabilities and project overview
    if any(phrase in lower for phrase in [
        "what can you do", "what are your abilities", "what can zara do",
        "who are you", "what can you help with"
    ]):
        reply = (
            "I can manage project status, open the workspace, read files, search the codebase, set reminders, remember notes, check weather, launch apps, generate code, and create local text-to-image artwork from prompts."
        )
        log_turn("user", user_text, lang_code)
        log_turn("assistant", reply, lang_code)
        return jsonify({"reply": reply})

    # 4. Text-to-image generation
    if any(phrase in lower for phrase in [
        "generate image", "create image", "make image", "draw image",
        "text to image", "image from text", "generate art"
    ]):
        prompt = user_text
        for marker in ["generate image", "create image", "make image", "draw image", "text to image", "image from text", "generate art"]:
            if marker in lower:
                prompt = user_text.split(marker, 1)[1].strip() if marker in user_text.lower() else user_text
                break
        if not prompt or prompt.lower() == user_text.lower():
            prompt = user_text.replace("generate image", "").replace("create image", "").replace("make image", "").replace("draw image", "").replace("text to image", "").replace("image from text", "").replace("generate art", "").strip()
        if not prompt:
            prompt = "Zara creative concept"
        generated = generate_image_result(prompt)
        reply = f"Image created for: {prompt}. Open this in your browser: {generated['url']}"
        log_turn("user", user_text, lang_code)
        log_turn("assistant", reply, lang_code)
        return jsonify({"reply": reply, "image_url": generated["url"]})

    # Explicit desktop intents use local tools; model output never selects executable commands.
    desktop_intent = classify_desktop_intent(user_text)
    if desktop_intent:
        tool_name, tool_args = desktop_intent
        logger.info("Desktop tool selected: %s", tool_name)
        tool_result = dispatch_tool(tool_name, tool_args)
        logger.info("Desktop tool %s: %s", tool_name, "success" if tool_result["success"] else "failure")
        reply = generate_tool_reply(user_text, lang_code, tool_result)
        log_turn("user", user_text, lang_code)
        log_turn("assistant", reply, lang_code)
        return jsonify({"reply": reply, "tool_result": tool_result})

    # 5. Workspace / Project Commands
    project_command = classify_project_command(user_text)
    if project_command:
        action, payload = project_command
        if action == "status":
            reply = get_system_status() if payload == "system" or "system" in lower or "workspace" in lower else describe_project_status()
        elif action == "briefing":
            reply = summarize_project_briefing()
        elif action == "open_file":
            reply = open_project_file(payload)
        elif action == "open_folder":
            reply = open_workspace_folder(payload)
        elif action == "list":
            reply = list_project_files(payload)
        elif action == "read":
            if not payload:
                reply = "Tell me which file you want me to read, for example: read README.md"
            else:
                reply = read_project_file(payload)
        elif action == "search":
            reply = search_project_content(payload)
        else:
            reply = "I can help with project status, file reads, searching, and workspace listing."
        log_turn("user", user_text, lang_code)
        log_turn("assistant", reply, lang_code)
        return jsonify({"reply": reply})

    # 6. Real-World Code Generation Intent
    code_triggers = [
        "write a script", "generate code", "write a python", "write python", 
        "write sql", "create a query", "write a function", "write an algorithm",
        "write code to", "write a bash", "write a shell", "create a script",
        "build a", "create a", "make a", "web page", "website", "html"
    ]
    if any(k in lower for k in code_triggers) and any(term in lower for term in ["code", "script", "page", "site", "html", "program", "app", "query"]):
        reply = generate_real_world_code(user_text)
        log_turn("user", user_text, lang_code)
        log_turn("assistant", reply, lang_code)
        return jsonify({"reply": reply})

    # 7. Live Weather & Temperature (Safe, error-free string parser)
    if any(k in lower for k in ['weather', 'temperature', 'వాతావరణం', 'मौसम']):
        reply = get_weather(lower)
        log_turn("user", user_text, lang_code)
        log_turn("assistant", reply, lang_code)
        return jsonify({"reply": reply})

    # 8. Conversational Brain (Continuous Threading)
    reply = generate_ai_reply(user_text, lang_code)
    log_turn("user", user_text, lang_code)
    log_turn("assistant", reply, lang_code)
    return jsonify({"reply": reply})

if __name__ == '__main__':
    logger.info("Zara running on http://127.0.0.1:5000")
    start_proactive_monitor()
    app.run(host=os.getenv("ZARA_HOST", "127.0.0.1"), port=5000, debug=False, use_reloader=False, threaded=True)
