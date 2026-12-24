"""Optional local image OCR using Tesseract (no cloud calls, graceful fallback).

Never logs extracted clipboard text. Runs safely via subprocess with shell=False
and strict timeouts so UI and clipboard monitoring never freeze.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from typing import Any, Optional

DEFAULT_TESSERACT_CANDIDATES = [
    r"C:\Program Files\Tesseract-OCR\tesseract.exe",
    r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
]


def find_tesseract(custom_path: str = "") -> Optional[str]:
    """Locate tesseract executable from custom path, PATH, or standard Windows dirs."""
    if custom_path and Path(custom_path).is_file():
        return str(Path(custom_path))
    env_path = os.environ.get("TESSERACT_CMD", "").strip()
    if env_path and Path(env_path).is_file():
        return str(Path(env_path))
    which = shutil.which("tesseract")
    if which:
        return which
    for candidate in DEFAULT_TESSERACT_CANDIDATES:
        if Path(candidate).is_file():
            return candidate
    return None


def get_ocr_status(custom_path: str = "") -> dict[str, Any]:
    exe = find_tesseract(custom_path)
    if not exe:
        return {
            "available": False,
            "engine": "tesseract",
            "executable": None,
            "version": None,
            "install_hint": (
                "Install Tesseract OCR locally on Windows (e.g., `winget install UB-Mannheim.TesseractOCR`) "
                "or set the path to tesseract.exe in Settings → OCR."
            ),
        }
    version = None
    try:
        proc = subprocess.run(
            [exe, "--version"],
            capture_output=True,
            text=True,
            timeout=5,
            shell=False,
        )
        first_line = (proc.stdout or proc.stderr or "").splitlines()
        if first_line:
            version = first_line[0].strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return {
        "available": True,
        "engine": "tesseract",
        "executable": exe,
        "version": version,
        "install_hint": None,
    }


def extract_text_from_image(
    image_path: Path,
    custom_path: str = "",
    lang: str = "eng",
    timeout: float = 25.0,
) -> dict[str, Any]:
    """Run local Tesseract OCR on an image file and return structured result."""
    if not image_path.is_file():
        return {"ok": False, "status": "error", "text": "", "error": "Image file not found on disk."}

    exe = find_tesseract(custom_path)
    if not exe:
        return {
            "ok": False,
            "status": "unavailable",
            "text": "",
            "error": (
                "Tesseract OCR is not installed locally. "
                "Install it with `winget install UB-Mannheim.TesseractOCR` or configure its path in Settings."
            ),
        }

    # Sanitize language code (allow letters, digits, '+', '_')
    safe_lang = "".join(ch for ch in (lang or "eng") if ch.isalnum() or ch in ("+", "_")) or "eng"
    cmd = [exe, str(image_path), "stdout", "-l", safe_lang, "--oem", "3", "--psm", "3"]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            timeout=timeout,
            shell=False,
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "status": "error", "text": "", "error": "OCR timed out."}
    except OSError as exc:
        return {"ok": False, "status": "error", "text": "", "error": f"Could not launch Tesseract: {exc}"}

    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace").strip() or f"Exit code {proc.returncode}"
        return {"ok": False, "status": "error", "text": "", "error": f"Tesseract error: {err[:300]}"}

    extracted = proc.stdout.decode("utf-8", errors="replace").strip()
    return {
        "ok": True,
        "status": "done",
        "text": extracted,
        "char_count": len(extracted),
        "engine": "tesseract",
    }
