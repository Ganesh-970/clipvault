"""Permanent SQLite vault storage for ClipVault 2.0.

Key guarantees:
- Backward-compatible automatic migration from v1.0.x databases (never drops user data).
- Items are permanent by default (retention_days=0, max_items=0); auto-cleanup runs ONLY
  when explicitly configured by the user.
- Supports favorites, pin/unpin, custom collections, tags, bulk ops, OCR text,
  sensitive-data metadata, optional AES-256-GCM encryption at rest, FTS5 search,
  ZIP backup/restore, integrity checks, and graceful recovery from corrupted DB files.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from .backup import create_backup_archive, extract_backup_safely, list_backups
from .classifier import make_auto_title, parse_url_preview
from .config import (
    DEFAULT_EXCLUDED_APPS,
    DEFAULT_HOTKEYS,
    DEFAULT_OLLAMA_URL,
    MAX_FILE_BACKUP_BYTES,
    get_paths,
)
from .crypto import VaultCrypto, is_encrypted_value
from .migrations import (
    LATEST_SCHEMA_VERSION,
    check_integrity,
    ensure_fts_table,
    has_fts5,
    quarantine_corrupt_db,
    run_migrations,
)
from .privacy import detect_sensitive_data, mask_sensitive_preview, normalize_excluded_apps
from .thumbnails import ThumbnailCache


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


def _make_fts_query(raw: str) -> str:
    """Turn arbitrary user search text into a safe FTS5 prefix query."""
    tokens = re.findall(r"[\w]+", raw, flags=re.UNICODE)
    if not tokens:
        return ""
    return " AND ".join(f'"{t}"*' for t in tokens[:10])


class ClipVaultDB:
    """Thread-safe permanent clipboard database with migrations, encryption, FTS5, and backups."""

    def __init__(self, data_dir: Optional[Path] = None) -> None:
        paths = get_paths(data_dir)
        self.data_dir = paths["data_dir"]
        self.db_path = paths["db_path"]
        self.images_dir = paths["images_dir"]
        self.files_dir = paths["files_dir"]
        self.thumbs_dir = paths["thumbs_dir"]
        self.backups_dir = paths["backups_dir"]
        self.logs_dir = paths["logs_dir"]

        self.crypto = VaultCrypto()
        self.thumbs = ThumbnailCache(self.thumbs_dir)
        self._lock = threading.RLock()
        self._fts5_enabled = False
        self.recovery_notice: Optional[str] = None
        self.migration_info: dict[str, Any] = {}

        self._conn = self._open_and_initialize()

    def _open_and_initialize(self) -> sqlite3.Connection:
        try:
            conn = sqlite3.connect(str(self.db_path), check_same_thread=False, timeout=15.0)
            conn.row_factory = sqlite3.Row
            integrity = check_integrity(conn)
            if not integrity["ok"]:
                conn.close()
                raise sqlite3.DatabaseError(f"Integrity check failed: {integrity['integrity']}")
        except sqlite3.DatabaseError as exc:
            quarantined = quarantine_corrupt_db(self.db_path, self.backups_dir)
            self.recovery_notice = (
                f"Detected a corrupted database ({exc}). Moved the original safely to "
                f"'{quarantined.name}' and initialized a clean ClipVault 2.0 database."
            )
            conn = sqlite3.connect(str(self.db_path), check_same_thread=False, timeout=15.0)
            conn.row_factory = sqlite3.Row

        self.migration_info = run_migrations(conn, self.db_path, self.backups_dir)
        self._fts5_enabled = bool(self.migration_info.get("fts5_available"))
        self._conn = conn
        self._seed_default_settings()

        # Load encryption metadata (salt + verifier only — never a stored key!)
        row = self._conn.execute("SELECT value FROM settings WHERE key = 'encryption_config'").fetchone()
        self.crypto.load_config(row["value"] if row else None)

        # Ensure FTS5 index is populated after upgrading a v1 database
        if self._fts5_enabled:
            self._ensure_fts_populated()
        return conn

    def _seed_default_settings(self) -> None:
        defaults = {
            "capture_enabled": "true",
            "private_mode": "false",
            "backup_files": "true",
            "max_file_backup_mb": str(MAX_FILE_BACKUP_BYTES // (1024 * 1024)),
            "deduplicate_exact": "true",
            "respect_password_exclusions": "true",
            "capture_images": "true",
            "capture_files": "true",
            "capture_text": "true",
            "mask_sensitive": "true",
            "excluded_apps_json": json.dumps(DEFAULT_EXCLUDED_APPS),
            # Retention defaults: 0 = NEVER auto-delete (permanent forever!)
            "retention_days": "0",
            "max_items": "0",
            "keep_pinned_on_cleanup": "true",
            "keep_favorites_on_cleanup": "true",
            # OCR (optional local Tesseract)
            "ocr_auto_enabled": "false",
            "ocr_tesseract_path": "",
            "ocr_lang": "eng",
            # AI (optional local Ollama first; external disabled by default)
            "ai_enabled": "true",
            "ai_endpoint": DEFAULT_OLLAMA_URL,
            "ai_model": "",
            "ai_allow_external": "false",
            # UI Theme
            "theme": "dark",
            # Global shortcuts
            "hotkeys_enabled": "true",
            "hotkeys_json": json.dumps(DEFAULT_HOTKEYS),
            # Future sync prep identity
            "local_device_id": uuid.uuid4().hex[:16],
            "local_device_name": os.environ.get("COMPUTERNAME") or "Windows PC",
            "sync_enabled": "false",
            "sync_mode": "disabled",  # disabled | lan_wifi (future) | remote (future)
        }
        with self._lock:
            for k, v in defaults.items():
                self._conn.execute("INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)", (k, v))
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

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

        def as_int(key: str, default: int, lo: int, hi: int) -> int:
            try:
                return max(lo, min(hi, int(raw.get(key, str(default)))))
            except ValueError:
                return default

        try:
            excluded = normalize_excluded_apps(json.loads(raw.get("excluded_apps_json", "[]")))
        except ValueError:
            excluded = list(DEFAULT_EXCLUDED_APPS)

        try:
            hotkeys = {**DEFAULT_HOTKEYS, **json.loads(raw.get("hotkeys_json", "{}"))}
        except ValueError:
            hotkeys = dict(DEFAULT_HOTKEYS)

        theme = raw.get("theme", "dark")
        if theme not in ("dark", "light"):
            theme = "dark"

        return {
            "capture_enabled": as_bool("capture_enabled", True),
            "private_mode": as_bool("private_mode", False),
            "backup_files": as_bool("backup_files", True),
            "max_file_backup_mb": as_int("max_file_backup_mb", MAX_FILE_BACKUP_BYTES // (1024 * 1024), 1, 500),
            "deduplicate_exact": as_bool("deduplicate_exact", True),
            "respect_password_exclusions": as_bool("respect_password_exclusions", True),
            "capture_images": as_bool("capture_images", True),
            "capture_files": as_bool("capture_files", True),
            "capture_text": as_bool("capture_text", True),
            "mask_sensitive": as_bool("mask_sensitive", True),
            "excluded_apps": excluded,
            "retention_days": as_int("retention_days", 0, 0, 3650),
            "max_items": as_int("max_items", 0, 0, 100000),
            "keep_pinned_on_cleanup": as_bool("keep_pinned_on_cleanup", True),
            "keep_favorites_on_cleanup": as_bool("keep_favorites_on_cleanup", True),
            "ocr_auto_enabled": as_bool("ocr_auto_enabled", False),
            "ocr_tesseract_path": raw.get("ocr_tesseract_path", ""),
            "ocr_lang": raw.get("ocr_lang", "eng"),
            "ai_enabled": as_bool("ai_enabled", True),
            "ai_endpoint": raw.get("ai_endpoint", DEFAULT_OLLAMA_URL),
            "ai_model": raw.get("ai_model", ""),
            "ai_allow_external": as_bool("ai_allow_external", False),
            "theme": theme,
            "hotkeys_enabled": as_bool("hotkeys_enabled", True),
            "hotkeys": hotkeys,
            "local_device_id": raw.get("local_device_id", ""),
            "local_device_name": raw.get("local_device_name", "Windows PC"),
            "sync_enabled": False,  # Architecture-ready only until Android client ships
            "sync_mode": raw.get("sync_mode", "disabled"),
            "encryption": self.crypto.status(),
        }

    def update_settings(self, updates: dict[str, Any]) -> dict[str, Any]:
        allowed_bool = {
            "capture_enabled",
            "private_mode",
            "backup_files",
            "deduplicate_exact",
            "respect_password_exclusions",
            "capture_images",
            "capture_files",
            "capture_text",
            "mask_sensitive",
            "keep_pinned_on_cleanup",
            "keep_favorites_on_cleanup",
            "ocr_auto_enabled",
            "ai_enabled",
            "ai_allow_external",
            "hotkeys_enabled",
        }
        int_bounds = {
            "max_file_backup_mb": (1, 500),
            "retention_days": (0, 3650),
            "max_items": (0, 100000),
        }
        str_keys = {"ocr_tesseract_path", "ocr_lang", "ai_endpoint", "ai_model", "local_device_name"}

        with self._lock:
            for key, val in updates.items():
                if key in allowed_bool:
                    self._set_setting(key, "true" if bool(val) else "false")
                elif key in int_bounds:
                    lo, hi = int_bounds[key]
                    try:
                        clamped = max(lo, min(hi, int(val)))
                    except (ValueError, TypeError):
                        continue
                    self._set_setting(key, str(clamped))
                elif key in str_keys:
                    self._set_setting(key, str(val or "").strip()[:500])
                elif key == "theme" and val in ("dark", "light"):
                    self._set_setting("theme", str(val))
                elif key == "excluded_apps" and isinstance(val, list):
                    self._set_setting("excluded_apps_json", json.dumps(normalize_excluded_apps(val)))
                elif key == "hotkeys" and isinstance(val, dict):
                    merged = {**DEFAULT_HOTKEYS}
                    for hk_name, hk_val in val.items():
                        if hk_name in DEFAULT_HOTKEYS:
                            merged[hk_name] = str(hk_val or "").strip()[:64]
                    self._set_setting("hotkeys_json", json.dumps(merged))
            self._conn.commit()
        return self.get_settings()

    def _set_setting(self, key: str, value: str) -> None:
        self._conn.execute(
            "INSERT INTO settings(key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )

    # -------------------- Encryption Controls --------------------

    def enable_encryption(self, passphrase: str) -> dict[str, Any]:
        """Enable optional AES-256-GCM encryption and encrypt existing plaintext text rows."""
        if not self.crypto.available:
            raise RuntimeError("Install 'cryptography' package to enable vault encryption.")
        if self.crypto.is_enabled:
            raise ValueError("Vault encryption is already enabled.")
        key, cfg_json = self.crypto.enable(passphrase)
        with self._lock:
            self._set_setting("encryption_config", cfg_json)
            rows = self._conn.execute("SELECT id, content, html_content, note, ocr_text FROM items").fetchall()
            for r in rows:
                c_enc, c_flag = self.crypto.encrypt_if_enabled(r["content"])
                h_enc, _ = self.crypto.encrypt_if_enabled(r["html_content"])
                n_enc, n_flag = self.crypto.encrypt_if_enabled(r["note"])
                o_enc, o_flag = self.crypto.encrypt_if_enabled(r["ocr_text"])
                is_enc = 1 if (c_flag or n_flag or o_flag) else 0
                self._conn.execute(
                    "UPDATE items SET content=?, html_content=?, note=?, ocr_text=?, is_encrypted=? WHERE id=?",
                    (c_enc, h_enc, n_enc, o_enc, is_enc, r["id"]),
                )
            # Clear plaintext FTS index when encrypted so secrets are not leaked via FTS!
            if self._fts5_enabled:
                self._conn.execute("DELETE FROM items_fts")
            self._conn.commit()
        return self.crypto.status()

    def disable_encryption(self, passphrase: str) -> dict[str, Any]:
        """Decrypt all records back to plaintext and turn off optional encryption."""
        if not self.crypto.is_enabled:
            return self.crypto.status()
        if not self.crypto.unlock(passphrase):
            raise ValueError("Incorrect passphrase.")
        with self._lock:
            rows = self._conn.execute("SELECT id, content, html_content, note, ocr_text FROM items").fetchall()
            for r in rows:
                self._conn.execute(
                    "UPDATE items SET content=?, html_content=?, note=?, ocr_text=?, is_encrypted=0 WHERE id=?",
                    (
                        self.crypto.decrypt_if_needed(r["content"]),
                        self.crypto.decrypt_if_needed(r["html_content"]),
                        self.crypto.decrypt_if_needed(r["note"]),
                        self.crypto.decrypt_if_needed(r["ocr_text"]),
                        r["id"],
                    ),
                )
            cfg_json = self.crypto.disable()
            self._set_setting("encryption_config", cfg_json)
            self._conn.commit()
        if self._fts5_enabled:
            self.rebuild_fts_index()
        return self.crypto.status()

    def unlock_vault(self, passphrase: str) -> bool:
        return self.crypto.unlock(passphrase)

    def lock_vault(self) -> None:
        self.crypto.lock()

    # -------------------- Collections --------------------

    def list_collections(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT c.*,
                       (SELECT COUNT(*) FROM items i WHERE i.collection_id = c.id AND i.is_deleted = 0) AS item_count
                FROM collections c
                ORDER BY c.name COLLATE NOCASE ASC
                """
            ).fetchall()
        return [
            {
                "id": r["id"],
                "name": r["name"],
                "color": r["color"],
                "icon": r["icon"],
                "description": r["description"],
                "item_count": int(r["item_count"]),
                "created_at": r["created_at"],
                "created_ts": r["created_ts"],
            }
            for r in rows
        ]

    def create_collection(
        self,
        name: str,
        color: str = "#0ea5e9",
        icon: str = "◈",
        description: str = "",
    ) -> dict[str, Any]:
        clean_name = (name or "").strip()[:60]
        if not clean_name:
            raise ValueError("Collection name cannot be empty.")
        cid = uuid.uuid4().hex[:16]
        now_iso = utc_now_iso()
        now_ts = time.time()
        with self._lock:
            try:
                self._conn.execute(
                    """
                    INSERT INTO collections(id, name, color, icon, description, created_at, created_ts)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (cid, clean_name, (color or "#0ea5e9")[:24], (icon or "◈")[:8], (description or "")[:240], now_iso, now_ts),
                )
                self._conn.commit()
            except sqlite3.IntegrityError as exc:
                raise ValueError(f'Collection "{clean_name}" already exists.') from exc
        return {
            "id": cid,
            "name": clean_name,
            "color": color,
            "icon": icon,
            "description": description,
            "item_count": 0,
            "created_at": now_iso,
            "created_ts": now_ts,
        }

    def update_collection(
        self,
        collection_id: str,
        name: Optional[str] = None,
        color: Optional[str] = None,
        icon: Optional[str] = None,
        description: Optional[str] = None,
    ) -> Optional[dict[str, Any]]:
        fields: list[str] = []
        params: list[Any] = []
        if name is not None:
            clean = name.strip()[:60]
            if not clean:
                raise ValueError("Collection name cannot be empty.")
            fields.append("name = ?")
            params.append(clean)
        if color is not None:
            fields.append("color = ?")
            params.append(color[:24])
        if icon is not None:
            fields.append("icon = ?")
            params.append(icon[:8])
        if description is not None:
            fields.append("description = ?")
            params.append(description[:240])
        if not fields:
            return next((c for c in self.list_collections() if c["id"] == collection_id), None)
        params.append(collection_id)
        with self._lock:
            try:
                self._conn.execute(f"UPDATE collections SET {', '.join(fields)} WHERE id = ?", params)
                self._conn.commit()
            except sqlite3.IntegrityError as exc:
                raise ValueError("A collection with that name already exists.") from exc
        if self._fts5_enabled and not self.crypto.is_enabled:
            self.rebuild_fts_index()
        return next((c for c in self.list_collections() if c["id"] == collection_id), None)

    def delete_collection(self, collection_id: str) -> bool:
        """Delete collection only; items stay permanently preserved (unassigned)."""
        with self._lock:
            row = self._conn.execute("SELECT id FROM collections WHERE id = ?", (collection_id,)).fetchone()
            if not row:
                return False
            self._conn.execute("UPDATE items SET collection_id = NULL WHERE collection_id = ?", (collection_id,))
            self._conn.execute("DELETE FROM collections WHERE id = ?", (collection_id,))
            self._conn.commit()
        if self._fts5_enabled and not self.crypto.is_enabled:
            self.rebuild_fts_index()
        return True

    # -------------------- Save Items --------------------

    def _prepare_encrypted(self, text: Optional[str]) -> tuple[Optional[str], bool]:
        if not self.crypto.is_enabled:
            return text, False
        if not self.crypto.is_unlocked:
            # Store encrypted only when unlocked; caller handles locked state cleanly
            raise RuntimeError("Vault is locked. Unlock ClipVault before saving new items.")
        return self.crypto.encrypt_if_enabled(text)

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
        collection_id: Optional[str] = None,
        favorite: bool = False,
    ) -> tuple[dict[str, Any], bool]:
        """Store text permanently. Returns (item_dict, is_new)."""
        content_hash = sha256_text(f"text:{text}")
        now_iso = utc_now_iso()
        now_ts = time.time()
        settings = self.get_settings()
        is_sens, sens_kinds = detect_sensitive_data(text)

        with self._lock:
            if settings["deduplicate_exact"]:
                existing = self._conn.execute(
                    "SELECT * FROM items WHERE content_hash = ? AND is_deleted = 0 LIMIT 1",
                    (content_hash,),
                ).fetchone()
                if existing:
                    self._conn.execute(
                        """
                        UPDATE items
                        SET copy_count = copy_count + 1,
                            last_copied_at = ?,
                            last_copied_ts = ?,
                            updated_at = ?,
                            updated_ts = ?,
                            source_app = CASE WHEN ? != 'Windows' THEN ? ELSE source_app END,
                            source_title = CASE WHEN ? != '' THEN ? ELSE source_title END
                        WHERE id = ?
                        """,
                        (now_iso, now_ts, now_iso, now_ts, source_app, source_app, source_title, source_title, existing["id"]),
                    )
                    self._conn.commit()
                    row = self._conn.execute("SELECT * FROM items WHERE id = ?", (existing["id"],)).fetchone()
                    return self._row_to_dict(row), False

            item_id = uuid.uuid4().hex
            # Avoid putting secret values verbatim into searchable title when sensitive!
            if custom_title and custom_title.strip():
                title = custom_title.strip()
            elif is_sens:
                label = sens_kinds[0].replace("_", " ").upper() if sens_kinds else "SENSITIVE"
                title = f"Protected {label}"
            else:
                title = make_auto_title("text", category, text)

            byte_size = len(text.encode("utf-8", errors="replace"))
            char_count = len(text)
            line_count = text.count("\n") + 1 if text else 0
            clean_tags = _normalize_tags(tags or [])

            stored_content, c_enc = self._prepare_encrypted(text)
            stored_html, _ = self._prepare_encrypted(html_content)
            stored_note, n_enc = self._prepare_encrypted(note or "")
            is_enc = 1 if (c_enc or n_enc) else 0

            self._conn.execute(
                """
                INSERT INTO items (
                    id, item_type, category, language, title, content, html_content,
                    content_hash, byte_size, char_count, line_count,
                    formats_json, source_app, source_title, tags_json, note,
                    pinned, favorite, collection_id,
                    is_sensitive, sensitive_kinds_json, is_encrypted,
                    copy_count, created_at, last_copied_at, created_ts, last_copied_ts,
                    updated_at, updated_ts, device_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    item_id,
                    "text",
                    category,
                    language,
                    title,
                    stored_content or "",
                    stored_html,
                    content_hash,
                    byte_size,
                    char_count,
                    line_count,
                    json.dumps(formats or ["CF_UNICODETEXT"]),
                    source_app or "Windows",
                    source_title or "",
                    json.dumps(clean_tags),
                    stored_note or "",
                    1 if favorite else 0,
                    collection_id or None,
                    1 if is_sens else 0,
                    json.dumps(sens_kinds),
                    is_enc,
                    now_iso,
                    now_iso,
                    now_ts,
                    now_ts,
                    now_iso,
                    now_ts,
                    settings["local_device_id"],
                ),
            )
            self._conn.commit()
            if self._fts5_enabled and not self.crypto.is_enabled:
                self._upsert_fts(item_id)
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
        is_screenshot: bool = False,
    ) -> tuple[dict[str, Any], bool]:
        """Store an image permanently on disk + cached thumbnail + SQLite metadata."""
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

        # Build thumbnail lazily (never blocks or breaks save if Pillow unavailable)
        thumb_rel: Optional[str] = None
        thumb_path = self.thumbs.get_or_create(abs_path)
        if thumb_path:
            thumb_rel = thumb_path.relative_to(self.data_dir).as_posix()

        with self._lock:
            if settings["deduplicate_exact"]:
                existing = self._conn.execute(
                    "SELECT * FROM items WHERE content_hash = ? AND is_deleted = 0 LIMIT 1",
                    (content_hash,),
                ).fetchone()
                if existing:
                    self._conn.execute(
                        """
                        UPDATE items
                        SET copy_count = copy_count + 1,
                            last_copied_at = ?,
                            last_copied_ts = ?,
                            updated_at = ?,
                            updated_ts = ?,
                            source_app = CASE WHEN ? != 'Windows' THEN ? ELSE source_app END,
                            source_title = CASE WHEN ? != '' THEN ? ELSE source_title END
                        WHERE id = ?
                        """,
                        (now_iso, now_ts, now_iso, now_ts, source_app, source_app, source_title, source_title, existing["id"]),
                    )
                    self._conn.commit()
                    row = self._conn.execute("SELECT * FROM items WHERE id = ?", (existing["id"],)).fetchone()
                    return self._row_to_dict(row), False

            item_id = uuid.uuid4().hex
            dims = f"{width}×{height}" if width and height else format_size(len(image_bytes))
            title = f"Screenshot · {dims}" if is_screenshot else f"Image · {dims}"
            stored_alt, c_enc = self._prepare_encrypted(alt_text or "")

            self._conn.execute(
                """
                INSERT INTO items (
                    id, item_type, category, language, title, content,
                    content_hash, byte_size, char_count, line_count,
                    image_path, thumb_path, image_width, image_height, image_mime,
                    is_screenshot, is_encrypted,
                    formats_json, source_app, source_title, tags_json, note,
                    pinned, favorite, copy_count, created_at, last_copied_at, created_ts, last_copied_ts,
                    updated_at, updated_ts, device_id
                ) VALUES (?, 'image', 'image', NULL, ?, ?, ?, ?, 0, 0, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '[]', '', 0, 0, 1, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    item_id,
                    title,
                    stored_alt or "",
                    content_hash,
                    len(image_bytes),
                    rel_path,
                    thumb_rel,
                    width,
                    height,
                    mime_type,
                    1 if is_screenshot else 0,
                    1 if c_enc else 0,
                    json.dumps(formats or ["PNG"]),
                    source_app or "Windows",
                    source_title or "",
                    now_iso,
                    now_iso,
                    now_ts,
                    now_ts,
                    now_iso,
                    now_ts,
                    settings["local_device_id"],
                ),
            )
            self._conn.commit()
            if self._fts5_enabled and not self.crypto.is_enabled:
                self._upsert_fts(item_id)
            row = self._conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
            return self._row_to_dict(row), True

    def save_files_item(
        self,
        paths: list[str],
        source_app: str = "File Explorer",
        source_title: str = "",
        formats: Optional[list[str]] = None,
    ) -> tuple[dict[str, Any], bool]:
        """Store copied file/folder references + permanent backup copies within limit."""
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
                    "SELECT * FROM items WHERE content_hash = ? AND is_deleted = 0 LIMIT 1",
                    (content_hash,),
                ).fetchone()
                if existing:
                    self._conn.execute(
                        """
                        UPDATE items
                        SET copy_count = copy_count + 1,
                            last_copied_at = ?,
                            last_copied_ts = ?,
                            updated_at = ?,
                            updated_ts = ?,
                            source_app = CASE WHEN ? != 'Windows' THEN ? ELSE source_app END
                        WHERE id = ?
                        """,
                        (now_iso, now_ts, now_iso, now_ts, source_app, source_app, existing["id"]),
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
        stored_content, c_enc = self._prepare_encrypted(content_text)

        with self._lock:
            self._conn.execute(
                """
                INSERT INTO items (
                    id, item_type, category, language, title, content,
                    content_hash, byte_size, char_count, line_count,
                    files_json, formats_json, source_app, source_title, tags_json, note,
                    pinned, favorite, is_encrypted,
                    copy_count, created_at, last_copied_at, created_ts, last_copied_ts,
                    updated_at, updated_ts, device_id
                ) VALUES (?, 'files', 'files', NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '[]', '', 0, 0, ?, 1, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    item_id,
                    title,
                    stored_content or "",
                    content_hash,
                    total_size,
                    len(content_text),
                    len(clean_paths),
                    json.dumps(file_entries),
                    json.dumps(formats or ["CF_HDROP"]),
                    source_app or "File Explorer",
                    source_title or "",
                    1 if c_enc else 0,
                    now_iso,
                    now_iso,
                    now_ts,
                    now_ts,
                    now_iso,
                    now_ts,
                    settings["local_device_id"],
                ),
            )
            self._conn.commit()
            if self._fts5_enabled and not self.crypto.is_enabled:
                self._upsert_fts(item_id)
            row = self._conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
            return self._row_to_dict(row), True

    # -------------------- FTS5 Search Sync --------------------

    def _ensure_fts_populated(self) -> None:
        if not self._fts5_enabled or self.crypto.is_enabled:
            return
        with self._lock:
            fts_count = int(self._conn.execute("SELECT COUNT(*) FROM items_fts").fetchone()[0])
            item_count = int(self._conn.execute("SELECT COUNT(*) FROM items WHERE is_deleted = 0").fetchone()[0])
        if item_count > 0 and fts_count == 0:
            self.rebuild_fts_index()

    def rebuild_fts_index(self) -> None:
        if not self._fts5_enabled or self.crypto.is_enabled:
            return
        with self._lock:
            ensure_fts_table(self._conn)
            self._conn.execute("DELETE FROM items_fts")
            ids = [r["id"] for r in self._conn.execute("SELECT id FROM items WHERE is_deleted = 0").fetchall()]
            for item_id in ids:
                self._upsert_fts(item_id, commit=False)
            self._conn.commit()

    def _upsert_fts(self, item_id: str, commit: bool = True) -> None:
        if not self._fts5_enabled or self.crypto.is_enabled:
            return
        row = self._conn.execute(
            """
            SELECT i.id, i.title, i.content, i.ocr_text, i.note, i.tags_json, i.source_app, i.files_json,
                   COALESCE(c.name, '') AS collection_name
            FROM items i
            LEFT JOIN collections c ON c.id = i.collection_id
            WHERE i.id = ? AND i.is_deleted = 0
            """,
            (item_id,),
        ).fetchone()
        self._conn.execute("DELETE FROM items_fts WHERE item_id = ?", (item_id,))
        if not row:
            if commit:
                self._conn.commit()
            return
        try:
            tags_text = " ".join(json.loads(row["tags_json"] or "[]"))
        except ValueError:
            tags_text = ""
        files_text = ""
        if row["files_json"]:
            try:
                files = json.loads(row["files_json"])
                files_text = " ".join(f"{f.get('name', '')} {f.get('original_path', '')}" for f in files)
            except ValueError:
                pass
        self._conn.execute(
            """
            INSERT INTO items_fts(item_id, title, content, ocr_text, note, tags, source_app, files_text, collection_name)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                row["id"],
                row["title"] or "",
                row["content"] or "",
                row["ocr_text"] or "",
                row["note"] or "",
                tags_text,
                row["source_app"] or "",
                files_text,
                row["collection_name"] or "",
            ),
        )
        if commit:
            self._conn.commit()

    def _delete_fts(self, item_id: str) -> None:
        if not self._fts5_enabled:
            return
        self._conn.execute("DELETE FROM items_fts WHERE item_id = ?", (item_id,))

    # -------------------- Query, Advanced Search & Stats --------------------

    def search_items(
        self,
        search: str = "",
        category: str = "all",
        sort: str = "newest",
        pinned_only: bool = False,
        favorite_only: bool = False,
        sensitive_only: bool = False,
        collection_id: str = "",
        tag: str = "",
        date_range: str = "",
        date_from: Optional[float] = None,
        date_to: Optional[float] = None,
        limit: int = 200,
        offset: int = 0,
    ) -> dict[str, Any]:
        """Advanced indexed search returning {items, count, total_matching, has_more}."""
        clauses: list[str] = ["i.is_deleted = 0"]
        params: list[Any] = []

        if pinned_only or category == "pinned":
            clauses.append("i.pinned = 1")
        elif favorite_only or category == "favorites":
            clauses.append("i.favorite = 1")
        elif sensitive_only or category == "sensitive":
            clauses.append("i.is_sensitive = 1")
        elif category and category != "all":
            if category == "code":
                clauses.append("i.category IN ('code', 'json')")
            elif category == "screenshots":
                clauses.append("i.item_type = 'image' AND i.is_screenshot = 1")
            elif category == "files":
                clauses.append("i.category IN ('files', 'file_path')")
            elif category == "text":
                clauses.append("i.category = 'text'")
            else:
                clauses.append("i.category = ?")
                params.append(category)

        if collection_id:
            if collection_id == "none":
                clauses.append("i.collection_id IS NULL")
            else:
                clauses.append("i.collection_id = ?")
                params.append(collection_id)

        if tag:
            clauses.append("i.tags_json LIKE ?")
            params.append(f'%"{tag.lower()}"%')

        # Date filtering
        now_dt = datetime.now()
        if date_range == "today":
            date_from = now_dt.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        elif date_range == "7d":
            date_from = time.time() - 7 * 86400
        elif date_range == "30d":
            date_from = time.time() - 30 * 86400
        elif date_range == "90d":
            date_from = time.time() - 90 * 86400

        if date_from is not None:
            clauses.append("i.last_copied_ts >= ?")
            params.append(float(date_from))
        if date_to is not None:
            clauses.append("i.last_copied_ts <= ?")
            params.append(float(date_to))

        clean_search = search.strip()
        join_fts = False
        if clean_search:
            # Use FTS5 when available and vault is not encrypted; fallback to LIKE otherwise
            fts_query = _make_fts_query(clean_search)
            if self._fts5_enabled and not self.crypto.is_enabled and fts_query:
                join_fts = True
                clauses.append("items_fts MATCH ?")
                params.append(fts_query)
            else:
                needle = f"%{clean_search}%"
                clauses.append(
                    "("
                    "i.title LIKE ? OR i.content LIKE ? OR i.ocr_text LIKE ? OR "
                    "i.source_app LIKE ? OR i.source_title LIKE ? OR i.note LIKE ? OR "
                    "i.tags_json LIKE ? OR COALESCE(i.files_json, '') LIKE ? OR "
                    "COALESCE(c.name, '') LIKE ?"
                    ")"
                )
                params.extend([needle] * 9)

        where_sql = f"WHERE {' AND '.join(clauses)}"
        from_sql = (
            "FROM items i "
            "LEFT JOIN collections c ON c.id = i.collection_id "
            + ("INNER JOIN items_fts ON items_fts.item_id = i.id " if join_fts else "")
        )

        order_map = {
            "newest": "i.last_copied_ts DESC",
            "oldest": "i.created_ts ASC",
            "most_copied": "i.copy_count DESC, i.last_copied_ts DESC",
            "pinned_first": "i.pinned DESC, i.favorite DESC, i.last_copied_ts DESC",
            "favorites_first": "i.favorite DESC, i.last_copied_ts DESC",
            "largest": "i.byte_size DESC, i.last_copied_ts DESC",
        }
        order_sql = order_map.get(sort, "i.last_copied_ts DESC")
        limit = max(1, min(2000, int(limit)))
        offset = max(0, int(offset))

        with self._lock:
            try:
                total_matching = int(
                    self._conn.execute(f"SELECT COUNT(*) {from_sql} {where_sql}", params).fetchone()[0]
                )
                rows = self._conn.execute(
                    f"SELECT i.*, COALESCE(c.name, '') AS collection_name, c.color AS collection_color "
                    f"{from_sql} {where_sql} ORDER BY {order_sql} LIMIT ? OFFSET ?",
                    (*params, limit, offset),
                ).fetchall()
            except sqlite3.OperationalError:
                # Safe fallback if user entered unusual FTS syntax
                if not join_fts:
                    raise
                return self._fallback_like_search(
                    clean_search, category, sort, pinned_only, favorite_only,
                    sensitive_only, collection_id, tag, date_from, date_to, limit, offset
                )

        items = [self._row_to_dict(r) for r in rows]
        return {
            "items": items,
            "count": len(items),
            "total_matching": total_matching,
            "has_more": (offset + len(items)) < total_matching,
            "offset": offset,
            "limit": limit,
            "fts_used": join_fts,
        }

    def _fallback_like_search(
        self,
        clean_search: str,
        category: str,
        sort: str,
        pinned_only: bool,
        favorite_only: bool,
        sensitive_only: bool,
        collection_id: str,
        tag: str,
        date_from: Optional[float],
        date_to: Optional[float],
        limit: int,
        offset: int,
    ) -> dict[str, Any]:
        orig = self._fts5_enabled
        self._fts5_enabled = False
        try:
            return self.search_items(
                search=clean_search,
                category=category,
                sort=sort,
                pinned_only=pinned_only,
                favorite_only=favorite_only,
                sensitive_only=sensitive_only,
                collection_id=collection_id,
                tag=tag,
                date_from=date_from,
                date_to=date_to,
                limit=limit,
                offset=offset,
            )
        finally:
            self._fts5_enabled = orig

    def list_items(
        self,
        search: str = "",
        category: str = "all",
        sort: str = "newest",
        pinned_only: bool = False,
        tag: str = "",
        limit: int = 500,
        offset: int = 0,
        **kwargs: Any,
    ) -> list[dict[str, Any]]:
        """Backward-compatible list helper returning only the items list."""
        return self.search_items(
            search=search,
            category=category,
            sort=sort,
            pinned_only=pinned_only,
            tag=tag,
            limit=limit,
            offset=offset,
            **kwargs,
        )["items"]

    def get_item(self, item_id: str) -> Optional[dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT i.*, COALESCE(c.name, '') AS collection_name, c.color AS collection_color
                FROM items i
                LEFT JOIN collections c ON c.id = i.collection_id
                WHERE i.id = ? AND i.is_deleted = 0
                """,
                (item_id,),
            ).fetchone()
        return self._row_to_dict(row) if row else None

    def update_item(
        self,
        item_id: str,
        title: Optional[str] = None,
        note: Optional[str] = None,
        tags: Optional[list[str]] = None,
        pinned: Optional[bool] = None,
        favorite: Optional[bool] = None,
        collection_id: Any = "__UNSET__",
        content: Optional[str] = None,
    ) -> Optional[dict[str, Any]]:
        fields: list[str] = []
        params: list[Any] = []
        if title is not None:
            fields.append("title = ?")
            params.append(title.strip() or "Untitled Clip")
        if note is not None:
            stored_note, n_enc = self._prepare_encrypted(note)
            fields.append("note = ?")
            params.append(stored_note or "")
            if n_enc:
                fields.append("is_encrypted = 1")
        if tags is not None:
            fields.append("tags_json = ?")
            params.append(json.dumps(_normalize_tags(tags)))
        if pinned is not None:
            fields.append("pinned = ?")
            params.append(1 if pinned else 0)
        if favorite is not None:
            fields.append("favorite = ?")
            params.append(1 if favorite else 0)
        if collection_id != "__UNSET__":
            fields.append("collection_id = ?")
            params.append(collection_id if collection_id else None)
        if content is not None:
            is_sens, sens_kinds = detect_sensitive_data(content)
            stored_content, c_enc = self._prepare_encrypted(content)
            fields.append("content = ?")
            params.append(stored_content or "")
            fields.append("byte_size = ?")
            params.append(len(content.encode("utf-8", errors="replace")))
            fields.append("char_count = ?")
            params.append(len(content))
            fields.append("line_count = ?")
            params.append(content.count("\n") + 1 if content else 0)
            fields.append("content_hash = ?")
            params.append(sha256_text(f"text:{content}"))
            fields.append("is_sensitive = ?")
            params.append(1 if is_sens else 0)
            fields.append("sensitive_kinds_json = ?")
            params.append(json.dumps(sens_kinds))
            fields.append("is_encrypted = ?")
            params.append(1 if c_enc else 0)

        if not fields:
            return self.get_item(item_id)

        fields.append("updated_at = ?")
        params.append(utc_now_iso())
        fields.append("updated_ts = ?")
        params.append(time.time())
        params.append(item_id)

        with self._lock:
            self._conn.execute(f"UPDATE items SET {', '.join(fields)} WHERE id = ?", params)
            self._conn.commit()
            if self._fts5_enabled and not self.crypto.is_enabled:
                self._upsert_fts(item_id)
        return self.get_item(item_id)

    def update_ocr_result(self, item_id: str, text: str, status: str) -> Optional[dict[str, Any]]:
        stored_ocr, o_enc = self._prepare_encrypted(text or "")
        with self._lock:
            extra = ", is_encrypted = 1" if o_enc else ""
            self._conn.execute(
                f"UPDATE items SET ocr_text = ?, ocr_status = ?, updated_at = ?, updated_ts = ?{extra} WHERE id = ?",
                (stored_ocr or "", status, utc_now_iso(), time.time(), item_id),
            )
            self._conn.commit()
            if self._fts5_enabled and not self.crypto.is_enabled:
                self._upsert_fts(item_id)
        return self.get_item(item_id)

    def bulk_update(
        self,
        item_ids: list[str],
        pinned: Optional[bool] = None,
        favorite: Optional[bool] = None,
        collection_id: Any = "__UNSET__",
    ) -> int:
        clean_ids = [i for i in item_ids if i]
        if not clean_ids:
            return 0
        count = 0
        for item_id in clean_ids:
            if self.update_item(item_id, pinned=pinned, favorite=favorite, collection_id=collection_id):
                count += 1
        return count

    def bulk_delete(self, item_ids: list[str]) -> int:
        deleted = 0
        for item_id in item_ids:
            if self.delete_item(item_id):
                deleted += 1
        return deleted

    def bump_copy_count(self, item_id: str) -> Optional[dict[str, Any]]:
        now_iso = utc_now_iso()
        now_ts = time.time()
        with self._lock:
            self._conn.execute(
                "UPDATE items SET copy_count = copy_count + 1, last_copied_at = ?, last_copied_ts = ?, updated_at = ?, updated_ts = ? WHERE id = ?",
                (now_iso, now_ts, now_iso, now_ts, item_id),
            )
            self._conn.commit()
        return self.get_item(item_id)

    def delete_item(self, item_id: str) -> bool:
        """Explicitly delete a single item and clean up any unreferenced media backups."""
        with self._lock:
            row = self._conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
            if not row:
                return False
            image_path = row["image_path"]
            files_json = row["files_json"]
            self._conn.execute("DELETE FROM items WHERE id = ?", (item_id,))
            self._delete_fts(item_id)
            self._conn.commit()

            if image_path:
                still_used = self._conn.execute(
                    "SELECT 1 FROM items WHERE image_path = ? LIMIT 1", (image_path,)
                ).fetchone()
                if not still_used:
                    abs_img = self.data_dir / image_path
                    self.thumbs.remove_for(abs_img)
                    _safe_unlink(abs_img)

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
        """Delete all non-pinned items while keeping pinned ones permanently."""
        with self._lock:
            ids = [r["id"] for r in self._conn.execute("SELECT id FROM items WHERE pinned = 0").fetchall()]
        return self.bulk_delete(ids)

    def clear_all_items(self) -> int:
        """Explicit user action: permanently wipe all clipboard history and media."""
        with self._lock:
            ids = [r["id"] for r in self._conn.execute("SELECT id FROM items").fetchall()]
        deleted = self.bulk_delete(ids)
        self.thumbs.clear()
        return deleted

    def apply_retention_cleanup(self) -> int:
        """Optional auto-cleanup; DOES NOTHING when retention_days=0 and max_items=0 (default)."""
        settings = self.get_settings()
        ret_days = int(settings["retention_days"])
        max_items = int(settings["max_items"])
        if ret_days <= 0 and max_items <= 0:
            return 0

        protected: list[str] = []
        if settings["keep_pinned_on_cleanup"]:
            protected.append("pinned = 0")
        if settings["keep_favorites_on_cleanup"]:
            protected.append("favorite = 0")
        guard_sql = f"AND {' AND '.join(protected)}" if protected else ""

        to_delete: list[str] = []
        with self._lock:
            if ret_days > 0:
                cutoff = time.time() - (ret_days * 86400)
                rows = self._conn.execute(
                    f"SELECT id FROM items WHERE last_copied_ts < ? {guard_sql}",
                    (cutoff,),
                ).fetchall()
                to_delete.extend(r["id"] for r in rows)

            if max_items > 0:
                total = int(self._conn.execute("SELECT COUNT(*) FROM items WHERE is_deleted = 0").fetchone()[0])
                excess = total - max_items
                if excess > 0:
                    rows = self._conn.execute(
                        f"SELECT id FROM items WHERE 1=1 {guard_sql} ORDER BY last_copied_ts ASC LIMIT ?",
                        (excess,),
                    ).fetchall()
                    for r in rows:
                        if r["id"] not in to_delete:
                            to_delete.append(r["id"])

        return self.bulk_delete(to_delete) if to_delete else 0

    # -------------------- Backup, Restore & Integrity --------------------

    def create_backup(
        self,
        include_media: bool = True,
        dest_path: Optional[Path] = None,
        prefix: str = "clipvault_backup",
    ) -> dict[str, Any]:
        with self._lock:
            return create_backup_archive(
                self.data_dir,
                self._conn,
                dest_path=dest_path,
                include_media=include_media,
                prefix=prefix,
            )

    def list_backups(self) -> list[dict[str, Any]]:
        return list_backups(self.backups_dir)

    def restore_backup(self, archive_path: Path) -> dict[str, Any]:
        """Safely restore a backup ZIP after taking a pre-restore safety snapshot."""
        safety = self.create_backup(include_media=False, prefix="pre_restore")
        with self._lock:
            self._conn.close()
            result = extract_backup_safely(archive_path, self.data_dir, self.db_path)
            self._conn = self._open_and_initialize()
        result["safety_backup"] = safety.get("filename")
        return result

    def check_integrity(self) -> dict[str, Any]:
        with self._lock:
            result = check_integrity(self._conn)
        result["schema_version"] = LATEST_SCHEMA_VERSION
        result["fts5_enabled"] = self._fts5_enabled
        result["recovery_notice"] = self.recovery_notice
        return result

    # -------------------- Stats & Export --------------------

    def get_stats(self) -> dict[str, Any]:
        today_start = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        with self._lock:
            total = int(self._conn.execute("SELECT COUNT(*) FROM items WHERE is_deleted = 0").fetchone()[0])
            pinned = int(self._conn.execute("SELECT COUNT(*) FROM items WHERE pinned = 1 AND is_deleted = 0").fetchone()[0])
            favorites = int(self._conn.execute("SELECT COUNT(*) FROM items WHERE favorite = 1 AND is_deleted = 0").fetchone()[0])
            sensitive = int(self._conn.execute("SELECT COUNT(*) FROM items WHERE is_sensitive = 1 AND is_deleted = 0").fetchone()[0])
            screenshots = int(self._conn.execute("SELECT COUNT(*) FROM items WHERE is_screenshot = 1 AND item_type = 'image' AND is_deleted = 0").fetchone()[0])
            today = int(self._conn.execute("SELECT COUNT(*) FROM items WHERE created_ts >= ? AND is_deleted = 0", (today_start,)).fetchone()[0])
            total_bytes = int(self._conn.execute("SELECT COALESCE(SUM(byte_size), 0) FROM items WHERE is_deleted = 0").fetchone()[0])
            cat_rows = self._conn.execute("SELECT category, COUNT(*) AS c FROM items WHERE is_deleted = 0 GROUP BY category").fetchall()
            tag_rows = self._conn.execute("SELECT tags_json FROM items WHERE tags_json != '[]' AND is_deleted = 0").fetchall()

        counts: dict[str, int] = {r["category"]: int(r["c"]) for r in cat_rows}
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
            "favorites": favorites,
            "sensitive": sensitive,
            "screenshots": screenshots,
            "captured_today": today,
            "total_content_bytes": total_bytes,
            "vault_disk_bytes": disk_bytes,
            "vault_disk_human": format_size(disk_bytes),
            "data_dir": str(self.data_dir),
            "schema_version": LATEST_SCHEMA_VERSION,
            "fts5_enabled": self._fts5_enabled,
            "categories": {
                "all": total,
                "pinned": pinned,
                "favorites": favorites,
                "sensitive": sensitive,
                "text": counts.get("text", 0),
                "code": counts.get("code", 0) + counts.get("json", 0),
                "json": counts.get("json", 0),
                "url": counts.get("url", 0),
                "email": counts.get("email", 0),
                "phone": counts.get("phone", 0),
                "color": counts.get("color", 0),
                "image": counts.get("image", 0),
                "screenshots": screenshots,
                "files": counts.get("files", 0) + counts.get("file_path", 0),
                "file_path": counts.get("file_path", 0),
            },
            "tags": sorted(all_tags.items(), key=lambda x: (-x[1], x[0])),
            "collections": self.list_collections(),
        }

    def export_metadata(self) -> dict[str, Any]:
        items = self.list_items(limit=2000, offset=0)
        return {
            "app": "ClipVault",
            "version": 2,
            "schema_version": LATEST_SCHEMA_VERSION,
            "exported_at": utc_now_iso(),
            "count": len(items),
            "collections": self.list_collections(),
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

    def resolve_thumbnail_path(self, item: dict[str, Any]) -> Optional[Path]:
        img_path = self.resolve_image_path(item)
        if not img_path:
            return None
        thumb = self.thumbs.get_or_create(img_path)
        return thumb or img_path

    def resolve_file_paths_for_copy(self, item: dict[str, Any]) -> list[str]:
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
        keys = row.keys()
        try:
            files = json.loads(row["files_json"]) if row["files_json"] else []
        except ValueError:
            files = []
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
        try:
            sensitive_kinds = (
                json.loads(row["sensitive_kinds_json"]) if "sensitive_kinds_json" in keys and row["sensitive_kinds_json"] else []
            )
        except ValueError:
            sensitive_kinds = []

        raw_content = row["content"] or ""
        raw_html = row["html_content"]
        raw_note = row["note"] or ""
        raw_ocr = row["ocr_text"] if "ocr_text" in keys else ""

        locked = bool(
            is_encrypted_value(raw_content) or is_encrypted_value(raw_note) or is_encrypted_value(raw_ocr)
        ) and not self.crypto.is_unlocked

        content = self.crypto.decrypt_if_needed(raw_content) or ""
        html_content = self.crypto.decrypt_if_needed(raw_html)
        note = self.crypto.decrypt_if_needed(raw_note) or ""
        ocr_text = self.crypto.decrypt_if_needed(raw_ocr) or ""

        is_sensitive = bool(row["is_sensitive"]) if "is_sensitive" in keys else False
        masked_preview = (
            mask_sensitive_preview(content, sensitive_kinds)
            if (is_sensitive and not locked)
            else None
        )
        url_preview = parse_url_preview(content) if (row["category"] == "url" and not locked) else None

        return {
            "id": row["id"],
            "item_type": row["item_type"],
            "category": row["category"],
            "language": row["language"],
            "title": row["title"],
            "content": content,
            "html_content": html_content,
            "masked_preview": masked_preview,
            "url_preview": url_preview,
            "byte_size": row["byte_size"],
            "size_human": format_size(row["byte_size"]),
            "char_count": row["char_count"],
            "line_count": row["line_count"],
            "image_path": row["image_path"],
            "image_url": f"/api/items/{row['id']}/image" if row["image_path"] else None,
            "thumb_url": f"/api/items/{row['id']}/thumb" if row["image_path"] else None,
            "image_width": row["image_width"],
            "image_height": row["image_height"],
            "image_mime": row["image_mime"],
            "is_screenshot": bool(row["is_screenshot"]) if "is_screenshot" in keys else False,
            "ocr_text": ocr_text,
            "ocr_status": row["ocr_status"] if "ocr_status" in keys else "none",
            "is_sensitive": is_sensitive,
            "sensitive_kinds": sensitive_kinds,
            "is_encrypted": bool(row["is_encrypted"]) if "is_encrypted" in keys else False,
            "is_locked": locked,
            "files": files,
            "formats": formats,
            "source_app": row["source_app"],
            "source_title": row["source_title"],
            "tags": tags,
            "collection_id": row["collection_id"] if "collection_id" in keys else None,
            "collection_name": row["collection_name"] if "collection_name" in keys else "",
            "collection_color": row["collection_color"] if "collection_color" in keys else None,
            "note": note,
            "pinned": bool(row["pinned"]),
            "favorite": bool(row["favorite"]) if "favorite" in keys else False,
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
