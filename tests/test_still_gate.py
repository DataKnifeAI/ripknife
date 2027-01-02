"""Still-verify gates NAS copy on a content mismatch."""

from __future__ import annotations

from pathlib import Path

import pytest

from ripknife.runner import confirm_still_or_quarantine


def test_mismatch_quarantines_and_skips_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:

    show = tmp_path / "Fringe"
    season = show / "Season 2"
    season.mkdir(parents=True)
    final = season / "Fringe - 2x19 - The Man from the Other Side.mkv"
    final.write_bytes(b"mkv")
    monkeypatch.setattr("ripknife.ffmpeg_ops.extract_still", lambda _p: b"\xff\xd8\xff\xd9")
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
        "ripknife.ffmpeg_ops.extract_still", lambda *_a, **_k: b"\xff\xd8\xff\xd9"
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
        "ripknife.ffmpeg_ops.extract_still", lambda *_a, **_k: b"\xff\xd8\xff\xd9"
    )
    monkeypatch.setattr("ripknife.llm.verify_episode_still", verify)
    monkeypatch.setattr("ripknife.map_agent.ROOT", tmp_path)
    from ripknife.runner import confirm_still_or_quarantine

    assert (
        confirm_still_or_quarantine(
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
    season = show / "Season 2"
    season.mkdir(parents=True)
    final = season / "Fringe - 1x01 - Pilot.mkv"
    final.write_bytes(b"mkv")
    monkeypatch.setattr("ripknife.ffmpeg_ops.extract_still", lambda _p: b"\xff\xd8\xff\xd9")
    monkeypatch.setattr("ripknife.llm.verify_episode_still", lambda *_a, **_k: "keep")
    ok = confirm_still_or_quarantine(final, "Pilot", show)
    assert ok is True
    assert final.is_file()


def test_pre_rip_disc_still_discard_skips(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ripknife.runner import confirm_disc_title_still

    monkeypatch.setattr(
        "ripknife.ffmpeg_ops.extract_disc_still",
        lambda *_a, **_k: b"\xff\xd8\xff\xd9",
    )
    monkeypatch.setattr("ripknife.llm.verify_episode_still", lambda *_a, **_k: "discard")
    monkeypatch.setattr("ripknife.map_agent.ROOT", tmp_path)
    assert (
        confirm_disc_title_still(
            "dev:/dev/sr0", 5, "White Tulip", disc_id="fringe-season-2-disc-3"
        )
        is False
    )
    from ripknife.map_agent import still_rejected_titles

    assert still_rejected_titles("fringe-season-2-disc-3") == {5}


def test_pre_rip_disc_still_empty_keeps(monkeypatch: pytest.MonkeyPatch) -> None:
    from ripknife.runner import confirm_disc_title_still

    monkeypatch.setattr("ripknife.ffmpeg_ops.extract_disc_still", lambda *_a, **_k: b"")
    assert confirm_disc_title_still("dev:/dev/sr0", 5, "White Tulip") is True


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

    def still(path: Path, **_k: object) -> bytes:
        return b"\xff\xd8same"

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


def test_library_hash_mismatch_discards_without_llm(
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
        return b"\xff\xd8lib" if path == library else b"\xff\xd8new"

    monkeypatch.setattr("ripknife.ffmpeg_ops.extract_still", still)
    monkeypatch.setattr("ripknife.llm.verify_episode_still", lambda *_a, **_k: "keep")
    ok = confirm_still_or_quarantine(
        final, "Of Human Action", show, season=2, episode=7
    )
    assert ok is False
    assert not final.exists()
