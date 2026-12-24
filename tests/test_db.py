"""Unit tests for permanent SQLite storage, media backups, and explicit-only deletion."""

from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

from backend.db import ClipVaultDB


class TestClipVaultDB(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="clipvault_db_test_"))
        self.db = ClipVaultDB(data_dir=self.tmp)

    def tearDown(self) -> None:
        self.db.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_persistence_across_reopen(self) -> None:
        item, is_new = self.db.save_text_item("Permanent secret note", "text", source_app="Notepad")
        self.assertTrue(is_new)
        self.db.close()

        reopened = ClipVaultDB(data_dir=self.tmp)
        try:
            loaded = reopened.get_item(item["id"])
            self.assertIsNotNone(loaded)
            self.assertEqual(loaded["content"], "Permanent secret note")
            self.assertEqual(loaded["source_app"], "Notepad")
        finally:
            self.db = reopened

    def test_no_auto_delete_or_cap(self) -> None:
        for i in range(150):
            self.db.save_text_item(f"Unique permanent item #{i}", "text")
        stats = self.db.get_stats()
        self.assertEqual(stats["total"], 150)

    def test_exact_dedup_bumps_count(self) -> None:
        a, new_a = self.db.save_text_item("hello world", "text")
        b, new_b = self.db.save_text_item("hello world", "text")
        self.assertTrue(new_a)
        self.assertFalse(new_b)
        self.assertEqual(a["id"], b["id"])
        self.assertEqual(b["copy_count"], 2)

    def test_pin_and_clear_unpinned_keeps_pinned(self) -> None:
        keep, _ = self.db.save_text_item("Keep forever", "text")
        drop, _ = self.db.save_text_item("Can clear", "text")
        self.db.update_item(keep["id"], pinned=True)

        deleted = self.db.clear_unpinned()
        self.assertEqual(deleted, 1)
        self.assertIsNotNone(self.db.get_item(keep["id"]))
        self.assertIsNone(self.db.get_item(drop["id"]))

    def test_search_tags_and_notes(self) -> None:
        item, _ = self.db.save_text_item("SELECT * FROM users;", "code", language="sql", source_app="VS Code")
        self.db.update_item(item["id"], title="User Query", note="Run in staging", tags=["SQL", "DB"])
        self.assertEqual(len(self.db.list_items(search="staging")), 1)
        self.assertEqual(len(self.db.list_items(tag="sql")), 1)
        self.assertEqual(len(self.db.list_items(category="code")), 1)

    def test_image_save_and_explicit_delete(self) -> None:
        fake_png = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x02\x00\x00\x00\x02\x08\x02\x00\x00\x00"
        item, is_new = self.db.save_image_item(fake_png, ext="png", width=2, height=2, source_app="Snipping Tool")
        self.assertTrue(is_new)
        img_path = self.db.resolve_image_path(item)
        self.assertIsNotNone(img_path)
        self.assertTrue(img_path.exists())

        self.assertTrue(self.db.delete_item(item["id"]))
        self.assertFalse(img_path.exists())

    def test_file_backup_survives_original_deletion(self) -> None:
        src = self.tmp / "important_doc.txt"
        src.write_text("Permanent backup data", encoding="utf-8")

        item, is_new = self.db.save_files_item([str(src)], source_app="File Explorer")
        self.assertTrue(is_new)
        self.assertTrue(item["files"][0]["backed_up"])

        # Delete the original file to prove vault backup still works!
        src.unlink()
        usable = self.db.resolve_file_paths_for_copy(item)
        self.assertEqual(len(usable), 1)
        self.assertTrue(Path(usable[0]).is_file())
        self.assertEqual(Path(usable[0]).read_text(encoding="utf-8"), "Permanent backup data")


if __name__ == "__main__":
    unittest.main()
