"""Multi-threaded HTTP API + SSE live event server for ClipVault."""

from __future__ import annotations

import json
import mimetypes
import os
import queue
import re
import subprocess
import sys
import threading
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Optional

from . import __version__
from .classifier import detect_text_category
from .config import get_frontend_dir
from .db import ClipVaultDB
from .monitor import ClipboardMonitor, EventBroker
from .win_clipboard import IS_WINDOWS, read_clipboard, write_text_to_clipboard

ITEM_ROUTE_RE = re.compile(r"^/api/items/([a-fA-F0-9]{16,64})(?:/(copy|image|reveal))?$")


class ClipVaultApp:
    """Shared runtime container attached to the HTTP server."""

    def __init__(self, db: ClipVaultDB, broker: EventBroker, monitor: ClipboardMonitor) -> None:
        self.db = db
        self.broker = broker
        self.monitor = monitor
        self.frontend_dir = get_frontend_dir()


class ClipVaultHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, server_address: tuple[str, int], app: ClipVaultApp) -> None:
        self.app = app
        super().__init__(server_address, ClipVaultHandler)


class ClipVaultHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        # Keep console output quiet unless running with verbose flag
        if os.environ.get("CLIPVAULT_VERBOSE") == "1":
            super().log_message(format, *args)

    @property
    def app(self) -> ClipVaultApp:
        return self.server.app  # type: ignore[attr-defined]

    # -------------------- Helpers --------------------

    def _send_json(self, payload: Any, status: int = 200, extra_headers: Optional[dict[str, str]] = None) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> dict[str, Any]:
        length_raw = self.headers.get("Content-Length", "0")
        try:
            length = int(length_raw)
        except ValueError:
            return {}
        if length <= 0 or length > 20 * 1024 * 1024:
            return {}
        raw = self.rfile.read(length)
        if not raw:
            return {}
        data = json.loads(raw.decode("utf-8"))
        return data if isinstance(data, dict) else {}

    def _serve_static(self, rel_path: str) -> None:
        base = self.app.frontend_dir.resolve()
        target = (base / rel_path.lstrip("/")).resolve()
        if not str(target).startswith(str(base)) or not target.is_file():
            self._send_json({"error": "Not found"}, status=404)
            return
        mime, _ = mimetypes.guess_type(str(target))
        content_type = mime or "application/octet-stream"
        if content_type.startswith(("text/", "application/javascript")):
            content_type += "; charset=utf-8"
        data = target.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(data)

    # -------------------- Routing --------------------

    def do_GET(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if path == "/api/health":
            self._send_json(
                {
                    "ok": True,
                    "version": __version__,
                    "status": self.app.monitor.get_status(),
                    "stats": self.app.db.get_stats(),
                }
            )
            return

        if path == "/api/events":
            self._handle_sse()
            return

        if path == "/api/stats":
            self._send_json(self.app.db.get_stats())
            return

        if path == "/api/settings":
            self._send_json(self.app.db.get_settings())
            return

        if path == "/api/export":
            data = self.app.db.export_metadata()
            self._send_json(
                data,
                status=200,
                extra_headers={"Content-Disposition": 'attachment; filename="clipvault-backup.json"'},
            )
            return

        if path == "/api/items":
            search = qs.get("search", [""])[0]
            category = qs.get("category", ["all"])[0]
            sort = qs.get("sort", ["newest"])[0]
            tag = qs.get("tag", [""])[0]
            pinned_only = qs.get("pinned", ["false"])[0].lower() == "true"
            try:
                limit = int(qs.get("limit", ["500"])[0])
            except ValueError:
                limit = 500
            try:
                offset = int(qs.get("offset", ["0"])[0])
            except ValueError:
                offset = 0
            items = self.app.db.list_items(
                search=search,
                category=category,
                sort=sort,
                pinned_only=pinned_only,
                tag=tag,
                limit=limit,
                offset=offset,
            )
            self._send_json({"items": items, "count": len(items)})
            return

        m = ITEM_ROUTE_RE.match(path)
        if m:
            item_id, action = m.group(1), m.group(2)
            item = self.app.db.get_item(item_id)
            if not item:
                self._send_json({"error": "Item not found"}, status=404)
                return
            if action == "image":
                img_path = self.app.db.resolve_image_path(item)
                if not img_path:
                    self._send_json({"error": "Image file not found"}, status=404)
                    return
                data = img_path.read_bytes()
                mime = item.get("image_mime") or "image/png"
                self.send_response(200)
                self.send_header("Content-Type", mime)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "public, max-age=31536000, immutable")
                self.end_headers()
                self.wfile.write(data)
                return
            if action is None:
                self._send_json(item)
                return

        # Static frontend assets
        if path == "/" or path == "/index.html":
            self._serve_static("index.html")
            return
        if not path.startswith("/api/"):
            self._serve_static(path)
            return

        self._send_json({"error": "Endpoint not found"}, status=404)

    def do_POST(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if path == "/api/items":
            try:
                body = self._read_json()
            except ValueError:
                self._send_json({"error": "Invalid JSON body"}, status=400)
                return
            content = str(body.get("content", ""))
            if not content.strip():
                self._send_json({"error": "Content cannot be empty"}, status=400)
                return
            category, lang = detect_text_category(content)
            tags = body.get("tags") if isinstance(body.get("tags"), list) else []
            item, is_new = self.app.db.save_text_item(
                text=content,
                category=category,
                language=lang,
                source_app="ClipVault",
                source_title="Manual entry",
                formats=["MANUAL_NOTE"],
                custom_title=body.get("title"),
                tags=tags,
                note=str(body.get("note", "")),
            )
            self.app.broker.publish("item_captured" if is_new else "item_updated", {"item": item, "is_new": is_new})
            self._send_json({"item": item, "is_new": is_new}, status=201 if is_new else 200)
            return

        if path == "/api/capture":
            result = self.app.monitor.capture_now(force=True, reason="manual_button")
            self._send_json(result, status=200)
            return

        if path == "/api/clear-unpinned":
            deleted = self.app.db.clear_unpinned()
            self.app.broker.publish("vault_cleared", {"deleted": deleted})
            self._send_json({"ok": True, "deleted": deleted, "stats": self.app.db.get_stats()})
            return

        if path == "/api/open-vault-folder":
            folder = str(self.app.db.data_dir)
            if IS_WINDOWS:
                try:
                    os.startfile(folder)  # type: ignore[attr-defined]
                except OSError as exc:
                    self._send_json({"ok": False, "error": str(exc)}, status=500)
                    return
            self._send_json({"ok": True, "path": folder})
            return

        if path == "/api/diagnostics/self-test":
            result = self._run_clipboard_self_test()
            self._send_json(result, status=200 if result["ok"] else 500)
            return

        m = ITEM_ROUTE_RE.match(path)
        if m:
            item_id, action = m.group(1), m.group(2)
            if action == "copy":
                file_index: Optional[int] = None
                try:
                    body = self._read_json()
                except ValueError:
                    body = {}
                if "file_index" in body and body["file_index"] is not None:
                    try:
                        file_index = int(body["file_index"])
                    except (ValueError, TypeError):
                        self._send_json({"ok": False, "error": "Invalid file_index"}, status=400)
                        return
                ok, msg, item = self.app.monitor.copy_item_back(item_id, file_index=file_index)
                if not item and not ok:
                    self._send_json({"ok": False, "error": msg}, status=404)
                    return
                self._send_json({"ok": ok, "message": msg, "item": item}, status=200 if ok else 500)
                return
            if action == "reveal":
                item = self.app.db.get_item(item_id)
                if not item:
                    self._send_json({"error": "Item not found"}, status=404)
                    return
                target: Optional[Path] = None
                if item["item_type"] == "image":
                    target = self.app.db.resolve_image_path(item)
                elif item["item_type"] == "files":
                    paths = self.app.db.resolve_file_paths_for_copy(item)
                    if paths:
                        target = Path(paths[0])
                if not target or not target.exists():
                    self._send_json({"ok": False, "error": "File not found on disk."}, status=404)
                    return
                if IS_WINDOWS:
                    subprocess.Popen(["explorer.exe", f"/select,{target}"])
                self._send_json({"ok": True, "path": str(target)})
                return

        self._send_json({"error": "Endpoint not found"}, status=404)

    def do_PATCH(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if path == "/api/settings":
            try:
                body = self._read_json()
            except ValueError:
                self._send_json({"error": "Invalid JSON body"}, status=400)
                return
            settings = self.app.db.update_settings(body)
            self.app.broker.publish("settings_updated", {"settings": settings})
            self._send_json(settings)
            return

        m = ITEM_ROUTE_RE.match(path)
        if m and m.group(2) is None:
            item_id = m.group(1)
            try:
                body = self._read_json()
            except ValueError:
                self._send_json({"error": "Invalid JSON body"}, status=400)
                return
            updated = self.app.db.update_item(
                item_id,
                title=body.get("title") if "title" in body else None,
                note=body.get("note") if "note" in body else None,
                tags=body.get("tags") if isinstance(body.get("tags"), list) else None,
                pinned=bool(body.get("pinned")) if "pinned" in body else None,
                content=body.get("content") if "content" in body else None,
            )
            if not updated:
                self._send_json({"error": "Item not found"}, status=404)
                return
            self.app.broker.publish("item_updated", {"item": updated, "is_new": False})
            self._send_json({"item": updated})
            return

        self._send_json({"error": "Endpoint not found"}, status=404)

    def do_DELETE(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        m = ITEM_ROUTE_RE.match(parsed.path)
        if m and m.group(2) is None:
            item_id = m.group(1)
            deleted = self.app.db.delete_item(item_id)
            if not deleted:
                self._send_json({"error": "Item not found"}, status=404)
                return
            self.app.broker.publish("item_deleted", {"id": item_id})
            self._send_json({"ok": True, "id": item_id, "stats": self.app.db.get_stats()})
            return
        self._send_json({"error": "Endpoint not found"}, status=404)

    def _run_clipboard_self_test(self) -> dict[str, Any]:
        if not IS_WINDOWS:
            return {"ok": False, "error": "Windows clipboard self-test requires Windows."}
        probe = f"ClipVault Self-Test ✅ {threading.get_ident()}"
        prev = read_clipboard(respect_exclusions=False)
        ok_w, msg_w = write_text_to_clipboard(probe)
        if not ok_w:
            return {"ok": False, "error": f"Write failed: {msg_w}"}
        snap = read_clipboard(respect_exclusions=False)
        matched = snap.kind == "text" and snap.text == probe
        # Restore previous plain text if there was one
        if prev.kind == "text" and prev.text:
            write_text_to_clipboard(prev.text)
        return {
            "ok": matched,
            "write_ok": ok_w,
            "read_kind": snap.kind,
            "read_match": matched,
            "sequence_number": snap.sequence_number,
            "message": (
                "Windows clipboard read/write verified with Unicode & emoji!"
                if matched
                else f"Mismatch during self-test: got kind={snap.kind}, error={snap.error}"
            ),
        }

    def _handle_sse(self) -> None:
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()

        q = self.app.broker.subscribe()
        try:
            # Initial hello with live status
            hello = json.dumps(
                {"type": "connected", "data": self.app.monitor.get_status()}
            )
            self.wfile.write(f"data: {hello}\n\n".encode("utf-8"))
            self.wfile.flush()

            while True:
                try:
                    event = q.get(timeout=15.0)
                    encoded = json.dumps(event, ensure_ascii=False)
                    self.wfile.write(f"data: {encoded}\n\n".encode("utf-8"))
                    self.wfile.flush()
                except queue.Empty:
                    self.wfile.write(b": heartbeat\n\n")
                    self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass
        finally:
            self.app.broker.unsubscribe(q)
