"""Permanent SQLite vault storage for ClipVault.

Items stored here NEVER expire and are NEVER auto-deleted or capped.
Only explicit user delete actions remove records and unreferenced media files.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from .classifier import make_auto_title
from .config import MAX_FILE_BACKUP_BYTES, get_paths


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()


def format_size(num_bytes: int) -> str:
    if num_bytes < 1024:
        return f"{num_bytes} B"
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.1f} KB"
    if num_bytes < 1024 * 1024 * 1024:
        return f"{num_bytes / (1024 * 1024):.2f} MB"
    return f"{num_bytes / (1024 * 1024 * 1024):.2f} GB"


class ClipVaultDB:
    """Thread-safe permanent clipboard database with media backup management."""

    def __init__(self, data_dir: Optional[Path] = None) -> None:
        if data_dir is not None:
            self.data_dir = Path(data_dir)
            self.data_dir.mkdir(parents=True, exist_ok=True)
            self.db_path = self.data_dir / "clipvault.db"
            self.images_dir = self.data_dir / "media" / "images"
            self.files_dir = self.data_dir / "media" / "files"
            self.logs_dir = self.data_dir / "logs"
            for folder in (self.images_dir, self.files_dir, self.logs_dir):
                folder.mkdir(parents=True, exist_ok=True)
        else:
            paths = get_paths()
            self.data_dir = paths["data_dir"]
            self.db_path = paths["db_path"]
            self.images_dir = paths["images_dir"]
            self.files_dir = paths["files_dir"]
            self.logs_dir = paths["logs_dir"]

        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False, timeout=15.0)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _init_schema(self) -> None:
        with self._lock:
            cur = self._conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL;")
            cur.execute("PRAGMA synchronous=NORMAL;")
            cur.execute("PRAGMA foreign_keys=ON;")
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS items (
                    id TEXT PRIMARY KEY,
                    item_type TEXT NOT NULL,            -- 'text', 'image', 'files', 'other'
                    category TEXT NOT NULL,             -- 'text', 'code', 'url', 'email', 'json', 'color', 'image', 'files', 'other'
                    language TEXT,
                    title TEXT NOT NULL,
                    content TEXT NOT NULL DEFAULT '',
                    html_content TEXT,
                    content_hash TEXT NOT NULL,
                    byte_size INTEGER NOT NULL DEFAULT 0,
                    char_count INTEGER NOT NULL DEFAULT 0,
                    line_count INTEGER NOT NULL DEFAULT 0,
                    image_path TEXT,
                    image_width INTEGER,
                    image_height INTEGER,
                    image_mime TEXT,
                    files_json TEXT,                    -- JSON list of file descriptors + backup paths
                    formats_json TEXT,                  -- JSON list of clipboard format names
                    source_app TEXT NOT NULL DEFAULT 'Windows',
                    source_title TEXT NOT NULL DEFAULT '',
                    tags_json TEXT NOT NULL DEFAULT '[]',
                    note TEXT NOT NULL DEFAULT '',
                    pinned INTEGER NOT NULL DEFAULT 0,
                    copy_count INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL,
                    last_copied_at TEXT NOT NULL,
                    created_ts REAL NOT NULL,
                    last_copied_ts REAL NOT NULL
                );
                """
            )
            cur.execute("CREATE INDEX IF NOT EXISTS idx_items_hash ON items(content_hash);")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_items_last_ts ON items(last_copied_ts DESC);")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_items_category ON items(category);")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_items_pinned ON items(pinned);")
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                """
            )
            defaults = {
                "capture_enabled": "true",
                "backup_files": "true",
                "max_file_backup_mb": str(MAX_FILE_BACKUP_BYTES // (1024 * 1024)),
                "deduplicate_exact": "true",
                "respect_password_exclusions": "true",
                "capture_images": "true",
                "capture_files": "true",
                "capture_text": "true",
            }
            for k, v in defaults.items():
                cur.execute("INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)", (k, v))
            self._conn.commit()

    # -------------------- Settings --------------------

    def get_settings(self) -> dict[str, Any]:
        with self._lock:
            rows = self._conn.execute("SELECT key, value FROM settings").fetchall()
        raw = {r["key"]: r["value"] for r in rows}

        def as_bool(key: str, default: bool = True) -> bool:
            val = raw.get(key)
            if val is None:
                return default
            return val.lower() in ("1", "true", "yes", "on")

        try:
            max_mb = max(1, min(500, int(raw.get("max_file_backup_mb", "50"))))
        except ValueError:
            max_mb = 50

        return {
            "capture_enabled": as_bool("capture_enabled", True),
            "backup_files": as_bool("backup_files", True),
            "max_file_backup_mb": max_mb,
            "deduplicate_exact": as_bool("deduplicate_exact", True),
            "respect_password_exclusions": as_bool("respect_password_exclusions", True),
            "capture_images": as_bool("capture_images", True),
            "capture_files": as_bool("capture_files", True),
            "capture_text": as_bool("capture_text", True),
        }

    def update_settings(self, updates: dict[str, Any]) -> dict[str, Any]:
        allowed_bool = {
            "capture_enabled",
            "backup_files",
            "deduplicate_exact",
            "respect_password_exclusions",
            "capture_images",
            "capture_files",
            "capture_text",
        }
        with self._lock:
            for key, val in updates.items():
                if key in allowed_bool:
                    self._conn.execute(
                        "INSERT INTO settings(key, value) VALUES (?, ?) "
                        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                        (key, "true" if bool(val) else "false"),
                    )
                elif key == "max_file_backup_mb":
                    try:
                        clamped = max(1, min(500, int(val)))
                    except (ValueError, TypeError):
                        continue
                    self._conn.execute(
                        "INSERT INTO settings(key, value) VALUES (?, ?) "
                        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                        (key, str(clamped)),
                    )
            self._conn.commit()
        return self.get_settings()

    # -------------------- Save Items --------------------

    def save_text_item(
        self,
        text: str,
        category: str,
        language: Optional[str] = None,
        html_content: Optional[str] = None,
        source_app: str = "Windows",
        source_title: str = "",
        formats: Optional[list[str]] = None,
        custom_title: Optional[str] = None,
        tags: Optional[list[str]] = None,
        note: str = "",
    ) -> tuple[dict[str, Any], bool]:
        """Store text permanently. Returns (item_dict, is_new)."""
        content_hash = sha256_text(f"text:{text}")
        now_iso = utc_now_iso()
        now_ts = time.time()
        settings = self.get_settings()

        with self._lock:
            if settings["deduplicate_exact"]:
                existing = self._conn.execute(
                    "SELECT * FROM items WHERE content_hash = ? LIMIT 1",
                    (content_hash,),
                ).fetchone()
                if existing:
                    self._conn.execute(
                        """
                        UPDATE items
                        SET copy_count = copy_count + 1,
                            last_copied_at = ?,
                            last_copied_ts = ?,
                            source_app = CASE WHEN ? != 'Windows' THEN ? ELSE source_app END,
                            source_title = CASE WHEN ? != '' THEN ? ELSE source_title END
                        WHERE id = ?
                        """,
                        (now_iso, now_ts, source_app, source_app, source_title, source_title, existing["id"]),
                    )
                    self._conn.commit()
                    row = self._conn.execute("SELECT * FROM items WHERE id = ?", (existing["id"],)).fetchone()
                    return self._row_to_dict(row), False

            item_id = uuid.uuid4().hex
            title = (custom_title or "").strip() or make_auto_title("text", category, text)
            byte_size = len(text.encode("utf-8", errors="replace"))
            char_count = len(text)
            line_count = text.count("\n") + 1 if text else 0
            clean_tags = _normalize_tags(tags or [])

            self._conn.execute(
                """
                INSERT INTO items (
                    id, item_type, category, language, title, content, html_content,
                    content_hash, byte_size, char_count, line_count,
                    formats_json, source_app, source_title, tags_json, note,
                    pinned, copy_count, created_at, last_copied_at, created_ts, last_copied_ts
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 1, ?, ?, ?, ?)
                """,
                (
                    item_id,
                    "text",
                    category,
                    language,
                    title,
                    text,
                    html_content,
                    content_hash,
                    byte_size,
                    char_count,
                    line_count,
                    json.dumps(formats or ["CF_UNICODETEXT"]),
                    source_app or "Windows",
                    source_title or "",
                    json.dumps(clean_tags),
                    note or "",
                    now_iso,
                    now_iso,
                    now_ts,
                    now_ts,
                ),
            )
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
            return self._row_to_dict(row), True

    def save_image_item(
        self,
        image_bytes: bytes,
        ext: str = "png",
        mime_type: str = "image/png",
        width: Optional[int] = None,
        height: Optional[int] = None,
        source_app: str = "Windows",
        source_title: str = "",
        formats: Optional[list[str]] = None,
        alt_text: str = "",
    ) -> tuple[dict[str, Any], bool]:
        """Store an image permanently on disk + SQLite metadata. Returns (item_dict, is_new)."""
        digest = sha256_bytes(image_bytes)
        content_hash = sha256_text(f"image:{digest}")
        now_iso = utc_now_iso()
        now_ts = time.time()
        settings = self.get_settings()

        clean_ext = ext.lstrip(".").lower() or "png"
        if clean_ext not in ("png", "bmp", "jpg", "jpeg", "webp", "gif"):
            clean_ext = "png"
        rel_path = f"media/images/{digest}.{clean_ext}"
        abs_path = self.data_dir / rel_path
        if not abs_path.exists():
            abs_path.write_bytes(image_bytes)

        with self._lock:
            if settings["deduplicate_exact"]:
                existing = self._conn.execute(
                    "SELECT * FROM items WHERE content_hash = ? LIMIT 1",
                    (content_hash,),
                ).fetchone()
                if existing:
                    self._conn.execute(
                        """
                        UPDATE items
                        SET copy_count = copy_count + 1,
                            last_copied_at = ?,
                            last_copied_ts = ?,
                            source_app = CASE WHEN ? != 'Windows' THEN ? ELSE source_app END,
                            source_title = CASE WHEN ? != '' THEN ? ELSE source_title END
                        WHERE id = ?
                        """,
                        (now_iso, now_ts, source_app, source_app, source_title, source_title, existing["id"]),
                    )
                    self._conn.commit()
                    row = self._conn.execute("SELECT * FROM items WHERE id = ?", (existing["id"],)).fetchone()
                    return self._row_to_dict(row), False

            item_id = uuid.uuid4().hex
            dims = f"{width}×{height}" if width and height else format_size(len(image_bytes))
            title = f"Screenshot · {dims}" if source_app in ("Snipping Tool", "Snip & Sketch") else f"Image · {dims}"

            self._conn.execute(
                """
                INSERT INTO items (
                    id, item_type, category, language, title, content,
                    content_hash, byte_size, char_count, line_count,
                    image_path, image_width, image_height, image_mime,
                    formats_json, source_app, source_title, tags_json, note,
                    pinned, copy_count, created_at, last_copied_at, created_ts, last_copied_ts
                ) VALUES (?, 'image', 'image', NULL, ?, ?, ?, ?, 0, 0, ?, ?, ?, ?, ?, ?, ?, '[]', '', 0, 1, ?, ?, ?, ?)
                """,
                (
                    item_id,
                    title,
                    alt_text or "",
                    content_hash,
                    len(image_bytes),
                    rel_path,
                    width,
                    height,
                    mime_type,
                    json.dumps(formats or ["PNG"]),
                    source_app or "Windows",
                    source_title or "",
                    now_iso,
                    now_iso,
                    now_ts,
                    now_ts,
                ),
            )
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
            return self._row_to_dict(row), True

    def save_files_item(
        self,
        paths: list[str],
        source_app: str = "File Explorer",
        source_title: str = "",
        formats: Optional[list[str]] = None,
    ) -> tuple[dict[str, Any], bool]:
        """Store copied file/folder references + permanent backup copies of files within limit."""
        clean_paths = [p for p in paths if p]
        normalized_key = "|".join(sorted(p.lower() for p in clean_paths))
        content_hash = sha256_text(f"files:{normalized_key}")
        now_iso = utc_now_iso()
        now_ts = time.time()
        settings = self.get_settings()
        backup_enabled = settings["backup_files"]
        max_bytes = settings["max_file_backup_mb"] * 1024 * 1024

        with self._lock:
            if settings["deduplicate_exact"]:
                existing = self._conn.execute(
                    "SELECT * FROM items WHERE content_hash = ? LIMIT 1",
                    (content_hash,),
                ).fetchone()
                if existing:
                    self._conn.execute(
                        """
                        UPDATE items
                        SET copy_count = copy_count + 1,
                            last_copied_at = ?,
                            last_copied_ts = ?,
                            source_app = CASE WHEN ? != 'Windows' THEN ? ELSE source_app END
                        WHERE id = ?
                        """,
                        (now_iso, now_ts, source_app, source_app, existing["id"]),
                    )
                    self._conn.commit()
                    row = self._conn.execute("SELECT * FROM items WHERE id = ?", (existing["id"],)).fetchone()
                    return self._row_to_dict(row), False

        item_id = uuid.uuid4().hex
        file_entries: list[dict[str, Any]] = []
        total_size = 0
        file_names: list[str] = []

        for raw_path in clean_paths:
            p = Path(raw_path)
            name = p.name or raw_path
            file_names.append(name)
            entry: dict[str, Any] = {
                "name": name,
                "original_path": str(raw_path),
                "is_dir": False,
                "size": 0,
                "ext": p.suffix.lower(),
                "backed_up": False,
                "backup_rel_path": None,
                "backup_note": None,
                "exists_original": p.exists(),
            }
            try:
                if p.is_dir():
                    entry["is_dir"] = True
                    entry["backup_note"] = "Folder path saved (re-copy works while folder exists)"
                elif p.is_file():
                    size = p.stat().st_size
                    entry["size"] = size
                    total_size += size
                    if backup_enabled and size <= max_bytes:
                        file_hash = _sha256_file(p)
                        backup_folder = self.files_dir / file_hash[:16]
                        backup_folder.mkdir(parents=True, exist_ok=True)
                        dest = backup_folder / name
                        if not dest.exists():
                            shutil.copy2(str(p), str(dest))
                        entry["backed_up"] = True
                        entry["backup_rel_path"] = dest.relative_to(self.data_dir).as_posix()
                        entry["sha256"] = file_hash
                    elif not backup_enabled:
                        entry["backup_note"] = "File backup disabled in Settings"
                    else:
                        entry["backup_note"] = f"Exceeds {settings['max_file_backup_mb']} MB backup limit; path stored"
            except OSError as exc:
                entry["backup_note"] = f"Could not inspect file: {exc}"
            file_entries.append(entry)

        title = make_auto_title("files", "files", "", file_names)
        content_text = "\n".join(clean_paths)

        with self._lock:
            self._conn.execute(
                """
                INSERT INTO items (
                    id, item_type, category, language, title, content,
                    content_hash, byte_size, char_count, line_count,
                    files_json, formats_json, source_app, source_title, tags_json, note,
                    pinned, copy_count, created_at, last_copied_at, created_ts, last_copied_ts
                ) VALUES (?, 'files', 'files', NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '[]', '', 0, 1, ?, ?, ?, ?)
                """,
                (
                    item_id,
                    title,
                    content_text,
                    content_hash,
                    total_size,
                    len(content_text),
                    len(clean_paths),
                    json.dumps(file_entries),
                    json.dumps(formats or ["CF_HDROP"]),
                    source_app or "File Explorer",
                    source_title or "",
                    now_iso,
                    now_iso,
                    now_ts,
                    now_ts,
                ),
            )
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
            return self._row_to_dict(row), True

    # -------------------- Query & Stats --------------------

    def list_items(
        self,
        search: str = "",
        category: str = "all",
        sort: str = "newest",
        pinned_only: bool = False,
        tag: str = "",
        limit: int = 500,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []

        if pinned_only or category == "pinned":
            clauses.append("pinned = 1")
        elif category and category != "all":
            if category == "code":
                clauses.append("category IN ('code', 'json')")
            elif category == "text":
                clauses.append("category = 'text'")
            else:
                clauses.append("category = ?")
                params.append(category)

        if tag:
            clauses.append("tags_json LIKE ?")
            params.append(f'%"{tag.lower()}"%')

        if search:
            needle = f"%{search.strip()}%"
            clauses.append(
                "(title LIKE ? OR content LIKE ? OR source_app LIKE ? OR source_title LIKE ? OR note LIKE ? OR tags_json LIKE ? OR COALESCE(files_json, '') LIKE ?)"
            )
            params.extend([needle, needle, needle, needle, needle, needle, needle])

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        order_map = {
            "newest": "last_copied_ts DESC",
            "oldest": "created_ts ASC",
            "most_copied": "copy_count DESC, last_copied_ts DESC",
            "pinned_first": "pinned DESC, last_copied_ts DESC",
            "largest": "byte_size DESC, last_copied_ts DESC",
        }
        order_sql = order_map.get(sort, "last_copied_ts DESC")
        limit = max(1, min(2000, int(limit)))
        offset = max(0, int(offset))

        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM items {where_sql} ORDER BY {order_sql} LIMIT ? OFFSET ?",
                (*params, limit, offset),
            ).fetchall()
        return [self._row_to_dict(r) for r in rows]

    def get_item(self, item_id: str) -> Optional[dict[str, Any]]:
        with self._lock:
            row = self._conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
        return self._row_to_dict(row) if row else None

    def update_item(
        self,
        item_id: str,
        title: Optional[str] = None,
        note: Optional[str] = None,
        tags: Optional[list[str]] = None,
        pinned: Optional[bool] = None,
        content: Optional[str] = None,
    ) -> Optional[dict[str, Any]]:
        fields: list[str] = []
        params: list[Any] = []
        if title is not None:
            fields.append("title = ?")
            params.append(title.strip() or "Untitled Clip")
        if note is not None:
            fields.append("note = ?")
            params.append(note)
        if tags is not None:
            fields.append("tags_json = ?")
            params.append(json.dumps(_normalize_tags(tags)))
        if pinned is not None:
            fields.append("pinned = ?")
            params.append(1 if pinned else 0)
        if content is not None:
            fields.append("content = ?")
            params.append(content)
            fields.append("byte_size = ?")
            params.append(len(content.encode("utf-8", errors="replace")))
            fields.append("char_count = ?")
            params.append(len(content))
            fields.append("line_count = ?")
            params.append(content.count("\n") + 1 if content else 0)
            fields.append("content_hash = ?")
            params.append(sha256_text(f"text:{content}"))

        if not fields:
            return self.get_item(item_id)

        params.append(item_id)
        with self._lock:
            self._conn.execute(f"UPDATE items SET {', '.join(fields)} WHERE id = ?", params)
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
        return self._row_to_dict(row) if row else None

    def bump_copy_count(self, item_id: str) -> Optional[dict[str, Any]]:
        now_iso = utc_now_iso()
        now_ts = time.time()
        with self._lock:
            self._conn.execute(
                "UPDATE items SET copy_count = copy_count + 1, last_copied_at = ?, last_copied_ts = ? WHERE id = ?",
                (now_iso, now_ts, item_id),
            )
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
        return self._row_to_dict(row) if row else None

    def delete_item(self, item_id: str) -> bool:
        """Explicitly delete a single item and clean up any unreferenced media backups."""
        with self._lock:
            row = self._conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
            if not row:
                return False
            image_path = row["image_path"]
            files_json = row["files_json"]
            self._conn.execute("DELETE FROM items WHERE id = ?", (item_id,))
            self._conn.commit()

            # Remove image file if no other item references it
            if image_path:
                still_used = self._conn.execute(
                    "SELECT 1 FROM items WHERE image_path = ? LIMIT 1", (image_path,)
                ).fetchone()
                if not still_used:
                    _safe_unlink(self.data_dir / image_path)

            # Remove file backups if no other item references them
            if files_json:
                try:
                    entries = json.loads(files_json)
                except ValueError:
                    entries = []
                for entry in entries:
                    rel = entry.get("backup_rel_path")
                    if not rel:
                        continue
                    still_used = self._conn.execute(
                        "SELECT 1 FROM items WHERE files_json LIKE ? LIMIT 1", (f"%{rel}%",)
                    ).fetchone()
                    if not still_used:
                        target = self.data_dir / rel
                        _safe_unlink(target)
                        _safe_rmdir_if_empty(target.parent)
        return True

    def clear_unpinned(self) -> int:
        """Explicit user action: delete all non-pinned items while keeping pinned ones permanently."""
        with self._lock:
            ids = [r["id"] for r in self._conn.execute("SELECT id FROM items WHERE pinned = 0").fetchall()]
        deleted = 0
        for item_id in ids:
            if self.delete_item(item_id):
                deleted += 1
        return deleted

    def get_stats(self) -> dict[str, Any]:
        today_start = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        with self._lock:
            total = self._conn.execute("SELECT COUNT(*) AS c FROM items").fetchone()["c"]
            pinned = self._conn.execute("SELECT COUNT(*) AS c FROM items WHERE pinned = 1").fetchone()["c"]
            today = self._conn.execute("SELECT COUNT(*) AS c FROM items WHERE created_ts >= ?", (today_start,)).fetchone()["c"]
            total_bytes = self._conn.execute("SELECT COALESCE(SUM(byte_size), 0) AS s FROM items").fetchone()["s"]
            cat_rows = self._conn.execute("SELECT category, COUNT(*) AS c FROM items GROUP BY category").fetchall()
            tag_rows = self._conn.execute("SELECT tags_json FROM items WHERE tags_json != '[]'").fetchall()

        counts: dict[str, int] = {r["category"]: r["c"] for r in cat_rows}
        all_tags: dict[str, int] = {}
        for r in tag_rows:
            try:
                for t in json.loads(r["tags_json"]):
                    all_tags[t] = all_tags.get(t, 0) + 1
            except ValueError:
                continue

        disk_bytes = _dir_size(self.data_dir)
        return {
            "total": total,
            "pinned": pinned,
            "captured_today": today,
            "total_content_bytes": total_bytes,
            "vault_disk_bytes": disk_bytes,
            "vault_disk_human": format_size(disk_bytes),
            "data_dir": str(self.data_dir),
            "categories": {
                "all": total,
                "pinned": pinned,
                "text": counts.get("text", 0),
                "code": counts.get("code", 0) + counts.get("json", 0),
                "json": counts.get("json", 0),
                "url": counts.get("url", 0),
                "email": counts.get("email", 0),
                "color": counts.get("color", 0),
                "image": counts.get("image", 0),
                "files": counts.get("files", 0),
            },
            "tags": sorted(all_tags.items(), key=lambda x: (-x[1], x[0])),
        }

    def export_metadata(self) -> dict[str, Any]:
        items = self.list_items(limit=2000, offset=0)
        return {
            "app": "ClipVault",
            "version": 1,
            "exported_at": utc_now_iso(),
            "count": len(items),
            "items": items,
        }

    def resolve_image_path(self, item: dict[str, Any]) -> Optional[Path]:
        rel = item.get("image_path")
        if not rel:
            return None
        candidate = (self.data_dir / rel).resolve()
        if not str(candidate).startswith(str(self.data_dir.resolve())):
            return None
        return candidate if candidate.is_file() else None

    def resolve_file_paths_for_copy(self, item: dict[str, Any]) -> list[str]:
        """Return usable paths for re-copying files (original if present, else vault backup)."""
        usable: list[str] = []
        for entry in item.get("files") or []:
            orig = entry.get("original_path")
            if orig and os.path.exists(orig):
                usable.append(orig)
                continue
            rel = entry.get("backup_rel_path")
            if rel:
                backup = self.data_dir / rel
                if backup.is_file():
                    usable.append(str(backup))
        return usable

    def _row_to_dict(self, row: sqlite3.Row) -> dict[str, Any]:
        try:
            files = json.loads(row["files_json"]) if row["files_json"] else []
        except ValueError:
            files = []
        # Update live existence status for each file entry
        for entry in files:
            orig = entry.get("original_path")
            entry["exists_original"] = bool(orig and os.path.exists(orig))
            rel = entry.get("backup_rel_path")
            entry["exists_backup"] = bool(rel and (self.data_dir / rel).is_file())

        try:
            formats = json.loads(row["formats_json"]) if row["formats_json"] else []
        except ValueError:
            formats = []
        try:
            tags = json.loads(row["tags_json"]) if row["tags_json"] else []
        except ValueError:
            tags = []

        return {
            "id": row["id"],
            "item_type": row["item_type"],
            "category": row["category"],
            "language": row["language"],
            "title": row["title"],
            "content": row["content"],
            "html_content": row["html_content"],
            "byte_size": row["byte_size"],
            "size_human": format_size(row["byte_size"]),
            "char_count": row["char_count"],
            "line_count": row["line_count"],
            "image_path": row["image_path"],
            "image_url": f"/api/items/{row['id']}/image" if row["image_path"] else None,
            "image_width": row["image_width"],
            "image_height": row["image_height"],
            "image_mime": row["image_mime"],
            "files": files,
            "formats": formats,
            "source_app": row["source_app"],
            "source_title": row["source_title"],
            "tags": tags,
            "note": row["note"],
            "pinned": bool(row["pinned"]),
            "copy_count": row["copy_count"],
            "created_at": row["created_at"],
            "last_copied_at": row["last_copied_at"],
            "created_ts": row["created_ts"],
            "last_copied_ts": row["last_copied_ts"],
        }


def _normalize_tags(tags: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for raw in tags:
        clean = str(raw).strip().lower().lstrip("#")
        if clean and clean not in seen:
            seen.add(clean)
            out.append(clean[:32])
    return out


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _safe_unlink(path: Path) -> None:
    try:
        if path.is_file():
            path.unlink()
    except OSError:
        pass


def _safe_rmdir_if_empty(path: Path) -> None:
    try:
        if path.is_dir() and not any(path.iterdir()):
            path.rmdir()
    except OSError:
        pass


def _dir_size(path: Path) -> int:
    total = 0
    for root, _, files in os.walk(path):
        for fname in files:
            try:
                total += os.path.getsize(os.path.join(root, fname))
            except OSError:
                continue
    return total
