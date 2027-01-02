"""Still-verify gates NAS copy on a content mismatch."""

from __future__ import annotations

from pathlib import Path

import pytest

from ripknife.runner import confirm_still_or_quarantine

SOLID = b"\xff\xd8" + b"J" * 20_000
SOLID_B = b"\xff\xd8" + b"K" * 20_000


def test_mismatch_quarantines_and_skips_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:

    show = tmp_path / "Fringe"
    season = show / "Season 2"
    season.mkdir(parents=True)
    final = season / "Fringe - 2x19 - The Man from the Other Side.mkv"
    final.write_bytes(b"mkv")
    monkeypatch.setattr("ripknife.ffmpeg_ops.extract_still", lambda *_a, **_k: SOLID)
    monkeypatch.setattr("ripknife.llm.verify_episode_still", lambda *_a, **_k: "discard")
    monkeypatch.setattr("ripknife.map_agent.ROOT", tmp_path)
    ok = confirm_still_or_quarantine(
        final,
        "The Man from the Other Side",
        show,
        disc_id="fringe-season-2-disc-4",
        makemkv_title=0,
    )
    assert ok is False
    assert not final.exists()
    quarantined = show / "_rerip-still-mismatch" / f"{final.stem}.t0{final.suffix}"
    assert quarantined.is_file()


def test_mismatch_keeps_prior_title_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    show = tmp_path / "Fringe"
    season = show / "Season 2"
    season.mkdir(parents=True)
    dest_dir = show / "_rerip-still-mismatch"
    dest_dir.mkdir()
    prior = dest_dir / "Fringe - 2x10 - Grey Matters.t1.mkv"
    prior.write_bytes(b"old")
    final = season / "Fringe - 2x10 - Grey Matters.mkv"
    final.write_bytes(b"new")
    monkeypatch.setattr(
        "ripknife.ffmpeg_ops.extract_still", lambda *_a, **_k: SOLID
    )
    monkeypatch.setattr("ripknife.llm.verify_episode_still", lambda *_a, **_k: "discard")
    monkeypatch.setattr("ripknife.map_agent.ROOT", tmp_path)
    confirm_still_or_quarantine(
        final, "Grey Matters", show, disc_id="d2", makemkv_title=1
    )
    assert prior.read_bytes() == b"old"
    assert list(dest_dir.glob("*.mkv"))


def test_second_still_discards_recover_candidate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    show = tmp_path / "Fringe"
    season = show / "Season 2"
    season.mkdir(parents=True)
    final = season / "Fringe - 2x10 - Grey Matters.mkv"
    final.write_bytes(b"mkv")
    calls = {"n": 0}

    def verify(_label: str, _jpeg: bytes) -> str:
        calls["n"] += 1
        return "keep" if calls["n"] == 1 else "discard"

    monkeypatch.setattr(
        "ripknife.ffmpeg_ops.extract_still", lambda *_a, **_k: SOLID
    )
    monkeypatch.setattr("ripknife.llm.verify_episode_still", verify)
    monkeypatch.setattr("ripknife.map_agent.ROOT", tmp_path)
    from ripknife.runner import confirm_still_or_quarantine as confirm

    assert (
        confirm(
            final, "Grey Matters", show, extra_offsets=(90,)
        )
        is False
    )
    assert not final.exists()


def test_next_same_duration_title_skips_short_and_used() -> None:
    from ripknife.makemkv import TitleInfo
    from ripknife.runner import next_same_duration_title

    titles = {
        2: TitleInfo(index=2, duration_sec=2608),
        3: TitleInfo(index=3, duration_sec=2637),
        4: TitleInfo(index=4, duration_sec=2638),
        5: TitleInfo(index=5, duration_sec=340),
    }
    assert next_same_duration_title(titles, 3, {3}) == 2
    assert next_same_duration_title(titles, 3, {2, 3}) == 4
    assert next_same_duration_title(titles, 3, {2, 3, 4}) is None
    assert next_same_duration_title(titles, 5, {5}) is None


