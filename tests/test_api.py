"""End-to-end HTTP API & static asset tests for ClipVault."""

from __future__ import annotations

import json
import shutil
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from backend.db import ClipVaultDB
from backend.monitor import ClipboardMonitor, EventBroker
from backend.server import ClipVaultApp, ClipVaultHTTPServer


class TestClipVaultAPI(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="clipvault_api_test_"))
        self.db = ClipVaultDB(data_dir=self.tmp)
        self.broker = EventBroker()
        self.monitor = ClipboardMonitor(self.db, self.broker, poll_interval=0.5)
        self.app = ClipVaultApp(self.db, self.broker, self.monitor)
        self.server = ClipVaultHTTPServer(("127.0.0.1", 0), self.app)
        self.port = self.server.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2.0)
        self.db.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _req(self, method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(
            f"{self.base}{path}",
            data=data,
            method=method,
            headers={"Content-Type": "application/json"},
        )
        with self.opener.open(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))

    def test_static_frontend_assets(self) -> None:
        for asset in ("/", "/styles.css", "/app.js"):
            with self.opener.open(f"{self.base}{asset}", timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                body = resp.read().decode("utf-8")
                self.assertGreater(len(body), 100)

    def test_full_crud_flow(self) -> None:
        st, health = self._req("GET", "/api/health")
        self.assertEqual(st, 200)
        self.assertTrue(health["ok"])

        st, created = self._req(
            "POST",
            "/api/items",
            {"title": "API Test", "content": "https://example.com/docs", "tags": ["Docs"]},
        )
        self.assertEqual(st, 201)
        item_id = created["item"]["id"]
        self.assertEqual(created["item"]["category"], "url")

        st, listed = self._req("GET", "/api/items?search=example.com")
        self.assertEqual(st, 200)
        self.assertEqual(listed["count"], 1)

        st, patched = self._req("PATCH", f"/api/items/{item_id}", {"pinned": True, "note": "Saved!"})
        self.assertEqual(st, 200)
        self.assertTrue(patched["item"]["pinned"])
        self.assertEqual(patched["item"]["note"], "Saved!")

        st, exported = self._req("GET", "/api/export")
        self.assertEqual(st, 200)
        self.assertEqual(exported["count"], 1)

        st, settings = self._req("PATCH", "/api/settings", {"capture_enabled": False})
        self.assertEqual(st, 200)
        self.assertFalse(settings["capture_enabled"])

        st, deleted = self._req("DELETE", f"/api/items/{item_id}")
        self.assertEqual(st, 200)
        self.assertTrue(deleted["ok"])
        self.assertEqual(deleted["stats"]["total"], 0)

    def test_diagnostics_self_test(self) -> None:
        st, res = self._req("POST", "/api/diagnostics/self-test")
        self.assertEqual(st, 200)
        self.assertTrue(res["ok"])
        self.assertTrue(res["read_match"])

    def test_v2_endpoints_collections_bulk_backup_sync_and_security(self) -> None:
        # Collections
        st, col_res = self._req("POST", "/api/collections", {"name": "Specs", "color": "#0284c7"})
        self.assertEqual(st, 201)
        cid = col_res["collection"]["id"]

        # Create JSON item & format
        st, j_res = self._req("POST", "/api/items", {"content": '{"hello":"world","n":1}', "collection_id": cid})
        self.assertEqual(st, 201)
        jid = j_res["item"]["id"]
        st, fmt = self._req("POST", f"/api/items/{jid}/format-json", {"mode": "pretty"})
        self.assertEqual(st, 200)
        self.assertTrue(fmt["ok"])

        # Bulk favorite
        st, bulk = self._req("POST", "/api/items/bulk", {"ids": [jid], "action": "favorite", "value": True})
        self.assertEqual(st, 200)
        self.assertEqual(bulk["count"], 1)

        # Advanced search filters
        st, srch = self._req("GET", f"/api/items?favorite=true&collection_id={cid}&date_range=today")
        self.assertEqual(st, 200)
        self.assertEqual(srch["total_matching"], 1)

        # OCR, AI, Sync, Hotkeys, Integrity & Backup endpoints
        self.assertEqual(self._req("GET", "/api/ocr/status")[0], 200)
        self.assertEqual(self._req("GET", "/api/ai/status")[0], 200)
        self.assertEqual(self._req("GET", "/api/hotkeys")[0], 200)
        st, sync_st = self._req("GET", "/api/sync/status")
        self.assertEqual(st, 200)
        self.assertFalse(sync_st["implemented_transport"])

        st, integ = self._req("GET", "/api/integrity")
        self.assertEqual(st, 200)
        self.assertTrue(integ["ok"])

        st, bk = self._req("POST", "/api/backups", {"include_media": False})
        self.assertEqual(st, 201)
        self.assertTrue(bk["ok"])

        # Clear-all requires explicit confirmation token
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self._req("POST", "/api/clear-all", {"confirm": "NOPE"})
        self.assertEqual(ctx.exception.code, 400)

        st, cleared = self._req("POST", "/api/clear-all", {"confirm": "DELETE_ALL"})
        self.assertEqual(st, 200)
        self.assertEqual(cleared["stats"]["total"], 0)


if __name__ == "__main__":
    unittest.main()
