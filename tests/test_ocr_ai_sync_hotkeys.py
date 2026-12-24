"""Tests for optional OCR, optional AI Ollama consent gate, global hotkeys, sync prep, and long-run monitor."""

from __future__ import annotations

import shutil
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from backend.ai import build_prompt, is_local_endpoint, run_ollama_action
from backend.db import ClipVaultDB
from backend.hotkeys import parse_hotkey
from backend.monitor import ClipboardMonitor, EventBroker
from backend.ocr import extract_text_from_image, get_ocr_status
from backend.sync.crypto import (
    HAS_SYNC_CRYPTO,
    derive_session_key,
    generate_device_keypair,
    open_envelope,
    seal_envelope,
)
from backend.sync.models import SyncOperation, compare_hlc, make_hlc
from backend.sync.protocol import resolve_conflict
from backend.sync.queue import SyncStore
from backend.win_clipboard import ClipboardSnapshot


class TestOcrAiHotkeysSync(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="clipvault_ext_test_"))
        self.db = ClipVaultDB(data_dir=self.tmp)

    def tearDown(self) -> None:
        self.db.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_ocr_graceful_unavailable_and_mocked_extract(self) -> None:
        with patch("backend.ocr.find_tesseract", return_value=None):
            status = get_ocr_status()
            self.assertFalse(status["available"])
            self.assertIn("Tesseract", status["install_hint"])

            img = self.tmp / "sample.png"
            img.write_bytes(b"\x89PNG\r\n\x1a\n")
            res = extract_text_from_image(img)
            self.assertFalse(res["ok"])
            self.assertEqual(res["status"], "unavailable")

        with patch("backend.ocr.find_tesseract", return_value="tesseract.exe"), patch("backend.ocr.subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0, stdout=b"Receipt Total $42.00\n", stderr=b"")
            img = self.tmp / "sample2.png"
            img.write_bytes(b"\x89PNG\r\n\x1a\n")
            res = extract_text_from_image(img)
            self.assertTrue(res["ok"])
            self.assertEqual(res["text"], "Receipt Total $42.00")

    def test_ai_local_check_consent_gate_and_prompts(self) -> None:
        self.assertTrue(is_local_endpoint("http://127.0.0.1:11434"))
        self.assertTrue(is_local_endpoint("http://localhost:11434"))
        self.assertFalse(is_local_endpoint("https://api.example.com/v1"))

        # Must block external endpoint without explicit opt-in & consent!
        res = run_ollama_action(
            action="summarize",
            content="Sensitive draft text",
            model="llama3.2",
            endpoint_url="https://api.example.com",
            allow_external=False,
            consent=False,
        )
        self.assertFalse(res["ok"])
        self.assertEqual(res["status"], "consent_required")

        # Still blocked if allow_external=True but per-call consent=False
        res2 = run_ollama_action(
            action="summarize",
            content="Sensitive draft text",
            model="llama3.2",
            endpoint_url="https://api.example.com",
            allow_external=True,
            consent=False,
        )
        self.assertEqual(res2["status"], "consent_required")

        # Offline local Ollama returns clean offline status
        res3 = run_ollama_action(
            action="explain",
            content="print(42)",
            model="llama3.2",
            endpoint_url="http://127.0.0.1:19999",
            timeout=0.5,
        )
        self.assertFalse(res3["ok"])
        self.assertEqual(res3["status"], "offline")

        # All 7 actions produce valid prompts
        for act in ("summarize", "explain", "rewrite", "grammar", "translate", "bullets", "extract"):
            self.assertIn("hello world", build_prompt(act, "hello world", target_language="Spanish"))

    def test_hotkey_parser_protects_standard_shortcuts(self) -> None:
        ok, mods, vk, err = parse_hotkey("Ctrl+Shift+V")
        self.assertTrue(ok, err)
        self.assertGreater(mods, 0)
        self.assertEqual(vk, ord("V"))

        for reserved in ("Ctrl+C", "Ctrl+V", "Ctrl+X", "Ctrl+A", "Ctrl+Z"):
            ok, _, _, _ = parse_hotkey(reserved)
            self.assertFalse(ok, f"Should block reserved shortcut {reserved}")

        self.assertFalse(parse_hotkey("F")[0])

    @unittest.skipUnless(HAS_SYNC_CRYPTO, "cryptography package required")
    def test_sync_crypto_conflicts_and_offline_queue(self) -> None:
        alice = generate_device_keypair()
        bob = generate_device_keypair()
        k_a = derive_session_key(alice["private_key_b64"], bob["public_key_b64"])
        k_b = derive_session_key(bob["private_key_b64"], alice["public_key_b64"])
        self.assertEqual(k_a, k_b)

        env = seal_envelope(k_a, {"title": "Encrypted Sync Test", "content": "Hello Android"})
        opened = open_envelope(k_b, env)
        self.assertEqual(opened["content"], "Hello Android")

        # LWW deterministic conflict resolution including tombstone deletion
        older = {"hlc_ts": make_hlc("devA", 1), "updated_ts": 1.0, "is_deleted": False}
        newer = {"hlc_ts": make_hlc("devB", 2), "updated_ts": 2.0, "is_deleted": True}
        self.assertEqual(compare_hlc(older["hlc_ts"], newer["hlc_ts"]), -1)
        winner, rec = resolve_conflict(older, newer)
        self.assertEqual(winner, "remote")
        self.assertTrue(rec["is_deleted"])

        store = SyncStore(self.db._conn, self.db._lock)
        dev = store.register_device("android_1", "Pixel Test", "android", bob["public_key_b64"], bob["fingerprint"], trusted=True)
        self.assertEqual(dev["device_id"], "android_1")
        op = SyncOperation("item", "abc", "upsert", {"title": "t"}, newer["hlc_ts"], "win_1")
        store.enqueue(op)
        self.assertEqual(store.queue_count(), 1)
        store.mark_acked(op.op_id)
        self.assertEqual(store.queue_count(), 0)
        self.assertTrue(store.revoke_device("android_1"))

    def test_long_running_monitor_burst_and_private_mode(self) -> None:
        broker = EventBroker()
        monitor = ClipboardMonitor(self.db, broker, poll_interval=0.05)

        # Simulate 50 sequential copies (with duplicates & private mode) safely without mutating OS clipboard
        snaps = [
            ClipboardSnapshot(kind="text", text=f"burst item {i // 2}", source_app="Notepad", source_exe="notepad.exe", sequence_number=i + 1)
            for i in range(40)
        ]
        idx = {"n": 0}

        def fake_read(respect_exclusions: bool = True) -> ClipboardSnapshot:
            i = min(idx["n"], len(snaps) - 1)
            idx["n"] += 1
            return snaps[i]

        with patch("backend.monitor.read_clipboard", side_effect=fake_read):
            for _ in range(40):
                monitor.capture_now(force=False, reason="burst")

        # 20 unique items stored (duplicates merged cleanly!)
        self.assertEqual(self.db.get_stats()["total"], 20)

        # Private mode blocks new non-forced captures
        self.db.update_settings({"private_mode": True})
        with patch("backend.monitor.read_clipboard", return_value=ClipboardSnapshot(kind="text", text="private secret", source_app="Edge", source_exe="msedge.exe", sequence_number=999)):
            res = monitor.capture_now(force=False, reason="change")
            self.assertFalse(res["captured"])
            self.assertTrue(res["skipped"])
        self.assertEqual(self.db.get_stats()["total"], 20)


if __name__ == "__main__":
    unittest.main()
