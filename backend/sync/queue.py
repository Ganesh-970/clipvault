"""Persistent SQLite storage for registered sync devices and offline change queue."""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from typing import Any, Optional

from .crypto import HAS_SYNC_CRYPTO, generate_device_keypair
from .models import SyncOperation
from .protocol import SYNC_PROTOCOL_VERSION, build_pairing_manifest


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class SyncStore:
    """Manages sync device registration records & persistent offline operation queue."""

    def __init__(self, conn: sqlite3.Connection, lock: threading.RLock) -> None:
        self._conn = conn
        self._lock = lock

    def list_devices(self, include_revoked: bool = False) -> list[dict[str, Any]]:
        sql = "SELECT * FROM sync_devices" + ("" if include_revoked else " WHERE revoked = 0") + " ORDER BY paired_at DESC"
        with self._lock:
            rows = self._conn.execute(sql).fetchall()
        return [
            {
                "device_id": r["device_id"],
                "device_name": r["device_name"],
                "platform": r["platform"],
                "public_key_b64": r["public_key_b64"],
                "fingerprint": r["fingerprint"],
                "trusted": bool(r["trusted"]),
                "paired_at": r["paired_at"],
                "last_seen_at": r["last_seen_at"],
                "revoked": bool(r["revoked"]),
            }
            for r in rows
        ]

    def register_device(
        self,
        device_id: str,
        device_name: str,
        platform: str,
        public_key_b64: str,
        fingerprint: str,
        trusted: bool = False,
    ) -> dict[str, Any]:
        now = _now_iso()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO sync_devices(device_id, device_name, platform, public_key_b64, fingerprint, trusted, paired_at, revoked)
                VALUES (?, ?, ?, ?, ?, ?, ?, 0)
                ON CONFLICT(device_id) DO UPDATE SET
                    device_name=excluded.device_name,
                    public_key_b64=excluded.public_key_b64,
                    fingerprint=excluded.fingerprint,
                    trusted=excluded.trusted,
                    revoked=0
                """,
                (device_id[:64], device_name[:80], platform[:24], public_key_b64, fingerprint, 1 if trusted else 0, now),
            )
            self._conn.commit()
        return next(d for d in self.list_devices(include_revoked=True) if d["device_id"] == device_id[:64])

    def revoke_device(self, device_id: str) -> bool:
        with self._lock:
            cur = self._conn.execute("UPDATE sync_devices SET revoked = 1, trusted = 0 WHERE device_id = ?", (device_id,))
            self._conn.commit()
            return cur.rowcount > 0

    def enqueue(self, op: SyncOperation) -> int:
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO sync_queue(op_id, entity_type, entity_id, op_type, payload_json, hlc_ts, device_id, created_at, status)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending')
                """,
                (
                    op.op_id,
                    op.entity_type,
                    op.entity_id,
                    op.op_type,
                    json.dumps(op.payload, ensure_ascii=False),
                    op.hlc_ts,
                    op.device_id,
                    _now_iso(),
                ),
            )
            self._conn.commit()
            return int(cur.lastrowid or 0)

    def pending_ops(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM sync_queue WHERE status = 'pending' ORDER BY seq ASC LIMIT ?",
                (max(1, min(500, limit)),),
            ).fetchall()
        return [
            {
                "seq": r["seq"],
                "op_id": r["op_id"],
                "entity_type": r["entity_type"],
                "entity_id": r["entity_id"],
                "op_type": r["op_type"],
                "payload": json.loads(r["payload_json"]),
                "hlc_ts": r["hlc_ts"],
                "device_id": r["device_id"],
                "created_at": r["created_at"],
                "attempts": r["attempts"],
            }
            for r in rows
        ]

    def mark_acked(self, op_id: str) -> None:
        with self._lock:
            self._conn.execute("UPDATE sync_queue SET status = 'acked' WHERE op_id = ?", (op_id,))
            self._conn.commit()

    def queue_count(self) -> int:
        with self._lock:
            return int(self._conn.execute("SELECT COUNT(*) FROM sync_queue WHERE status = 'pending'").fetchone()[0])

    def get_architecture_status(self, device_id: str, device_name: str) -> dict[str, Any]:
        pairing_preview: Optional[dict[str, Any]] = None
        if HAS_SYNC_CRYPTO:
            kp = generate_device_keypair()
            pairing_preview = build_pairing_manifest(
                device_id=device_id,
                device_name=device_name,
                public_key_b64=kp["public_key_b64"],
                fingerprint=kp["fingerprint"],
            )
        return {
            "implemented_transport": False,
            "status": "architecture_ready",
            "protocol_version": SYNC_PROTOCOL_VERSION,
            "crypto_available": HAS_SYNC_CRYPTO,
            "local_device_id": device_id,
            "local_device_name": device_name,
            "registered_devices": self.list_devices(),
            "pending_queue_count": self.queue_count(),
            "pairing_manifest_sample": pairing_preview,
            "note": (
                "Sync foundation is prepared (X25519 pairing crypto, AES-256-GCM envelopes, "
                "LWW conflict resolver, persistent offline queue). Real network sync is disabled "
                "until the Android companion app is built."
            ),
        }