def test_next_same_duration_exhausted_is_none() -> None:
    from ripknife.makemkv import TitleInfo
    from ripknife.runner import next_same_duration_title

    titles = {3: TitleInfo(index=3, duration_sec=2637)}
    assert next_same_duration_title(titles, 3, {3}) is None


def test_keep_leaves_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:

    show = tmp_path / "Fringe"
    season = show / "Season 1"
    season.mkdir(parents=True)
    monkeypatch.setattr("ripknife.ffmpeg_ops.extract_still", lambda *_a, **_k: SOLID)
    library = season / "Fringe - 1x01 - Pilot.mkv"
    library.write_bytes(b"nas")
    staging = tmp_path / "out"
    staging.mkdir()
    final = staging / "Fringe - 1x01 - Pilot.mkv"
    final.write_bytes(b"mkv")
    ok = confirm_still_or_quarantine(final, "Pilot", show, season=1, episode=1)
    assert ok is True
    assert final.is_file()


def test_first_copy_without_library_file_keeps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    show = tmp_path / "Fringe"
    (show / "Season 2").mkdir(parents=True)
    staging = tmp_path / "out"
    staging.mkdir()
    final = staging / "Fringe - 2x17 - Olivia. In the Lab. With the Revolver.mkv"
    final.write_bytes(b"mkv")
    monkeypatch.setattr(
        "ripknife.ffmpeg_ops.extract_still_cluster", lambda *_a, **_k: SOLID
    )
    ok = confirm_still_or_quarantine(
        final, "Olivia. In the Lab. With the Revolver.", show, season=2, episode=17
    )
    assert ok is True
    assert final.is_file()


def test_tiny_first_copy_still_leftovers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    show = tmp_path / "Fringe"
    (show / "Season 2").mkdir(parents=True)
    staging = tmp_path / "out"
    staging.mkdir()
    final = staging / "Fringe - 2x17 - Olivia.mkv"
    final.write_bytes(b"mkv")
    tiny = b"\xff\xd8" + b"x" * 100
    monkeypatch.setattr(
        "ripknife.ffmpeg_ops.extract_still_cluster", lambda *_a, **_k: tiny
    )
    monkeypatch.setattr("ripknife.map_agent.ROOT", tmp_path)
    ok = confirm_still_or_quarantine(
        final, "Olivia", show, season=2, episode=17, disc_id="fringe-d4", makemkv_title=6
    )
    assert ok is False
    assert not final.exists()


def test_empty_first_copy_does_not_keep(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    show = tmp_path / "Fringe"
    (show / "Season 2").mkdir(parents=True)
    staging = tmp_path / "out"
    staging.mkdir()
    final = staging / "Fringe - 2x17 - Olivia.mkv"
    final.write_bytes(b"mkv")
    monkeypatch.setattr(
        "ripknife.ffmpeg_ops.extract_still_cluster", lambda *_a, **_k: b""
    )
    monkeypatch.setattr("ripknife.map_agent.ROOT", tmp_path)
    ok = confirm_still_or_quarantine(
        final, "Olivia", show, season=2, episode=17, disc_id="fringe-d4", makemkv_title=6
    )
    assert ok is False
    assert not final.exists()
    assert list((show / "_rerip-still-mismatch").glob("*.mkv"))


def test_pre_rip_disc_still_does_not_block() -> None:
    from ripknife.runner import confirm_disc_title_still

    assert confirm_disc_title_still("dev:/dev/sr0", 5, "White Tulip") is True


def test_pre_rip_disc_still_empty_keeps() -> None:
    from ripknife.runner import confirm_disc_title_still

    assert confirm_disc_title_still("dev:/dev/sr0", 5, "White Tulip") is True


def test_skip_still_when_not_copying_to_nas(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    show = tmp_path / "Fringe"
    season = show / "Season 2"
    season.mkdir(parents=True)
    final = season / "Fringe - 2x01 - A New Day.mkv"
    final.write_bytes(b"mkv")
    monkeypatch.setattr(
        "ripknife.ffmpeg_ops.extract_still",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("no still when not copying")),
    )
    ok = confirm_still_or_quarantine(final, "A New Day", show, copy_to_nas=False)
    assert ok is True
    assert final.is_file()


def test_empty_still_leftovers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    show = tmp_path / "Fringe"
    season = show / "Season 2"
    season.mkdir(parents=True)
    final = season / "Fringe - 2x09 - Snakehead.mkv"
    final.write_bytes(b"mkv")
    monkeypatch.setattr("ripknife.ffmpeg_ops.extract_still", lambda *_a, **_k: b"")
    monkeypatch.setattr("ripknife.map_agent.ROOT", tmp_path)
    ok = confirm_still_or_quarantine(final, "Snakehead", show)
    assert ok is False
    assert not final.exists()


def test_unknown_leftovers_without_llm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    show = tmp_path / "Fringe"
    season = show / "Season 2"
    season.mkdir(parents=True)
    final = season / "Fringe - 2x11 - Unearthed.mkv"
    final.write_bytes(b"mkv")
    monkeypatch.setattr("ripknife.ffmpeg_ops.extract_still", lambda *_a, **_k: SOLID)
    monkeypatch.setattr(
        "ripknife.llm.verify_episode_still",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("llm should not run")),
    )
    monkeypatch.setattr("ripknife.map_agent.ROOT", tmp_path)
    ok = confirm_still_or_quarantine(final, "Unearthed", show, season=2, episode=11)
    assert ok is False
    assert not final.exists()
    assert list((show / "_rerip-still-mismatch").glob("*.mkv"))


