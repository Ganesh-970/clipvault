"""Backup, restore, and integrity verification utilities for ClipVault 2.0.

Uses SQLite's online backup API so backups are consistent even while WAL mode is active.
Backups are standard ZIP archives containing:
  - manifest.json (version, timestamp, checksums, item count)
  - clipvault.db  (consistent SQLite snapshot)
  - media/...     (optional images & file backups)
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from .migrations import LATEST_SCHEMA_VERSION, check_integrity


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def create_backup_archive(
    data_dir: Path,
    db_conn: sqlite3.Connection,
    dest_path: Optional[Path] = None,
    include_media: bool = True,
    prefix: str = "clipvault_backup",
) -> dict[str, Any]:
    """Create a consistent ZIP backup of the SQLite vault (and optionally media)."""
    backups_dir = data_dir / "backups"
    backups_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
    archive_path = Path(dest_path) if dest_path else backups_dir / f"{prefix}_{stamp}.zip"
    archive_path.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="cv_bk_") as tmp_dir:
        tmp_db = Path(tmp_dir) / "clipvault.db"
        dst_conn = sqlite3.connect(str(tmp_db), timeout=15.0)
        try:
            db_conn.backup(dst_conn)
            item_count = int(dst_conn.execute("SELECT COUNT(*) FROM items").fetchone()[0])
            integrity = check_integrity(dst_conn)
        finally:
            dst_conn.close()

        db_hash = _sha256_file(tmp_db)
        media_files: list[tuple[Path, str]] = []
        if include_media:
            for sub in ("images", "files"):
                folder = data_dir / "media" / sub
                if not folder.exists():
                    continue
                for root, _, files in os.walk(folder):
                    for fname in files:
                        fp = Path(root) / fname
                        arc = fp.relative_to(data_dir).as_posix()
                        media_files.append((fp, arc))

        manifest = {
            "app": "ClipVault",
            "format_version": 2,
            "schema_version": LATEST_SCHEMA_VERSION,
            "created_at": datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "item_count": item_count,
            "include_media": include_media,
            "media_count": len(media_files),
            "db_sha256": db_hash,
            "integrity_ok": integrity["ok"],
        }

        with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            zf.writestr("manifest.json", json.dumps(manifest, indent=2))
            zf.write(tmp_db, arcname="clipvault.db")
            for fp, arc in media_files:
                zf.write(fp, arcname=arc)

    return {
        "ok": True,
        "path": str(archive_path),
        "filename": archive_path.name,
        "size_bytes": archive_path.stat().st_size,
        "manifest": manifest,
    }


def list_backups(backups_dir: Path) -> list[dict[str, Any]]:
    if not backups_dir.exists():
        return []
    out: list[dict[str, Any]] = []
    for p in sorted(backups_dir.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True):
        if not p.is_file():
            continue
        if p.suffix.lower() not in (".zip", ".db"):
            continue
        stat = p.stat()
        out.append(
            {
                "filename": p.name,
                "path": str(p),
                "size_bytes": stat.st_size,
                "modified_at": datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc)
                .isoformat(timespec="seconds")
                .replace("+00:00", "Z"),
                "kind": "corrupt_quarantine" if p.name.startswith("corrupt_") else (
                    "pre_migration" if p.name.startswith("pre_") else "backup"
                ),
            }
        )
    return out


def validate_backup_archive(archive_path: Path) -> dict[str, Any]:
    """Validate ZIP structure, manifest, SHA-256 checksum, and SQLite integrity."""
    if not archive_path.is_file():
        return {"ok": False, "error": "Backup file not found."}
    if not zipfile.is_zipfile(archive_path):
        return {"ok": False, "error": "File is not a valid ZIP backup archive."}

    with tempfile.TemporaryDirectory(prefix="cv_val_") as tmp_dir:
        tmp = Path(tmp_dir)
        with zipfile.ZipFile(archive_path, "r") as zf:
            names = set(zf.namelist())
            if "clipvault.db" not in names:
                return {"ok": False, "error": "Archive is missing clipvault.db."}
            manifest: dict[str, Any] = {}
            if "manifest.json" in names:
                manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
            # Prevent Zip Slip traversal on validation extract
            db_out = tmp / "clipvault.db"
            db_out.write_bytes(zf.read("clipvault.db"))

        actual_hash = _sha256_file(db_out)
        expected_hash = manifest.get("db_sha256")
        if expected_hash and actual_hash != expected_hash:
            return {"ok": False, "error": "Database checksum mismatch — archive may be corrupted."}

        conn = sqlite3.connect(str(db_out), timeout=10.0)
        try:
            integrity = check_integrity(conn)
            if not integrity["ok"]:
                return {"ok": False, "error": f"Database integrity check failed: {integrity['integrity']}"}
            item_count = int(conn.execute("SELECT COUNT(*) FROM items").fetchone()[0])
        except sqlite3.Error as exc:
            return {"ok": False, "error": f"SQLite error: {exc}"}
        finally:
            conn.close()

    return {
        "ok": True,
        "item_count": item_count,
        "db_sha256": actual_hash,
        "manifest": manifest,
    }


def extract_backup_safely(archive_path: Path, data_dir: Path, db_path: Path) -> dict[str, Any]:
    """Validate and extract a backup archive into data_dir safely (guards against Zip Slip)."""
    validation = validate_backup_archive(archive_path)
    if not validation["ok"]:
        return validation

    resolved_root = data_dir.resolve()
    with zipfile.ZipFile(archive_path, "r") as zf:
        # Remove old WAL/SHM sidecars before swapping DB file
        for suffix in ("-wal", "-shm"):
            sidecar = Path(str(db_path) + suffix)
            if sidecar.exists():
                try:
                    sidecar.unlink()
                except OSError:
                    pass
        db_path.write_bytes(zf.read("clipvault.db"))

        restored_media = 0
        for member in zf.infolist():
            name = member.filename.replace("\\", "/")
            if not name.startswith(("media/images/", "media/files/")) or name.endswith("/"):
                continue
            target = (data_dir / name).resolve()
            if not str(target).startswith(str(resolved_root)):
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(member, "r") as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst)
            restored_media += 1

    return {
        "ok": True,
        "item_count": validation["item_count"],
        "restored_media": restored_media,
        "manifest": validation["manifest"],
    }
