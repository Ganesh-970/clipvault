"""ClipVault 2.0 — Privacy-First Permanent Windows Clipboard Manager.

Usage:
    python app.py              # Start server + live watcher + global hotkeys + app window
    python app.py --no-window  # Start headless (background capture + localhost web UI)
    python app.py --port 47821 # Choose custom port
"""

from __future__ import annotations

import argparse
import http.client
import os
import shutil
import subprocess
import threading
import webbrowser
from pathlib import Path

from backend import __version__
from backend.config import DEFAULT_HOST, DEFAULT_PORT
from backend.db import ClipVaultDB
from backend.hotkeys import GlobalHotkeyManager
from backend.monitor import ClipboardMonitor, EventBroker
from backend.server import ClipVaultApp, ClipVaultHTTPServer


def _is_already_running(host: str, port: int) -> bool:
    conn = None
    try:
        conn = http.client.HTTPConnection(host, port, timeout=0.6)
        conn.request("GET", "/api/health")
        resp = conn.getresponse()
        resp.read()
        return resp.status == 200
    except Exception:
        return False
    finally:
        if conn is not None:
            conn.close()


def _find_app_browser() -> str | None:
    """Locate Edge or Chrome so ClipVault opens in a standalone Windows app window."""
    candidates = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    ]
    for path in candidates:
        if Path(path).is_file():
            return path
    return shutil.which("msedge") or shutil.which("chrome")


def open_app_window(url: str) -> None:
    browser = _find_app_browser()
    if browser:
        try:
            subprocess.Popen(
                [browser, f"--app={url}", "--window-size=1380,860", "--disable-extensions"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return
        except OSError:
            pass
    webbrowser.open(url)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="ClipVault 2.0 — Privacy-First Windows Clipboard Manager")
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--no-window", action="store_true", help="Run without opening a UI window")
    parser.add_argument("--verbose", action="store_true", help="Enable minimal request status logging (never logs clipboard data)")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.verbose:
        os.environ["CLIPVAULT_VERBOSE"] = "1"

    url = f"http://{args.host}:{args.port}"

    if _is_already_running(args.host, args.port):
        if not args.no_window:
            open_app_window(url)
        return 0

    db = ClipVaultDB()
    broker = EventBroker()
    monitor = ClipboardMonitor(db, broker)

    def handle_global_hotkey(action: str) -> None:
        if action == "open_window":
            open_app_window(url)
        elif action == "quick_search":
            open_app_window(url)
            broker.publish("hotkey_triggered", {"action": "focus_search"})

    hotkeys = GlobalHotkeyManager(handle_global_hotkey)
    app = ClipVaultApp(db, broker, monitor, hotkeys=hotkeys)

    server = ClipVaultHTTPServer((args.host, args.port), app)
    settings = db.get_settings()
    hotkeys.start(settings["hotkeys"], enabled=settings["hotkeys_enabled"])
    monitor.start()

    print(f"ClipVault v{__version__} is running at {url}")
    print(f"Local vault folder: {db.data_dir}")
    print("Privacy guarantee: clipboard contents are never logged or uploaded by default.")

    if not args.no_window:
        threading.Timer(0.45, lambda: open_app_window(url)).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down ClipVault...")
    finally:
        hotkeys.stop()
        monitor.stop()
        server.server_close()
        db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
