"""Configurable Windows global hotkeys using user32.RegisterHotKey.

Notes:
- Preserves standard Windows Ctrl+C / Ctrl+V copy-paste completely.
- Runs on a dedicated message-loop thread so UI & clipboard capture never block.
- Detects hotkey registration conflicts and reports them cleanly to the UI.
"""

from __future__ import annotations

import ctypes
import sys
import threading
from ctypes import wintypes
from typing import Callable, Optional

IS_WINDOWS = sys.platform == "win32"

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312
WM_QUIT = 0x0012

RESERVED_SHORTCUTS = {"ctrl+c", "ctrl+v", "ctrl+x", "ctrl+a", "ctrl+z"}

VK_MAP: dict[str, int] = {
    **{chr(c): c for c in range(ord("A"), ord("Z") + 1)},
    **{str(d): ord(str(d)) for d in range(10)},
    "SPACE": 0x20,
    "TAB": 0x09,
    "ENTER": 0x0D,
    "INSERT": 0x2D,
    "HOME": 0x24,
    "END": 0x23,
    "F1": 0x70, "F2": 0x71, "F3": 0x72, "F4": 0x73,
    "F5": 0x74, "F6": 0x75, "F7": 0x76, "F8": 0x77,
    "F9": 0x78, "F10": 0x79, "F11": 0x7A, "F12": 0x7B,
}


def parse_hotkey(chord: str) -> tuple[bool, int, int, str]:
    """Parse a human chord like 'Ctrl+Shift+V' into (ok, modifiers, vk_code, error)."""
    clean = (chord or "").strip()
    if not clean:
        return False, 0, 0, "Empty shortcut."
    if clean.lower().replace(" ", "") in RESERVED_SHORTCUTS:
        return False, 0, 0, f"Cannot override standard Windows shortcut '{clean}'."

    parts = [p.strip().upper() for p in clean.split("+") if p.strip()]
    if len(parts) < 2:
        return False, 0, 0, "Global shortcut must include at least one modifier (Ctrl/Alt/Shift/Win)."

    mods = MOD_NOREPEAT
    vk = 0
    for part in parts[:-1]:
        if part in ("CTRL", "CONTROL"):
            mods |= MOD_CONTROL
        elif part == "ALT":
            mods |= MOD_ALT
        elif part == "SHIFT":
            mods |= MOD_SHIFT
        elif part in ("WIN", "SUPER", "META"):
            mods |= MOD_WIN
        else:
            return False, 0, 0, f"Unknown modifier: {part}"

    key_name = parts[-1]
    if key_name not in VK_MAP:
        return False, 0, 0, f"Unsupported key: {key_name}"
    vk = VK_MAP[key_name]
    if mods == MOD_NOREPEAT:
        return False, 0, 0, "Shortcut needs at least one modifier."
    return True, mods, vk, ""


class GlobalHotkeyManager:
    """Thread-safe Windows global hotkey listener with conflict reporting."""

    def __init__(self, on_trigger: Callable[[str], None]) -> None:
        self.on_trigger = on_trigger
        self._thread: Optional[threading.Thread] = None
        self._thread_id: int = 0
        self._ready = threading.Event()
        self._lock = threading.Lock()
        self._status: dict[str, dict[str, object]] = {}
        self._hotkeys: dict[str, str] = {}
        self._enabled: bool = True

    def start(self, hotkeys: dict[str, str], enabled: bool = True) -> dict[str, dict[str, object]]:
        self.stop()
        with self._lock:
            self._hotkeys = dict(hotkeys)
            self._enabled = enabled
            self._status = {}
        if not IS_WINDOWS or not enabled:
            for name, chord in hotkeys.items():
                ok, _, _, err = parse_hotkey(chord)
                self._status[name] = {
                    "chord": chord,
                    "registered": False,
                    "error": err if not ok else ("Disabled" if not enabled else "Non-Windows platform"),
                }
            return dict(self._status)

        self._ready.clear()
        self._thread = threading.Thread(target=self._loop, name="ClipVaultHotkeys", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=2.0)
        with self._lock:
            return dict(self._status)

    def stop(self) -> None:
        if IS_WINDOWS and self._thread and self._thread.is_alive() and self._thread_id:
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            user32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
            user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
            self._thread.join(timeout=2.0)
        self._thread = None
        self._thread_id = 0

    def get_status(self) -> dict[str, dict[str, object]]:
        with self._lock:
            return dict(self._status)

    def _loop(self) -> None:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

        user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
        user32.RegisterHotKey.restype = wintypes.BOOL
        user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.UnregisterHotKey.restype = wintypes.BOOL
        user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
        user32.GetMessageW.restype = wintypes.BOOL
        kernel32.GetCurrentThreadId.restype = wintypes.DWORD

        self._thread_id = int(kernel32.GetCurrentThreadId())
        id_to_name: dict[int, str] = {}
        status: dict[str, dict[str, object]] = {}

        idx = 1
        for name, chord in self._hotkeys.items():
            ok, mods, vk, err = parse_hotkey(chord)
            if not ok:
                status[name] = {"chord": chord, "registered": False, "error": err}
                continue
            if user32.RegisterHotKey(None, idx, mods, vk):
                id_to_name[idx] = name
                status[name] = {"chord": chord, "registered": True, "error": None}
            else:
                win_err = ctypes.get_last_error()
                reason = (
                    f"Shortcut '{chord}' is already used by another app (WinError {win_err}). Choose another key chord."
                )
                status[name] = {"chord": chord, "registered": False, "error": reason}
            idx += 1

        with self._lock:
            self._status = status
        self._ready.set()

        try:
            msg = wintypes.MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_HOTKEY:
                    action = id_to_name.get(int(msg.wParam))
                    if action:
                        try:
                            self.on_trigger(action)
                        except Exception:
                            pass
        finally:
            for reg_id in id_to_name:
                user32.UnregisterHotKey(None, reg_id)
