"""Bulletproof 64-bit safe Win32 clipboard reader & writer for Windows.

Fixes the common Windows clipboard capture failures:
- Explicit 64-bit ctypes argtypes/restype so handles/pointers are never truncated.
- Retry loop on OpenClipboard to survive temporary clipboard locks from other apps.
- Full support for CF_UNICODETEXT, CF_TEXT, HTML Format, PNG, CF_DIB, CF_DIBV5, and CF_HDROP (files).
- Smart Excel/Word disambiguation so copying formatted text isn't misread as an image.
- Source window & process name detection via QueryFullProcessImageNameW.
"""

from __future__ import annotations

import ctypes
import io
import os
import re
import struct
import sys
import time
from ctypes import wintypes
from dataclasses import dataclass, field
from typing import Optional

from .classifier import friendly_app_name

IS_WINDOWS = sys.platform == "win32"

try:
    from PIL import Image  # type: ignore

    HAS_PILLOW = True
except ImportError:
    Image = None
    HAS_PILLOW = False

# Standard clipboard format IDs
CF_TEXT = 1
CF_BITMAP = 2
CF_DIB = 8
CF_UNICODETEXT = 13
CF_HDROP = 15
CF_DIBV5 = 17

GMEM_MOVEABLE = 0x0002
GMEM_ZEROINIT = 0x0040
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

STANDARD_FORMAT_NAMES = {
    1: "CF_TEXT",
    2: "CF_BITMAP",
    3: "CF_METAFILEPICT",
    4: "CF_SYLK",
    5: "CF_DIF",
    6: "CF_TIFF",
    7: "CF_OEMTEXT",
    8: "CF_DIB",
    9: "CF_PALETTE",
    10: "CF_PENDATA",
    11: "CF_RIFF",
    12: "CF_WAVE",
    13: "CF_UNICODETEXT",
    14: "CF_ENHMETAFILE",
    15: "CF_HDROP",
    16: "CF_LOCALE",
    17: "CF_DIBV5",
}


@dataclass
class ClipboardSnapshot:
    kind: str  # 'text', 'image', 'files', 'empty', 'excluded'
    text: str = ""
    html_content: Optional[str] = None
    image_bytes: Optional[bytes] = None
    image_ext: str = "png"
    image_mime: str = "image/png"
    image_width: Optional[int] = None
    image_height: Optional[int] = None
    files: list[str] = field(default_factory=list)
    formats: list[str] = field(default_factory=list)
    source_app: str = "Windows"
    source_exe: str = ""
    source_title: str = ""
    sequence_number: int = 0
    error: Optional[str] = None


if IS_WINDOWS:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)

    # Declare exact 64-bit-safe signatures
    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.OpenClipboard.restype = wintypes.BOOL

    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = wintypes.BOOL

    user32.EmptyClipboard.argtypes = []
    user32.EmptyClipboard.restype = wintypes.BOOL

    user32.GetClipboardSequenceNumber.argtypes = []
    user32.GetClipboardSequenceNumber.restype = wintypes.DWORD

    user32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
    user32.IsClipboardFormatAvailable.restype = wintypes.BOOL

    user32.GetClipboardData.argtypes = [wintypes.UINT]
    user32.GetClipboardData.restype = wintypes.HANDLE

    user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    user32.SetClipboardData.restype = wintypes.HANDLE

    user32.EnumClipboardFormats.argtypes = [wintypes.UINT]
    user32.EnumClipboardFormats.restype = wintypes.UINT

    user32.GetClipboardFormatNameW.argtypes = [wintypes.UINT, wintypes.LPWSTR, ctypes.c_int]
    user32.GetClipboardFormatNameW.restype = ctypes.c_int

    user32.RegisterClipboardFormatW.argtypes = [wintypes.LPCWSTR]
    user32.RegisterClipboardFormatW.restype = wintypes.UINT

    user32.GetClipboardOwner.argtypes = []
    user32.GetClipboardOwner.restype = wintypes.HWND

    user32.GetForegroundWindow.argtypes = []
    user32.GetForegroundWindow.restype = wintypes.HWND

    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowTextW.restype = ctypes.c_int

    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextLengthW.restype = ctypes.c_int

    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD

    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = wintypes.HGLOBAL

    kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalFree.restype = wintypes.HGLOBAL

    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = ctypes.c_void_p

    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalUnlock.restype = wintypes.BOOL

    kernel32.GlobalSize.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalSize.restype = ctypes.c_size_t

    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE

    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL

    shell32.DragQueryFileW.argtypes = [wintypes.HANDLE, wintypes.UINT, wintypes.LPWSTR, wintypes.UINT]
    shell32.DragQueryFileW.restype = wintypes.UINT

    CF_PNG = user32.RegisterClipboardFormatW("PNG")
    CF_HTML = user32.RegisterClipboardFormatW("HTML Format")
    CF_EXCLUDE_MONITOR = user32.RegisterClipboardFormatW("ExcludeClipboardContentFromMonitorProcessing")
    CF_CAN_INCLUDE_HISTORY = user32.RegisterClipboardFormatW("CanIncludeInClipboardHistory")
