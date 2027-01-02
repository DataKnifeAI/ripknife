"""Skip fade/black stills by sampling a few seconds around the mark."""

from __future__ import annotations

from ripknife.identity import MIN_JPEG_BYTES, first_solid_jpeg


def test_first_solid_skips_tiny_transition() -> None:
    tiny = b"\xff\xd8" + b"\x00" * 100
    solid = b"\xff\xd8" + b"x" * MIN_JPEG_BYTES
    assert first_solid_jpeg([tiny, solid]) == solid


def test_first_solid_empty_when_all_tiny() -> None:
    assert first_solid_jpeg([b"\xff\xd8tiny"]) == b""


def test_still_center_short_file_is_midpoint() -> None:
    from ripknife.identity import still_center

    assert still_center(60.0) == 30.0


def test_still_center_hour_file_is_seven_minutes() -> None:
    from ripknife.identity import still_center

    assert still_center(2637.0) == 420.0
