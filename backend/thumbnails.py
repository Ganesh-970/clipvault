"""Bounded lazy thumbnail cache using Pillow (keeps UI fast on large image histories)."""

from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Optional

from .config import DEFAULT_THUMB_SIZE, MAX_THUMB_CACHE_FILES

try:
    from PIL import Image

    HAS_PILLOW = True
except ImportError:
    Image = None  # type: ignore[assignment]
    HAS_PILLOW = False


class ThumbnailCache:
    """Thread-safe disk thumbnail cache with bounded file count eviction (LRU by mtime)."""

    def __init__(
        self,
        thumbs_dir: Path,
        size: tuple[int, int] = DEFAULT_THUMB_SIZE,
        max_files: int = MAX_THUMB_CACHE_FILES,
    ) -> None:
        self.thumbs_dir = Path(thumbs_dir)
        self.thumbs_dir.mkdir(parents=True, exist_ok=True)
        self.size = size
        self.max_files = max_files
        self._lock = threading.Lock()

    def get_or_create(self, source_image_path: Path) -> Optional[Path]:
        if not HAS_PILLOW or not source_image_path.is_file():
            return None
        dest = self.thumbs_dir / f"{source_image_path.stem}.png"
        with self._lock:
            if dest.is_file():
                try:
                    os.utime(dest, None)
                except OSError:
                    pass
                return dest
            try:
                with Image.open(source_image_path) as img:
                    img.thumbnail(self.size, Image.Resampling.LANCZOS)
                    img.save(dest, format="PNG", optimize=True)
                self._prune_if_needed()
                return dest
            except Exception:
                return None

    def remove_for(self, source_image_path: Path) -> None:
        dest = self.thumbs_dir / f"{source_image_path.stem}.png"
        try:
            if dest.is_file():
                dest.unlink()
        except OSError:
            pass

    def clear(self) -> int:
        count = 0
        with self._lock:
            for p in self.thumbs_dir.iterdir():
                if p.is_file():
                    try:
                        p.unlink()
                        count += 1
                    except OSError:
                        pass
        return count

    def _prune_if_needed(self) -> None:
        try:
            files = [p for p in self.thumbs_dir.iterdir() if p.is_file()]
            if len(files) <= self.max_files:
                return
            files.sort(key=lambda p: p.stat().st_mtime)
            to_delete = len(files) - self.max_files
            for p in files[:to_delete]:
                try:
                    p.unlink()
                except OSError:
                    pass
        except OSError:
            pass
