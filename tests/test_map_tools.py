"""Tests for map tool session + OpenRouter tool loop."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from ripknife import llm, map_tools, media_match


def _scan_movie(tmp_path: Path) -> tuple[Path, Path]:
    pending = tmp_path / "staging" / "pending"
    pending.mkdir(parents=True)
    scan = pending / "the-bad-guys.scan.json"
    meta = pending / "the-bad-guys.meta.json"
    payload = {
        "disc_name": "The Bad Guys",
        "titles": [
            {"index": 0, "duration_sec": 330},
            {"index": 1, "duration_sec": 6007},
        ],
        "identification": {
            "bluray_title": "The Bad Guys",
            "feature_duration_sec": 6007,
        },
    }
    scan.write_text(json.dumps(payload), encoding="utf-8")
    meta.write_text(json.dumps({"id": "the-bad-guys"}), encoding="utf-8")
    return scan, meta


def test_session_classify_movie(tmp_path: Path) -> None:
    scan, meta = _scan_movie(tmp_path)
    session = map_tools.MapToolSession("the-bad-guys", scan, meta)
    out = session.run(map_tools.TOOL_CLASSIFY, {})
    assert out.final is None
    assert out.payload["shape"] == "movie"
    assert out.payload["required_kind"] == "movie"
    assert out.payload["feature_title_index"] == 1


def test_lookup_tv_underscore_season_play_all(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Underscore season labels still look up episodes, not the play-all movie."""
    monkeypatch.setattr(
        "ripknife.tvmaze.fetch_season_episode_names",
        lambda *_args, **_kwargs: [
            (1, "Pilot", 120),
            (2, "The Same Old Story", 60),
            (3, "The Ghost Network", 60),
        ],
    )
    pending = tmp_path / "staging" / "pending"
    pending.mkdir(parents=True)
    scan = pending / "fringe-season-1.scan.json"
    meta = pending / "fringe-season-1.meta.json"
    payload = {
        "disc_name": "Fringe_Season_1",
        "titles": [
            {"index": 0, "duration_sec": 13929},
            {"index": 1, "duration_sec": 3027},
            {"index": 2, "duration_sec": 4898},
            {"index": 3, "duration_sec": 731},
        ],
        "identification": {
            "bluray_title": "Fringe_Season_1",
            "feature_duration_sec": 13929,
        },
    }
    scan.write_text(json.dumps(payload), encoding="utf-8")
    meta.write_text("{}", encoding="utf-8")
    session = map_tools.MapToolSession("fringe-season-1", scan, meta)
    classified = session.run(map_tools.TOOL_CLASSIFY, {})
    assert classified.payload["shape"] == "tv"
    assert classified.payload["required_kind"] == "tv_disc"
    out = session.run(map_tools.TOOL_TV, {})
    assert out.payload["ok"] is True
    assert out.payload["show_query"] == "Fringe"
    assert out.payload["season"] == 1
    assert out.payload["episodes"][0] == {
        "number": 1,
        "name": "Pilot",
        "runtime_min": 120,
    }
    assert [(item["index"], item["title"]) for item in out.payload["assignment"]] == [
        (2, "Pilot"),
        (1, "The Same Old Story"),
    ]
    assert "extract_chapter" in out.payload["instruction"]
    swapped = session.run(
        map_tools.TOOL_SUBMIT,
        {
            "action": "write",
            "manifest": {
                "kind": "tv_disc",
                "meta": {
                    "id": "fringe-season-1",
                    "disc_name": "Fringe_Season_1",
                    "show": "Fringe",
                    "season": 1,
                },
                "output": {"season_dir": "Fringe/Season 1"},
                "tracks": [
                    {
                        "slot": 1,
                        "makemkv_title": 1,
                        "episode": "01",
                        "title": "Pilot",
                    },
                    {
                        "slot": 2,
                        "makemkv_title": 2,
                        "episode": "02",
                        "title": "The Same Old Story",
                    },
                    {
                        "slot": 3,
                        "makemkv_title": 2,
                        "episode": "03",
                        "title": "The Ghost Network",
                        "extract_chapter": {"chapter_index": 1, "chapter_end": 1},
                    },
                ],
            },
        },
    )
    assert swapped.final is None
    assert swapped.payload["ok"] is False
    assert "title 2 = episode 01 Pilot" in swapped.payload["error"]
    assert "not Pilot" in swapped.payload["error"]
    chaptered = session.run(
        map_tools.TOOL_SUBMIT,
        {
            "action": "write",
            "manifest": {
                "kind": "tv_disc",
                "meta": {
                    "id": "fringe-season-1",
                    "disc_name": "Fringe_Season_1",
                    "show": "Fringe",
                    "season": 1,
                },
                "output": {"season_dir": "Fringe/Season 1"},
                "tracks": [
                    {
                        "slot": 1,
                        "makemkv_title": 2,
                        "episode": "01",
                        "title": "Pilot",
                    },
                    {
                        "slot": 2,
                        "makemkv_title": 1,
                        "episode": "02",
                        "title": "The Same Old Story",
                    },
                    {
                        "slot": 3,
                        "makemkv_title": 0,
                        "episode": "03",
                        "title": "The Ghost Network",
                        "extract_chapter": {"chapter_index": 1},
                    },
                ],
            },
        },
    )
    assert chaptered.payload["ok"] is False
    assert "extract_chapter" in chaptered.payload["error"]