else:
    user32 = None
    kernel32 = None
    shell32 = None
    CF_PNG = 0
    CF_HTML = 0
    CF_EXCLUDE_MONITOR = 0
    CF_CAN_INCLUDE_HISTORY = 0


def get_sequence_number() -> int:
    if not IS_WINDOWS:
        return 0
    return int(user32.GetClipboardSequenceNumber())


def _open_clipboard_with_retry(retries: int = 12, delay: float = 0.025) -> bool:
    for _ in range(retries):
        if user32.OpenClipboard(None):
            return True
        time.sleep(delay)
    return False


def _read_handle_bytes(fmt: int) -> Optional[bytes]:
    handle = user32.GetClipboardData(fmt)
    if not handle:
        return None
    size = int(kernel32.GlobalSize(handle))
    if size <= 0:
        return None
    ptr = kernel32.GlobalLock(handle)
    if not ptr:
        return None
    try:
        return ctypes.string_at(ptr, size)
    finally:
        kernel32.GlobalUnlock(handle)


def _list_clipboard_formats() -> list[str]:
    names: list[str] = []
    fmt = 0
    for _ in range(128):
        fmt = int(user32.EnumClipboardFormats(fmt))
        if fmt == 0:
            break
        if fmt in STANDARD_FORMAT_NAMES:
            names.append(STANDARD_FORMAT_NAMES[fmt])
        else:
            buf = ctypes.create_unicode_buffer(128)
            length = user32.GetClipboardFormatNameW(fmt, buf, 128)
            if length > 0:
                names.append(buf.value)
            else:
                names.append(f"FORMAT_{fmt}")
    return names


def _get_source_app_info() -> tuple[str, str, str]:
    """Identify the app, executable name & window title where the user copied from."""
    if not IS_WINDOWS:
        return "Windows", "", ""
    hwnd = user32.GetForegroundWindow() or user32.GetClipboardOwner()
    if not hwnd:
        return "Windows", "", ""

    # Read window title
    title = ""
    length = user32.GetWindowTextLengthW(hwnd)
    if length > 0:
        buf = ctypes.create_unicode_buffer(min(length + 1, 512))
        user32.GetWindowTextW(hwnd, buf, len(buf))
        title = buf.value.strip()

    # Resolve owning process exe
    exe_name = ""
    pid = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if pid.value:
        proc = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        if proc:
            try:
                path_buf = ctypes.create_unicode_buffer(1024)
                size = wintypes.DWORD(len(path_buf))
                if kernel32.QueryFullProcessImageNameW(proc, 0, path_buf, ctypes.byref(size)):
                    exe_name = os.path.basename(path_buf.value)
            finally:
                kernel32.CloseHandle(proc)

    return friendly_app_name(exe_name, title), exe_name, title


def _read_unicode_text() -> Optional[str]:
    if user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
        raw = _read_handle_bytes(CF_UNICODETEXT)
        if raw is not None:
            # Trim to even byte length and stop at first UTF-16 null terminator
            if len(raw) % 2 == 1:
                raw = raw[:-1]
            decoded = raw.decode("utf-16-le", errors="replace")
            return decoded.split("\x00", 1)[0]
    if user32.IsClipboardFormatAvailable(CF_TEXT):
        raw = _read_handle_bytes(CF_TEXT)
        if raw is not None:
            raw_z = raw.split(b"\x00", 1)[0]
            try:
                return raw_z.decode("utf-8")
            except UnicodeDecodeError:
                return raw_z.decode("mbcs", errors="replace")
    return None


