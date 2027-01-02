"""Skip fade/black stills by sampling a few seconds around the mark."""

from __future__ import annotations

from ripknife.identity import MIN_JPEG_BYTES, first_solid_jpeg


def test_first_solid_skips_tiny_transition() -> None:
    tiny = b"\xff\xd8" + b"\x00" * 100
    solid = b"\xff\xd8" + b"x" * MIN_JPEG_BYTES
    assert first_solid_jpeg([tiny, solid]) == solid


def test_first_solid_empty_when_all_tiny() -> None:
    assert first_solid_jpeg([b"\xff\xd8tiny"]) == b""