def test_lookup_tv_continues_after_prior_episodes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Disc 3 must not be remapped as Pilot after those titles are already used."""
    monkeypatch.setattr(
        "ripknife.tvmaze.fetch_season_episode_names",
        lambda *_args, **_kwargs: [
            (1, "Pilot", 120),
            (2, "The Same Old Story", 60),
            (3, "The Ghost Network", 60),
            (4, "The Arrival", 60),
            (5, "Power Hungry", 60),
            (6, "The Cure", 60),
            (7, "In Which We Meet Mr. Jones", 60),
            (8, "The Equation", 60),
            (9, "The Dreamscape", 60),
            (10, "Safe", 60),
        ],
    )
    pending = tmp_path / "staging" / "pending"
    pending.mkdir(parents=True)
    scan = pending / "fringe-season-1-disc-3.scan.json"
    meta = pending / "fringe-season-1-disc-3.meta.json"
    payload = {
        "disc_name": "Fringe Season 1 Disc 3",
        "titles": [
            {"index": 0, "duration_sec": 12006},
            {"index": 1, "duration_sec": 2994},
            {"index": 2, "duration_sec": 2985},
            {"index": 3, "duration_sec": 6025},
        ],
        "identification": {
            "bluray_title": "Fringe Season 1 Disc 3",
            "feature_duration_sec": 12006,
        },
    }
    scan.write_text(json.dumps(payload), encoding="utf-8")
    meta.write_text("{}", encoding="utf-8")
    used = {
        "pilot",
        "the same old story",
        "the ghost network",
        "the arrival",
        "power hungry",
        "the cure",
    }
    session = map_tools.MapToolSession(
        "fringe-season-1-disc-3",
        scan,
        meta,
        used_episode_titles=lambda _disc_id: used,
    )
    out = session.run(map_tools.TOOL_TV, {})
    assert out.payload["ok"] is True
    assert out.payload["episodes"][0]["name"] == "In Which We Meet Mr. Jones"
    assert [
        (item["index"], [part["title"] for part in item["parts"]])
        for item in out.payload["assignment"]
    ] == [
        (1, ["In Which We Meet Mr. Jones"]),
        (2, ["The Equation"]),
        (3, ["The Dreamscape", "Safe"]),
    ]
    assert "prior discs" in out.payload["instruction"]
    assert "split at" in out.payload["instruction"]
    ctx = session.classify()
    assert ctx.library_episode_sec == {}
    assert session._tv_held.get(1) == 1
    assert 7 not in session._tv_held
    reused = session.run(
        map_tools.TOOL_SUBMIT,
        {
            "action": "write",
            "manifest": {
                "kind": "tv_disc",
                "meta": {
                    "id": "fringe-season-1-disc-3",
                    "disc_name": "Fringe Season 1 Disc 3",
                    "show": "Fringe",
                    "season": 1,
                },
                "output": {"season_dir": "Fringe/Season 1"},
                "tracks": [
                    {
                        "slot": 1,
                        "makemkv_title": 3,
                        "episode": "01",
                        "title": "Pilot",
                    }
                ],
            },
        },
    )
    assert reused.payload["ok"] is False
    assert "In Which We Meet Mr. Jones" in reused.payload["error"]
    accepted = session.run(
        map_tools.TOOL_SUBMIT,
        {
            "action": "write",
            "manifest": {
                "kind": "tv_disc",
                "meta": {
                    "id": "fringe-season-1-disc-3",
                    "disc_name": "Fringe Season 1 Disc 3",
                    "show": "Fringe",
                    "season": 1,
                },
                "output": {"season_dir": "Fringe/Season 1"},
                "tracks": [
                    {
                        "slot": 1,
                        "makemkv_title": 1,
                        "episode": "07",
                        "title": "In Which We Meet Mr. Jones",
                    },
                    {
                        "slot": 2,
                        "makemkv_title": 2,
                        "episode": "08",
                        "title": "The Equation",
                    },
                    {
                        "slot": 3,
                        "makemkv_title": 3,
                        "split": {
                            "at_seconds": 3012.5,
                            "outputs": [
                                {"episode": "09", "title": "The Dreamscape"},
                                {"episode": "10", "title": "Safe"},
                            ],
                        },
                    },
                ],
            },
        },
    )
    assert accepted.payload["ok"] is True
    assert accepted.final is not None
    assert accepted.final.action == "write"
    sloppy = session.run(
        map_tools.TOOL_SUBMIT,
        {
            "action": "write",
            "manifest": {
                "kind": "tv_disc",
                "meta": {
                    "id": "fringe-season-1-disc-3",
                    "disc_name": "Fringe Season 1 Disc 3",
                    "show": "Fringe",
                    "season": 1,
                },
                "output": {"season_dir": "Fringe/Season 1"},
                "tracks": [
                    {
                        "slot": 1,
                        "makemkv_title": 1,
                        "episode": "07",
                        "title": "In Which We Meet Mr. Jones",
                    },
                    {
                        "slot": 2,
                        "makemkv_title": 2,
                        "episode": "08",
                        "title": "The Equation",
                    },
                    {
                        "slot": 3,
                        "makemkv_title": 3,
                        "split": {
                            "cuts": [1, 9999],
                            "outputs": [
                                {"episode": "09", "title": "The Dreamscape"},
                                {"episode": "10", "title": "Safe"},
                            ],
                        },
                    },
                ],
            },
        },
    )
    assert sloppy.payload["ok"] is True
    assert sloppy.final is not None
    written = sloppy.final.manifest
    assert written is not None
    assert written["tracks"][2]["split"]["cuts"] == [3012.5]
    assert "at_seconds" not in written["tracks"][2]["split"]


def _tv_manifest(disc_id: str, disc_name: str, tracks: list[dict]) -> dict:
    return {
        "kind": "tv_disc",
        "meta": {
            "id": disc_id,
            "disc_name": disc_name,
            "show": "Fringe",
            "season": 1,
        },
        "output": {"season_dir": "Fringe/Season 1"},
        "tracks": tracks,
    }


def test_lookup_tv_omits_assignment_when_catalog_is_already_on_nas(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A complete season on Disc N is the set's films, not another play-all."""
    monkeypatch.setattr(
        "ripknife.tvmaze.fetch_season_episode_names",
        lambda *_args, **_kwargs: [
            (number, f"Story {number}", 25) for number in range(1, 27)
        ],
    )
    monkeypatch.setattr(
        "ripknife.map_agent.season_library_durations",
        lambda *_a, **_k: {number: 1240 for number in range(1, 27)},
    )
    monkeypatch.setattr(
        "ripknife.media_match.fetch_movie_hint",
        lambda *_args, **_kwargs: None,
    )
    pending = tmp_path / "staging" / "pending"
    pending.mkdir(parents=True)
    scan = pending / "example-show-disc-5.scan.json"
    meta = pending / "example-show-disc-5.meta.json"
    scan.write_text(
        json.dumps(
            {
                "disc_name": "Example Show - Disc 5",
                "titles": [
                    {"index": 0, "duration_sec": 1612, "size_bytes": 1_400_000_000},
                    {"index": 2, "duration_sec": 9684, "size_bytes": 40_000_000_000},
                ],
                "identification": {"feature_duration_sec": 9684},
            }
        ),
        encoding="utf-8",
    )
    meta.write_text("{}", encoding="utf-8")
    session = map_tools.MapToolSession(
        "example-show-disc-5",
        scan,
        meta,
        used_episode_titles=lambda _did: {f"story {n}" for n in range(1, 27)},
    )
    ctx = session.classify()
    assert ctx.shape is media_match.DiscShape.TV
    looked = session.run(map_tools.TOOL_TV, {"show": "Example Show"})
    assert looked.payload.get("ok") is True
    assert "assignment" not in looked.payload
    assert "lookup_movie" in looked.payload.get("instruction", "")


