"""Tests for deterministic disc shape + media match helpers."""

from __future__ import annotations

import json
from pathlib import Path

from ripknife import media_match


def _write_scan(path: Path, payload: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_classify_movie_feature_outlier(tmp_path: Path) -> None:
    scan = _write_scan(
        tmp_path / "bad-guys.scan.json",
        {
            "disc_name": "The Bad Guys",
            "titles": [
                {"index": 0, "duration_sec": 330},
                {"index": 1, "duration_sec": 6007},
                {"index": 2, "duration_sec": 416},
            ],
            "identification": {
                "bluray_title": "The Bad Guys",
                "feature_duration_sec": 6007,
            },
        },
    )
    data = media_match.load_scan_dict(scan)
    assert media_match.classify_disc_shape(data) is media_match.DiscShape.MOVIE
    assert media_match.feature_title_index(data, 6007) == 1


def test_classify_tv_season_label(tmp_path: Path) -> None:
    scan = _write_scan(
        tmp_path / "show.scan.json",
        {
            "disc_name": "Show",
            "titles": [
                {"index": 0, "duration_sec": 1420},
                {"index": 1, "duration_sec": 1410},
                {"index": 2, "duration_sec": 1435},
            ],
            "identification": {
                "bluray_title": "Show: Season One - Disc Two",
            },
        },
    )
    assert (
        media_match.classify_disc_shape(media_match.load_scan_dict(scan))
        is media_match.DiscShape.TV
    )


def test_fail_closed_ambiguous_without_title(tmp_path: Path) -> None:
    scan = _write_scan(
        tmp_path / "bdrom.scan.json",
        {
            "disc_name": "BDROM",
            "titles": [
                {"index": 0, "duration_sec": 600},
                {"index": 1, "duration_sec": 900},
            ],
            "identification": {"is_generic_label": True},
        },
    )
    ctx = media_match.build_media_match_context(scan)
    assert ctx.shape is media_match.DiscShape.AMBIGUOUS
    assert ctx.fail_closed is True


def test_season_from_label_words() -> None:
    assert media_match.season_from_label("DAN DA DAN: Season One - Disc Two") == 1
    assert media_match.season_from_label("Show Season 3 Disc 1") == 3


def test_classify_disc_one_label_is_not_tv(tmp_path: Path) -> None:
    """Multi-disc movie labels use Disc N — that is not season packaging."""
    scan = _write_scan(
        tmp_path / "film-d1.scan.json",
        {
            "disc_name": "Example Film Disc One",
            "titles": [
                {"index": 0, "duration_sec": 3600},
                {"index": 1, "duration_sec": 400},
            ],
            "identification": {
                "bluray_title": "Example Film Disc One",
                "feature_duration_sec": 3600,
            },
        },
    )
    shape = media_match.classify_disc_shape(media_match.load_scan_dict(scan))
    assert shape is not media_match.DiscShape.TV


def test_season_from_disc_id() -> None:
    assert media_match.season_from_disc_id("show-s2-d1") == 2
    assert media_match.season_from_disc_id("show-season-3-disc-1") == 3
    assert media_match.season_from_disc_id("turbo-2013") is None


def test_classify_turbo_style_feature_plus_shorts(tmp_path: Path) -> None:
    """~95m feature + bonus shorts must be movie, not same-named TV series."""
    scan = _write_scan(
        tmp_path / "turbo.scan.json",
        {
            "disc_name": "TURBO",
            "titles": [
                {"index": 0, "duration_sec": 5740},
                {"index": 1, "duration_sec": 767},
                {"index": 2, "duration_sec": 392},
                {"index": 9, "duration_sec": 3656},
            ],
            "identification": {
                "bluray_title": "TURBO",
                "feature_duration_sec": 5740,
            },
        },
    )
    data = media_match.load_scan_dict(scan)
    assert media_match.classify_disc_shape(data) is media_match.DiscShape.MOVIE
    assert media_match.feature_title_index(data, 5740) == 0
