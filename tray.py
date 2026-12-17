"""Launch Zara in its own Windows desktop window."""

import socket
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import webview

ROOT_DIR = Path(__file__).resolve().parent
APP_DIR = ROOT_DIR / "zara-assistant"
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import app as zara_app

HOST = "127.0.0.1"
PORT = 5000
URL = f"http://{HOST}:{PORT}"


def server_is_zara() -> bool:
    try:
        with urllib.request.urlopen(f"{URL}/assistant/status", timeout=1) as response:
            return response.status == 200
    except (OSError, urllib.error.URLError):
        return False


def wait_for_server(timeout: float = 20.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if server_is_zara():
            return
        time.sleep(0.2)
    raise RuntimeError(f"Zara's local server did not start at {URL}.")


def main() -> None:
    with socket.socket() as listener:
        port_in_use = listener.connect_ex((HOST, PORT)) == 0

    if port_in_use:
        if not server_is_zara():
            raise RuntimeError(f"Port {PORT} is already in use by another application.")
    else:
        zara_app.start_proactive_monitor()
        server_thread = threading.Thread(
            target=lambda: zara_app.app.run(
                host=HOST,
                port=PORT,
                debug=False,
                use_reloader=False,
                threaded=True,
            ),
            daemon=True,
            name="zara-flask-server",
        )
        server_thread.start()
        wait_for_server()

    webview.create_window(
        "Zara",
        URL,
        width=1100,
        height=760,
        min_size=(720, 560),
        background_color="#15110d",
    )
    webview.start(gui="edgechromium")


if __name__ == "__main__":
    main()
