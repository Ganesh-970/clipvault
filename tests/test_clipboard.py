"""Live Windows clipboard read/write & background monitor integration tests."""

from __future__ import annotations

import io
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path

from backend.db import ClipVaultDB
from backend.monitor import ClipboardMonitor, EventBroker
from backend.win_clipboard import (
    HAS_PILLOW,
    IS_WINDOWS,
    read_clipboard,
    write_files_to_clipboard,
    write_image_to_clipboard,
    write_text_to_clipboard,
)

if HAS_PILLOW:
    from PIL import Image


@unittest.skipUnless(IS_WINDOWS, "Requires Windows OS")
class TestLiveWindowsClipboard(unittest.TestCase):
    def setUp(self) -> None:
        self.prev = read_clipboard(respect_exclusions=False)
        self.tmp = Path(tempfile.mkdtemp(prefix="clipvault_clip_test_"))
        self.db = ClipVaultDB(data_dir=self.tmp)
        self.broker = EventBroker()
        self.monitor = ClipboardMonitor(self.db, self.broker, poll_interval=0.1)

    def tearDown(self) -> None:
        self.monitor.stop()
        # Restore previous plain text clipboard if any
        if self.prev.kind == "text" and self.prev.text:
            write_text_to_clipboard(self.prev.text)
        self.db.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_unicode_and_emoji_roundtrip(self) -> None:
        sample = "ClipVault Test 🚀 नमस्ते 日本語\nLine 2\tIndented!"
        ok, msg = write_text_to_clipboard(sample)
        self.assertTrue(ok, msg)
        snap = read_clipboard(respect_exclusions=False)
        self.assertEqual(snap.kind, "text")
        self.assertEqual(snap.text, sample)

    def test_image_roundtrip(self) -> None:
        if not HAS_PILLOW:
            self.skipTest("Pillow not installed")
        img = Image.new("RGB", (32, 24), (99, 102, 241))
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        ok, msg = write_image_to_clipboard(buf.getvalue(), ext="png")
        self.assertTrue(ok, msg)
        snap = read_clipboard(respect_exclusions=False)
        self.assertEqual(snap.kind, "image")
        self.assertIsNotNone(snap.image_bytes)
        self.assertEqual((snap.image_width, snap.image_height), (32, 24))

    def test_files_hdrop_roundtrip(self) -> None:
        f1 = self.tmp / "alpha.txt"
        f2 = self.tmp / "beta_notes.txt"
        f1.write_text("file 1", encoding="utf-8")
        f2.write_text("file 2", encoding="utf-8")

        ok, msg = write_files_to_clipboard([str(f1), str(f2)])
        self.assertTrue(ok, msg)
        snap = read_clipboard(respect_exclusions=False)
        self.assertEqual(snap.kind, "files")
        self.assertEqual(len(snap.files), 2)
        self.assertIn(str(f1), snap.files)
        self.assertIn(str(f2), snap.files)

    def test_copy_single_file_or_folder_by_index(self) -> None:
        doc = self.tmp / "report.txt"
        doc.write_text("Quarterly report", encoding="utf-8")
        folder = self.tmp / "MyProjectFolder"
        folder.mkdir()

        item, is_new = self.db.save_files_item([str(doc), str(folder)], source_app="File Explorer")
        self.assertTrue(is_new)

        # Copy only the individual file (index 0)
        ok_f, msg_f, _ = self.monitor.copy_item_back(item["id"], file_index=0)
        self.assertTrue(ok_f, msg_f)
        self.assertIn("file", msg_f.lower())
        snap_f = read_clipboard(respect_exclusions=False)
        self.assertEqual(snap_f.kind, "files")
        self.assertEqual(snap_f.files, [str(doc)])

        # Copy only the individual folder (index 1)
        ok_d, msg_d, _ = self.monitor.copy_item_back(item["id"], file_index=1)
        self.assertTrue(ok_d, msg_d)
        self.assertIn("folder", msg_d.lower())
        snap_d = read_clipboard(respect_exclusions=False)
        self.assertEqual(snap_d.kind, "files")
        self.assertEqual(snap_d.files, [str(folder)])

        # Copy all together (file_index=None)
        ok_all, msg_all, _ = self.monitor.copy_item_back(item["id"], file_index=None)
        self.assertTrue(ok_all, msg_all)
        snap_all = read_clipboard(respect_exclusions=False)
        self.assertEqual(set(snap_all.files), {str(doc), str(folder)})

    def test_monitor_auto_captures_sequential_copies_and_recopy(self) -> None:
        events = self.broker.subscribe()
        try:
            self.monitor.start()

            nonce = time.time_ns()
            first = f"First copied snippet {nonce}"
            second = f"Second copied snippet {nonce}"
            self.assertTrue(write_text_to_clipboard(first)[0])
            time.sleep(0.45)
            self.assertTrue(write_text_to_clipboard(second)[0])
            time.sleep(0.45)

            items = self.db.list_items()
            contents = [i["content"] for i in items]
            self.assertIn(first, contents)
            self.assertIn(second, contents)

            # Verify re-copying the first item restores it to Windows clipboard without double-capturing!
            first_item = next(i for i in items if i["content"] == first)
            ok, msg, updated = self.monitor.copy_item_back(first_item["id"])
            self.assertTrue(ok, msg)
            self.assertEqual(updated["copy_count"], 2)
            time.sleep(0.2)
            self.assertEqual(self.db.get_item(first_item["id"])["copy_count"], 2)
            self.assertEqual(read_clipboard(respect_exclusions=False).text, first)
            self.assertFalse(events.empty())
        finally:
            self.broker.unsubscribe(events)


if __name__ == "__main__":
    unittest.main()
