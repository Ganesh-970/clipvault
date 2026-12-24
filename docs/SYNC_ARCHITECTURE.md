# ClipVault Cross-Device Synchronization Architecture (Future Android Companion)

> **Status:** Architecture & primitive foundation implemented in `backend/sync/`.  
> **Network transport is NOT active yet.** ClipVault 2.0 does not perform fake syncing or send clipboard data over the network.

## Goals
1. **Optional & User-Controlled** — Off by default. Users choose between **Local Wi-Fi (LAN)** direct peer sync or an optional self-hosted/encrypted relay in a future release.
2. **End-to-End Encrypted** — Devices never rely on plaintext server storage.
3. **Offline-First** — Works completely offline with persistent SQLite operation queuing.
4. **Predictable Conflict Resolution** — Deterministic Last-Write-Wins (LWW) using Hybrid Logical Clocks (HLC).

## Components Already Implemented (`backend/sync/`)
| Module | Responsibility |
|---|---|
| `models.py` | `DeviceRecord`, `SyncOperation`, sortable Hybrid Logical Clock (`make_hlc`, `compare_hlc`) |
| `crypto.py` | X25519 ECDH keypair generation, SHA-256 verification fingerprint, HKDF-SHA256 session key derivation, AES-256-GCM authenticated envelope sealing/opening |
| `protocol.py` | Pairing manifest builder (QR-ready) + deterministic LWW conflict resolver (`resolve_conflict`) with tombstone deletion handling |
| `queue.py` | `SyncStore` backed by SQLite `sync_devices` and `sync_queue` tables (register/revoke devices, enqueue/ack pending ops) |

## Planned Pairing Flow (Windows ↔ Android)
1. Windows displays a QR code containing the pairing manifest (`build_pairing_manifest`): `device_id`, `device_name`, `public_key_b64`, `fingerprint`, and optional local LAN address.
2. Android scans the QR code, generates its own X25519 keypair, and displays the mutual SHA-256 fingerprint.
3. User confirms both screens match → Windows marks `sync_devices.trusted = 1`.
4. Both peers derive a shared 256-bit AES-GCM session key via X25519 + HKDF-SHA256.
5. Clipboard records and collections are serialized, wrapped with `seal_envelope()`, and queued in `sync_queue` while offline.

## Conflict Resolution Rules
- Every mutation stamps `hlc_ts = "<15-digit-ms>:<6-digit-counter>:<device_id>"`.
- Deletions emit tombstones (`is_deleted = 1`) carrying an HLC so deletions propagate predictably without resurrecting old clips.
- Equal timestamps break ties deterministically via `updated_ts`, then retaining the local copy.

## Transport Modes (Planned, Optional)
- **LAN Wi-Fi (mDNS / TLS over local subnet):** Direct peer-to-peer between Windows and Android on the same network; zero internet required.
- **Encrypted Relay (optional future):** Blind relay that forwards opaque AES-256-GCM envelopes only.
