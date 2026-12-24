"""Versioned SQLite schema migrations, integrity checks, and corrupt DB recovery.

Guarantees backward compatibility with ClipVault v1.0.x databases:
- Never drops existing user rows.
- Creates a timestamped pre-migration backup before upgrading from an older version.
- Supports graceful quarantine & rebuild if a database file is ever corrupted.
"""

from __future__ import annotations

import shutil
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

LATEST_SCHEMA_VERSION = 2

V1_ITEMS_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS items (
    id TEXT PRIMARY KEY,
    item_type TEXT NOT NULL,
    category TEXT NOT NULL,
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
    files_json TEXT,
    formats_json TEXT,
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

V2_NEW_ITEM_COLUMNS: list[tuple[str, str]] = [
    ("favorite", "INTEGER NOT NULL DEFAULT 0"),
    ("collection_id", "TEXT"),
    ("ocr_text", "TEXT NOT NULL DEFAULT ''"),
    ("ocr_status", "TEXT NOT NULL DEFAULT 'none'"),  # none, pending, done, unavailable, error
    ("is_sensitive", "INTEGER NOT NULL DEFAULT 0"),
    ("sensitive_kinds_json", "TEXT NOT NULL DEFAULT '[]'"),
    ("is_screenshot", "INTEGER NOT NULL DEFAULT 0"),
    ("is_encrypted", "INTEGER NOT NULL DEFAULT 0"),
    ("thumb_path", "TEXT"),
    ("updated_at", "TEXT"),
    ("updated_ts", "REAL"),
    ("hlc_ts", "TEXT"),
    ("device_id", "TEXT"),
    ("is_deleted", "INTEGER NOT NULL DEFAULT 0"),
]


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def has_fts5(conn: sqlite3.Connection) -> bool:
    """Detect whether this Python SQLite build supports FTS5."""
    try:
        conn.execute("CREATE VIRTUAL TABLE temp._fts5_probe USING fts5(x)")
        conn.execute("DROP TABLE temp._fts5_probe")
        return True
    except sqlite3.OperationalError:
        return False


def check_integrity(conn: sqlite3.Connection) -> dict[str, Any]:
    """Run SQLite integrity_check and foreign_key_check."""
    try:
        rows = conn.execute("PRAGMA integrity_check;").fetchall()
        messages = [str(r[0]) for r in rows]
        ok = len(messages) == 1 and messages[0].lower() == "ok"
        fk_rows = conn.execute("PRAGMA foreign_key_check;").fetchall()
        fk_issues = [list(r) for r in fk_rows]
        return {
            "ok": ok and not fk_issues,
            "integrity": messages,
            "foreign_key_issues": fk_issues,
        }
    except sqlite3.DatabaseError as exc:
        return {
            "ok": False,
            "integrity": [str(exc)],
            "foreign_key_issues": [],
        }


def quarantine_corrupt_db(db_path: Path, backups_dir: Path) -> Path:
    """Move a corrupted database (and WAL/SHM sidecars) aside safely for recovery."""
    backups_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    dest = backups_dir / f"corrupt_{stamp}_{db_path.name}"
    if db_path.exists():
        shutil.move(str(db_path), str(dest))
    for suffix in ("-wal", "-shm"):
        sidecar = Path(str(db_path) + suffix)
        if sidecar.exists():
            try:
                shutil.move(str(sidecar), str(dest) + suffix)
            except OSError:
                pass
    return dest


def _snapshot_pre_migration(db_path: Path, backups_dir: Path, from_version: int) -> Path | None:
    """Create a safe file backup copy before running schema upgrades on existing data."""
    if not db_path.exists() or db_path.stat().st_size == 0:
        return None
    backups_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    dest = backups_dir / f"pre_v{from_version}_to_v{LATEST_SCHEMA_VERSION}_{stamp}.db"
    try:
        src_conn = sqlite3.connect(str(db_path), timeout=10.0)
        dst_conn = sqlite3.connect(str(dest), timeout=10.0)
        try:
            src_conn.backup(dst_conn)
        finally:
            dst_conn.close()
            src_conn.close()
        return dest
    except sqlite3.Error:
        return None


def _get_table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def ensure_fts_table(conn: sqlite3.Connection) -> bool:
    """Create the FTS5 search index table if available (external content-less synced via code)."""
    if not has_fts5(conn):
        return False
    conn.execute(
        """
        CREATE VIRTUAL TABLE IF NOT EXISTS items_fts USING fts5(
            item_id UNINDEXED,
            title,
            content,
            ocr_text,
            note,
            tags,
            source_app,
            files_text,
            collection_name,
            tokenize='unicode61 remove_diacritics 2'
        );
        """
    )
    return True


def run_migrations(
    conn: sqlite3.Connection,
    db_path: Path,
    backups_dir: Path,
) -> dict[str, Any]:
    """Ensure ClipVault database is at LATEST_SCHEMA_VERSION, preserving all user data."""
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA foreign_keys=ON;")

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            applied_at TEXT NOT NULL
        );
        """
    )
    conn.execute(V1_ITEMS_TABLE_SQL)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
        """
    )

    row = conn.execute("PRAGMA user_version;").fetchone()
    current_version = int(row[0]) if row else 0
    item_count_before = int(conn.execute("SELECT COUNT(*) FROM items").fetchone()[0])
    pre_backup: Path | None = None

    if current_version < 2 and item_count_before > 0:
        pre_backup = _snapshot_pre_migration(db_path, backups_dir, current_version or 1)

    applied: list[int] = []

    # ---- Migration 1: Baseline v1 record ----
    if current_version < 1:
        conn.execute("CREATE INDEX IF NOT EXISTS idx_items_hash ON items(content_hash);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_items_last_ts ON items(last_copied_ts DESC);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_items_category ON items(category);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_items_pinned ON items(pinned);")
        conn.execute(
            "INSERT OR IGNORE INTO schema_migrations(version, name, applied_at) VALUES (?, ?, ?)",
            (1, "baseline_v1_schema", _utc_now_iso()),
        )
        applied.append(1)

    # ---- Migration 2: ClipVault 2.0 schema ----
    if current_version < 2:
        existing_cols = _get_table_columns(conn, "items")
        for col_name, col_def in V2_NEW_ITEM_COLUMNS:
            if col_name not in existing_cols:
                conn.execute(f"ALTER TABLE items ADD COLUMN {col_name} {col_def};")

        # Backfill updated_at / updated_ts cleanly for existing v1 rows
        now_iso = _utc_now_iso()
        now_ts = time.time()
        conn.execute(
            """
            UPDATE items
            SET updated_at = COALESCE(updated_at, last_copied_at, created_at, ?),
                updated_ts = COALESCE(updated_ts, last_copied_ts, created_ts, ?)
            WHERE updated_at IS NULL OR updated_ts IS NULL
            """,
            (now_iso, now_ts),
        )

        # Custom collections
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS collections (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL UNIQUE COLLATE NOCASE,
                color TEXT NOT NULL DEFAULT '#0ea5e9',
                icon TEXT NOT NULL DEFAULT '◈',
                description TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                created_ts REAL NOT NULL
            );
            """
        )

        # Future Android sync preparation tables (real persistent schema, no fake sync)
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS sync_devices (
                device_id TEXT PRIMARY KEY,
                device_name TEXT NOT NULL,
                platform TEXT NOT NULL,
                public_key_b64 TEXT NOT NULL,
                fingerprint TEXT NOT NULL,
                trusted INTEGER NOT NULL DEFAULT 0,
                paired_at TEXT NOT NULL,
                last_seen_at TEXT,
                revoked INTEGER NOT NULL DEFAULT 0
            );
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS sync_queue (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                op_id TEXT NOT NULL UNIQUE,
                entity_type TEXT NOT NULL,     -- 'item', 'collection'
                entity_id TEXT NOT NULL,
                op_type TEXT NOT NULL,         -- 'upsert', 'delete'
                payload_json TEXT NOT NULL,
                hlc_ts TEXT NOT NULL,
                device_id TEXT NOT NULL,
                created_at TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending', -- pending, acked, failed
                attempts INTEGER NOT NULL DEFAULT 0,
                last_error TEXT
            );
            """
        )

        # Composite & filter indexes for fast large-history search/sorting
        indexes = [
            "CREATE INDEX IF NOT EXISTS idx_items_hash ON items(content_hash);",
            "CREATE INDEX IF NOT EXISTS idx_items_last_ts ON items(last_copied_ts DESC);",
            "CREATE INDEX IF NOT EXISTS idx_items_created_ts ON items(created_ts DESC);",
            "CREATE INDEX IF NOT EXISTS idx_items_category ON items(category);",
            "CREATE INDEX IF NOT EXISTS idx_items_pinned ON items(pinned);",
            "CREATE INDEX IF NOT EXISTS idx_items_favorite ON items(favorite);",
            "CREATE INDEX IF NOT EXISTS idx_items_collection ON items(collection_id);",
            "CREATE INDEX IF NOT EXISTS idx_items_sensitive ON items(is_sensitive);",
            "CREATE INDEX IF NOT EXISTS idx_items_deleted ON items(is_deleted);",
            "CREATE INDEX IF NOT EXISTS idx_items_copy_count ON items(copy_count DESC, last_copied_ts DESC);",
            "CREATE INDEX IF NOT EXISTS idx_sync_queue_status ON sync_queue(status, seq);",
        ]
        for sql in indexes:
            conn.execute(sql)

        ensure_fts_table(conn)

        conn.execute(
            "INSERT OR IGNORE INTO schema_migrations(version, name, applied_at) VALUES (?, ?, ?)",
            (2, "clipvault_2_0_collections_fts_privacy_sync", _utc_now_iso()),
        )
        conn.execute(f"PRAGMA user_version = {LATEST_SCHEMA_VERSION};")
        applied.append(2)

    conn.commit()
    return {
        "from_version": current_version,
        "to_version": LATEST_SCHEMA_VERSION,
        "applied": applied,
        "pre_migration_backup": str(pre_backup) if pre_backup else None,
        "fts5_available": has_fts5(conn),
    }
