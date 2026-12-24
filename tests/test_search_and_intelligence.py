"""Tests for advanced search, collections, bulk ops, intelligence, and large-history speed."""

from __future__ import annotations

import shutil
import tempfile
import time
import unittest
from pathlib import Path

from backend.classifier import detect_text_category, format_json_text, is_screenshot_source, parse_url_preview
from backend.db import ClipVaultDB


class TestSearchAndIntelligence(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="clipvault_srch_test_"))
        self.db = ClipVaultDB(data_dir=self.tmp)

    def tearDown(self) -> None:
        self.db.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_phone_path_screenshot_json_url_intelligence(self) -> None:
        self.assertEqual(detect_text_category("+1 (555) 234-5678")[0], "phone")
        self.assertEqual(detect_text_category(r"C:\Users\Ganesh\Documents\notes.pdf")[0], "file_path")
        self.assertTrue(is_screenshot_source("Snipping Tool"))
        self.assertFalse(is_screenshot_source("Notepad"))

        pretty = format_json_text('{"a":1,"b":[2,3]}', mode="pretty")
        self.assertTrue(pretty["ok"])
        self.assertIn("\n  \"a\": 1", pretty["formatted"])

        url_meta = parse_url_preview("https://example.com/docs/intro?tab=api&v=2#top")
        self.assertTrue(url_meta["valid"])
        self.assertTrue(url_meta["is_https"])
        self.assertEqual(url_meta["host"], "example.com")
        self.assertEqual(url_meta["query_keys"], ["tab", "v"])

    def test_collections_favorites_bulk_and_advanced_search(self) -> None:
        col = self.db.create_collection("Work Queries", color="#10b981")
        i1, _ = self.db.save_text_item("SELECT * FROM orders;", "code", language="sql", tags=["sql"])
        i2, _ = self.db.save_text_item("Deploy checklist notes", "text", tags=["ops"])
        i3, _ = self.db.save_text_item("https://docs.python.org/3/", "url")

        # Bulk move & favorite
        self.assertEqual(self.db.bulk_update([i1["id"], i2["id"]], collection_id=col["id"], favorite=True), 2)
        self.assertEqual(self.db.search_items(collection_id=col["id"])["total_matching"], 2)
        self.assertEqual(self.db.search_items(favorite_only=True)["total_matching"], 2)

        # Search by collection name & OCR text
        self.assertEqual(self.db.search_items(search="Work Queries")["total_matching"], 2)
        self.db.update_ocr_result(i3["id"], "Invoice total 4950 USD", "done")
        self.assertEqual(self.db.search_items(search="4950")["total_matching"], 1)

        # Delete collection preserves items!
        self.assertTrue(self.db.delete_collection(col["id"]))
        self.assertIsNotNone(self.db.get_item(i1["id"]))
        self.assertIsNone(self.db.get_item(i1["id"])["collection_id"])

        # Bulk delete
        self.assertEqual(self.db.bulk_delete([i1["id"], i2["id"]]), 2)
        self.assertEqual(self.db.get_stats()["total"], 1)

    def test_large_history_search_performance(self) -> None:
        # Insert 1,000 items to confirm indexed/FTS5 search stays snappy
        for idx in range(1000):
            self.db.save_text_item(f"Clip record number {idx} keyword_{idx % 25}", "text")
        t0 = time.perf_counter()
        res = self.db.search_items(search="keyword_17", limit=50)
        elapsed_ms = (time.perf_counter() - t0) * 1000
        self.assertEqual(res["total_matching"], 40)
        self.assertLess(elapsed_ms, 500.0)


if __name__ == "__main__":
    unittest.main()
