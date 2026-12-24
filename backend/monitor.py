"""Real-time Windows clipboard watcher with privacy guards, async OCR worker, and SSE broadcast.

Privacy rule: NEVER logs clipboard contents anywhere.
"""

from __future__ import annotations

import queue
import threading
import time
from datetime import datetime, timezone
from typing import Any, Optional

from .classifier import detect_text_category, is_screenshot_source
from .config import MAX_SSE_QUEUE_SIZE, POLL_INTERVAL_SECONDS
from .db import ClipVaultDB
from .ocr import extract_text_from_image
from .privacy import is_app_excluded
from .win_clipboard import (
    IS_WINDOWS,
    get_sequence_number,
    read_clipboard,
    write_files_to_clipboard,
    write_image_to_clipboard,
    write_text_to_clipboard,
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class EventBroker:
    """Thread-safe bounded pub/sub broker for Server-Sent Events."""

    def __init__(self, max_queue_size: int = MAX_SSE_QUEUE_SIZE) -> None:
        self._lock = threading.Lock()
        self._clients: list[queue.Queue[dict[str, Any]]] = []
        self._max_queue_size = max_queue_size

    def subscribe(self) -> queue.Queue[dict[str, Any]]:
        q: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=self._max_queue_size)
        with self._lock:
            self._clients.append(q)
        return q

    def unsubscribe(self, q: queue.Queue[dict[str, Any]]) -> None:
        with self._lock:
            if q in self._clients:
                self._clients.remove(q)

    def publish(self, event_type: str, data: dict[str, Any]) -> None:
        payload = {"type": event_type, "data": data, "ts": _now_iso()}
        with self._lock:
            dead: list[queue.Queue[dict[str, Any]]] = []
            for q in self._clients:
                try:
                    q.put_nowait(payload)
                except queue.Full:
                    dead.append(q)
            for q in dead:
                self._clients.remove(q)

    @property
    def subscriber_count(self) -> int:
        with self._lock:
            return len(self._clients)


