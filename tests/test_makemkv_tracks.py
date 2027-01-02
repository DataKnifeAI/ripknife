"""Tests for MakeMKV track selection helpers."""

from __future__ import annotations

from pathlib import Path

import pytest

from ripknife.makemkv import build_selection_string, makemkv_selection_profile
from ripknife.models import StreamDefaultsConfig


def test_parse_scan_output_keeps_audio_names() -> None:
    from ripknife.makemkv import parse_scan_output, scan_to_json

    raw = "\n".join(
        [
            'CINFO:2,0,"Example"',
            'TINFO:0,2,0,"Example"',
            'TINFO:0,9,0,"0:43:00"',
            'TINFO:0,11,0,"1000"',
            'TINFO:0,16,0,"00071.mpls"',
            'SINFO:0,1,1,0,"Audio"',
            'SINFO:0,1,3,0,"eng"',
            'SINFO:0,1,6,0,"Commentary"',
            'SINFO:0,1,7,0,"ac3"',
            'SINFO:0,1,13,0,"192 Kb/s"',
            'SINFO:0,1,14,0,"2"',
            'SINFO:0,2,1,0,"Audio"',
            'SINFO:0,2,3,0,"eng"',
            'SINFO:0,2,2,0,"Surround 5.1"',
            'SINFO:0,2,7,0,"dts"',
            'SINFO:0,2,13,0,"640 Kb/s"',
            'SINFO:0,2,14,0,"6"',
            'SINFO:0,0,1,0,"Video"',
        ]
    )
    scan = parse_scan_output(raw)
    audio = scan.titles[0].audio
    assert [(item.name, item.language, item.codec) for item in audio] == [
        ("Commentary", "eng", "ac3"),
        ("Surround 5.1", "eng", "dts"),
    ]
    assert (audio[0].channels, audio[0].bitrate_kbps) == (2, 192)
    assert (audio[1].channels, audio[1].bitrate_kbps) == (6, 640)
    payload = scan_to_json(scan)
    assert payload["titles"][0]["audio"][0]["name"] == "Commentary"
    assert payload["titles"][0]["audio"][1]["channels"] == 6
    assert payload["titles"][0]["audio"][1]["bitrate_kbps"] == 640
    assert payload["titles"][0]["source_file"] == "00071.mpls"


def test_build_selection_string_keep_all_with_defaults() -> None:
    cfg = StreamDefaultsConfig(
        keep_all_tracks=True,
        audio_default="jpn",
        subtitle_default="eng",
    )
    assert build_selection_string(cfg) == "+sel:all,=100:all,+50:(jpn&audio),+50:(eng&subtitle)"


def test_build_selection_string_audio_only() -> None:
    cfg = StreamDefaultsConfig(keep_all_tracks=False, audio_default="jpn")
    assert build_selection_string(cfg) == "=100:all,+50:(jpn&audio)"


def test_build_selection_string_keep_all_no_subtitle_default() -> None:
    cfg = StreamDefaultsConfig(keep_all_tracks=True, audio_default="eng")
    assert build_selection_string(cfg) == "+sel:all,=100:all,+50:(eng&audio)"


def test_makemkv_selection_profile_restores_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    makemkv_dir = tmp_path / ".MakeMKV"
    makemkv_dir.mkdir()
    settings = makemkv_dir / "settings.conf"
    settings.write_text('app_Key = "test-key"\n', encoding="utf-8")
    monkeypatch.setattr("ripknife.makemkv.Path.home", lambda: tmp_path)

    with makemkv_selection_profile("+sel:all"):
        during = settings.read_text(encoding="utf-8")
        assert 'app_DefaultSelectionString = "+sel:all"' in during

    after = settings.read_text(encoding="utf-8")
    assert after == 'app_Key = "test-key"\n'
    assert "DefaultSelectionString" not in after
