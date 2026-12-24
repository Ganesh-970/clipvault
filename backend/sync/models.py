"""Data models & Hybrid Logical Clock (HLC) helpers for cross-device sync."""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Literal

SyncMode = Literal["disabled", "lan_wifi", "remote"]


def make_hlc(device_id: str, counter: int = 0) -> str:
    """Create a sortable Hybrid Logical Clock string: '<ms_wall>:<counter>:<device_id>'."""
    ms = int(time.time() * 1000)
    return f"{ms:015d}:{counter:06d}:{device_id[:16]}"


def parse_hlc(hlc: str) -> tuple[int, int, str]:
    try:
        ms_s, ctr_s, dev = hlc.split(":", 2)
        return int(ms_s), int(ctr_s), dev
    except (ValueError, AttributeError):
        return 0, 0, ""


def compare_hlc(a: str, b: str) -> int:
    """Deterministic total ordering across devices (-1 if a < b, 0 if equal, 1 if a > b)."""
    pa, pb = parse_hlc(a), parse_hlc(b)
    if pa < pb:
        return -1
    if pa > pb:
        return 1
    return 0


@dataclass
class DeviceRecord:
    device_id: str
    device_name: str
    platform: str  # 'windows' | 'android'
    public_key_b64: str
    fingerprint: str
    trusted: bool = False
    paired_at: str = ""
    last_seen_at: str | None = None
    revoked: bool = False


@dataclass
class SyncOperation:
    entity_type: str  # 'item' | 'collection'
    entity_id: str
    op_type: str  # 'upsert' | 'delete'
    payload: dict[str, Any]
    hlc_ts: str
    device_id: str
    op_id: str = field(default_factory=lambda: uuid.uuid4().hex)
