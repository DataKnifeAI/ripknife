"""Tests for ffmpeg stream-defaults remux helpers."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from ripknife.ffmpeg_ops import _pick_default_stream, apply_stream_defaults_or_keep
from ripknife.models import MovieManifest
from ripknife.movie import _postprocess_ripped


def test_pick_default_stream_prefers_first_lang_match() -> None:
    streams = [
        {"codec_type": "audio", "codec_name": "ac3", "tags": {"language": "fre"}},
        {"codec_type": "audio", "codec_name": "ac3", "tags": {"language": "eng"}},
        {"codec_type": "audio", "codec_name": "ac3", "tags": {"language": "eng"}},
    ]
    assert _pick_default_stream(streams, "eng") == 1


def test_pick_default_stream_skips_commentary() -> None:
    streams = [
        {
            "codec_type": "audio",
            "codec_name": "truehd",
            "channels": 6,
            "tags": {"language": "eng", "title": "Director Commentary"},
        },
        {
            "codec_type": "audio",
            "codec_name": "ac3",
            "channels": 6,
            "tags": {"language": "eng", "title": "Surround 5.1"},
        },
    ]
    assert _pick_default_stream(streams, "eng", prefer_lossless=True) == 1


def test_pick_default_stream_prefers_more_channels_over_stereo_lossless() -> None:
    streams = [
        {
            "codec_type": "audio",
            "codec_name": "dts",
            "channels": 2,
            "tags": {"language": "eng", "title": "Stereo"},
        },
        {
            "codec_type": "audio",
            "codec_name": "ac3",
            "channels": 6,
            "tags": {"language": "eng", "title": "Surround 5.1"},
        },
    ]
    assert _pick_default_stream(streams, "eng", prefer_lossless=True) == 1


def test_audio_output_order_puts_feature_first() -> None:
    from ripknife.ffmpeg_ops import _audio_output_order

    assert _audio_output_order([{}, {}, {}], 2) == [2, 0, 1]


def test_pick_default_stream_prefers_lossless_when_requested() -> None:
    streams = [
        {"codec_type": "audio", "codec_name": "ac3", "tags": {"language": "eng"}},
        {"codec_type": "audio", "codec_name": "truehd", "tags": {"language": "eng"}},
    ]
    assert _pick_default_stream(streams, "eng", prefer_lossless=True) == 1


def test_movie_postprocess_skipped_without_stream_defaults(tmp_path: Path) -> None:
    ripped = tmp_path / "feature.mkv"
    ripped.write_bytes(b"x")
    manifest = MovieManifest.model_validate(
        {
            "kind": "movie",
            "meta": {"id": "test", "title": "Test"},
            "output": {"dir": "Movies", "filename": "Test.mkv"},
        }
    )
    assert _postprocess_ripped(ripped, tmp_path, manifest) == ripped


def test_movie_postprocess_calls_ffmpeg_when_audio_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ripped = tmp_path / "feature.mkv"
    ripped.write_bytes(b"x")
    processed = tmp_path / ".defaults_feature.mkv"
    processed.write_bytes(b"y")
    manifest = MovieManifest.model_validate(
        {
            "kind": "movie",
            "meta": {"id": "test", "title": "Test"},
            "output": {"dir": "Movies", "filename": "Test.mkv"},
            "stream_defaults": {"keep_all_tracks": True, "audio_default": "eng"},
        }
    )

    def _fake_apply(src: Path, dest: Path, **kwargs: object) -> Path:
        assert src == ripped
        assert kwargs["audio_lang"] == "eng"
        assert kwargs["subtitle_lang"] is None
        return processed

    monkeypatch.setattr(
        "ripknife.movie.ffmpeg_ops.apply_stream_defaults_or_keep",
        _fake_apply,
    )
    assert _postprocess_ripped(ripped, tmp_path, manifest) == processed


def test_apply_stream_defaults_or_keep_moves_when_no_langs(tmp_path: Path) -> None:
    src = tmp_path / "a.mkv"
    src.write_bytes(b"a")
    dest = tmp_path / "b.mkv"
    assert apply_stream_defaults_or_keep(src, dest) == dest
    assert dest.read_bytes() == b"a"
    assert not src.exists()


def test_set_container_title_uses_mkvpropedit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Plex reads format title; MakeMKV stores the disc volume there."""
    from ripknife.ffmpeg_ops import set_container_title

    dest = tmp_path / "Fringe - 1x05 - Power Hungry.mkv"
    dest.write_bytes(b"x")
    calls: list[list[str]] = []

    def fake_run(cmd: list[str], **_kwargs: object):
        calls.append(list(cmd))

        class Result:
            returncode = 0
            stdout = ""
            stderr = ""

        return Result()

    monkeypatch.setattr("ripknife.ffmpeg_ops.shutil.which", lambda _name: "/usr/bin/mkvpropedit")
    monkeypatch.setattr("ripknife.ffmpeg_ops.subprocess.run", fake_run)
    set_container_title(dest, "Power Hungry")
    assert calls
    assert Path(calls[0][0]).name == "mkvpropedit"
    assert "--set" in calls[0]
    assert "title=Power Hungry" in calls[0]


