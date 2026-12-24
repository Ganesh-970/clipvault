"""Backup, restore, and checksum tampering validation tests."""

from __future__ import annotations

import shutil
import tempfile
import unittest
import zipfile
from pathlib import Path

from backend.backup import validate_backup_archive
from backend.db import ClipVaultDB


class TestBackupRestore(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="clipvault_bk_test_"))
        self.db = ClipVaultDB(data_dir=self.tmp)

    def tearDown(self) -> None:
        self.db.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_full_backup_and_restore_with_media(self) -> None:
        t_item, _ = self.db.save_text_item("Backup survives wipe", "text", tags=["safe"])
        fake_png = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x02\x00\x00\x00\x02\x08\x02\x00\x00\x00"
        img_item, _ = self.db.save_image_item(fake_png, ext="png", width=2, height=2)

        bk = self.db.create_backup(include_media=True)
        self.assertTrue(bk["ok"])
        bk_path = Path(bk["path"])
        self.assertTrue(validate_backup_archive(bk_path)["ok"])

        # Wipe database and media completely
        self.db.clear_all_items()
        self.assertEqual(self.db.get_stats()["total"], 0)
        self.assertIsNone(self.db.resolve_image_path(img_item))

        # Restore backup
        res = self.db.restore_backup(bk_path)
        self.assertTrue(res["ok"])
        self.assertEqual(res["item_count"], 2)
        self.assertEqual(self.db.get_item(t_item["id"])["content"], "Backup survives wipe")
        self.assertIsNotNone(self.db.resolve_image_path(img_item))
        self.assertIsNotNone(res["safety_backup"])

    def test_tampered_backup_rejected(self) -> None:
        self.db.save_text_item("Original data", "text")
        bk = self.db.create_backup(include_media=False)
        bad_zip = self.tmp / "tampered.zip"
        with zipfile.ZipFile(bk["path"], "r") as src, zipfile.ZipFile(bad_zip, "w") as dst:
            for item in src.infolist():
                data = src.read(item.filename)
                if item.filename == "clipvault.db":
                    data = b"CORRUPT" + data[7:]
                dst.writestr(item, data)

        val = validate_backup_archive(bad_zip)
        self.assertFalse(val["ok"])


if __name__ == "__main__":
    unittest.main()
