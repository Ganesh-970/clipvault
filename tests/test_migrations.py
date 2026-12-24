"""Database migration (v1.0.1 -> v2.0.0) & corrupt database recovery tests."""

from __future__ import annotations

import shutil
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path

from backend.db import ClipVaultDB
from backend.migrations import LATEST_SCHEMA_VERSION, V1_ITEMS_TABLE_SQL


class TestMigrationsAndRecovery(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="clipvault_mig_test_"))

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_v1_database_migrates_preserving_all_rows(self) -> None:
        db_path = self.tmp / "clipvault.db"
        now_ts = time.time() - 3600
        conn = sqlite3.connect(str(db_path))
        conn.execute(V1_ITEMS_TABLE_SQL)
        conn.execute(
            "CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
        )
        conn.execute(
            """
            INSERT INTO items (
                id, item_type, category, language, title, content, content_hash,
                byte_size, char_count, line_count, source_app, source_title,
                tags_json, note, pinned, copy_count,
                created_at, last_copied_at, created_ts, last_copied_ts
            ) VALUES (?, 'text', 'text', NULL, ?, ?, ?, 18, 18, 1, 'Notepad', '', '["legacy"]', 'keep me', 1, 3,
                      '2026-01-01T00:00:00.000Z', '2026-01-01T01:00:00.000Z', ?, ?)
            """,
            ("a" * 32, "Legacy Clip", "Legacy secret note", "h" * 64, now_ts, now_ts),
        )
        conn.execute("PRAGMA user_version = 0;")
        conn.commit()
        conn.close()

        # Upgrade by opening with ClipVault 2.0
        db = ClipVaultDB(data_dir=self.tmp)
        try:
            self.assertEqual(db.migration_info["to_version"], LATEST_SCHEMA_VERSION)
            self.assertIsNotNone(db.migration_info["pre_migration_backup"])
            self.assertTrue(Path(db.migration_info["pre_migration_backup"]).is_file())

            item = db.get_item("a" * 32)
            self.assertIsNotNone(item)
            self.assertEqual(item["content"], "Legacy secret note")
            self.assertEqual(item["note"], "keep me")
            self.assertTrue(item["pinned"])
            self.assertFalse(item["favorite"])
            self.assertEqual(item["tags"], ["legacy"])

            # Verify migrated legacy row is immediately FTS-searchable
            found = db.search_items(search="Legacy")
            self.assertEqual(found["total_matching"], 1)
            self.assertTrue(db.check_integrity()["ok"])
        finally:
            db.close()

    def test_corrupt_database_is_quarantined_and_recovered(self) -> None:
        db_path = self.tmp / "clipvault.db"
        db_path.write_bytes(b"THIS IS NOT A VALID SQLITE FILE" * 20)

        db = ClipVaultDB(data_dir=self.tmp)
        try:
            self.assertIsNotNone(db.recovery_notice)
            quarantined = list((self.tmp / "backups").glob("corrupt_*"))
            self.assertEqual(len(quarantined), 1)
            self.assertTrue(db.check_integrity()["ok"])

            item, is_new = db.save_text_item("After recovery", "text")
            self.assertTrue(is_new)
            self.assertIsNotNone(db.get_item(item["id"]))
        finally:
            db.close()


if __name__ == "__main__":
    unittest.main()
