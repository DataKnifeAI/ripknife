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


def test_rewrite_uses_site_via_install_dotenv(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """PREFIX installs often leave module NAS roots as placeholders until .env."""
    personal = tmp_path / "configs"
    personal.mkdir()
    (personal / "site.env").write_text(
        "RIPKNIFE_ANIME_NAS=/mnt/tn-sas/Anime\n"
        "RIPKNIFE_MOVIES_NAS=/mnt/tn-sas/Movies\n"
        "RIPKNIFE_SHOWS_NAS=/mnt/tn-sas/Shows\n",
        encoding="utf-8",
    )
    install = tmp_path / "install"
    install.mkdir()
    (install / ".env").write_text(
        f"RIPKNIFE_CONFIG_DIR={personal}\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(paths, "INSTALL_ROOT", install)
    monkeypatch.setattr(paths, "ANIME_NAS", Path(paths.PLACEHOLDER_ANIME))
    monkeypatch.setattr(paths, "MOVIES_NAS", Path(paths.PLACEHOLDER_MOVIES))
    monkeypatch.setattr(paths, "SHOWS_NAS", Path(paths.PLACEHOLDER_SHOWS))
    monkeypatch.setattr(paths, "NAS_SHARE", Path(paths.PLACEHOLDER_NAS))
    monkeypatch.delenv("RIPKNIFE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("RIPKNIFE_ANIME_NAS", raising=False)
    monkeypatch.delenv("RIPKNIFE_SITE", raising=False)
    assert (
        paths.rewrite_placeholder_nas_share("/path/to/library/Anime/Movies")
        == "/mnt/tn-sas/Anime/Movies"
    )


def test_rewrite_keeps_concrete_root_when_another_is_placeholder(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A placeholder sibling root must not replace a patched concrete root."""
    personal = tmp_path / "configs"
    personal.mkdir()
    (personal / "site.env").write_text(
        "RIPKNIFE_ANIME_NAS=/mnt/site/Anime\n"
        "RIPKNIFE_MOVIES_NAS=/mnt/site/Movies\n",
        encoding="utf-8",
    )
    install = tmp_path / "install"
    install.mkdir()
    (install / ".env").write_text(
        f"RIPKNIFE_CONFIG_DIR={personal}\n"
        "RIPKNIFE_ROOT=/mnt/site/ripknife\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(paths, "INSTALL_ROOT", install)
    monkeypatch.setattr(paths, "ANIME_NAS", Path("/mnt/real/Anime"))
    monkeypatch.setattr(paths, "MOVIES_NAS", Path(paths.PLACEHOLDER_MOVIES))
    monkeypatch.setattr(paths, "SHOWS_NAS", Path("/mnt/real/Shows"))
    monkeypatch.setattr(paths, "NAS_SHARE", Path(paths.PLACEHOLDER_NAS))
    monkeypatch.delenv("RIPKNIFE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("RIPKNIFE_ANIME_NAS", raising=False)
    monkeypatch.delenv("RIPKNIFE_MOVIES_NAS", raising=False)
    monkeypatch.delenv("RIPKNIFE_SITE", raising=False)
    assert (
        paths.rewrite_placeholder_nas_share("/path/to/library/Anime/Movies")
        == "/mnt/real/Anime/Movies"
    )
    assert (
        paths.rewrite_placeholder_nas_share("/path/to/library/Movies")
        == "/mnt/site/Movies"
    )
    assert personal.resolve() not in {
        item.resolve() for item in paths.config_search_dirs()
    }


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
