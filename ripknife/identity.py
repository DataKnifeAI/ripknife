"""High-confidence episode identity from JPEG hashes.

Cuehash ``stillHashes`` or a library remux at the same ffmpeg stamp beats
the vision model. Empty stills fall through (unknown).
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

MIN_JPEG_BYTES = 20_000


def still_md5(jpeg: bytes) -> str:
    return hashlib.md5(jpeg).hexdigest()


def first_solid_jpeg(jpegs: list[bytes]) -> bytes:
    """Skip fades/black (tiny JPEGs). First frame at/over MIN_JPEG_BYTES."""
    for jpeg in jpegs:
        if len(jpeg) >= MIN_JPEG_BYTES:
            return jpeg
    return b""


def still_center(
    duration_sec: float,
    preferred: float = 420.0,
    recap: float = 90.0,
    preview: float = 90.0,
) -> float:
    """Seek for identity stills. Short files use midpoint, not 7 min past EOF."""
    if duration_sec <= 0:
        return 0.0
    if duration_sec < recap + preview + 30:
        return max(0.0, duration_sec / 2.0)
    return min(max(preferred, recap), duration_sec - preview)


def decide_identity(
    jpeg: bytes,
    *,
    expected_md5: str | None = None,
    library_jpeg: bytes | None = None,
) -> str:
    """Return ``keep``, ``discard``, or ``unknown`` (caller may use the LLM)."""
    if not jpeg:
        return "unknown"
    got = still_md5(jpeg)
    if expected_md5 and got.lower() == expected_md5.strip().lower():
        return "keep"
    if expected_md5:
        return "discard"
    if library_jpeg and still_md5(library_jpeg) == got:
        return "keep"
    return "unknown"


def library_episode_path(show_dir: Path | None, season: int | None, episode: int | None) -> Path | None:
    if show_dir is None or season is None or episode is None:
        return None
    folder = show_dir / f"Season {season}"
    if not folder.is_dir():
        return None
    needle = re.compile(rf"(?:^|[^\d]){season}x{int(episode):02d}(?:[^\d]|$)")
    hits = [
        path
        for path in folder.glob("*.mkv")
        if needle.search(path.name) and not path.name.startswith(".")
    ]
    if len(hits) != 1:
        return None
    return hits[0]
