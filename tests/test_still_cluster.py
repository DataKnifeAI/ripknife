"""Skip fade/black stills by sampling a few seconds around the mark."""

from __future__ import annotations

from pathlib import Path

import pytest

from ripknife.identity import MIN_JPEG_BYTES, first_solid_jpeg


def test_first_solid_skips_tiny_transition() -> None:
    tiny = b"\xff\xd8" + b"\x00" * 100
    solid = b"\xff\xd8" + b"x" * MIN_JPEG_BYTES
    assert first_solid_jpeg([tiny, solid]) == solid


def test_identity_sample_ready_is_seven_minutes() -> None:
    from ripknife.ffmpeg_ops import identity_sample_ready

    assert identity_sample_ready(90) is False
    assert identity_sample_ready(180) is False
    assert identity_sample_ready(430) is True


def test_first_solid_empty_when_all_tiny() -> None:
    assert first_solid_jpeg([b"\xff\xd8tiny"]) == b""


def test_still_center_short_file_is_midpoint() -> None:
    from ripknife.identity import still_center

    assert still_center(60.0) == 30.0


def test_still_center_hour_file_is_seven_minutes() -> None:
    from ripknife.identity import still_center

    assert still_center(2637.0) == 420.0


def test_probe_failure_keeps_seven_minute_seek(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ripknife.ffmpeg_ops import extract_still_cluster

    dest = tmp_path / "ep.mkv"
    dest.write_bytes(b"x")
    seen: list[int] = []

    def fake_still(_path: Path, *, offset_sec: int = 0) -> bytes:
        seen.append(offset_sec)
        return b"\xff\xd8" + b"x" * MIN_JPEG_BYTES

    monkeypatch.setattr(
        "ripknife.ffmpeg_ops.probe_duration",
        lambda _p: (_ for _ in ()).throw(RuntimeError("ffprobe")),
    )
    monkeypatch.setattr("ripknife.ffmpeg_ops.extract_still", fake_still)
    jpeg = extract_still_cluster(dest)
    assert jpeg
    assert any(abs(off - 420) <= 8 for off in seen)
