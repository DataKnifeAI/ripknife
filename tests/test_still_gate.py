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
    quarantined = show / "_rerip-still-mismatch" / final.name
    assert quarantined.is_file()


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