def _read_html_fragment() -> Optional[str]:
    if not CF_HTML or not user32.IsClipboardFormatAvailable(CF_HTML):
        return None
    raw = _read_handle_bytes(CF_HTML)
    if not raw:
        return None
    text = raw.split(b"\x00", 1)[0].decode("utf-8", errors="replace")
    m_start = re.search(r"StartFragment:(\d+)", text)
    m_end = re.search(r"EndFragment:(\d+)", text)
    if m_start and m_end:
        start = int(m_start.group(1))
        end = int(m_end.group(1))
        raw_bytes = raw.split(b"\x00", 1)[0]
        if 0 <= start < end <= len(raw_bytes):
            return raw_bytes[start:end].decode("utf-8", errors="replace").strip()
    return text.strip() or None


def _read_files() -> list[str]:
    if not user32.IsClipboardFormatAvailable(CF_HDROP):
        return []
    handle = user32.GetClipboardData(CF_HDROP)
    if not handle:
        return []
    count = int(shell32.DragQueryFileW(handle, 0xFFFFFFFF, None, 0))
    paths: list[str] = []
    for i in range(count):
        length = int(shell32.DragQueryFileW(handle, i, None, 0))
        if length <= 0:
            continue
        buf = ctypes.create_unicode_buffer(length + 2)
        if shell32.DragQueryFileW(handle, i, buf, len(buf)) > 0:
            paths.append(buf.value)
    return paths


def _dib_to_bmp_bytes(dib: bytes) -> Optional[bytes]:
    """Prepend a valid 14-byte BITMAPFILEHEADER to CF_DIB / CF_DIBV5 bytes."""
    if len(dib) < 40:
        return None
    header_size = struct.unpack_from("<I", dib, 0)[0]
    bit_count = struct.unpack_from("<H", dib, 14)[0]
    compression = struct.unpack_from("<I", dib, 16)[0]
    clr_used = struct.unpack_from("<I", dib, 32)[0]

    extra = 0
    if header_size == 40:
        if clr_used > 0:
            extra = clr_used * 4
        elif bit_count <= 8:
            extra = (1 << bit_count) * 4
        elif compression == 3 and bit_count in (16, 32):
            extra = 12

    offset = 14 + header_size + extra
    bf_size = 14 + len(dib)
    file_header = struct.pack("<2sIHHI", b"BM", bf_size, 0, 0, offset)
    return file_header + dib


def _read_image_bytes() -> Optional[tuple[bytes, str, str, Optional[int], Optional[int]]]:
    """Return (image_bytes, ext, mime_type, width, height) or None."""
    # 1. Prefer registered PNG format (lossless + preserves transparency)
    if CF_PNG and user32.IsClipboardFormatAvailable(CF_PNG):
        png_bytes = _read_handle_bytes(CF_PNG)
        if png_bytes and png_bytes.startswith(b"\x89PNG"):
            w, h = _image_dimensions(png_bytes)
            return png_bytes, "png", "image/png", w, h

    # 2. Fallback to CF_DIB or CF_DIBV5
    for fmt in (CF_DIB, CF_DIBV5):
        if user32.IsClipboardFormatAvailable(fmt):
            dib = _read_handle_bytes(fmt)
            if not dib:
                continue
            bmp_bytes = _dib_to_bmp_bytes(dib)
            if not bmp_bytes:
                continue
            if HAS_PILLOW:
                try:
                    with Image.open(io.BytesIO(bmp_bytes)) as img:
                        out = io.BytesIO()
                        img.save(out, format="PNG", optimize=True)
                        return out.getvalue(), "png", "image/png", img.width, img.height
                except Exception:
                    pass
            w, h = _bmp_dimensions(bmp_bytes)
            return bmp_bytes, "bmp", "image/bmp", w, h
    return None


def _image_dimensions(data: bytes) -> tuple[Optional[int], Optional[int]]:
    if HAS_PILLOW:
        try:
            with Image.open(io.BytesIO(data)) as img:
                return int(img.width), int(img.height)
        except Exception:
            pass
    # Pure-Python PNG IHDR parser
    if len(data) >= 24 and data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR":
        w, h = struct.unpack_from(">II", data, 16)
        return int(w), int(h)
    return None, None


