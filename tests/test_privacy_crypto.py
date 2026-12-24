"""Privacy, sensitive-data detection, AES-256-GCM encryption, and retention tests."""

from __future__ import annotations

import shutil
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path

from backend.crypto import ENCRYPTED_PREFIX, HAS_CRYPTO
from backend.db import ClipVaultDB
from backend.privacy import detect_sensitive_data, is_app_excluded, mask_sensitive_preview


class TestPrivacyAndCrypto(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="clipvault_sec_test_"))
        self.db = ClipVaultDB(data_dir=self.tmp)

    def tearDown(self) -> None:
        self.db.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_sensitive_detection_positives(self) -> None:
        ok, kinds = detect_sensitive_data("Your verification code is 482910")
        self.assertTrue(ok)
        self.assertIn("otp", kinds)

        ok, kinds = detect_sensitive_data("password=MySuperSecretValue123")
        self.assertTrue(ok)
        self.assertIn("password", kinds)

        ok, kinds = detect_sensitive_data("sk-proj-abcdefghijklmnopqrstuvwxyz123456")
        self.assertTrue(ok)
        self.assertIn("api_key", kinds)

        ok, kinds = detect_sensitive_data("-----BEGIN OPENSSH PRIVATE KEY-----\nabc")
        self.assertTrue(ok)
        self.assertIn("private_key", kinds)

        # Valid Luhn test card (4111...1111)
        ok, kinds = detect_sensitive_data("4111 1111 1111 1111")
        self.assertTrue(ok)
        self.assertIn("credit_card", kinds)

    def test_sensitive_detection_negatives_and_masking(self) -> None:
        ok, kinds = detect_sensitive_data("Meeting starts at 10:30 AM tomorrow in room 204.")
        self.assertFalse(ok)
        self.assertEqual(kinds, [])

        # Fails Luhn checksum
        ok, _ = detect_sensitive_data("4111 1111 1111 1112")
        self.assertFalse(ok)

        masked = mask_sensitive_preview("4111 1111 1111 1111", ["credit_card"])
        self.assertNotIn("4111", masked)
        self.assertTrue(masked.endswith("1111"))

    def test_excluded_apps(self) -> None:
        excluded, rule = is_app_excluded("KeePassXC.exe", "KeePassXC", "Passwords", ["keepassxc.exe", "bitwarden.exe"])
        self.assertTrue(excluded)
        self.assertEqual(rule, "keepassxc.exe")

        excluded, _ = is_app_excluded("notepad.exe", "Notepad", "notes.txt", ["keepassxc.exe"])
        self.assertFalse(excluded)

    @unittest.skipUnless(HAS_CRYPTO, "cryptography package required")
    def test_optional_encryption_at_rest_lifecycle(self) -> None:
        secret = "Top secret vault text 987654"
        item, _ = self.db.save_text_item(secret, "text")

        status = self.db.enable_encryption("MyPassphrase!99")
        self.assertTrue(status["enabled"])
        self.assertTrue(status["unlocked"])

        # Raw SQLite row MUST be encrypted (plaintext absent from DB column!)
        raw_conn = sqlite3.connect(str(self.db.db_path))
        raw_val = raw_conn.execute("SELECT content FROM items WHERE id = ?", (item["id"],)).fetchone()[0]
        raw_conn.close()
        self.assertTrue(raw_val.startswith(ENCRYPTED_PREFIX))
        self.assertNotIn(secret, raw_val)

        # Lock vault -> wrong passphrase rejected -> reads return locked state
        self.db.lock_vault()
        self.assertFalse(self.db.unlock_vault("wrongpass"))
        locked_item = self.db.get_item(item["id"])
        self.assertTrue(locked_item["is_locked"])
        self.assertNotIn(secret, locked_item["content"])

        # Right passphrase restores access
        self.assertTrue(self.db.unlock_vault("MyPassphrase!99"))
        self.assertEqual(self.db.get_item(item["id"])["content"], secret)

        # Disable encryption decrypts rows cleanly back to plaintext
        off = self.db.disable_encryption("MyPassphrase!99")
        self.assertFalse(off["enabled"])
        self.assertEqual(self.db.get_item(item["id"])["content"], secret)
        self.assertEqual(self.db.search_items(search="987654")["total_matching"], 1)

    def test_retention_cleanup_disabled_by_default_and_respects_guards(self) -> None:
        old_item, _ = self.db.save_text_item("Old unpinned", "text")
        pin_item, _ = self.db.save_text_item("Old pinned", "text")
        fav_item, _ = self.db.save_text_item("Old favorite", "text")
        self.db.update_item(pin_item["id"], pinned=True)
        self.db.update_item(fav_item["id"], favorite=True)

        # Backdate all 3 items by 60 days
        old_ts = time.time() - 60 * 86400
        with self.db._lock:
            self.db._conn.execute("UPDATE items SET last_copied_ts = ?", (old_ts,))
            self.db._conn.commit()

        # Default retention_days=0 must delete NOTHING
        self.assertEqual(self.db.apply_retention_cleanup(), 0)

        # Enable 30-day cleanup keeping pinned & favorites
        self.db.update_settings({"retention_days": 30, "keep_pinned_on_cleanup": True, "keep_favorites_on_cleanup": True})
        self.assertEqual(self.db.apply_retention_cleanup(), 1)
        self.assertIsNone(self.db.get_item(old_item["id"]))
        self.assertIsNotNone(self.db.get_item(pin_item["id"]))
        self.assertIsNotNone(self.db.get_item(fav_item["id"]))


if __name__ == "__main__":
    unittest.main()