def test_set_container_title_skips_blank(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from ripknife.ffmpeg_ops import set_container_title

    dest = tmp_path / "ep.mkv"
    dest.write_bytes(b"x")
    monkeypatch.setattr(
        "ripknife.ffmpeg_ops.subprocess.run",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("should not run")),
    )
    set_container_title(dest, "  ")


def test_extract_still_seeks_ninety_seconds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ripknife.ffmpeg_ops import extract_still

    dest = tmp_path / "ep.mkv"
    dest.write_bytes(b"x")
    calls: list[list[str]] = []

    def fake_run(cmd: list[str], **_kwargs: object):
        calls.append(list(cmd))

        class Result:
            returncode = 0
            stdout = b"\xff\xd8\xff\xd9"
            stderr = b""

        return Result()

    monkeypatch.setattr("ripknife.ffmpeg_ops.subprocess.run", fake_run)
    jpeg = extract_still(dest)
    assert jpeg == b"\xff\xd8\xff\xd9"
    assert "-ss" in calls[0]
    assert "90" in calls[0]
    assert str(dest) in calls[0]


def test_extract_still_missing_ffmpeg_returns_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ripknife.ffmpeg_ops import extract_still

    dest = tmp_path / "ep.mkv"
    dest.write_bytes(b"x")

    def boom(*_a: object, **_k: object):
        raise FileNotFoundError("ffmpeg")

    monkeypatch.setattr("ripknife.ffmpeg_ops.subprocess.run", boom)
    assert extract_still(dest) == b""


def test_extract_disc_still_samples_partial_mkv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ripknife.ffmpeg_ops import extract_disc_still

    written: list[Path] = []

    class Proc:
        def poll(self) -> int | None:
            dest = written[0]
            dest.mkdir(parents=True, exist_ok=True)
            (dest / "t.mkv").write_bytes(b"mkv")
            return None

        def terminate(self) -> None:
            return None

        def wait(self, timeout: float | None = None) -> int:
            return 0

        def kill(self) -> None:
            return None

    def fake_popen(cmd: list[str], **_k: object) -> Proc:
        written.append(Path(cmd[-1]))
        return Proc()

    offsets: list[int] = []

    def fake_extract(path: Path, offset_sec: int = 15, **_k: object) -> bytes:
        offsets.append(offset_sec)
        return b"\xff\xd8\xff\xd9" if path.suffix == ".mkv" else b""

    monkeypatch.setattr("ripknife.ffmpeg_ops.subprocess.Popen", fake_popen)
    monkeypatch.setattr("ripknife.ffmpeg_ops.extract_still", fake_extract)
    monkeypatch.setattr("ripknife.ffmpeg_ops.probe_duration", lambda _p: 100)
    jpeg = extract_disc_still("dev:/dev/sr0", 5, staging=tmp_path / "s", min_bytes=1, wait_sec=2)
    assert jpeg == b"\xff\xd8\xff\xd9"
    assert offsets[:1] == [90]


