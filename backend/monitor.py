"""Real-time Windows clipboard watcher with SSE broadcast and diagnostics."""

from __future__ import annotations

import queue
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable, Optional

from .classifier import detect_text_category
from .config import POLL_INTERVAL_SECONDS
from .db import ClipVaultDB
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
    """Thread-safe pub/sub broker for Server-Sent Events."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._clients: list[queue.Queue[dict[str, Any]]] = []

    def subscribe(self) -> queue.Queue[dict[str, Any]]:
        q: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=100)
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
        self._running: bool = False

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._running = True
        # Capture whatever is ALREADY on the clipboard at startup so nothing copied earlier is missed!
        if IS_WINDOWS:
            try:
                self.capture_now(force=True, reason="startup")
            except Exception as exc:
                self._last_error = str(exc)
        self._thread = threading.Thread(target=self._run_loop, name="ClipVaultMonitor", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        self._running = False
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)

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
                        if settings["capture_enabled"]:
                            self.capture_now(force=False, reason="change")
                        else:
                            with self._lock:
                                self._last_sequence = seq
                                self._last_skipped_reason = "Capture paused by user"
            except Exception as exc:
                with self._lock:
                    self._last_error = str(exc)
            self._stop_event.wait(self.poll_interval)

    def capture_now(self, force: bool = True, reason: str = "manual") -> dict[str, Any]:
        """Read current Windows clipboard and persist into the permanent vault."""
        settings = self.db.get_settings()
        snap = read_clipboard(respect_exclusions=settings["respect_password_exclusions"])

        with self._lock:
            self._last_sequence = snap.sequence_number

        if snap.error:
            with self._lock:
                self._last_error = snap.error
            # Do NOT advance sequence on temporary lock error so next tick retries!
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
            )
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
    ) -> tuple[bool, str, Optional[dict[str, Any]]]:
        """Put a permanently saved item (or a single file/folder inside it) back onto the Windows clipboard."""
        item = self.db.get_item(item_id)
        if not item:
            return False, "Item not found.", None

        with self._lock:
            before_seq = get_sequence_number()
            self._recopy_in_progress = True

        ok = False
        msg = ""
        try:
            if item["item_type"] == "files":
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
            updated = self.db.bump_copy_count(item_id)
            if updated:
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
                "sequence_number": get_sequence_number() if IS_WINDOWS else 0,
                "last_sequence_seen": self._last_sequence,
                "last_capture_at": self._last_capture_at,
                "last_capture_kind": self._last_capture_kind,
                "last_error": self._last_error,
                "last_skipped_reason": self._last_skipped_reason,
                "session_captures": self._capture_count_session,
                "sse_clients": self.broker.subscriber_count,
                "poll_interval_ms": int(self.poll_interval * 1000),
                "data_dir": str(self.db.data_dir),
            }
