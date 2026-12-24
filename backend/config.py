"""Configuration and Windows path helpers for ClipVault 2.0."""

from __future__ import annotations

import os
import sys
from pathlib import Path

APP_NAME = "ClipVault"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 47821
POLL_INTERVAL_SECONDS = 0.25
MAX_FILE_BACKUP_BYTES = 50 * 1024 * 1024  # 50 MB per file automatic permanent backup
DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434"
DEFAULT_THUMB_SIZE = (480, 320)
MAX_THUMB_CACHE_FILES = 1000
MAX_SSE_QUEUE_SIZE = 100

# Default excluded apps (common password managers) — editable by user in Settings.
# Note: Clipboard monitoring cannot reliably detect every password field across all apps.
DEFAULT_EXCLUDED_APPS = [
    "keepass.exe",
    "keepassxc.exe",
    "bitwarden.exe",
    "1password.exe",
    "lastpass.exe",
    "dashlane.exe",
    "enpass.exe",
    "protonpass.exe",
]

# Default configurable global Windows shortcuts (do not override standard Ctrl+C / Ctrl+V)
DEFAULT_HOTKEYS = {
    "open_window": "Ctrl+Shift+V",
    "quick_search": "Ctrl+Shift+F",
}


def get_data_dir() -> Path:
    """Return the persistent storage directory on Windows (never temp)."""
    override = os.environ.get("CLIPVAULT_DATA_DIR")
    if override:
        base = Path(override)
    else:
        local_app_data = os.environ.get("LOCALAPPDATA")
        if local_app_data:
            base = Path(local_app_data) / APP_NAME
        else:
            base = Path.home() / f".{APP_NAME.lower()}"
    base.mkdir(parents=True, exist_ok=True)
    return base


def get_paths(data_dir: Path | None = None) -> dict[str, Path]:
    """Ensure and return all persistent storage paths."""
    base = Path(data_dir) if data_dir is not None else get_data_dir()
    base.mkdir(parents=True, exist_ok=True)
    images_dir = base / "media" / "images"
    files_dir = base / "media" / "files"
    thumbs_dir = base / "media" / "thumbs"
    backups_dir = base / "backups"
    logs_dir = base / "logs"
    for folder in (images_dir, files_dir, thumbs_dir, backups_dir, logs_dir):
        folder.mkdir(parents=True, exist_ok=True)
    return {
        "data_dir": base,
        "db_path": base / "clipvault.db",
        "images_dir": images_dir,
        "files_dir": files_dir,
        "thumbs_dir": thumbs_dir,
        "backups_dir": backups_dir,
        "logs_dir": logs_dir,
    }


def get_frontend_dir() -> Path:
    # Works both from source and inside a PyInstaller --onefile Windows .exe
    bundle_root = getattr(sys, "_MEIPASS", None)
    if bundle_root:
        return Path(bundle_root) / "frontend"
    return Path(__file__).resolve().parent.parent / "frontend"