def test_library_hash_match_skips_llm(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    show = tmp_path / "Fringe"
    season = show / "Season 2"
    season.mkdir(parents=True)
    library = season / "Fringe - 2x07 - Of Human Action.mkv"
    library.write_bytes(b"nas")
    staging = tmp_path / "out"
    staging.mkdir()
    final = staging / "Fringe - 2x07 - Of Human Action.mkv"
    final.write_bytes(b"new")

    def still(_path: Path, **_k: object) -> bytes:
        return SOLID

    monkeypatch.setattr("ripknife.ffmpeg_ops.extract_still", still)
    monkeypatch.setattr(
        "ripknife.llm.verify_episode_still",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("llm should not run")),
    )
    ok = confirm_still_or_quarantine(
        final, "Of Human Action", show, season=2, episode=7
    )
    assert ok is True
    assert final.is_file()


def test_library_hash_mismatch_leftovers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    show = tmp_path / "Fringe"
    season = show / "Season 2"
    season.mkdir(parents=True)
    library = season / "Fringe - 2x07 - Of Human Action.mkv"
    library.write_bytes(b"nas")
    staging = tmp_path / "out"
    staging.mkdir()
    final = staging / "Fringe - 2x07 - Of Human Action.mkv"
    final.write_bytes(b"new")

    def still(path: Path, **_k: object) -> bytes:
        return SOLID if path == library else SOLID_B

    monkeypatch.setattr("ripknife.ffmpeg_ops.extract_still", still)
    monkeypatch.setattr(
        "ripknife.llm.verify_episode_still",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("llm should not run")),
    )
    ok = confirm_still_or_quarantine(
        final, "Of Human Action", show, season=2, episode=7
    )
    assert ok is False
    assert not final.exists()


def test_avoid_title_indexes_includes_skips_and_rejects() -> None:
    from ripknife.models import TvDiscManifest
    from ripknife.runner import avoid_title_indexes

    manifest = TvDiscManifest.model_validate(
        {
            "kind": "tv_disc",
            "meta": {
                "id": "fringe-season-2-disc-3",
                "show": "Fringe",
                "season": 2,
                "disc_name": "Fringe Season 2 Disc 3",
                "device": "dev:/dev/sr0",
            },
            "output": {"season_dir": "Season 2"},
            "tracks": [
                {"slot": 1, "makemkv_title": 1, "episode": "13", "title": "What Lies Below"},
                {"slot": 2, "makemkv_title": 6, "episode": "17", "title": "Olivia"},
            ],
            "skips": [{"makemkv_title": 0, "reason": "weaker mix of episode 13"}],
        }
    )
    got = avoid_title_indexes(manifest, 6, {5})
    assert 0 in got
    assert 1 in got
    assert 5 in got
    assert 6 not in got