def test_extract_disc_still_matches_rip_minlength(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ripknife.ffmpeg_ops import extract_disc_still

    cmds: list[list[str]] = []

    class Proc:
        def poll(self) -> int | None:
            return 0

        def terminate(self) -> None:
            return None

        def wait(self, timeout: float | None = None) -> int:
            return 0

        def kill(self) -> None:
            return None

    monkeypatch.setattr(
        "ripknife.ffmpeg_ops.subprocess.Popen",
        lambda cmd, **_k: cmds.append(list(cmd)) or Proc(),
    )
    extract_disc_still("dev:/dev/sr0", 0, staging=tmp_path / "s", wait_sec=0.1)
    assert "--minlength=300" in cmds[0]


def test_extract_disc_still_does_not_keep_15s_until_wait_ends(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ripknife.ffmpeg_ops import extract_disc_still

    written: list[Path] = []
    offsets: list[int] = []

    class Proc:
        def poll(self) -> int | None:
            dest = written[0]
            dest.mkdir(parents=True, exist_ok=True)
            (dest / "t.mkv").write_bytes(b"mkv")
            return None

        def terminate(self) -> None:
            return None

        def wait(self, timeout: float | None = None) -> int:
            return 0

        def kill(self) -> None:
            return None

    def fake_extract(path: Path, offset_sec: int = 15, **_k: object) -> bytes:
        offsets.append(offset_sec)
        if offset_sec == 90:
            return b""
        return b"\xff\xd8\xff\xd9"

    monkeypatch.setattr(
        "ripknife.ffmpeg_ops.subprocess.Popen",
        lambda cmd, **_k: written.append(Path(cmd[-1])) or Proc(),
    )
    monkeypatch.setattr("ripknife.ffmpeg_ops.extract_still", fake_extract)
    monkeypatch.setattr("ripknife.ffmpeg_ops.probe_duration", lambda _p: 100)
    jpeg = extract_disc_still(
        "dev:/dev/sr0", 0, staging=tmp_path / "s", min_bytes=1, wait_sec=0.6
    )
    assert jpeg == b"\xff\xd8\xff\xd9"
    assert offsets.count(90) >= 2
    assert offsets.count(15) == 1
    assert offsets[-1] == 15


def test_extract_disc_still_waits_until_ninety_seconds_of_video(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ripknife import ffmpeg_ops

    written: list[Path] = []
    offsets: list[int] = []
    ticks = {"n": 0}

    class Proc:
        def poll(self) -> int | None:
            dest = written[0]
            dest.mkdir(parents=True, exist_ok=True)
            (dest / "t.mkv").write_bytes(b"mkv" * 100)
            return None

        def terminate(self) -> None:
            return None

        def wait(self, timeout: float | None = None) -> int:
            return 0

        def kill(self) -> None:
            return None

    def fake_duration(path: Path) -> float:
        ticks["n"] += 1
        return 30.0 if ticks["n"] < 3 else 100.0

    def fake_extract(path: Path, offset_sec: int = 15, **_k: object) -> bytes:
        offsets.append(offset_sec)
        return b"\xff\xd8\xff\xd9"

    monkeypatch.setattr(
        "ripknife.ffmpeg_ops.subprocess.Popen",
        lambda cmd, **_k: written.append(Path(cmd[-1])) or Proc(),
    )
    monkeypatch.setattr("ripknife.ffmpeg_ops.extract_still", fake_extract)
    monkeypatch.setattr("ripknife.ffmpeg_ops.probe_duration", fake_duration)
    jpeg = ffmpeg_ops.extract_disc_still(
        "dev:/dev/sr0", 0, staging=tmp_path / "s", min_bytes=1, wait_sec=2
    )
    assert jpeg == b"\xff\xd8\xff\xd9"
    assert offsets == [90]


def test_write_hour_stills_skips_extras(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ripknife.ffmpeg_ops import write_hour_stills

    called: list[int] = []

    def fake_extract(device: str, title_index: int, **_k: object) -> bytes:
        called.append(title_index)
        return b"\xff\xd8\xff\xd9"

    monkeypatch.setattr("ripknife.ffmpeg_ops.extract_disc_still", fake_extract)
    dest = tmp_path / "stills"
    titles = [
        {"index": 0, "duration_sec": 2637},
        {"index": 5, "duration_sec": 340},
        {"index": 6, "duration_sec": 2608},
    ]
    written = write_hour_stills("dev:/dev/sr0", titles, dest)
    assert called == [0, 6]
    assert (dest / "0.jpg").read_bytes() == b"\xff\xd8\xff\xd9"
    assert (dest / "6.jpg").is_file()
    assert 5 not in written


def test_extract_disc_still_timeout_returns_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ripknife.ffmpeg_ops import extract_disc_still

    class Proc:
        def poll(self) -> None:
            return None

        def terminate(self) -> None:
            return None

        def wait(self, timeout: float | None = None) -> int:
            raise subprocess.TimeoutExpired(cmd="makemkvcon", timeout=timeout or 0)

        def kill(self) -> None:
            return None

    monkeypatch.setattr(
        "ripknife.ffmpeg_ops.subprocess.Popen", lambda *_a, **_k: Proc()
    )
    assert (
        extract_disc_still("dev:/dev/sr0", 5, staging=tmp_path / "s", min_bytes=1, wait_sec=0.1)
        == b""
    )