def _bmp_dimensions(data: bytes) -> tuple[Optional[int], Optional[int]]:
    if len(data) >= 26 and data[:2] == b"BM":
        w, h = struct.unpack_from("<ii", data, 18)
        return abs(int(w)), abs(int(h))
    return None, None


def read_clipboard(respect_exclusions: bool = True) -> ClipboardSnapshot:
    """Safely read the current Windows clipboard contents."""
    if not IS_WINDOWS:
        return ClipboardSnapshot(kind="empty", error="ClipVault clipboard capture requires Windows.")

    seq = get_sequence_number()
    source_app, source_exe, source_title = _get_source_app_info()

    if not _open_clipboard_with_retry():
        err = ctypes.get_last_error()
        return ClipboardSnapshot(
            kind="empty",
            source_app=source_app,
            source_exe=source_exe,
            source_title=source_title,
            sequence_number=seq,
            error=f"Clipboard is temporarily locked by another app (WinError {err}).",
        )

    try:
        formats = _list_clipboard_formats()
        if not formats:
            return ClipboardSnapshot(
                kind="empty",
                source_app=source_app,
                source_exe=source_exe,
                source_title=source_title,
                sequence_number=seq,
            )

        # Password manager protection check (optional setting)
        if respect_exclusions and CF_EXCLUDE_MONITOR and user32.IsClipboardFormatAvailable(CF_EXCLUDE_MONITOR):
            return ClipboardSnapshot(
                kind="excluded",
                formats=formats,
                source_app=source_app,
                source_exe=source_exe,
                source_title=source_title,
                sequence_number=seq,
            )

        # 1. Copied files / folders (CF_HDROP)
        files = _read_files()
        if files:
            return ClipboardSnapshot(
                kind="files",
                files=files,
                formats=formats,
                source_app=source_app or "File Explorer",
                source_exe=source_exe,
                source_title=source_title,
                sequence_number=seq,
            )

        # Read both text & image presence to handle Word/Excel smartly
        text = _read_unicode_text()
        has_text = bool(text and text.strip())
        has_png = bool(CF_PNG and user32.IsClipboardFormatAvailable(CF_PNG))
        has_dib = bool(
            user32.IsClipboardFormatAvailable(CF_DIB)
            or user32.IsClipboardFormatAvailable(CF_DIBV5)
        )
        office_markers = {"Rich Text Format", "Biff12", "XML Spreadsheet", "HTML Format", "Csv"}
        looks_like_office_text = has_text and not has_png and any(f in office_markers for f in formats)

        # 2. Images (standalone PNG or DIB, or when text is absent/not office selection)
        if (has_png or has_dib) and not looks_like_office_text:
            # If user copied an image from a browser, Chrome puts both PNG/DIB and sometimes a tiny alt URL
            img = _read_image_bytes()
            if img is not None:
                img_bytes, ext, mime, w, h = img
                return ClipboardSnapshot(
                    kind="image",
                    text=(text or "").strip(),
                    image_bytes=img_bytes,
                    image_ext=ext,
                    image_mime=mime,
                    image_width=w,
                    image_height=h,
                    formats=formats,
                    source_app=source_app,
                    source_exe=source_exe,
                    source_title=source_title,
                    sequence_number=seq,
                )

        # 3. Text (preserve exact whitespace & newlines if non-empty)
        if has_text and text is not None:
            html_frag = _read_html_fragment()
            return ClipboardSnapshot(
                kind="text",
                text=text,
                html_content=html_frag,
                formats=formats,
                source_app=source_app,
                source_exe=source_exe,
                source_title=source_title,
                sequence_number=seq,
            )

        return ClipboardSnapshot(
            kind="empty",
            formats=formats,
            source_app=source_app,
            source_exe=source_exe,
            source_title=source_title,
            sequence_number=seq,
        )
    finally:
        user32.CloseClipboard()


# -------------------- Writers (Copy back to Windows clipboard) --------------------


def _alloc_and_copy(data: bytes) -> Optional[int]:
    hmem = kernel32.GlobalAlloc(GMEM_MOVEABLE | GMEM_ZEROINIT, len(data))
    if not hmem:
        return None
    ptr = kernel32.GlobalLock(hmem)
    if not ptr:
        kernel32.GlobalFree(hmem)
        return None
    try:
        ctypes.memmove(ptr, data, len(data))
    finally:
        kernel32.GlobalUnlock(hmem)
    return hmem


