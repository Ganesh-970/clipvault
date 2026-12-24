"""Conflict resolution & pairing manifest helpers for ClipVault sync protocol v1."""

from __future__ import annotations

from typing import Any

from .models import compare_hlc

SYNC_PROTOCOL_VERSION = 1


def resolve_conflict(local_record: dict[str, Any], remote_record: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """Deterministic Last-Write-Wins (LWW) conflict resolver using HLC + device tie-breaker.

    Returns ('local' | 'remote', winning_record).
    Tombstones (`is_deleted=True`) participate using the same HLC ordering so
    intentional deletions propagate predictably rather than resurrecting old copies.
    """
    local_hlc = str(local_record.get("hlc_ts") or "")
    remote_hlc = str(remote_record.get("hlc_ts") or "")
    cmp = compare_hlc(local_hlc, remote_hlc)
    if cmp > 0:
        return "local", local_record
    if cmp < 0:
        return "remote", remote_record
    # Exact tie fallback: higher content updated_ts wins, else local stays
    local_ts = float(local_record.get("updated_ts") or 0.0)
    remote_ts = float(remote_record.get("updated_ts") or 0.0)
    if remote_ts > local_ts:
        return "remote", remote_record
    return "local", local_record


def build_pairing_manifest(
    device_id: str,
    device_name: str,
    public_key_b64: str,
    fingerprint: str,
    local_mode: str = "lan_wifi_future",
) -> dict[str, Any]:
    """Build a serializable pairing descriptor (suitable for future QR code exchange)."""
    return {
        "protocol": "clipvault-sync",
        "version": SYNC_PROTOCOL_VERSION,
        "device_id": device_id,
        "device_name": device_name,
        "platform": "windows",
        "public_key_b64": public_key_b64,
        "fingerprint": fingerprint,
        "transport_status": "not_active_yet",
        "intended_modes": [local_mode, "remote_encrypted_relay_optional"],
    }