class ClipboardMonitor:
    """Background daemon that watches Windows clipboard sequence changes reliably."""

    def __init__(
        self,
        db: ClipVaultDB,
        broker: EventBroker,
        poll_interval: float = POLL_INTERVAL_SECONDS,
    ) -> None:
        self.db = db
        self.broker = broker
        self.poll_interval = poll_interval
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._ocr_queue: queue.Queue[Optional[str]] = queue.Queue(maxsize=200)
        self._ocr_thread: Optional[threading.Thread] = None
        self._lock = threading.RLock()

        # Sequence tracking & self-copy guard
        self._last_sequence: int = -1
        self._ignore_sequences: set[int] = set()
        self._recopy_in_progress: bool = False
        self._last_capture_at: Optional[str] = None
        self._last_capture_kind: Optional[str] = None
        self._last_error: Optional[str] = None
        self._last_skipped_reason: Optional[str] = None
        self._capture_count_session: int = 0
        self._skipped_count_session: int = 0
        self._last_cleanup_ts: float = 0.0
        self._running: bool = False

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._running = True
        if IS_WINDOWS:
            try:
                settings = self.db.get_settings()
                if settings["capture_enabled"] and not settings["private_mode"] and self.db.crypto.is_unlocked:
                    self.capture_now(force=True, reason="startup")
                else:
                    self._last_sequence = get_sequence_number()
            except Exception as exc:
                self._last_error = str(exc)

        self._ocr_thread = threading.Thread(target=self._ocr_loop, name="ClipVaultOCR", daemon=True)
        self._ocr_thread.start()
        self._thread = threading.Thread(target=self._run_loop, name="ClipVaultMonitor", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        self._running = False
        try:
            self._ocr_queue.put_nowait(None)
        except queue.Full:
            pass
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        if self._ocr_thread and self._ocr_thread.is_alive():
            self._ocr_thread.join(timeout=2.0)

    def enqueue_ocr(self, item_id: str) -> bool:
        """Schedule optional background OCR without blocking UI or clipboard monitoring."""
        try:
            self._ocr_queue.put_nowait(item_id)
            return True
        except queue.Full:
            return False

    def _ocr_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                item_id = self._ocr_queue.get(timeout=1.0)
            except queue.Empty:
                continue
            if item_id is None:
                break
            try:
                item = self.db.get_item(item_id)
                if not item or item["item_type"] != "image":
                    continue
                if not self.db.crypto.is_unlocked:
                    continue
                img_path = self.db.resolve_image_path(item)
                if not img_path:
                    continue
                settings = self.db.get_settings()
                self.db.update_ocr_result(item_id, "", "pending")
                res = extract_text_from_image(
                    img_path,
                    custom_path=settings["ocr_tesseract_path"],
                    lang=settings["ocr_lang"],
                )
                updated = self.db.update_ocr_result(item_id, res.get("text", ""), res.get("status", "error"))
                if updated:
                    self.broker.publish("item_updated", {"item": updated, "is_new": False, "reason": "ocr"})
            except Exception:
                pass

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                if IS_WINDOWS:
                    with self._lock:
                        if self._recopy_in_progress:
                            seq = None
                        else:
                            seq = get_sequence_number()
                            if seq == self._last_sequence:
                                seq = None
                            elif seq in self._ignore_sequences:
                                self._ignore_sequences.discard(seq)
                                self._last_sequence = seq
                                seq = None
                    if seq is not None:
                        settings = self.db.get_settings()
                        if settings["private_mode"]:
                            with self._lock:
                                self._last_sequence = seq
                                self._last_skipped_reason = "Private Mode is active — clip not saved"
                                self._skipped_count_session += 1
                        elif not settings["capture_enabled"]:
                            with self._lock:
                                self._last_sequence = seq
                                self._last_skipped_reason = "Capture paused by user"
                        elif not self.db.crypto.is_unlocked:
                            with self._lock:
                                self._last_sequence = seq
                                self._last_skipped_reason = "Vault is locked — unlock to resume saving"
                        else:
                            self.capture_now(force=False, reason="change")

                # Periodically enforce optional retention cleanup (no-op when disabled)
                now = time.time()
                if now - self._last_cleanup_ts >= 300.0:
                    self._last_cleanup_ts = now
                    removed = self.db.apply_retention_cleanup()
                    if removed > 0:
                        self.broker.publish("vault_cleared", {"deleted": removed, "reason": "retention"})
            except Exception as exc:
                with self._lock:
                    self._last_error = str(exc)
            self._stop_event.wait(self.poll_interval)

    def capture_now(self, force: bool = True, reason: str = "manual") -> dict[str, Any]:
        """Read current Windows clipboard and persist into the permanent vault."""
        settings = self.db.get_settings()
        if settings["private_mode"] and not force:
            msg = "Private Mode is active — clipboard item skipped."
            with self._lock:
                self._last_skipped_reason = msg
                self._skipped_count_session += 1
            return {"captured": False, "skipped": True, "message": msg, "reason": reason}

        if not self.db.crypto.is_unlocked:
            msg = "Vault is locked — unlock ClipVault before capturing."
            with self._lock:
                self._last_skipped_reason = msg
            return {"captured": False, "skipped": True, "message": msg, "reason": reason}

        snap = read_clipboard(respect_exclusions=settings["respect_password_exclusions"])

        with self._lock:
            self._last_sequence = snap.sequence_number

        if snap.error:
            with self._lock:
                self._last_error = snap.error
            if not force:
                with self._lock:
                    self._last_sequence = -1
            return {"captured": False, "error": snap.error, "reason": reason}

        with self._lock:
            self._last_error = None

        if snap.kind == "excluded":
            msg = "Protected clipboard item skipped (password manager exclusion flag)."
            with self._lock:
                self._last_skipped_reason = msg
                self._skipped_count_session += 1
            return {"captured": False, "skipped": True, "message": msg, "reason": reason}

        # Check user-configured excluded applications
        if not force:
            excluded, matched_rule = is_app_excluded(
                snap.source_exe,
                snap.source_app,
                snap.source_title,
                settings["excluded_apps"],
            )
            if excluded:
                msg = f"Skipped clip from excluded app ({matched_rule})."
                with self._lock:
                    self._last_skipped_reason = msg
                    self._skipped_count_session += 1
                return {"captured": False, "skipped": True, "message": msg, "reason": reason}

        if snap.kind == "empty":
            return {"captured": False, "empty": True, "message": "Clipboard is currently empty.", "reason": reason}

        item: Optional[dict[str, Any]] = None
        is_new = False

        if snap.kind == "files":
            if not settings["capture_files"] and not force:
                return {"captured": False, "skipped": True, "message": "File capture disabled."}
            item, is_new = self.db.save_files_item(
                paths=snap.files,
                source_app=snap.source_app,
                source_title=snap.source_title,
                formats=snap.formats,
            )
        elif snap.kind == "image" and snap.image_bytes:
            if not settings["capture_images"] and not force:
                return {"captured": False, "skipped": True, "message": "Image capture disabled."}
            screenshot_flag = is_screenshot_source(snap.source_app, snap.source_title)
            item, is_new = self.db.save_image_item(
                image_bytes=snap.image_bytes,
                ext=snap.image_ext,
                mime_type=snap.image_mime,
                width=snap.image_width,
                height=snap.image_height,
                source_app=snap.source_app,
                source_title=snap.source_title,
                formats=snap.formats,
                alt_text=snap.text,
                is_screenshot=screenshot_flag,
            )
            if is_new and settings["ocr_auto_enabled"] and item:
                self.enqueue_ocr(item["id"])
        elif snap.kind == "text" and snap.text:
            if not settings["capture_text"] and not force:
                return {"captured": False, "skipped": True, "message": "Text capture disabled."}
            category, lang = detect_text_category(snap.text)
            item, is_new = self.db.save_text_item(
                text=snap.text,
                category=category,
                language=lang,
                html_content=snap.html_content,
                source_app=snap.source_app,
                source_title=snap.source_title,
                formats=snap.formats,
            )

        if item is not None:
            with self._lock:
                self._last_capture_at = _now_iso()
                self._last_capture_kind = item["category"]
                self._last_skipped_reason = None
                self._capture_count_session += 1
            self.broker.publish(
                "item_captured" if is_new else "item_updated",
                {"item": item, "is_new": is_new, "reason": reason},
            )
            return {"captured": True, "is_new": is_new, "item": item, "reason": reason}

        return {"captured": False, "empty": True, "message": "Unsupported or empty clipboard content."}

    def copy_item_back(
        self,
        item_id: str,
        file_index: Optional[int] = None,
        override_text: Optional[str] = None,
    ) -> tuple[bool, str, Optional[dict[str, Any]]]:
        """Put a saved item (or individual file/folder, or OCR text) onto Windows clipboard."""
        item = self.db.get_item(item_id)
        if not item:
            return False, "Item not found.", None
        if item.get("is_locked"):
            return False, "Vault is locked. Unlock ClipVault to copy encrypted items.", item

        with self._lock:
            before_seq = get_sequence_number()
            self._recopy_in_progress = True

        ok = False
        msg = ""
        try:
            if override_text is not None:
                ok, msg = write_text_to_clipboard(override_text)
            elif item["item_type"] == "files":
                entries = item.get("files") or []
                if file_index is not None:
                    if not (0 <= file_index < len(entries)):
                        return False, "Selected file or folder index is out of range.", item
                    entry = entries[file_index]
                    single_paths = self.db.resolve_file_paths_for_copy({"files": [entry]})
                    if not single_paths:
                        return False, f'"{entry.get("name", "Item")}" is no longer available on disk.', item
                    ok, msg = write_files_to_clipboard(single_paths)
                    if ok:
                        kind_word = "folder" if entry.get("is_dir") else "file"
                        msg = f'Copied {kind_word} "{entry.get("name", "item")}" to clipboard.'
                else:
                    paths = self.db.resolve_file_paths_for_copy(item)
                    ok, msg = write_files_to_clipboard(paths)
                    if ok and len(entries) == 1:
                        kind_word = "folder" if entries[0].get("is_dir") else "file"
                        msg = f'Copied {kind_word} "{entries[0].get("name", "item")}" to clipboard.'
            elif item["item_type"] == "image":
                img_path = self.db.resolve_image_path(item)
                if not img_path:
                    return False, "Saved image file is missing on disk.", item
                ok, msg = write_image_to_clipboard(img_path.read_bytes(), ext=img_path.suffix.lstrip("."))
            else:
                ok, msg = write_text_to_clipboard(item["content"])
        finally:
            after_seq = get_sequence_number()
            with self._lock:
                if ok:
                    if after_seq != before_seq:
                        self._ignore_sequences.add(after_seq)
                    self._last_sequence = after_seq
                self._recopy_in_progress = False

        if ok:
            updated = self.db.bump_copy_count(item_id) if override_text is None else item
            if updated and override_text is None:
                self.broker.publish("item_updated", {"item": updated, "is_new": False, "reason": "recopy"})
            return True, msg, updated

        return False, msg, item

    def get_status(self) -> dict[str, Any]:
        settings = self.db.get_settings()
        with self._lock:
            return {
                "platform": "windows" if IS_WINDOWS else "non-windows",
                "is_windows": IS_WINDOWS,
                "monitor_running": self._running and bool(self._thread and self._thread.is_alive()),
                "capture_enabled": settings["capture_enabled"],
                "private_mode": settings["private_mode"],
                "vault_unlocked": self.db.crypto.is_unlocked,
                "encryption_enabled": self.db.crypto.is_enabled,
                "sequence_number": get_sequence_number() if IS_WINDOWS else 0,
                "last_sequence_seen": self._last_sequence,
                "last_capture_at": self._last_capture_at,
                "last_capture_kind": self._last_capture_kind,
                "last_error": self._last_error,
                "last_skipped_reason": self._last_skipped_reason,
                "session_captures": self._capture_count_session,
                "session_skipped": self._skipped_count_session,
                "sse_clients": self.broker.subscriber_count,
                "poll_interval_ms": int(self.poll_interval * 1000),
                "ocr_queue_size": self._ocr_queue.qsize(),
                "data_dir": str(self.db.data_dir),
                "recovery_notice": self.db.recovery_notice,
            }
