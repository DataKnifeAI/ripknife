"""Cuehash lookup/light-map without the OpenRouter mapper."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from ripknife.cuehash_map import (
    assignments_from_stills,
    parse_episode_filename,
    tv_payload_from_assignments,
)


def test_parse_episode_filename() -> None:
    got = parse_episode_filename("Fringe - 2x01 - A New Day in the Old Town.mkv")
    assert got == {"season": 2, "episode": 1, "title": "A New Day in the Old Town"}


def test_tv_payload_from_cuehash_assignments() -> None:
    titles = [
        {"index": 5, "source_file": "00001.mpls", "duration_sec": 2637},
        {"index": 1, "source_file": "00002.mpls", "duration_sec": 2637},
        {"index": 0, "source_file": "00001.mpls", "duration_sec": 2637},
        {"index": 9, "source_file": "00055.mpls", "duration_sec": 340},
    ]
    assignments = [
        {"title_id": 5, "season": 2, "episode": 1, "name": "A New Day in the Old Town"},
        {"title_id": 1, "season": 2, "episode": 2, "name": "Night of Desirable Objects"},
        {"title_id": 0, "season": 2, "episode": 1, "name": "A New Day in the Old Town"},
    ]
    payload = tv_payload_from_assignments(
        disc_id="fringe-season-2-disc-1",
        disc_name="Fringe Season 2 Disc 1",
        show="Fringe",
        season=2,
        nas_share="/mnt/tn-sas/Shows/Fringe",
        titles=titles,
        assignments=assignments,
    )
    eps = [t["episode"] for t in payload["tracks"]]
    assert eps == ["01", "02"]
    reasons = {s["makemkv_title"]: s["reason"] for s in payload["skips"]}
    assert 0 in reasons
    assert 9 in reasons
    assert payload["kind"] == "tv_disc"
    assert payload["nas"]["share"] == "/mnt/tn-sas/Shows/Fringe"


def test_assignments_from_unique_library_still() -> None:
    titles = [{"index": 5, "source_file": "00001.mpls", "duration_sec": 2637}]
    digest = "aaa111"
    stills = {5: b"jpeg-bytes"}
    index = {digest: ["Fringe - 2x01 - A New Day in the Old Town.mkv"]}
    rows = assignments_from_stills(
        titles,
        stills,
        index,
        md5_of=lambda _jpeg: digest,
    )
    assert rows[0]["episode"] == 1
    assert rows[0]["title_id"] == 5
    assert rows[0]["name"] == "A New Day in the Old Town"


def test_ambiguous_library_still_is_unlabeled() -> None:
    titles = [{"index": 5, "source_file": "00001.mpls", "duration_sec": 2637}]
    rows = assignments_from_stills(
        titles,
        {5: b"x"},
        {"aaa": ["a.mkv", "b.mkv"]},
        md5_of=lambda _jpeg: "aaa",
    )
    assert rows == []


def test_apply_cuehash_hit_writes_manifest(tmp_path: Path) -> None:
    from ripknife.cuehash_map import apply_cuehash_map
    from ripknife.models import TvDiscManifest

    record = {
        "contentHash": "ABC",
        "media": {"title": "Fringe", "season": 2},
        "titles": [
            {
                "sourceFile": "00001.mpls",
                "item": {"title": "A New Day in the Old Town", "season": 2, "episode": 1},
            }
        ],
    }
    written: list[Path] = []

    def write(model: TvDiscManifest) -> Path:
        dest = tmp_path / f"{model.meta.id}.yaml"
        dest.write_text("ok", encoding="utf-8")
        written.append(dest)
        return dest

    dest = apply_cuehash_map(
        disc_id="fringe-s2-d1",
        disc_name="Fringe Season 2 Disc 1",
        titles=[{"index": 5, "source_file": "00001.mpls", "duration_sec": 2637}],
        disc_hash="ABC",
        nas_share="/mnt/tn-sas/Shows/Fringe",
        write_manifest=write,
        record=record,
    )
    assert dest == written[0]


def test_missing_share_does_not_wipe_library_cache(tmp_path: Path) -> None:
    from ripknife.cuehash_map import cached_library_index

    cache = tmp_path / "library.json"
    cache.write_text(
        json.dumps({"files": {"/old.mkv": {"mtime": 1, "size": 2, "md5": "aaa"}}}) + "\n",
        encoding="utf-8",
    )
    missing = tmp_path / "nope"
    calls: list[Path] = []
    got = cached_library_index(missing, cache, lambda p: calls.append(p) or b"")
    assert calls == []
    assert got["aaa"] == ["old.mkv"]
    assert "aaa" in json.loads(cache.read_text())["files"]["/old.mkv"]["md5"]


def test_one_unmatched_hour_fills_one_missing_episode() -> None:
    titles = [
        {"index": 1, "source_file": "a.mpls", "duration_sec": 2637},
        {"index": 2, "source_file": "b.mpls", "duration_sec": 2637},
    ]
    assignments = [
        {"title_id": 1, "season": 2, "episode": 16, "name": "Peter"},
    ]
    payload = tv_payload_from_assignments(
        disc_id="d3",
        disc_name="Fringe Season 2 Disc 3",
        show="Fringe",
        season=2,
        nas_share="/nas/Fringe",
        titles=titles,
        assignments=assignments,
        missing_episodes={17},
        episode_names={17: "Olivia. In the Lab. With the Revolver."},
    )
    by_slot = {t["makemkv_title"]: t for t in payload["tracks"]}
    assert by_slot[1]["episode"] == "16"
    assert by_slot[2]["episode"] == "17"
    assert by_slot[2]["title"] == "Olivia. In the Lab. With the Revolver."


def test_prefers_english_5ch_twin_over_stereo() -> None:
    titles = [
        {
            "index": 0,
            "source_file": "a.mpls",
            "duration_sec": 2646,
            "audio": [{"language": "eng", "channels": 2}],
        },
        {
            "index": 1,
            "source_file": "b.mpls",
            "duration_sec": 2646,
            "audio": [{"language": "eng", "channels": 6}],
        },
    ]
    assignments = [
        {"title_id": 0, "season": 2, "episode": 13, "name": "stereo cut"},
        {"title_id": 1, "season": 2, "episode": 13, "name": "What Lies Below"},
    ]
    payload = tv_payload_from_assignments(
        disc_id="d3",
        disc_name="Fringe Season 2 Disc 3",
        show="Fringe",
        season=2,
        nas_share="/nas/Fringe",
        titles=titles,
        assignments=assignments,
    )
    tracks = payload["tracks"]
    assert [t["makemkv_title"] for t in tracks] == [1]
    assert tracks[0]["episode"] == "13"
    assert tracks[0]["title"] == "What Lies Below"
    skips = {s["makemkv_title"]: s["reason"] for s in payload["skips"]}
    assert skips[0].startswith("weaker mix")


def test_does_not_downgrade_to_stereo_twin() -> None:
    titles = [
        {
            "index": 0,
            "duration_sec": 2646,
            "audio": [{"language": "eng", "channels": 6}],
        },
        {
            "index": 1,
            "duration_sec": 2646,
            "audio": [{"language": "eng", "channels": 2}],
        },
    ]
    payload = tv_payload_from_assignments(
        disc_id="d3",
        disc_name="Fringe Season 2 Disc 3",
        show="Fringe",
        season=2,
        nas_share="/nas/Fringe",
        titles=titles,
        assignments=[
            {"title_id": 0, "season": 2, "episode": 13, "name": "What Lies Below"},
            {"title_id": 1, "season": 2, "episode": 13, "name": "stereo cut"},
        ],
    )
    assert [t["makemkv_title"] for t in payload["tracks"]] == [0]
    assert payload["tracks"][0]["title"] == "What Lies Below"


def test_twin_upgrade_does_not_cross_season() -> None:
    titles = [
        {
            "index": 0,
            "duration_sec": 2646,
            "audio": [{"language": "eng", "channels": 2}],
        },
        {
            "index": 1,
            "duration_sec": 2646,
            "audio": [{"language": "eng", "channels": 6}],
        },
    ]
    payload = tv_payload_from_assignments(
        disc_id="d",
        disc_name="x",
        show="Fringe",
        season=2,
        nas_share="/nas/Fringe",
        titles=titles,
        assignments=[
            {"title_id": 0, "season": 1, "episode": 13, "name": "The Same Old Story"},
            {"title_id": 1, "season": 2, "episode": 13, "name": "What Lies Below"},
        ],
    )
    by_id = {t["makemkv_title"]: t["title"] for t in payload["tracks"]}
    assert by_id[0] == "The Same Old Story"
    assert by_id[1] == "What Lies Below"


def test_one_unmatched_hour_skips_without_real_title() -> None:
    from ripknife.cuehash_map import tv_payload_from_assignments

    payload = tv_payload_from_assignments(
        disc_id="d3",
        disc_name="Fringe Season 2 Disc 3",
        show="Fringe",
        season=2,
        nas_share="/nas/Fringe",
        titles=[
            {"index": 1, "source_file": "a.mpls", "duration_sec": 2637},
            {"index": 2, "source_file": "b.mpls", "duration_sec": 2637},
        ],
        assignments=[{"title_id": 1, "season": 2, "episode": 16, "name": "Peter"}],
        missing_episodes={17},
    )
    eps = {t["makemkv_title"]: t["title"] for t in payload["tracks"]}
    assert eps[1] == "Peter"
    assert 2 not in eps
    assert any(s.get("makemkv_title") == 2 for s in payload["skips"])


def test_empty_filename_title_does_not_block_unmatched_fill() -> None:
    from ripknife.cuehash_map import tv_payload_from_assignments

    payload = tv_payload_from_assignments(
        disc_id="d3",
        disc_name="Fringe Season 2 Disc 3",
        show="Fringe",
        season=2,
        nas_share="/nas/Fringe",
        titles=[
            {"index": 1, "source_file": "a.mpls", "duration_sec": 2637},
            {"index": 2, "source_file": "b.mpls", "duration_sec": 2637},
        ],
        assignments=[{"title_id": 1, "season": 2, "episode": 16, "name": ""}],
        missing_episodes={17},
        episode_names={17: "Olivia. In the Lab. With the Revolver."},
    )
    by_id = {t["makemkv_title"]: t for t in payload["tracks"]}
    assert 1 not in by_id
    assert by_id[2]["episode"] == "17"
    assert by_id[2]["title"] == "Olivia. In the Lab. With the Revolver."


def test_try_cuehash_payload_fetches_tvmaze_names(monkeypatch: pytest.MonkeyPatch) -> None:
    from ripknife import cuehash_map

    monkeypatch.setattr(
        cuehash_map,
        "lookup_local",
        lambda _h: None,
    )
    monkeypatch.setattr(
        cuehash_map,
        "assignments_from_stills",
        lambda *_a, **_k: [
            {"title_id": 1, "season": 2, "episode": 16, "name": "Peter"},
            {"title_id": 3, "season": 2, "episode": 18, "name": "White Tulip"},
        ],
    )
    monkeypatch.setattr(
        cuehash_map,
        "library_mkv_paths",
        lambda _p: [
            Path("Fringe - 2x16 - Peter.mkv"),
            Path("Fringe - 2x18 - White Tulip.mkv"),
        ],
    )
    monkeypatch.setattr(
        "ripknife.tvmaze.fetch_season_episode_names",
        lambda *_a, **_k: [(17, "Olivia. In the Lab. With the Revolver.")],
    )
    payload = cuehash_map.try_cuehash_payload(
        disc_id="d3",
        disc_name="Fringe Season 2 Disc 3",
        titles=[
            {"index": 1, "source_file": "a.mpls", "duration_sec": 2637},
            {"index": 2, "source_file": "b.mpls", "duration_sec": 2637},
            {"index": 3, "source_file": "c.mpls", "duration_sec": 2637},
        ],
        disc_hash="ABC",
        nas_share="/nas/Fringe",
        stills={1: b"x", 2: b"y"},
        library_index={"aa": ["Fringe - 2x16 - Peter.mkv"]},
    )
    by_id = {t["makemkv_title"]: t for t in payload["tracks"]}
    assert by_id[1]["title"] == "Peter"
    assert by_id[2]["title"] == "Olivia. In the Lab. With the Revolver."


def test_cached_library_index_skips_unchanged_files(tmp_path: Path) -> None:
    from ripknife.cuehash_map import cached_library_index

    lib = tmp_path / "Season 2"
    lib.mkdir()
    mkv = lib / "Fringe - 2x01 - A New Day in the Old Town.mkv"
    mkv.write_bytes(b"x")
    cache = tmp_path / "library.json"
    calls: list[Path] = []

    def hasher(path: Path) -> bytes:
        calls.append(path)
        return b"\xff\xd8" + b"J" * 20_000

    first = cached_library_index(lib, cache, hasher, md5_of=lambda _j: "aaa")
    assert calls == [mkv]
    assert first["aaa"] == [mkv.name]
    second = cached_library_index(lib, cache, hasher, md5_of=lambda _j: "aaa")
    assert calls == [mkv]
    assert second["aaa"] == [mkv.name]


def test_append_cuehash_log_writes_cuehash_and_map(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from ripknife import map_agent

    monkeypatch.setattr(map_agent, "MAP_LOG", tmp_path / "map.log")
    monkeypatch.setattr(map_agent, "CUEHASH_LOG", tmp_path / "cuehash.log")
    stages: list[tuple[str, str]] = []
    monkeypatch.setattr(
        "ripknife.logging_setup.log_stage",
        lambda stage, **kwargs: stages.append((stage, str(kwargs.get("detail") or ""))),
    )
    monkeypatch.setattr("ripknife.logging_setup.log_progress", lambda *a, **k: None)
    map_agent.append_cuehash_log("CUEHASH hash=ABC lookup=miss")
    assert "CUEHASH hash=ABC lookup=miss" in (tmp_path / "cuehash.log").read_text(encoding="utf-8")
    assert "CUEHASH hash=ABC lookup=miss" in (tmp_path / "map.log").read_text(encoding="utf-8")
    assert stages and stages[0][0] == "CUEHASH"


def test_append_cuehash_log_sample_is_n_of_m(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ripknife import map_agent

    monkeypatch.setattr(map_agent, "MAP_LOG", tmp_path / "map.log")
    monkeypatch.setattr(map_agent, "CUEHASH_LOG", tmp_path / "cuehash.log")
    progress: list[tuple] = []
    monkeypatch.setattr(
        "ripknife.logging_setup.log_progress",
        lambda stage, current, total, **kw: progress.append((stage, current, total, kw.get("detail"))),
    )
    monkeypatch.setattr("ripknife.logging_setup.log_stage", lambda *a, **k: None)
    map_agent.append_cuehash_log("CUEHASH sample 3/7 title=4 mux")
    map_agent.append_cuehash_log("CUEHASH sample 3/7 title=4 ok [+7m51s]")
    assert progress[0] == ("CUEHASH", 3, 7, "title=4 mux")
    assert progress[1] == ("CUEHASH", 3, 7, "title=4 ok [+7m51s]")


def test_cuehash_sample_line_includes_elapsed() -> None:
    from ripknife.map_agent import cuehash_sample_line

    assert cuehash_sample_line(4, "mux", current=3, total=7) == "CUEHASH sample 3/7 title=4 mux"
    assert cuehash_sample_line(4, "ok", current=3, total=7, elapsed_sec=471) == (
        "CUEHASH sample 3/7 title=4 ok [+7m51s]"
    )
