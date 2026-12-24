"""ClipVault — Permanent AI-Styled Windows Clipboard Vault.

Usage:
    python app.py              # Start server + live watcher + open desktop app window
    python app.py --no-window  # Start headless (background capture + localhost web UI)
    python app.py --port 47821 # Choose custom port
"""

from __future__ import annotations

import argparse
import http.client
import os
import shutil
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path

from backend.config import DEFAULT_HOST, DEFAULT_PORT
from backend.db import ClipVaultDB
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
    """Locate Edge or Chrome so ClipVault opens in a sleek standalone Windows app window."""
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
                [browser, f"--app={url}", "--window-size=1320,840", "--disable-extensions"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return
        except OSError:
            pass
    webbrowser.open(url)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="ClipVault — Permanent Windows Clipboard Vault")
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--no-window", action="store_true", help="Run without opening a UI window")
    parser.add_argument("--verbose", action="store_true", help="Enable HTTP request logging")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.verbose:
        os.environ["CLIPVAULT_VERBOSE"] = "1"

    url = f"http://{args.host}:{args.port}"

    # If ClipVault is already running in the background, just reopen the window cleanly
    if _is_already_running(args.host, args.port):
        if not args.no_window:
            open_app_window(url)
        return 0

    db = ClipVaultDB()
    broker = EventBroker()
    monitor = ClipboardMonitor(db, broker)
    app = ClipVaultApp(db, broker, monitor)

    server = ClipVaultHTTPServer((args.host, args.port), app)
    monitor.start()

    print(f"ClipVault is running at {url}")
    print(f"Permanent vault folder: {db.data_dir}")
    print("Live Windows clipboard capture: ACTIVE (Ctrl+C to stop)")

    if not args.no_window:
        threading.Timer(0.45, lambda: open_app_window(url)).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down ClipVault...")
    finally:
        monitor.stop()
        server.server_close()
        db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
