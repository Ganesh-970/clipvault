"""Multi-threaded HTTP API + SSE live event server for ClipVault 2.0.

Security guarantee:
- Binds strictly to 127.0.0.1 (never exposed to LAN/internet).
- NEVER logs clipboard contents, OCR text, passphrases, or AI prompts.
"""

from __future__ import annotations

import json
import mimetypes
import os
import queue
import re
import subprocess
import threading
import urllib.parse
import uuid
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Optional

from . import __version__
from .ai import AIRequestManager, check_ollama_status, run_ollama_action
from .classifier import detect_text_category, format_json_text
from .config import get_frontend_dir
from .db import ClipVaultDB
from .hotkeys import GlobalHotkeyManager
from .monitor import ClipboardMonitor, EventBroker
from .ocr import extract_text_from_image, get_ocr_status
from .sync.queue import SyncStore
from .win_clipboard import IS_WINDOWS, read_clipboard, write_text_to_clipboard

ITEM_ROUTE_RE = re.compile(r"^/api/items/([a-fA-F0-9]{16,64})(?:/(copy|image|thumb|reveal|ocr|format-json))?$")
COLLECTION_ROUTE_RE = re.compile(r"^/api/collections/([a-fA-F0-9]{8,32})$")
SYNC_DEVICE_RE = re.compile(r"^/api/sync/devices/([a-zA-Z0-9_\-]{1,64})$")


class ClipVaultApp:
    """Shared runtime container attached to the HTTP server."""

    def __init__(
        self,
        db: ClipVaultDB,
        broker: EventBroker,
        monitor: ClipboardMonitor,
        hotkeys: Optional[GlobalHotkeyManager] = None,
    ) -> None:
        self.db = db
        self.broker = broker
        self.monitor = monitor
        self.hotkeys = hotkeys
        self.ai_manager = AIRequestManager()
        self.sync_store = SyncStore(db._conn, db._lock)
        self.frontend_dir = get_frontend_dir()


class ClipVaultHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, server_address: tuple[str, int], app: ClipVaultApp) -> None:
        self.app = app
        super().__init__(server_address, ClipVaultHandler)

    def handle_error(self, request: Any, client_address: Any) -> None:
        import sys

        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError, TimeoutError)):
            return
        super().handle_error(request, client_address)


class ClipVaultHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        # Only emit route-level status when verbose is enabled; never log bodies or query secrets
        if os.environ.get("CLIPVAULT_VERBOSE") == "1":
            super().log_message("%s", self.command)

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
        self.send_header("X-Content-Type-Options", "nosniff")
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

    def _serve_file(self, target: Path, content_type: str, cache_control: str = "no-cache") -> None:
        data = target.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", cache_control)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)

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
        self._serve_file(target, content_type, cache_control="no-cache")

    # -------------------- GET --------------------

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
                    "hotkeys": self.app.hotkeys.get_status() if self.app.hotkeys else {},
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

        if path == "/api/collections":
            self._send_json({"collections": self.app.db.list_collections()})
            return

        if path == "/api/export":
            if not self.app.db.crypto.is_unlocked:
                self._send_json({"error": "Unlock vault before exporting."}, status=423)
                return
            data = self.app.db.export_metadata()
            self._send_json(
                data,
                status=200,
                extra_headers={"Content-Disposition": 'attachment; filename="clipvault-backup.json"'},
            )
            return

        if path == "/api/backups":
            self._send_json({"backups": self.app.db.list_backups()})
            return

        if path == "/api/integrity":
            self._send_json(self.app.db.check_integrity())
            return

        if path == "/api/ocr/status":
            settings = self.app.db.get_settings()
            self._send_json(get_ocr_status(settings["ocr_tesseract_path"]))
            return

        if path == "/api/ai/status":
            settings = self.app.db.get_settings()
            endpoint = qs.get("endpoint", [settings["ai_endpoint"]])[0]
            self._send_json(check_ollama_status(endpoint))
            return

        if path == "/api/hotkeys":
            settings = self.app.db.get_settings()
            self._send_json(
                {
                    "enabled": settings["hotkeys_enabled"],
                    "hotkeys": settings["hotkeys"],
                    "status": self.app.hotkeys.get_status() if self.app.hotkeys else {},
                }
            )
            return

        if path == "/api/sync/status":
            settings = self.app.db.get_settings()
            self._send_json(
                self.app.sync_store.get_architecture_status(
                    settings["local_device_id"],
                    settings["local_device_name"],
                )
            )
            return

        if path == "/api/items":
            search = qs.get("search", [""])[0]
            category = qs.get("category", ["all"])[0]
            sort = qs.get("sort", ["newest"])[0]
            tag = qs.get("tag", [""])[0]
            collection_id = qs.get("collection_id", [""])[0]
            date_range = qs.get("date_range", [""])[0]
            pinned_only = qs.get("pinned", ["false"])[0].lower() == "true"
            favorite_only = qs.get("favorite", ["false"])[0].lower() == "true"
            sensitive_only = qs.get("sensitive", ["false"])[0].lower() == "true"
            date_from = _opt_float(qs.get("date_from", [None])[0])
            date_to = _opt_float(qs.get("date_to", [None])[0])
            try:
                limit = int(qs.get("limit", ["120"])[0])
            except ValueError:
                limit = 120
            try:
                offset = int(qs.get("offset", ["0"])[0])
            except ValueError:
                offset = 0

            result = self.app.db.search_items(
                search=search,
                category=category,
                sort=sort,
                pinned_only=pinned_only,
                favorite_only=favorite_only,
                sensitive_only=sensitive_only,
                collection_id=collection_id,
                tag=tag,
                date_range=date_range,
                date_from=date_from,
                date_to=date_to,
                limit=limit,
                offset=offset,
            )
            self._send_json(result)
            return

        m = ITEM_ROUTE_RE.match(path)
        if m:
            item_id, action = m.group(1), m.group(2)
            item = self.app.db.get_item(item_id)
            if not item:
                self._send_json({"error": "Item not found"}, status=404)
                return
            if action in ("image", "thumb"):
                target = (
                    self.app.db.resolve_thumbnail_path(item)
                    if action == "thumb"
                    else self.app.db.resolve_image_path(item)
                )
                if not target:
                    self._send_json({"error": "Image file not found"}, status=404)
                    return
                mime = "image/png" if action == "thumb" and target.suffix.lower() == ".png" else (item.get("image_mime") or "image/png")
                self._serve_file(target, mime, cache_control="public, max-age=31536000, immutable")
                return
            if action is None:
                self._send_json(item)
                return

        if path == "/" or path == "/index.html":
            index_path = (self.app.frontend_dir.resolve() / "index.html")
            if index_path.is_file():
                html = index_path.read_text(encoding="utf-8")
                theme = self.app.db.get_settings().get("theme", "dark")
                html = html.replace('data-theme="dark"', f'data-theme="{theme}"', 1)
                data = html.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-cache")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.write(data)
                return
            self._serve_static("index.html")
            return
        if not path.startswith("/api/"):
            self._serve_static(path)
            return

        self._send_json({"error": "Endpoint not found"}, status=404)

    # -------------------- POST --------------------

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
            try:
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
                    collection_id=body.get("collection_id"),
                    favorite=bool(body.get("favorite", False)),
                )
            except RuntimeError as exc:
                self._send_json({"error": str(exc)}, status=423)
                return
            self.app.broker.publish("item_captured" if is_new else "item_updated", {"item": item, "is_new": is_new})
            self._send_json({"item": item, "is_new": is_new}, status=201 if is_new else 200)
            return

        if path == "/api/items/bulk":
            try:
                body = self._read_json()
            except ValueError:
                self._send_json({"error": "Invalid JSON body"}, status=400)
                return
            ids = body.get("ids")
            action = str(body.get("action", "")).lower()
            if not isinstance(ids, list) or not ids:
                self._send_json({"error": "Provide a non-empty list of item IDs."}, status=400)
                return
            if action == "delete":
                count = self.app.db.bulk_delete(ids)
                self.app.broker.publish("bulk_updated", {"action": "delete", "count": count})
                self._send_json({"ok": True, "count": count, "stats": self.app.db.get_stats()})
                return
            if action == "pin":
                count = self.app.db.bulk_update(ids, pinned=bool(body.get("value", True)))
            elif action == "favorite":
                count = self.app.db.bulk_update(ids, favorite=bool(body.get("value", True)))
            elif action == "move_collection":
                count = self.app.db.bulk_update(ids, collection_id=body.get("collection_id"))
            else:
                self._send_json({"error": f"Unknown bulk action: {action}"}, status=400)
                return
            self.app.broker.publish("bulk_updated", {"action": action, "count": count})
            self._send_json({"ok": True, "count": count, "stats": self.app.db.get_stats()})
            return

        if path == "/api/collections":
            try:
                body = self._read_json()
                col = self.app.db.create_collection(
                    name=str(body.get("name", "")),
                    color=str(body.get("color", "#0ea5e9")),
                    icon=str(body.get("icon", "◈")),
                    description=str(body.get("description", "")),
                )
            except (ValueError, json.JSONDecodeError) as exc:
                self._send_json({"error": str(exc)}, status=400)
                return
            self.app.broker.publish("collections_updated", {"collection": col})
            self._send_json({"collection": col}, status=201)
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

        if path == "/api/clear-all":
            try:
                body = self._read_json()
            except ValueError:
                body = {}
            if body.get("confirm") != "DELETE_ALL":
                self._send_json({"error": "Explicit confirmation required."}, status=400)
                return
            deleted = self.app.db.clear_all_items()
            self.app.broker.publish("vault_cleared", {"deleted": deleted, "all": True})
            self._send_json({"ok": True, "deleted": deleted, "stats": self.app.db.get_stats()})
            return

        if path == "/api/cleanup":
            deleted = self.app.db.apply_retention_cleanup()
            if deleted > 0:
                self.app.broker.publish("vault_cleared", {"deleted": deleted, "reason": "retention"})
            self._send_json({"ok": True, "deleted": deleted, "stats": self.app.db.get_stats()})
            return

        if path == "/api/backups":
            try:
                body = self._read_json()
            except ValueError:
                body = {}
            include_media = bool(body.get("include_media", True))
            result = self.app.db.create_backup(include_media=include_media)
            self._send_json(result, status=201)
            return

        if path == "/api/backups/restore":
            try:
                body = self._read_json()
            except ValueError:
                self._send_json({"error": "Invalid JSON body"}, status=400)
                return
            filename = os.path.basename(str(body.get("filename", "")))
            if not filename:
                self._send_json({"error": "Provide a backup filename."}, status=400)
                return
            archive_path = (self.app.db.backups_dir / filename).resolve()
            if not str(archive_path).startswith(str(self.app.db.backups_dir.resolve())) or not archive_path.is_file():
                self._send_json({"error": "Backup file not found."}, status=404)
                return
            res = self.app.db.restore_backup(archive_path)
            if res.get("ok"):
                self.app.broker.publish("vault_restored", res)
                self._send_json(res, status=200)
            else:
                self._send_json(res, status=400)
            return

        if path == "/api/security/enable":
            try:
                body = self._read_json()
                status = self.app.db.enable_encryption(str(body.get("passphrase", "")))
            except (ValueError, RuntimeError) as exc:
                self._send_json({"error": str(exc)}, status=400)
                return
            self.app.broker.publish("security_updated", status)
            self._send_json({"ok": True, "encryption": status})
            return

        if path == "/api/security/disable":
            try:
                body = self._read_json()
                status = self.app.db.disable_encryption(str(body.get("passphrase", "")))
            except (ValueError, RuntimeError) as exc:
                self._send_json({"error": str(exc)}, status=400)
                return
            self.app.broker.publish("security_updated", status)
            self._send_json({"ok": True, "encryption": status})
            return

        if path == "/api/security/unlock":
            try:
                body = self._read_json()
                ok = self.app.db.unlock_vault(str(body.get("passphrase", "")))
            except RuntimeError as exc:
                self._send_json({"error": str(exc)}, status=400)
                return
            if not ok:
                self._send_json({"ok": False, "error": "Incorrect passphrase."}, status=403)
                return
            status = self.app.db.crypto.status()
            self.app.broker.publish("security_updated", status)
            self._send_json({"ok": True, "encryption": status})
            return

        if path == "/api/security/lock":
            self.app.db.lock_vault()
            status = self.app.db.crypto.status()
            self.app.broker.publish("security_updated", status)
            self._send_json({"ok": True, "encryption": status})
            return

        if path == "/api/ai/run":
            self._handle_ai_run()
            return

        if path == "/api/ai/cancel":
            try:
                body = self._read_json()
            except ValueError:
                body = {}
            req_id = str(body.get("request_id", ""))
            cancelled = self.app.ai_manager.cancel(req_id)
            self._send_json({"ok": True, "cancelled": cancelled})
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
                override_text: Optional[str] = None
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
                if body.get("copy_ocr"):
                    item_rec = self.app.db.get_item(item_id)
                    if not item_rec or not item_rec.get("ocr_text"):
                        self._send_json({"ok": False, "error": "No OCR text available for this image."}, status=400)
                        return
                    override_text = item_rec["ocr_text"]
                elif "custom_text" in body and isinstance(body["custom_text"], str):
                    override_text = body["custom_text"]

                ok, msg, item = self.app.monitor.copy_item_back(
                    item_id,
                    file_index=file_index,
                    override_text=override_text,
                )
                if not item and not ok:
                    self._send_json({"ok": False, "error": msg}, status=404)
                    return
                self._send_json({"ok": ok, "message": msg, "item": item}, status=200 if ok else 500)
                return

            if action == "ocr":
                item = self.app.db.get_item(item_id)
                if not item or item["item_type"] != "image":
                    self._send_json({"ok": False, "error": "OCR applies to image clips only."}, status=400)
                    return
                img_path = self.app.db.resolve_image_path(item)
                if not img_path:
                    self._send_json({"ok": False, "error": "Image file not found on disk."}, status=404)
                    return
                settings = self.app.db.get_settings()
                res = extract_text_from_image(
                    img_path,
                    custom_path=settings["ocr_tesseract_path"],
                    lang=settings["ocr_lang"],
                )
                updated = self.app.db.update_ocr_result(item_id, res.get("text", ""), res.get("status", "error"))
                if updated:
                    self.app.broker.publish("item_updated", {"item": updated, "is_new": False, "reason": "ocr"})
                self._send_json({**res, "item": updated}, status=200 if res["ok"] else 200)
                return

            if action == "format-json":
                item = self.app.db.get_item(item_id)
                if not item:
                    self._send_json({"error": "Item not found"}, status=404)
                    return
                try:
                    body = self._read_json()
                except ValueError:
                    body = {}
                mode = "minify" if body.get("mode") == "minify" else "pretty"
                res = format_json_text(item["content"], mode=mode)
                self._send_json(res, status=200 if res["ok"] else 400)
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
                elif item["category"] == "file_path":
                    p = Path(item["content"].strip().strip('"').strip("'"))
                    if p.exists():
                        target = p
                if not target or not target.exists():
                    self._send_json({"ok": False, "error": "File not found on disk."}, status=404)
                    return
                if IS_WINDOWS:
                    subprocess.Popen(["explorer.exe", f"/select,{target}"])
                self._send_json({"ok": True, "path": str(target)})
                return

        self._send_json({"error": "Endpoint not found"}, status=404)

    # -------------------- PATCH --------------------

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
            if self.app.hotkeys and ("hotkeys" in body or "hotkeys_enabled" in body):
                self.app.hotkeys.start(settings["hotkeys"], enabled=settings["hotkeys_enabled"])
            self.app.broker.publish("settings_updated", {"settings": settings})
            self._send_json(settings)
            return

        mc = COLLECTION_ROUTE_RE.match(path)
        if mc:
            cid = mc.group(1)
            try:
                body = self._read_json()
                col = self.app.db.update_collection(
                    cid,
                    name=body.get("name") if "name" in body else None,
                    color=body.get("color") if "color" in body else None,
                    icon=body.get("icon") if "icon" in body else None,
                    description=body.get("description") if "description" in body else None,
                )
            except (ValueError, json.JSONDecodeError) as exc:
                self._send_json({"error": str(exc)}, status=400)
                return
            if not col:
                self._send_json({"error": "Collection not found"}, status=404)
                return
            self.app.broker.publish("collections_updated", {"collection": col})
            self._send_json({"collection": col})
            return

        m = ITEM_ROUTE_RE.match(path)
        if m and m.group(2) is None:
            item_id = m.group(1)
            try:
                body = self._read_json()
            except ValueError:
                self._send_json({"error": "Invalid JSON body"}, status=400)
                return
            try:
                updated = self.app.db.update_item(
                    item_id,
                    title=body.get("title") if "title" in body else None,
                    note=body.get("note") if "note" in body else None,
                    tags=body.get("tags") if isinstance(body.get("tags"), list) else None,
                    pinned=bool(body.get("pinned")) if "pinned" in body else None,
                    favorite=bool(body.get("favorite")) if "favorite" in body else None,
                    collection_id=body.get("collection_id") if "collection_id" in body else "__UNSET__",
                    content=body.get("content") if "content" in body else None,
                )
            except RuntimeError as exc:
                self._send_json({"error": str(exc)}, status=423)
                return
            if not updated:
                self._send_json({"error": "Item not found"}, status=404)
                return
            self.app.broker.publish("item_updated", {"item": updated, "is_new": False})
            self._send_json({"item": updated})
            return

        self._send_json({"error": "Endpoint not found"}, status=404)

    # -------------------- DELETE --------------------

    def do_DELETE(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)

        mc = COLLECTION_ROUTE_RE.match(parsed.path)
        if mc:
            deleted = self.app.db.delete_collection(mc.group(1))
            if not deleted:
                self._send_json({"error": "Collection not found"}, status=404)
                return
            self.app.broker.publish("collections_updated", {"deleted_id": mc.group(1)})
            self._send_json({"ok": True, "stats": self.app.db.get_stats()})
            return

        ms = SYNC_DEVICE_RE.match(parsed.path)
        if ms:
            ok = self.app.sync_store.revoke_device(ms.group(1))
            self._send_json({"ok": ok}, status=200 if ok else 404)
            return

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

    # -------------------- AI & Diagnostics --------------------

    def _handle_ai_run(self) -> None:
        try:
            body = self._read_json()
        except ValueError:
            self._send_json({"error": "Invalid JSON body"}, status=400)
            return
        settings = self.app.db.get_settings()
        if not settings["ai_enabled"]:
            self._send_json({"ok": False, "status": "disabled", "error": "AI Assistant is disabled in Settings."}, status=403)
            return

        item_id = str(body.get("item_id", ""))
        item = self.app.db.get_item(item_id) if item_id else None
        if item and item.get("is_locked"):
            self._send_json({"ok": False, "status": "locked", "error": "Unlock vault before running AI actions."}, status=423)
            return
        text = str(body.get("text", "")) or (
            item["ocr_text"] if (item and item["item_type"] == "image" and item.get("ocr_text")) else (item["content"] if item else "")
        )
        action = str(body.get("action", "summarize"))
        model = str(body.get("model") or settings["ai_model"] or "")
        endpoint = str(body.get("endpoint") or settings["ai_endpoint"])
        target_language = str(body.get("target_language", "English"))
        consent = bool(body.get("consent", False))
        request_id = str(body.get("request_id") or uuid.uuid4().hex)

        cancel_ev = self.app.ai_manager.register(request_id)
        try:
            res = run_ollama_action(
                action=action,
                content=text,
                model=model,
                endpoint_url=endpoint,
                target_language=target_language,
                allow_external=settings["ai_allow_external"],
                consent=consent,
                cancel_event=cancel_ev,
            )
            res["request_id"] = request_id
            status_code = 200 if res.get("ok") else (403 if res.get("status") == "consent_required" else 200)
            self._send_json(res, status=status_code)
        finally:
            self.app.ai_manager.finish(request_id)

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
            hello = json.dumps({"type": "connected", "data": self.app.monitor.get_status()})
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


def _opt_float(val: Optional[str]) -> Optional[float]:
    if not val:
        return None
    try:
        return float(val)
    except ValueError:
        return None