def _set_format_bytes(fmt: int, data: bytes) -> bool:
    hmem = _alloc_and_copy(data)
    if not hmem:
        return False
    res = user32.SetClipboardData(fmt, hmem)
    if not res:
        # Ownership stays with us on failure — must free
        kernel32.GlobalFree(hmem)
        return False
    return True


def _format_win_error(prefix: str, err: int) -> str:
    if err == 5:
        return (
            f"{prefix} (WinError 5: Access denied). "
            "Launch ClipVault normally in your Windows desktop session (not a restricted/low-integrity shell)."
        )
    return f"{prefix} (WinError {err})."


def write_text_to_clipboard(text: str) -> tuple[bool, str]:
    if not IS_WINDOWS:
        return False, "Only supported on Windows."
    encoded = text.encode("utf-16-le") + b"\x00\x00"
    if not _open_clipboard_with_retry():
        return False, "Could not open Windows clipboard (busy)."
    try:
        user32.EmptyClipboard()
        ok = _set_format_bytes(CF_UNICODETEXT, encoded)
        if not ok:
            return False, _format_win_error("SetClipboardData failed", ctypes.get_last_error())
        return True, "Text copied to clipboard."
    finally:
        user32.CloseClipboard()


def write_image_to_clipboard(image_bytes: bytes, ext: str = "png") -> tuple[bool, str]:
    if not IS_WINDOWS:
        return False, "Only supported on Windows."
    png_bytes: Optional[bytes] = None
    dib_bytes: Optional[bytes] = None

    if ext.lower() == "png" and image_bytes.startswith(b"\x89PNG"):
        png_bytes = image_bytes

    if HAS_PILLOW:
        try:
            with Image.open(io.BytesIO(image_bytes)) as img:
                if png_bytes is None:
                    p_out = io.BytesIO()
                    img.save(p_out, format="PNG")
                    png_bytes = p_out.getvalue()
                rgb = img.convert("RGB")
                b_out = io.BytesIO()
                rgb.save(b_out, format="BMP")
                bmp_data = b_out.getvalue()
                if len(bmp_data) > 14:
                    dib_bytes = bmp_data[14:]
        except Exception:
            pass
    elif ext.lower() == "bmp" and len(image_bytes) > 14 and image_bytes[:2] == b"BM":
        dib_bytes = image_bytes[14:]

    if not png_bytes and not dib_bytes:
        return False, "Could not prepare image format for clipboard."

    if not _open_clipboard_with_retry():
        return False, "Could not open Windows clipboard (busy)."
    try:
        user32.EmptyClipboard()
        wrote_any = False
        if dib_bytes:
            wrote_any = _set_format_bytes(CF_DIB, dib_bytes) or wrote_any
        if png_bytes and CF_PNG:
            wrote_any = _set_format_bytes(CF_PNG, png_bytes) or wrote_any
        if not wrote_any:
            return False, _format_win_error("Failed to write image", ctypes.get_last_error())
        return True, "Image copied to clipboard."
    finally:
        user32.CloseClipboard()


def write_files_to_clipboard(paths: list[str]) -> tuple[bool, str]:
    if not IS_WINDOWS:
        return False, "Only supported on Windows."
    valid = [p for p in paths if p and os.path.exists(p)]
    if not valid:
        return False, "Original file and backup are no longer available on disk."
    # DROPFILES struct (20 bytes) + UTF-16LE paths separated by \0 and terminated by \0\0
    header = struct.pack("<IiiII", 20, 0, 0, 0, 1)
    file_list = ("\x00".join(valid) + "\x00\x00").encode("utf-16-le")
    payload = header + file_list

    if not _open_clipboard_with_retry():
        return False, "Could not open Windows clipboard (busy)."
    try:
        user32.EmptyClipboard()
        ok = _set_format_bytes(CF_HDROP, payload)
        if not ok:
            return False, _format_win_error("Failed to copy file(s)", ctypes.get_last_error())
        return True, f"Copied {len(valid)} file(s) to clipboard."
    finally:
        user32.CloseClipboard()
