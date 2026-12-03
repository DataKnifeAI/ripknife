"""Placeholder /path/to/library share rewrite and movie completion."""

from __future__ import annotations

from pathlib import Path

import pytest

from ripknife import models, paths, pipeline
from ripknife.models import MovieManifest


def test_rewrite_placeholder_anime_movies(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(paths, "ANIME_NAS", Path("/mnt/real/Anime"))
    monkeypatch.setattr(paths, "MOVIES_NAS", Path("/mnt/real/Movies"))
    assert (
        paths.rewrite_placeholder_nas_share("/path/to/library/Anime/Movies")
        == "/mnt/real/Anime/Movies"
    )
    assert (
        paths.rewrite_placeholder_nas_share(
            "/path/to/library/Anime/Movies/Collection"
        )
        == "/mnt/real/Anime/Movies/Collection"
    )
    assert (
        paths.rewrite_placeholder_nas_share("/path/to/library/Movies")
        == "/mnt/real/Movies"
    )
    assert (
        paths.rewrite_placeholder_nas_share("/path/to/library/Anime/Example Show")
        == "/mnt/real/Anime/Example Show"
    )
    assert paths.rewrite_placeholder_nas_share("/mnt/real/Anime/Movies") == (
        "/mnt/real/Anime/Movies"
    )


def test_prepare_manifest_rewrites_placeholder_share(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(paths, "ANIME_NAS", Path("/mnt/real/Anime"))
    raw = {
        "kind": "movie",
        "meta": {"id": "example", "title": "Example", "disc_name": "EXAMPLE"},
        "nas": {"share": "/path/to/library/Anime/Movies", "movies": True},
        "output": {"dir": "Movies", "filename": "Example.mkv"},
        "title_selection": {"mode": "fixed", "title": 0},
    }
    prepared = models.prepare_manifest_dict(raw)
    assert prepared["nas"]["share"] == "/mnt/real/Anime/Movies"


def test_already_ripped_movie_requires_nas_when_copy_enabled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(paths, "OUTPUT_ROOT", tmp_path / "output")
    nas_root = tmp_path / "nas-movies"
    manifest = MovieManifest.model_validate(
        {
            "kind": "movie",
            "meta": {"id": "test-movie", "title": "Test Movie", "minlength": 300},
            "output": {"dir": "Movies", "filename": "Test Movie.mkv"},
            "nas": {"movies": True, "share": str(nas_root)},
            "post": {"copy_to_nas": True},
            "validation": {"min_duration_sec": 1, "min_size_bytes": 100},
        }
    )
    out = tmp_path / "output" / "Movies" / "Test Movie.mkv"
    out.parent.mkdir(parents=True)
    out.write_bytes(b"x" * 200)
    assert pipeline.already_ripped(manifest) is False
    nas_path = nas_root / "Test Movie.mkv"
    nas_path.parent.mkdir(parents=True)
    nas_path.write_bytes(b"x" * 200)
    assert pipeline.already_ripped(manifest) is True
