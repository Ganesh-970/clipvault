"""Modular synchronization foundation for a future ClipVault Android companion app.

IMPORTANT:
    This package provides real data models, pairing key generation/fingerprinting,
    AES-256-GCM envelope encryption helpers, persistent SQLite offline queue storage,
    and deterministic LWW conflict resolution. No network transport or pretend sync
    is active yet — sync remains disabled until a real companion client connects.
"""
