"""Configuration and Windows path helpers for ClipVault."""

from __future__ import annotations

import os
import sys
from pathlib import Path

APP_NAME = "ClipVault"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 47821
POLL_INTERVAL_SECONDS = 0.25
MAX_FILE_BACKUP_BYTES = 50 * 1024 * 1024  # 50 MB per file automatic permanent backup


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


def get_paths() -> dict[str, Path]:
    """Ensure and return all persistent storage paths."""
    data_dir = get_data_dir()
    images_dir = data_dir / "media" / "images"
    files_dir = data_dir / "media" / "files"
    logs_dir = data_dir / "logs"
    for folder in (images_dir, files_dir, logs_dir):
        folder.mkdir(parents=True, exist_ok=True)
    return {
        "data_dir": data_dir,
        "db_path": data_dir / "clipvault.db",
        "images_dir": images_dir,
        "files_dir": files_dir,
        "logs_dir": logs_dir,
    }


def get_frontend_dir() -> Path:
    # Works both from source and inside a PyInstaller --onefile Windows .exe
    bundle_root = getattr(sys, "_MEIPASS", None)
    if bundle_root:
        return Path(bundle_root) / "frontend"
    return Path(__file__).resolve().parent.parent / "frontend"