def test_lookup_tv_points_at_movie_when_season_is_already_ripped(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A TV-shaped leftover feature after a complete catalog is still a film."""
    monkeypatch.setattr(
        "ripknife.tvmaze.fetch_season_episode_names",
        lambda *_args, **_kwargs: [
            (number, f"Story {number}", 25) for number in range(1, 27)
        ],
    )
    pending = tmp_path / "staging" / "pending"
    pending.mkdir(parents=True)
    scan = pending / "example-show-disc-5.scan.json"
    meta = pending / "example-show-disc-5.meta.json"
    scan.write_text(
        json.dumps(
            {
                "disc_name": "Example Show - Disc 5",
                "titles": [
                    {"index": 0, "duration_sec": 1612, "size_bytes": 1_400_000_000},
                    {"index": 2, "duration_sec": 9684, "size_bytes": 40_000_000_000},
                ],
                "identification": {"feature_duration_sec": 9684},
            }
        ),
        encoding="utf-8",
    )
    meta.write_text("{}", encoding="utf-8")
    session = map_tools.MapToolSession(
        "example-show-disc-5",
        scan,
        meta,
        used_episode_titles=lambda _did: {f"story {n}" for n in range(1, 27)},
    )
    session.seed_context(
        media_match.MediaMatchContext(
            shape=media_match.DiscShape.TV,
            label="Example Show - Disc 5",
            feature_duration_sec=9684,
            feature_title_index=2,
            season=1,
        )
    )
    looked = session.run(map_tools.TOOL_TV, {"show": "Example Show"})
    assert looked.payload["count"] == 0
    assert "assignment" not in looked.payload
    assert looked.payload.get("assignment_omitted") == "catalog_complete"
    assert "lookup_movie" in looked.payload["instruction"]
    assert session.classify().shape is media_match.DiscShape.TV


def test_lookup_movie_does_not_fail_open_when_catalog_fetch_raises(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A TV-shaped disc stays TV if TVMaze raises — empty catalog is not complete."""
    def _boom(*_args, **_kwargs):
        raise OSError("tvmaze down")

    monkeypatch.setattr("ripknife.tvmaze.fetch_season_episode_names", _boom)
    pending = tmp_path / "staging" / "pending"
    pending.mkdir(parents=True)
    scan = pending / "example-show-disc-5.scan.json"
    meta = pending / "example-show-disc-5.meta.json"
    scan.write_text(
        json.dumps(
            {
                "disc_name": "Example Show - Disc 5",
                "titles": [
                    {"index": 0, "duration_sec": 1612, "size_bytes": 1_400_000_000},
                    {"index": 2, "duration_sec": 9684, "size_bytes": 40_000_000_000},
                ],
                "identification": {"feature_duration_sec": 9684},
            }
        ),
        encoding="utf-8",
    )
    meta.write_text("{}", encoding="utf-8")
    session = map_tools.MapToolSession("example-show-disc-5", scan, meta)
    session.seed_context(
        media_match.MediaMatchContext(
            shape=media_match.DiscShape.TV,
            label="Example Show - Disc 5",
            feature_duration_sec=9684,
            feature_title_index=2,
            season=1,
        )
    )
    looked = session.run(map_tools.TOOL_MOVIE, {"title_query": "Example Show"})
    assert looked.payload.get("ok") is False
    assert "catalog fetch failed" in looked.payload.get("error", "")


def test_lookup_tv_rejects_stop_while_an_episode_is_assigned(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A 50-minute title still has to be written; extras do not cancel the map."""
    monkeypatch.setattr(
        "ripknife.tvmaze.fetch_season_episode_names",
        lambda *_args, **_kwargs: [
            (12, "The No-Brainer", 60),
            (13, "The Transformation", 60),
        ],
    )
    pending = tmp_path / "staging" / "pending"
    pending.mkdir(parents=True)
    scan = pending / "fringe-season-1-disc-5.scan.json"
    meta = pending / "fringe-season-1-disc-5.meta.json"
    payload = {
        "disc_name": "Fringe Season 1 Disc 5",
        "titles": [
            {"index": 0, "duration_sec": 3017},
            {"index": 1, "duration_sec": 11884},
            {"index": 2, "duration_sec": 604},
            {"index": 4, "duration_sec": 11868},
        ],
        "identification": {
            "bluray_title": "Fringe Season 1 Disc 5",
            "feature_duration_sec": 11884,
        },
    }
    scan.write_text(json.dumps(payload), encoding="utf-8")
    meta.write_text("{}", encoding="utf-8")
    session = map_tools.MapToolSession("fringe-season-1-disc-5", scan, meta)
    looked = session.run(map_tools.TOOL_TV, {})
    assert [(item["index"], item["title"]) for item in looked.payload["assignment"]] == [
        (0, "The No-Brainer"),
    ]
    stopped = session.run(map_tools.TOOL_SUBMIT, {"action": "stop", "reason": "extras"})
    assert stopped.final is None
    assert stopped.payload["ok"] is False
    assert "The No-Brainer" in stopped.payload["error"]
    written = session.run(
        map_tools.TOOL_SUBMIT,
        {
            "action": "write",
            "manifest": _tv_manifest(
                "fringe-season-1-disc-5",
                "Fringe Season 1 Disc 5",
                [
                    {
                        "slot": 1,
                        "makemkv_title": 0,
                        "episode": "12",
                        "title": "The No-Brainer",
                    }
                ],
            ),
        },
    )
    assert written.payload["ok"] is True
    assert written.final is not None


def test_lookup_tv_refuses_to_name_extras_as_episodes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A play-all plus ten-minute extras is not the next three episodes."""
    monkeypatch.setattr(
        "ripknife.tvmaze.fetch_season_episode_names",
        lambda *_args, **_kwargs: [
            (9, "The Dreamscape", 60),
            (10, "Safe", 60),
            (11, "Bound", 60),
        ],
    )
    pending = tmp_path / "staging" / "pending"
    pending.mkdir(parents=True)
    scan = pending / "fringe-season-1-disc-4.scan.json"
    meta = pending / "fringe-season-1-disc-4.meta.json"
    payload = {
        "disc_name": "Fringe Season 1 Disc 4",
        "titles": [
            {"index": 0, "duration_sec": 12021},
            {"index": 1, "duration_sec": 628},
            {"index": 2, "duration_sec": 561},
            {"index": 3, "duration_sec": 547},
        ],
        "identification": {
            "bluray_title": "Fringe Season 1 Disc 4",
            "feature_duration_sec": 12021,
        },
    }
    scan.write_text(json.dumps(payload), encoding="utf-8")
    meta.write_text("{}", encoding="utf-8")
    session = map_tools.MapToolSession("fringe-season-1-disc-4", scan, meta)
    looked = session.run(map_tools.TOOL_TV, {})
    assert "assignment" not in looked.payload
    assert "action=stop" in looked.payload["instruction"]
    written = session.run(
        map_tools.TOOL_SUBMIT,
        {
            "action": "write",
            "manifest": _tv_manifest(
                "fringe-season-1-disc-4",
                "Fringe Season 1 Disc 4",
                [
                    {
                        "slot": 1,
                        "makemkv_title": 1,
                        "episode": "09",
                        "title": "The Dreamscape",
                    }
                ],
            ),
        },
    )
    assert written.payload["ok"] is False
    assert "no title fits" in written.payload["error"]
    stopped = session.run(map_tools.TOOL_SUBMIT, {"action": "stop"})
    assert stopped.final is not None
    assert stopped.final.action == "stop"


def test_lookup_tv_keeps_season_disc_with_long_title(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Season packaging plus a long title is still a TV lookup (play-all / long episode)."""
    monkeypatch.setattr(
        "ripknife.tvmaze.fetch_season_episode_names",
        lambda *_args, **_kwargs: [(1, "Home")],
    )
    pending = tmp_path / "staging" / "pending"
    pending.mkdir(parents=True)
    scan = pending / "example-season-1.scan.json"
    meta = pending / "example-season-1.meta.json"
    payload = {
        "disc_name": "Example Season 1",
        "titles": [
            {"index": 0, "duration_sec": 6000},
            {"index": 1, "duration_sec": 3100},
            {"index": 2, "duration_sec": 3100},
        ],
        "identification": {
            "bluray_title": "Example Season 1",
            "feature_duration_sec": 6000,
        },
    }
    scan.write_text(json.dumps(payload), encoding="utf-8")
    meta.write_text("{}", encoding="utf-8")
    session = map_tools.MapToolSession("example-season-1", scan, meta)
    out = session.run(map_tools.TOOL_TV, {})
    assert out.payload["ok"] is True
    assert out.payload["season"] == 1
    assert out.payload["episodes"] == [{"number": 1, "name": "Home"}]


def test_priors_mark_other_seasons_as_layout() -> None:
    session = map_tools.MapToolSession(
        "cr-season-scope-show-s2-d1",
        Path("missing.scan.json"),
        Path("missing.meta.json"),
        load_priors=lambda _disc: [("cr-season-scope-show-s1-d1.yaml", "title: Home\n")],
    )
    out = session.run(map_tools.TOOL_PRIORS, {})
    assert out.payload["manifests"][0]["role"] == "layout"
    assert out.payload["manifests"][0]["season"] == 1
    assert "episode 01" in out.payload["instruction"]
    assert "highest already used" not in out.payload["instruction"]
    assert "may be reused" in out.payload["instruction"]
    assert "Do not reuse their episode titles" not in out.payload["instruction"]


def test_priors_keep_same_season_numbering_under_limit() -> None:
    session = map_tools.MapToolSession(
        "cr-season-scope-show-s2-d5",
        Path("missing.scan.json"),
        Path("missing.meta.json"),
        load_priors=lambda _disc: [
            ("cr-season-scope-show-s1-d1.yaml", "title: Home\n"),
            ("cr-season-scope-show-s1-d2.yaml", "title: Away\n"),
            ("cr-season-scope-show-s2-d1.yaml", "title: Start\n"),
            ("cr-season-scope-show-s2-d4.yaml", "title: Later\n"),
        ],
    )
    out = session.run(map_tools.TOOL_PRIORS, {"limit": 2})
    paths = [item["path"] for item in out.payload["manifests"]]
    assert paths == [
        "cr-season-scope-show-s2-d1.yaml",
        "cr-season-scope-show-s2-d4.yaml",
    ]
    assert {item["role"] for item in out.payload["manifests"]} == {"numbering"}
    assert "episode 01" not in out.payload["instruction"]


def test_priors_title_exclusion_is_numbering_only() -> None:
    session = map_tools.MapToolSession(
        "cr-season-scope-show-s2-d2",
        Path("missing.scan.json"),
        Path("missing.meta.json"),
        load_priors=lambda _disc: [
            ("cr-season-scope-show-s1-d1.yaml", "title: Home\n"),
            ("cr-season-scope-show-s2-d1.yaml", "title: Away\n"),
        ],
    )
    out = session.run(map_tools.TOOL_PRIORS, {"limit": 2})
    assert {item["role"] for item in out.payload["manifests"]} == {"layout", "numbering"}
    instruction = out.payload["instruction"]
    assert "role=numbering" in instruction
    assert "may be reused" in instruction
    assert "Do not reuse episode titles from these files" not in instruction


def test_lookup_movie_uses_ambiguous_fingerprint(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(media_match, "fetch_movie_hint", lambda *_args, **_kwargs: None)
    pending = tmp_path / "staging" / "pending"
    pending.mkdir(parents=True)
    scan = pending / "bdrom.scan.json"
    meta = pending / "bdrom.meta.json"
    payload = {
        "disc_name": "BDROM",
        "titles": [
            {"index": 0, "duration_sec": 600},
            {"index": 1, "duration_sec": 900},
        ],
        "identification": {"fingerprint_title": "Harbor Lantern"},
    }
    scan.write_text(json.dumps(payload), encoding="utf-8")
    meta.write_text("{}", encoding="utf-8")
    session = map_tools.MapToolSession("bdrom", scan, meta)
    out = session.run(map_tools.TOOL_MOVIE, {})
    assert out.payload["ok"] is True
    assert out.payload["match"]["title"] == "Harbor Lantern"
    assert out.payload["match"]["source"] == "fingerprint"


def test_session_rejects_tv_lookup_on_movie(tmp_path: Path) -> None:
    scan, meta = _scan_movie(tmp_path)
    session = map_tools.MapToolSession("the-bad-guys", scan, meta)
    session.run(map_tools.TOOL_CLASSIFY, {})
    out = session.run(map_tools.TOOL_TV, {"show_query": "The Bad Guys"})
    assert out.payload["ok"] is False
    assert "movie-shaped" in out.payload["error"]


def test_session_submit_validates_kind(tmp_path: Path) -> None:
    scan, meta = _scan_movie(tmp_path)
    session = map_tools.MapToolSession("the-bad-guys", scan, meta)
    session.run(map_tools.TOOL_CLASSIFY, {})
    out = session.run(
        map_tools.TOOL_SUBMIT,
        {
            "action": "write",
            "manifest": {
                "kind": "tv_disc",
                "meta": {"id": "x", "title": "X", "disc_name": "The Bad Guys"},
                "tracks": [],
            },
        },
    )
    assert out.final is None
    assert out.payload["ok"] is False
    assert "required kind is movie" in out.payload["error"]


def test_session_submit_stop(tmp_path: Path) -> None:
    scan, meta = _scan_movie(tmp_path)
    session = map_tools.MapToolSession("the-bad-guys", scan, meta)
    out = session.run(
        map_tools.TOOL_SUBMIT,
        {"action": "stop", "reason": "unknown"},
    )
    assert out.final is not None
    assert out.final.action == "stop"


def test_session_submit_rejects_ambiguous_with_clear_title(tmp_path: Path) -> None:
    scan, meta = _scan_movie(tmp_path)
    session = map_tools.MapToolSession("the-bad-guys", scan, meta)
    session.run(map_tools.TOOL_CLASSIFY, {})
    out = session.run(
        map_tools.TOOL_SUBMIT,
        {"action": "ambiguous", "reason": "unsure year"},
    )
    assert out.final is None
    assert out.payload["ok"] is False
    assert "ambiguous rejected" in out.payload["error"]
    assert "action=write" in out.payload["instruction"]
    assert "meta.title='The Bad Guys'" in out.payload["instruction"]
    assert "BDROM" not in out.payload["instruction"]


def test_session_submit_allows_ambiguous_when_fail_closed(tmp_path: Path) -> None:
    pending = tmp_path / "staging" / "pending"
    pending.mkdir(parents=True)
    scan = pending / "mystery.scan.json"
    meta = pending / "mystery.meta.json"
    payload = {
        "disc_name": "BDROM",
        "titles": [
            {"index": 0, "duration_sec": 3600},
            {"index": 1, "duration_sec": 3500},
            {"index": 2, "duration_sec": 1200},
        ],
        "identification": {
            "is_generic_label": True,
            "bluray_title": None,
            "feature_duration_sec": 3600,
            "ambiguous": False,
        },
    }
    scan.write_text(json.dumps(payload), encoding="utf-8")
    meta.write_text("{}", encoding="utf-8")
    session = map_tools.MapToolSession("mystery", scan, meta)
    ctx = session.classify()
    assert ctx.fail_closed is True
    out = session.run(
        map_tools.TOOL_SUBMIT,
        {"action": "ambiguous", "reason": "cannot classify"},
    )
    assert out.final is not None
    assert out.final.action == "ambiguous"
    assert out.payload["ok"] is True


def test_request_map_with_tools_loop(tmp_path: Path) -> None:
    scan, meta = _scan_movie(tmp_path)
    session = map_tools.MapToolSession("the-bad-guys", scan, meta)
    calls = {"n": 0}
    manifest = {
        "kind": "movie",
        "meta": {
            "id": "the-bad-guys-2022",
            "title": "The Bad Guys (2022)",
            "disc_name": "The Bad Guys",
        },
        "output": {"dir": "Movies", "filename": "The Bad Guys (2022).mkv"},
        "title_selection": {"mode": "fixed", "titles": [1]},
    }

    def open_req(req, timeout=None):
        calls["n"] += 1
        body = json.loads(req.data.decode("utf-8"))
        assert "tools" in body
        if calls["n"] == 1:
            payload = {
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "call_1",
                                    "type": "function",
                                    "function": {
                                        "name": map_tools.TOOL_CLASSIFY,
                                        "arguments": "{}",
                                    },
                                }
                            ],
                        }
                    }
                ]
            }
        else:
            payload = {
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "call_2",
                                    "type": "function",
                                    "function": {
                                        "name": map_tools.TOOL_SUBMIT,
                                        "arguments": json.dumps(
                                            {
                                                "action": "write",
                                                "manifest": manifest,
                                            }
                                        ),
                                    },
                                }
                            ],
                        }
                    }
                ]
            }

        class _Resp:
            def read(self) -> bytes:
                return json.dumps(payload).encode("utf-8")

            def __enter__(self) -> _Resp:
                return self

            def __exit__(self, *_exc: object) -> None:
                return None

        return _Resp()

    reply = llm.request_map_with_tools(
        "map this disc",
        tools=map_tools.OPENROUTER_TOOLS,
        run_tool=session.run,
        env={llm.ENV_API_KEY: "test-key"},
        opener=open_req,
        max_rounds=4,
    )
    assert calls["n"] == 2
    assert reply.action == "write"
    assert reply.manifest == manifest


def test_content_fallback_runs_submit_validation(tmp_path: Path) -> None:
    """Bare JSON write must not bypass kind/shape checks."""
    scan, meta = _scan_movie(tmp_path)
    session = map_tools.MapToolSession("the-bad-guys", scan, meta)
    session.seed_context(media_match.build_media_match_context(scan, meta))
    calls = {"n": 0}

    def open_req(req, timeout=None):
        calls["n"] += 1
        if calls["n"] == 1:
            # Wrong kind as bare content — submit_map must reject.
            content = json.dumps(
                {
                    "action": "write",
                    "manifest": {
                        "kind": "tv_disc",
                        "meta": {
                            "id": "x",
                            "title": "X",
                            "disc_name": "The Bad Guys",
                            "show": "X",
                            "season": 1,
                        },
                        "output": {"season_dir": "X/Season 1"},
                        "tracks": [],
                    },
                }
            )
        else:
            content = json.dumps({"action": "stop", "manifest": None})
        payload = {"choices": [{"message": {"role": "assistant", "content": content}}]}

        class _Resp:
            def read(self) -> bytes:
                return json.dumps(payload).encode("utf-8")

            def __enter__(self) -> _Resp:
                return self

            def __exit__(self, *_exc: object) -> None:
                return None

        return _Resp()

    reply = llm.request_map_with_tools(
        "map",
        tools=map_tools.OPENROUTER_TOOLS,
        run_tool=session.run,
        env={llm.ENV_API_KEY: "k"},
        opener=open_req,
        max_rounds=4,
    )
    assert calls["n"] == 2
    assert reply.action == "stop"


def test_request_map_with_tools_validation_retry(tmp_path: Path) -> None:
    scan, meta = _scan_movie(tmp_path)
    errors = {"n": 0}

    def validate(manifest: dict) -> None:
        errors["n"] += 1
        if errors["n"] == 1:
            raise ValueError("missing stream_defaults")

    session = map_tools.MapToolSession(
        "the-bad-guys",
        scan,
        meta,
        validate_manifest=validate,
    )
    calls = {"n": 0}
    good = {
        "kind": "movie",
        "meta": {
            "id": "the-bad-guys-2022",
            "title": "The Bad Guys (2022)",
            "disc_name": "The Bad Guys",
        },
        "output": {"dir": "Movies", "filename": "The Bad Guys (2022).mkv"},
    }

    def open_req(req, timeout=None):
        calls["n"] += 1
        if calls["n"] == 1:
            tool = {
                "id": "c1",
                "type": "function",
                "function": {
                    "name": map_tools.TOOL_SUBMIT,
                    "arguments": json.dumps(
                        {
                            "action": "write",
                            "manifest": {**good, "kind": "movie"},
                        }
                    ),
                },
            }
        else:
            tool = {
                "id": "c2",
                "type": "function",
                "function": {
                    "name": map_tools.TOOL_SUBMIT,
                    "arguments": json.dumps({"action": "write", "manifest": good}),
                },
            }
        payload = {
            "choices": [
                {
                    "message": {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [tool],
                    }
                }
            ]
        }

        class _Resp:
            def read(self) -> bytes:
                return json.dumps(payload).encode("utf-8")

            def __enter__(self) -> _Resp:
                return self

            def __exit__(self, *_exc: object) -> None:
                return None

        return _Resp()

    # Seed movie shape so kind check passes.
    session.seed_context(
        media_match.build_media_match_context(scan, meta)
    )
    reply = llm.request_map_with_tools(
        "map",
        tools=map_tools.OPENROUTER_TOOLS,
        run_tool=session.run,
        env={llm.ENV_API_KEY: "k"},
        opener=open_req,
        max_rounds=4,
    )
    assert errors["n"] == 2
    assert calls["n"] == 2
    assert reply.action == "write"


def test_split_mismatch_rejects_renumbered_episode() -> None:
    """The episode number has to match, including 1 and \"01\"."""
    item = {
        "index": 2,
        "episode": 1,
        "title": "Pilot",
        "parts": [{"episode": 1, "title": "Pilot"}],
    }
    renamed = {"episode": "09", "title": "Pilot"}
    assert map_tools._split_mismatch(renamed, item) == "title 2 is episode 01, not 09."
    assert map_tools._split_mismatch({"episode": "01", "title": "Pilot"}, item) is None
    assert map_tools._split_mismatch({"episode": 1, "title": "Pilot"}, item) is None
    split_item = {
        "index": 0,
        "parts": [
            {"episode": 1, "title": "Pilot"},
            {"episode": 2, "title": "The Same Old Story"},
        ],
        "cuts": [100.0],
    }
    split_track = {
        "split": {
            "cuts": [100],
            "outputs": [
                {"episode": "09", "title": "Pilot"},
                {"episode": "02", "title": "The Same Old Story"},
            ],
        }
    }
    assert map_tools._split_mismatch(split_track, split_item) == (
        "title 0 is episode 01, not 09."
    )


def test_assignment_error_skips_enforcement_when_runtime_missing() -> None:
    scan = {
        "titles": [
            {"index": 0, "duration_sec": 2600},
            {"index": 1, "duration_sec": 2610},
            {"index": 2, "duration_sec": 2590},
        ]
    }
    episodes = [(1, "One", 60), (2, "Two", None), (3, "Three", 60)]
    manifest = {
        "tracks": [
            {"makemkv_title": 0, "episode": "01", "title": "One"},
            {"makemkv_title": 1, "episode": "02", "title": "Two"},
            {"makemkv_title": 2, "episode": "03", "title": "Three"},
        ]
    }
    assert map_tools._assignment_error(manifest, scan, episodes) is None


def test_check_title_still_unavailable_without_jpeg(tmp_path: Path) -> None:
    scan, meta = _scan_movie(tmp_path)
    session = map_tools.MapToolSession("the-bad-guys", scan, meta)
    out = session.run(
        map_tools.TOOL_STILL,
        {"makemkv_title": 1, "episode_title": "White Tulip"},
    )
    assert out.payload["available"] is False
    assert out.payload["action"] == "unavailable"


def test_check_title_still_discard_when_sidecar_mismatches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scan, meta = _scan_movie(tmp_path)
    stills = scan.parent / f"{scan.stem}.stills"
    stills.mkdir()
    (stills / "1.jpg").write_bytes(b"\xff\xd8\xff\xd9")
    monkeypatch.setattr(
        "ripknife.llm.verify_episode_still", lambda *_a, **_k: "discard"
    )
    session = map_tools.MapToolSession("the-bad-guys", scan, meta)
    out = session.run(
        map_tools.TOOL_STILL,
        {"makemkv_title": 1, "episode_title": "White Tulip"},
    )
    assert out.payload["available"] is True
    assert out.payload["action"] == "discard"


def test_check_title_still_unavailable_when_verify_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scan, meta = _scan_movie(tmp_path)
    stills = scan.parent / f"{scan.stem}.stills"
    stills.mkdir()
    (stills / "1.jpg").write_bytes(b"\xff\xd8\xff\xd9")

    def boom(*_a: object, **_k: object) -> str:
        raise OSError("openrouter")

    monkeypatch.setattr("ripknife.llm.verify_episode_still", boom)
    session = map_tools.MapToolSession("the-bad-guys", scan, meta)
    out = session.run(
        map_tools.TOOL_STILL,
        {"makemkv_title": 1, "episode_title": "White Tulip"},
    )
    assert out.payload["available"] is False
    assert out.payload["action"] == "unavailable"
