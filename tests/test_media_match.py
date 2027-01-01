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
    assert media_match.season_from_disc_id("dan-da-dan-season-one-disc-two") == 1
    assert media_match.season_from_disc_id("turbo-2013") is None


def test_select_prior_indexes_keeps_latest_same_season() -> None:
    stems = [
        "show-s1-d1",
        "show-s1-d2",
        "show-season-two-disc-one",
        "show-s2-d4",
    ]
    kept = media_match.select_prior_indexes("show-s2-d5", stems, 2)
    assert [stems[index] for index in kept] == [
        "show-season-two-disc-one",
        "show-s2-d4",
    ]
    overflow = [
        "show-s1-d1",
        "show-season-two-disc-one",
        "show-s2-d2",
        "show-season-two-disc-four",
    ]
    overflow_kept = media_match.select_prior_indexes("show-s2-d5", overflow, 2)
    assert [overflow[index] for index in overflow_kept] == [
        "show-s2-d2",
        "show-season-two-disc-four",
    ]
    assert media_match.disc_index_from_disc_id("dan-da-dan-season-one-disc-two") == 2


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


def test_classify_sub_90m_feature_plus_shorts_is_movie() -> None:
    """~85m animated feature + ~9m extras must not become a fake TV series."""
    data = {
        "disc_name": "Flushed Away",
        "titles": [
            {"index": 0, "duration_sec": 330},
            {"index": 1, "duration_sec": 5102},
            {"index": 2, "duration_sec": 536},
            {"index": 3, "duration_sec": 523},
            {"index": 4, "duration_sec": 535},
            {"index": 5, "duration_sec": 522},
        ],
        "identification": {
            "bluray_title": "Flushed Away",
            "feature_duration_sec": 5102,
        },
    }
    assert media_match.classify_disc_shape(data) is media_match.DiscShape.MOVIE
    assert media_match.feature_title_index(data, 5102) == 1


def test_classify_season_labelled_long_episodes_stay_tv() -> None:
    """Three equal ~83m titles with a season label stay TV."""
    data = {
        "disc_name": "Example Show",
        "titles": [
            {"index": 0, "duration_sec": 5000},
            {"index": 1, "duration_sec": 4980},
            {"index": 2, "duration_sec": 5010},
        ],
        "identification": {
            "bluray_title": "Example Show: Season Two - Disc One",
            "feature_duration_sec": 5010,
        },
    }
    assert media_match.tv_episode_cluster(data) == (0, 1, 2)
    assert media_match.classify_disc_shape(data) is media_match.DiscShape.TV


def test_classify_unlabelled_long_episodes_stay_tv() -> None:
    """Equal 80m+ titles without a season label are still an episode set."""
    data = {
        "disc_name": "Example Show",
        "titles": [
            {"index": 0, "duration_sec": 5000},
            {"index": 1, "duration_sec": 5000},
            {"index": 2, "duration_sec": 5000},
        ],
        "identification": {
            "bluray_title": "Example Show",
            "feature_duration_sec": 5000,
        },
    }
    assert media_match.classify_disc_shape(data) is media_match.DiscShape.TV


def test_classify_feature_plus_trailer_without_recorded_duration() -> None:
    """A long title plus a trailer is a movie even when identify omitted the field."""
    data = {
        "disc_name": "HARBOR_LANTERN",
        "titles": [
            {"index": 0, "duration_sec": 90},
            {"index": 1, "duration_sec": 6120},
        ],
    }
    assert media_match.feature_duration_sec(data) == 6120
    assert media_match.classify_disc_shape(data) is media_match.DiscShape.MOVIE


def test_episode_assignment_keeps_longest_episode_when_runtimes_differ() -> None:
    """The longest file is an episode when it does not span several slots."""
    scan = {
        "titles": [
            {"index": 0, "duration_sec": 2820},
            {"index": 1, "duration_sec": 2520},
            {"index": 2, "duration_sec": 2460},
        ],
        "identification": {"feature_duration_sec": 2820},
    }
    episodes = [(1, "One", 70), (2, "Two", 60), (3, "Three", 55)]
    assigned = media_match.episode_title_assignment(scan, episodes)
    assert [(item["index"], item["episode"]) for item in assigned] == [
        (0, 1),
        (1, 2),
        (2, 3),
    ]


def test_overlay_still_identities_moves_title_onto_missing_episode() -> None:
    assigned = [
        media_match._assignment_row(0, 2637, [(9, "Snakehead", 44)]),
        media_match._assignment_row(1, 2637, [(10, "Grey Matters", 44)]),
        media_match._assignment_row(6, 2608, [(12, "Johari Window", 44)]),
    ]
    episodes = [
        (9, "Snakehead", 44),
        (10, "Grey Matters", 44),
        (12, "Johari Window", 44),
    ]
    out = media_match.overlay_still_identities(assigned, {6: 10}, episodes)
    pairs = [(item["index"], item["episode"]) for item in out]
    assert (6, 10) in pairs
    assert (1, 10) not in pairs


def test_still_ids_for_unused_requires_unique_keep(tmp_path: Path) -> None:
    dest = tmp_path / "stills"
    dest.mkdir()
    (dest / "1.jpg").write_bytes(b"\xff\xd8aa")
    (dest / "6.jpg").write_bytes(b"\xff\xd8bb")

    def verify(name: str, jpeg: bytes) -> str:
        if name == "Grey Matters" and jpeg == b"\xff\xd8bb":
            return "keep"
        return "discard"

    found = media_match.still_ids_for_unused(
        dest, [(10, "Grey Matters", 44)], verify=verify
    )
    assert found == {6: 10}


def test_episode_assignment_keeps_hour_episodes_off_the_finale() -> None:
    """A 58-minute title is not the 90-minute finale, and a 68-minute title is the pilot."""
    scan = {
        "titles": [
            {"index": 0, "duration_sec": 340},
            {"index": 1, "duration_sec": 4086},
            {"index": 2, "duration_sec": 3515},
            {"index": 3, "duration_sec": 3508},
        ],
        "identification": {"feature_duration_sec": 4086},
    }
    episodes = [
        (1, "The Original", 68),
        (2, "Chestnut", 60),
        (3, "The Stray", 60),
        (10, "The Bicameral Mind", 90),
    ]
    assigned = media_match.episode_title_assignment(scan, episodes)
    assert [(item["index"], item["episode"], item["title"]) for item in assigned] == [
        (1, 1, "The Original"),
        (2, 2, "Chestnut"),
        (3, 3, "The Stray"),
    ]


def test_episode_assignment_puts_the_finale_on_its_own_disc() -> None:
    """Disc 3 is episodes 8-10 even when episode 4 is still missing."""
    scan = {
        "titles": [
            {"index": 0, "duration_sec": 340},
            {"index": 1, "duration_sec": 3457},
            {"index": 2, "duration_sec": 3508},
            {"index": 3, "duration_sec": 5401},
            {"index": 5, "duration_sec": 1756},
        ],
        "identification": {"feature_duration_sec": 5401},
    }
    episodes = [
        (4, "Dissonance Theory", 60),
        (5, "Contrapasso", 60),
        (6, "The Adversary", 60),
        (7, "Trompe L'Oeil", 60),
        (8, "Trace Decay", 60),
        (9, "The Well-Tempered Clavier", 60),
        (10, "The Bicameral Mind", 90),
    ]
    assigned = media_match.episode_title_assignment(scan, episodes)
    assert [(item["index"], item["episode"], item["title"]) for item in assigned] == [
        (1, 8, "Trace Decay"),
        (2, 9, "The Well-Tempered Clavier"),
        (3, 10, "The Bicameral Mind"),
    ]


def test_episode_assignment_continues_hour_episodes_in_disc_order() -> None:
    """Four similar titles stay in playlist order on the next 60-minute episodes."""
    scan = {
        "titles": [
            {"index": 1, "duration_sec": 3514},
            {"index": 2, "duration_sec": 3393},
            {"index": 3, "duration_sec": 3434},
            {"index": 4, "duration_sec": 3390},
        ],
        "identification": {"feature_duration_sec": 3514},
    }
    episodes = [(number, f"Episode {number}", 60) for number in range(4, 11)]
    episodes[-1] = (10, "The Bicameral Mind", 90)
    assigned = media_match.episode_title_assignment(scan, episodes)
    assert [(item["index"], item["episode"]) for item in assigned] == [
        (1, 4),
        (2, 5),
        (3, 6),
        (4, 7),
    ]


def test_episode_assignment_keeps_disc_order_when_catalog_is_a_few_minutes_off() -> None:
    """A 50-minute file stays on its 55-minute episode, not the 51-minute slot later."""
    scan = {
        "titles": [
            {"index": 0, "duration_sec": 3252},
            {"index": 2, "duration_sec": 2999},
            {"index": 3, "duration_sec": 3301},
        ],
        "identification": {"feature_duration_sec": 3301},
    }
    episodes = [
        (1, "The Auguries", 55),
        (2, "Well Enough Alone", 55),
        (3, "Années Folles", 55),
        (4, "Generation Loss", 51),
        (5, "Zhuangzi", 60),
        (6, "Fidelity", 60),
        (7, "Metanoia", 60),
        (8, "Que Será, Será", 60),
    ]
    assigned = media_match.episode_title_assignment(scan, episodes)
    assert [(item["index"], item["episode"], item["title"]) for item in assigned] == [
        (0, 1, "The Auguries"),
        (2, 2, "Well Enough Alone"),
        (3, 3, "Années Folles"),
    ]


def test_episode_assignment_skips_episodes_whose_file_is_a_different_length() -> None:
    """Disc 3 is episodes 7-8 when 4 is missing and 5-6 are already the other titles."""
    scan = {
        "titles": [
            {"index": 0, "duration_sec": 3161},
            {"index": 2, "duration_sec": 3528},
        ],
        "identification": {"feature_duration_sec": 3528},
    }
    episodes = [
        (4, "Generation Loss", 51),
        (5, "Zhuangzi", 60),
        (6, "Fidelity", 60),
        (7, "Metanoia", 60),
        (8, "Que Será, Será", 60),
    ]
    assigned = media_match.episode_title_assignment(
        scan,
        episodes,
        present={5: 3535, 6: 3474},
    )
    assert [(item["index"], item["episode"], item["title"]) for item in assigned] == [
        (0, 7, "Metanoia"),
        (2, 8, "Que Será, Será"),
    ]


def test_episode_assignment_leaves_a_long_pilot_for_its_own_title() -> None:
    """Four hour-long titles do not occupy a 68-minute premiere."""
    scan = {
        "titles": [
            {"index": 1, "duration_sec": 3514},
            {"index": 2, "duration_sec": 3393},
            {"index": 3, "duration_sec": 3434},
            {"index": 4, "duration_sec": 3390},
        ],
        "identification": {"feature_duration_sec": 3514},
    }
    episodes = [
        (1, "The Original", 68),
        (2, "Chestnut", 60),
        (3, "The Stray", 60),
        (4, "Dissonance Theory", 60),
        (5, "Contrapasso", 60),
        (10, "The Bicameral Mind", 90),
    ]
    assigned = media_match.episode_title_assignment(scan, episodes)
    assert [(item["index"], item["episode"]) for item in assigned] == [
        (1, 2),
        (2, 3),
        (3, 4),
        (4, 5),
    ]


def test_episode_assignment_skips_a_short_extra_on_a_full_length_disc() -> None:
    """A 27-minute bonus is not the next 42-minute episode."""
    scan = {
        "titles": [
            {"index": 0, "duration_sec": 2645},
            {"index": 1, "duration_sec": 1661},
            {"index": 2, "duration_sec": 340},
            {"index": 3, "duration_sec": 2550},
            {"index": 4, "duration_sec": 2660},
            {"index": 5, "duration_sec": 2623},
            {"index": 6, "duration_sec": 2626},
        ],
        "identification": {"feature_duration_sec": 2660},
    }
    episodes = [
        (6, "Broken Trust", 44),
        (7, "Man of Steel", 42),
        (8, "Holding the Wrench", 44),
        (9, "Loyal Subjekts", 43),
        (10, "O Mother, Where Art Thou?", 44),
        (11, "A Brief Reminiscence In-Between Cataclysmic Events", 42),
        (12, "Through the Valley of Death", 42),
        (13, "Fail Safe", 44),
        (14, "The Eradicator", 40),
        (15, "Last Sons of Krypton", 45),
    ]
    assigned = media_match.episode_title_assignment(scan, episodes)
    assert [(item["index"], item["episode"]) for item in assigned] == [
        (0, 6),
        (3, 7),
        (4, 8),
        (5, 9),
        (6, 10),
    ]


def test_episode_assignment_keeps_the_finale_with_the_other_episodes() -> None:
    """A 45-minute finale stays when it is one title among the episode lengths."""
    scan = {
        "titles": [
            {"index": 0, "duration_sec": 2517},
            {"index": 1, "duration_sec": 340},
            {"index": 2, "duration_sec": 2548},
            {"index": 3, "duration_sec": 2668},
            {"index": 4, "duration_sec": 2407},
            {"index": 5, "duration_sec": 2725},
            {"index": 6, "duration_sec": 545},
            {"index": 7, "duration_sec": 1248},
        ],
        "identification": {"feature_duration_sec": 2725},
    }
    episodes = [
        (11, "A Brief Reminiscence In-Between Cataclysmic Events", 42),
        (12, "Through the Valley of Death", 42),
        (13, "Fail Safe", 44),
        (14, "The Eradicator", 40),
        (15, "Last Sons of Krypton", 45),
    ]
    assigned = media_match.episode_title_assignment(scan, episodes)
    assert [(item["index"], item["episode"]) for item in assigned] == [
        (0, 11),
        (2, 12),
        (3, 13),
        (4, 14),
        (5, 15),
    ]


def test_episode_assignment_hour_slots_skip_the_short_extra_and_use_saved_files() -> None:
    """TVMaze's 60-minute slots still leave the 20-minute bonus off the finale."""
    scan = {
        "titles": [
            {"index": 0, "duration_sec": 2517, "size_bytes": 1},
            {"index": 1, "duration_sec": 340, "size_bytes": 2},
            {"index": 2, "duration_sec": 2548, "size_bytes": 3},
            {"index": 3, "duration_sec": 2668, "size_bytes": 4},
            {"index": 4, "duration_sec": 2407, "size_bytes": 5},
            {"index": 5, "duration_sec": 2725, "size_bytes": 6},
            {"index": 6, "duration_sec": 545, "size_bytes": 7},
            {"index": 7, "duration_sec": 1248, "size_bytes": 8},
        ],
        "identification": {"feature_duration_sec": 2725},
    }
    episodes = [
        (number, f"Episode {number}", 60) for number in range(6, 16)
    ]
    episodes[5] = (11, "A Brief Reminiscence In-Between Cataclysmic Events", 60)
    episodes[9] = (15, "Last Sons of Krypton", 60)
    present = {
        6: 2646,
        7: 2550,
        8: 2661,
        9: 2623,
        10: 2626,
        11: 2518,
        12: 2548,
        13: 2669,
        14: 2408,
    }
    assigned = media_match.episode_title_assignment(scan, episodes, present)
    assert [(item["index"], item["episode"]) for item in assigned] == [
        (0, 11),
        (2, 12),
        (3, 13),
        (4, 14),
        (5, 15),
    ]


def test_episode_assignment_keeps_commercial_episodes_beside_one_full_title() -> None:
    """One full-length pilot does not turn 42-minute episodes into extras."""
    scan = {
        "titles": [
            {"index": 0, "duration_sec": 5400},
            {"index": 1, "duration_sec": 2520},
            {"index": 2, "duration_sec": 2520},
            {"index": 3, "duration_sec": 2520},
            {"index": 4, "duration_sec": 2520},
        ],
        "identification": {"feature_duration_sec": 5400},
    }
    episodes = [
        (1, "Pilot", 90),
        (2, "Two", 60),
        (3, "Three", 60),
        (4, "Four", 60),
        (5, "Five", 60),
    ]
    assigned = media_match.episode_title_assignment(scan, episodes)
    assert [(item["index"], item["episode"]) for item in assigned] == [
        (0, 1),
        (1, 2),
        (2, 3),
        (3, 4),
        (4, 5),
    ]


def test_episode_assignment_skips_enforcement_when_runtime_missing() -> None:
    """A missing runtime must not move the next title onto that number."""
    scan = {
        "titles": [
            {"index": 0, "duration_sec": 2600},
            {"index": 1, "duration_sec": 2610},
            {"index": 2, "duration_sec": 2590},
        ],
        "identification": {"feature_duration_sec": 2610},
    }
    episodes = [(1, "One", 60), (2, "Two", None), (3, "Three", 60)]
    assert media_match.catalog_runtimes_incomplete(episodes)
    assert media_match.episode_title_assignment(scan, episodes) == []


def test_episode_assignment_pairs_longest_slot_with_longest_title() -> None:
    """Pilot's 120-minute slot is the 82-minute title, not the 50-minute one."""
    scan = {
        "disc_name": "Fringe_Season_1",
        "titles": [
            {"index": 0, "duration_sec": 13929},
            {"index": 1, "duration_sec": 3027},
            {"index": 2, "duration_sec": 4898},
            {"index": 3, "duration_sec": 731},
        ],
        "identification": {"feature_duration_sec": 13929},
    }
    episodes = [
        (1, "Pilot", 120),
        (2, "The Same Old Story", 60),
        (3, "The Ghost Network", 60),
        (4, "The Arrival", 60),
    ]
    assigned = media_match.episode_title_assignment(scan, episodes)
    assert [(item["index"], item["title"]) for item in assigned] == [
        (2, "Pilot"),
        (1, "The Same Old Story"),
    ]


def test_episode_assignment_splits_joined_playlist() -> None:
    """A 100-minute file is the next two episodes, not one slot and not a skip."""
    scan = {
        "titles": [
            {"index": 0, "duration_sec": 12006},
            {"index": 1, "duration_sec": 2994},
            {"index": 2, "duration_sec": 2985},
            {"index": 3, "duration_sec": 6025},
        ],
        "identification": {"feature_duration_sec": 12006},
    }
    episodes = [
        (7, "In Which We Meet Mr. Jones", 60),
        (8, "The Equation", 60),
        (9, "The Dreamscape", 60),
        (10, "Safe", 60),
    ]
    assigned = media_match.episode_title_assignment(scan, episodes)
    assert [
        (item["index"], [part["episode"] for part in item["parts"]]) for item in assigned
    ] == [
        (1, [7]),
        (2, [8]),
        (3, [9, 10]),
    ]
    assert assigned[2]["cuts"] == [3012.5]


def test_episode_assignment_splits_a_play_all_with_no_parts() -> None:
    """Four episodes that exist only as the play-all are cut out of that file."""
    scan = {
        "titles": [
            {"index": 0, "duration_sec": 12021},
            {"index": 1, "duration_sec": 628},
            {"index": 2, "duration_sec": 561},
            {"index": 3, "duration_sec": 547},
        ],
        "identification": {"feature_duration_sec": 12021},
    }
    episodes = [(number, f"Episode {number}", 60) for number in range(11, 15)]
    assigned = media_match.episode_title_assignment(scan, episodes)
    assert len(assigned) == 1
    assert assigned[0]["index"] == 0
    assert [part["episode"] for part in assigned[0]["parts"]] == [11, 12, 13, 14]
    assert len(assigned[0]["cuts"]) == 3


def test_episode_assignment_prefers_play_all_over_one_part() -> None:
    """One separate title plus a four-episode play-all is the whole play-all."""
    scan = {
        "titles": [
            {"index": 0, "duration_sec": 3017},
            {"index": 1, "duration_sec": 11884},
            {"index": 4, "duration_sec": 11868},
        ],
        "identification": {"feature_duration_sec": 11884},
    }
    episodes = [(number, f"Episode {number}", 60) for number in range(15, 19)]
    assigned = media_match.episode_title_assignment(scan, episodes)
    assert [item["index"] for item in assigned] == [1]
    assert [part["episode"] for part in assigned[0]["parts"]] == [15, 16, 17, 18]


def test_episode_assignment_keeps_order_when_runtimes_match() -> None:
    scan = {
        "titles": [
            {"index": 0, "duration_sec": 5000},
            {"index": 1, "duration_sec": 1400},
            {"index": 2, "duration_sec": 1410},
        ],
        "identification": {"feature_duration_sec": 5000},
    }
    episodes = [(1, "One", 60), (2, "Two", 60), (3, "Three", 60)]
    assigned = media_match.episode_title_assignment(scan, episodes)
    assert [(item["index"], item["episode"]) for item in assigned] == [
        (1, 1),
        (2, 2),
    ]


def _fringe_disc1_scan(play_all: dict, episode: dict) -> dict:
    return {
        "disc_name": "Fringe_Season_1",
        "titles": [
            {"index": 0, "duration_sec": 13929, "audio": [play_all]},
            {"index": 1, "duration_sec": 3027, "audio": [episode]},
            {"index": 2, "duration_sec": 4898, "audio": [episode]},
            {"index": 3, "duration_sec": 731, "audio": [episode]},
        ],
        "identification": {"feature_duration_sec": 13929},
    }


_FRINGE_DISC1_EPISODES = [
    (1, "Pilot", 120),
    (2, "The Same Old Story", 60),
    (3, "The Ghost Network", 60),
    (4, "The Arrival", 60),
]


def test_episode_assignment_splits_play_all_with_the_feature_mix() -> None:
    """Stereo episode titles lose to the surround mix on the play-all."""
    surround = {
        "name": "Surround 5.1",
        "language": "eng",
        "codec": "Dolby Digital",
        "channels": 6,
        "bitrate_kbps": 640,
    }
    stereo = {
        "name": "Stereo",
        "language": "eng",
        "codec": "Dolby Digital",
        "channels": 2,
        "bitrate_kbps": 192,
    }
    assigned = media_match.episode_title_assignment(
        _fringe_disc1_scan(surround, stereo),
        _FRINGE_DISC1_EPISODES,
    )
    assert len(assigned) == 1
    assert assigned[0]["index"] == 0
    assert [part["episode"] for part in assigned[0]["parts"]] == [1, 2, 3, 4]
    cuts = assigned[0]["cuts"]
    assert len(cuts) == 3
    assert abs(cuts[0] - 4898) < 5
    assert abs(cuts[1] - (4898 + 3027)) < 5
    assert abs(cuts[2] - (4898 + 3027 + 3000)) < 5


def test_episode_assignment_splits_continuation_play_all_after_library() -> None:
    """A lossless play-all of 8 is 19-26 when 01-23 are already on the share."""
    surround = [
        {
            "name": "DTS-HD MA",
            "language": "jpn",
            "codec": "DTS-HD Master Audio",
            "channels": 6,
        }
    ]
    stereo = [
        {
            "name": "DD",
            "language": "eng",
            "codec": "Dolby Digital",
            "channels": 2,
            "bitrate_kbps": 192,
        }
    ]
    shorts = [
        {
            "index": idx,
            "duration_sec": 1246,
            "size_bytes": 450_000_000 + idx,
            "audio": stereo,
        }
        for idx in (*range(6), *range(7, 12))
    ]
    scan = {
        "titles": [
            *shorts,
            {
                "index": 6,
                "duration_sec": 9762,
                "size_bytes": 43_961_579_520,
                "audio": surround,
            },
        ],
        "identification": {"feature_duration_sec": 9762},
    }
    episodes = [(number, f"Episode {number}", 24) for number in range(1, 27)]
    present = {number: 1246 for number in range(1, 24)}
    assigned = media_match.episode_title_assignment(scan, episodes, present)
    assert len(assigned) == 1
    assert assigned[0]["index"] == 6
    assert [part["episode"] for part in assigned[0]["parts"]] == list(range(19, 27))


def test_play_all_tail_keeps_uncovered_unused_before_the_window() -> None:
    """A mid-catalog play-all must still offer earlier unused episodes to leftover titles."""
    episodes = [(number, f"Story {number}", 24) for number in range(1, 9)]
    covered = episodes[4:8]
    present = {1: 1246, 2: 1246}
    tail = media_match._play_all_tail(episodes, covered, present)
    assert [episode[0] for episode in tail] == [3, 4]


def test_episode_assignment_keeps_separate_titles_with_the_feature_mix() -> None:
    """A play-all does not replace episode titles that already have the mix."""
    surround = {
        "name": "Surround 5.1",
        "language": "eng",
        "codec": "Dolby Digital",
        "channels": 6,
        "bitrate_kbps": 640,
    }
    assigned = media_match.episode_title_assignment(
        _fringe_disc1_scan(surround, surround),
        _FRINGE_DISC1_EPISODES,
    )
    assert [(item["index"], item["title"]) for item in assigned] == [
        (2, "Pilot"),
        (1, "The Same Old Story"),
    ]


def test_feature_title_prefers_surround_over_longer_stereo() -> None:
    scan = {
        "titles": [
            {
                "index": 0,
                "duration_sec": 7200,
                "audio": [
                    {
                        "name": "Stereo",
                        "channels": 2,
                        "bitrate_kbps": 192,
                        "codec": "ac3",
                    }
                ],
            },
            {
                "index": 1,
                "duration_sec": 7160,
                "audio": [
                    {
                        "name": "Surround 5.1",
                        "channels": 6,
                        "bitrate_kbps": 640,
                        "codec": "ac3",
                    }
                ],
            },
        ]
    }
    assert media_match.feature_title_index(scan, 7200) == 1


def test_episode_assignment_skips_commentary_only_title() -> None:
    """A same-length title whose audio is only commentary is not the episode."""
    scan = {
        "titles": [
            {
                "index": 0,
                "duration_sec": 2640,
                "size_bytes": 100,
                "audio": [{"name": "Commentary", "language": "eng", "codec": "ac3"}],
            },
            {
                "index": 1,
                "duration_sec": 2638,
                "size_bytes": 200,
                "audio": [{"name": "Surround 5.1", "language": "eng", "codec": "dts"}],
            },
        ],
        "identification": {"feature_duration_sec": 2640},
    }
    episodes = [(1, "Pilot", 60), (2, "Next", 60)]
    assigned = media_match.episode_title_assignment(scan, episodes)
    assert [(item["index"], item["episode"]) for item in assigned] == [(1, 1)]


def test_episode_assignment_skips_unlabeled_stereo_when_surround_twin_exists() -> None:
    """MakeMKV often names commentary DD; a 5.1 twin is the episode."""
    scan = {
        "titles": [
            {
                "index": 0,
                "duration_sec": 2637,
                "size_bytes": 6753521664,
                "audio": [
                    {
                        "name": "DD",
                        "language": "eng",
                        "codec": "Dolby Digital",
                        "channels": 2,
                        "bitrate_kbps": 192,
                    },
                    {
                        "name": "DD",
                        "language": "eng",
                        "codec": "Dolby Digital",
                        "channels": 2,
                        "bitrate_kbps": 192,
                    },
                ],
            },
            {
                "index": 5,
                "duration_sec": 2637,
                "size_bytes": 6753521664,
                "audio": [
                    {
                        "name": "DD",
                        "language": "eng",
                        "codec": "Dolby Digital",
                        "channels": 6,
                        "bitrate_kbps": 640,
                    },
                    {
                        "name": "DD",
                        "language": "por",
                        "codec": "Dolby Digital",
                        "channels": 2,
                        "bitrate_kbps": 192,
                    },
                ],
            },
        ],
        "identification": {"feature_duration_sec": 2637},
    }
    episodes = [(1, "A New Day in the Old Town", 60), (2, "Night of Desirable Objects", 60)]
    assigned = media_match.episode_title_assignment(scan, episodes)
    assert [(item["index"], item["episode"]) for item in assigned] == [(5, 1)]


def test_weaker_mix_twin_ignores_named_commentary_with_more_channels() -> None:
    """A commentary playlist is not a better mix even at 7.1."""
    rows = [
        {
            "index": 0,
            "duration_sec": 2637,
            "audio": [
                {
                    "name": "DD",
                    "language": "eng",
                    "codec": "Dolby Digital",
                    "channels": 6,
                    "bitrate_kbps": 640,
                }
            ],
        },
        {
            "index": 1,
            "duration_sec": 2637,
            "audio": [
                {
                    "name": "Commentary",
                    "language": "eng",
                    "codec": "Dolby Digital",
                    "channels": 8,
                    "bitrate_kbps": 640,
                }
            ],
        },
    ]
    assert media_match.weaker_mix_twin_index(rows[0], rows) is None


def test_weaker_mix_twin_requires_same_cut_size() -> None:
    """A 5.1 title of the same length but a different file size is another episode."""
    rows = [
        {
            "index": 0,
            "duration_sec": 2637,
            "size_bytes": 6753521664,
            "audio": [
                {
                    "name": "DD",
                    "language": "eng",
                    "codec": "Dolby Digital",
                    "channels": 2,
                    "bitrate_kbps": 192,
                }
            ],
        },
        {
            "index": 1,
            "duration_sec": 2637,
            "size_bytes": 6505777152,
            "audio": [
                {
                    "name": "DD",
                    "language": "eng",
                    "codec": "Dolby Digital",
                    "channels": 6,
                    "bitrate_kbps": 640,
                }
            ],
        },
    ]
    assert media_match.weaker_mix_twin_index(rows[0], rows) is None


def test_weaker_mix_twin_does_not_match_a_later_episode() -> None:
    """A 5.1 title half a minute away is the next episode, not a twin."""
    rows = [
        {
            "index": 0,
            "duration_sec": 2637,
            "audio": [
                {
                    "name": "DD",
                    "language": "eng",
                    "codec": "Dolby Digital",
                    "channels": 2,
                    "bitrate_kbps": 192,
                }
            ],
        },
        {
            "index": 1,
            "duration_sec": 2668,
            "audio": [
                {
                    "name": "DD",
                    "language": "eng",
                    "codec": "Dolby Digital",
                    "channels": 6,
                    "bitrate_kbps": 640,
                }
            ],
        },
    ]
    assert media_match.weaker_mix_twin_index(rows[0], rows) is None


def test_episode_assignment_skips_documentary_only_title() -> None:
    """A documentary playlist is not the episode it matches in length."""
    scan = {
        "titles": [
            {
                "index": 0,
                "duration_sec": 2640,
                "size_bytes": 100,
                "audio": [{"name": "Documentary", "language": "eng", "codec": "ac3"}],
            },
            {
                "index": 1,
                "duration_sec": 2638,
                "size_bytes": 200,
                "audio": [{"name": "Surround 5.1", "language": "eng", "codec": "dts"}],
            },
        ],
        "identification": {"feature_duration_sec": 2640},
    }
    episodes = [(1, "Pilot", 60), (2, "Next", 60)]
    assigned = media_match.episode_title_assignment(scan, episodes)
    assert [(item["index"], item["episode"]) for item in assigned] == [(1, 1)]


def test_episode_assignment_keeps_same_length_episodes() -> None:
    """Equal episode titles are not copies of a play-all. Same byte size is."""
    scan = {
        "titles": [
            {"index": 0, "duration_sec": 2637, "size_bytes": 100},
            {"index": 1, "duration_sec": 2636, "size_bytes": 200},
            {"index": 2, "duration_sec": 2637, "size_bytes": 300},
            {"index": 5, "duration_sec": 2637, "size_bytes": 100},
            {"index": 6, "duration_sec": 340, "size_bytes": 10},
            {"index": 7, "duration_sec": 2637, "size_bytes": 400},
        ],
        "identification": {"feature_duration_sec": 2637},
    }
    episodes = [(number, f"Episode {number}", 60) for number in range(1, 9)]
    assigned = media_match.episode_title_assignment(scan, episodes)
    assert [(item["index"], item["episode"]) for item in assigned] == [
        (0, 1),
        (1, 2),
        (2, 3),
        (7, 4),
    ]


def test_assignment_uses_later_window_when_holes_are_gappy() -> None:
    """Five hour titles with 10 and 18 also missing still map 19-23, not 10+18."""
    surround = {
        "name": "DD",
        "language": "eng",
        "codec": "Dolby Digital",
        "channels": 6,
        "bitrate_kbps": 640,
    }
    scan = {
        "titles": [
            {"index": 0, "duration_sec": 2630, "size_bytes": 10, "audio": [surround]},
            {"index": 1, "duration_sec": 2637, "size_bytes": 11, "audio": [surround]},
            {"index": 4, "duration_sec": 2637, "size_bytes": 12, "audio": [surround]},
            {"index": 5, "duration_sec": 2636, "size_bytes": 13, "audio": [surround]},
            {"index": 6, "duration_sec": 2636, "size_bytes": 14, "audio": [surround]},
            {"index": 8, "duration_sec": 1609, "size_bytes": 2, "audio": [surround]},
        ],
        "identification": {"feature_duration_sec": 2637},
    }
    episodes = [(number, f"Story {number}", 60) for number in range(1, 24)]
    present = {number: 2630 for number in list(range(1, 10)) + list(range(11, 18)) + [21]}
    assigned = media_match.episode_title_assignment(scan, episodes, present)
    assert [item["episode"] for item in assigned] == [19, 20, 21, 22, 23]


def test_assignment_prefers_this_disc_window_when_gappy() -> None:
    """Disc 3 in the tray maps 13-18, not the later 18-23 remake window."""
    surround = {
        "name": "DD",
        "language": "eng",
        "codec": "Dolby Digital",
        "channels": 6,
        "bitrate_kbps": 640,
    }
    scan = {
        "titles": [
            {"index": 1, "duration_sec": 2646, "size_bytes": 10, "audio": [surround]},
            {"index": 2, "duration_sec": 2646, "size_bytes": 11, "audio": [surround]},
            {"index": 3, "duration_sec": 2637, "size_bytes": 12, "audio": [surround]},
            {"index": 4, "duration_sec": 2637, "size_bytes": 13, "audio": [surround]},
            {"index": 5, "duration_sec": 2645, "size_bytes": 14, "audio": [surround]},
            {"index": 6, "duration_sec": 2636, "size_bytes": 15, "audio": [surround]},
        ],
        "identification": {"feature_duration_sec": 2646},
    }
    episodes = [(number, f"Story {number}", 60) for number in range(1, 24)]
    present = {number: 2640 for number in list(range(1, 10)) + list(range(11, 18)) + [21]}
    assigned = media_match.episode_title_assignment(
        scan, episodes, present, preferred_nums=set(range(13, 19))
    )
    assert [item["episode"] for item in assigned] == [13, 14, 15, 16, 17, 18]


def test_assignment_skips_still_rejected_title_index() -> None:
    surround = {
        "name": "DD",
        "language": "eng",
        "codec": "Dolby Digital",
        "channels": 6,
        "bitrate_kbps": 640,
    }
    scan = {
        "titles": [
            {"index": 0, "duration_sec": 2638, "size_bytes": 10, "audio": [surround]},
            {"index": 1, "duration_sec": 2638, "size_bytes": 11, "audio": [surround]},
            {"index": 3, "duration_sec": 2638, "size_bytes": 12, "audio": [surround]},
        ],
        "identification": {"feature_duration_sec": 2638},
    }
    episodes = [(7, "Of Human Action", 60), (8, "August", 60), (10, "Grey Matters", 60)]
    assigned = media_match.episode_title_assignment(
        scan, episodes, skip_indices={3}
    )
    assert [item["index"] for item in assigned] == [0, 1]
    assert 3 not in [item["index"] for item in assigned]


def test_classify_underscore_season_play_all_is_tv() -> None:
    """``Fringe_Season_1`` is one regex word; the long title is a play-all."""
    data = {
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
    assert media_match.season_from_label("Fringe_Season_1") == 1
    assert media_match.tv_episode_cluster(data) == ()
    assert media_match.classify_disc_shape(data) is media_match.DiscShape.TV


def test_classify_season_feature_without_episodes_stays_ambiguous() -> None:
    """A season label plus one theatrical title and a trailer is not a play-all."""
    data = {
        "disc_name": "Example",
        "titles": [
            {"index": 0, "duration_sec": 5700},
            {"index": 1, "duration_sec": 400},
        ],
        "identification": {
            "bluray_title": "Example Season 1",
            "feature_duration_sec": 5700,
        },
    }
    assert media_match.classify_disc_shape(data) is media_match.DiscShape.AMBIGUOUS


def test_classify_play_all_without_season_label_is_tv() -> None:
    """Four episodes plus a playlist that sums to them stay TV without 'Season'."""
    data = {
        "disc_name": "Example Show",
        "titles": [
            {"index": 0, "duration_sec": 6000},
            {"index": 1, "duration_sec": 1500},
            {"index": 2, "duration_sec": 1500},
            {"index": 3, "duration_sec": 1500},
            {"index": 4, "duration_sec": 1500},
            {"index": 5, "duration_sec": 3200},
        ],
        "identification": {
            "bluray_title": "Example Show",
            "feature_duration_sec": 6000,
        },
    }
    assert media_match.classify_disc_shape(data) is media_match.DiscShape.TV


def test_ambiguous_fingerprint_sets_movie_hint(tmp_path: Path) -> None:
    scan = _write_scan(
        tmp_path / "bdrom.scan.json",
        {
            "disc_name": "BDROM",
            "titles": [
                {"index": 0, "duration_sec": 600},
                {"index": 1, "duration_sec": 900},
            ],
            "identification": {"fingerprint_title": "Harbor Lantern"},
        },
    )
    ctx = media_match.build_media_match_context(scan)
    assert ctx.shape is media_match.DiscShape.AMBIGUOUS
    assert ctx.fail_closed is False
    assert ctx.movie_hint is not None
    assert ctx.movie_hint.title == "Harbor Lantern"
    assert ctx.movie_hint.source == "fingerprint"


def test_disc_play_all_with_tvmaze_hit_is_tv(tmp_path: Path, monkeypatch) -> None:
    """A Show - Disc 1 play-all is TV when TVMaze knows the series."""
    monkeypatch.setattr(
        "ripknife.tvmaze.fetch_season_episode_names",
        lambda *_args, **_kwargs: [
            (1, "Angel Attack"),
            (2, "The Beast"),
            (3, "A Transfer"),
            (4, "Hedgehog's Dilemma"),
            (5, "Rei I"),
            (6, "Rei II"),
        ],
    )
    monkeypatch.setattr(
        "ripknife.media_match.fetch_movie_hint",
        lambda *_args, **_kwargs: None,
    )
    scan = _write_scan(
        tmp_path / "neon-genesis-evangelion-disc-1.scan.json",
        {
            "disc_name": "Neon Genesis Evangelion - Disc 1",
            "titles": [{"index": 0, "duration_sec": 10151}],
            "identification": {"feature_duration_sec": 10151},
        },
    )
    ctx = media_match.build_media_match_context(scan)
    assert ctx.shape is media_match.DiscShape.TV
    assert ctx.required_kind == "tv_disc"
    assert ctx.season == 1
    assert [name for _n, name in ctx.tv_episodes] == [
        "Angel Attack",
        "The Beast",
        "A Transfer",
        "Hedgehog's Dilemma",
        "Rei I",
        "Rei II",
    ]


def test_disc_n_with_complete_library_stays_tv_without_movie_hint(
    tmp_path: Path, monkeypatch
) -> None:
    """NAS completeness must not reclassify every leftover Disc N as a movie."""
    monkeypatch.setattr(
        "ripknife.tvmaze.fetch_season_episode_names",
        lambda *_args, **_kwargs: [
            (number, f"Story {number}") for number in range(1, 27)
        ],
    )
    monkeypatch.setattr(
        "ripknife.media_match.fetch_movie_hint",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        "ripknife.map_agent.season_library_durations",
        lambda *_args, **_kwargs: {number: 1240 for number in range(1, 27)},
    )
    scan = _write_scan(
        tmp_path / "neon-genesis-evangelion-disc-5.scan.json",
        {
            "disc_name": "Neon Genesis Evangelion - Disc 5",
            "titles": [
                {"index": 0, "duration_sec": 1612},
                {"index": 2, "duration_sec": 9684},
            ],
            "identification": {"feature_duration_sec": 9684},
        },
    )
    ctx = media_match.build_media_match_context(scan)
    assert ctx.shape is media_match.DiscShape.TV
    assert "tv_catalog_on_nas_keep_movie" not in ctx.notes


def test_complete_library_does_not_demote_episode_play_all_disc(
    tmp_path: Path, monkeypatch
) -> None:
    """A later Disc N with an episode cluster stays TV even if NAS looks full."""
    monkeypatch.setattr(
        "ripknife.tvmaze.fetch_season_episode_names",
        lambda *_args, **_kwargs: [
            (number, f"Story {number}") for number in range(1, 27)
        ],
    )
    monkeypatch.setattr(
        "ripknife.media_match.fetch_movie_hint",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        "ripknife.map_agent.season_library_durations",
        lambda *_args, **_kwargs: {number: 1240 for number in range(1, 27)},
    )
    scan = _write_scan(
        tmp_path / "example-show-disc-6.scan.json",
        {
            "disc_name": "Example Show - Disc 6",
            "titles": [
                *[{"index": idx, "duration_sec": 1240} for idx in range(8)],
                {"index": 8, "duration_sec": 9920},
            ],
            "identification": {"feature_duration_sec": 9920},
        },
    )
    ctx = media_match.build_media_match_context(scan)
    assert ctx.shape is media_match.DiscShape.TV
    assert "tv_catalog_on_nas_keep_movie" not in ctx.notes


def test_complete_library_does_not_demote_lone_play_all_disc(
    tmp_path: Path, monkeypatch
) -> None:
    """One multi-hour playlist with no extras stays TV after the season is ripped."""
    monkeypatch.setattr(
        "ripknife.tvmaze.fetch_season_episode_names",
        lambda *_args, **_kwargs: [
            (number, f"Story {number}") for number in range(1, 27)
        ],
    )
    monkeypatch.setattr(
        "ripknife.media_match.fetch_movie_hint",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        "ripknife.map_agent.season_library_durations",
        lambda *_args, **_kwargs: {number: 1240 for number in range(1, 27)},
    )
    scan = _write_scan(
        tmp_path / "neon-genesis-evangelion-disc-2.scan.json",
        {
            "disc_name": "Neon Genesis Evangelion - Disc 2",
            "titles": [{"index": 0, "duration_sec": 10150}],
            "identification": {"feature_duration_sec": 10150},
        },
    )
    ctx = media_match.build_media_match_context(scan)
    assert ctx.shape is media_match.DiscShape.TV
    assert "tv_catalog_on_nas_keep_movie" not in ctx.notes


def test_short_disc_one_film_stays_movie_despite_tvmaze(tmp_path: Path, monkeypatch) -> None:
    """A one-hour Disc 1 feature is not a season play-all even if TVMaze collides."""
    monkeypatch.setattr(
        "ripknife.tvmaze.fetch_season_episode_names",
        lambda *_args, **_kwargs: [(1, "Pilot")],
    )
    monkeypatch.setattr(
        "ripknife.media_match.fetch_movie_hint",
        lambda *_args, **_kwargs: None,
    )
    scan = _write_scan(
        tmp_path / "example-film-disc-one.scan.json",
        {
            "disc_name": "Example Film Disc One",
            "titles": [
                {"index": 0, "duration_sec": 6007},
                {"index": 1, "duration_sec": 400},
            ],
            "identification": {"feature_duration_sec": 6007},
        },
    )
    ctx = media_match.build_media_match_context(scan)
    assert ctx.shape is media_match.DiscShape.MOVIE


def test_year_disc_one_film_stays_movie_despite_tvmaze(tmp_path: Path, monkeypatch) -> None:
    """A long Disc 1 cut with a year is a movie, not a season play-all."""
    monkeypatch.setattr(
        "ripknife.tvmaze.fetch_season_episode_names",
        lambda *_args, **_kwargs: [(1, "Pilot"), (2, "Next")],
    )
    monkeypatch.setattr(
        "ripknife.media_match.fetch_movie_hint",
        lambda *_args, **_kwargs: None,
    )
    scan = _write_scan(
        tmp_path / "dune-2021-disc-1.scan.json",
        {
            "disc_name": "Dune (2021) - Disc 1",
            "titles": [{"index": 0, "duration_sec": 9300}],
            "identification": {"feature_duration_sec": 9300},
        },
    )
    ctx = media_match.build_media_match_context(scan)
    assert ctx.shape is media_match.DiscShape.MOVIE


def test_tvmaze_error_leaves_disc_one_as_movie(tmp_path: Path, monkeypatch) -> None:
    """A TVMaze failure must not abort classify."""

    def _boom(*_args, **_kwargs):
        raise OSError("tvmaze down")

    monkeypatch.setattr("ripknife.tvmaze.fetch_season_episode_names", _boom)
    monkeypatch.setattr(
        "ripknife.media_match.fetch_movie_hint",
        lambda *_args, **_kwargs: None,
    )
    scan = _write_scan(
        tmp_path / "neon-genesis-evangelion-disc-1.scan.json",
        {
            "disc_name": "Neon Genesis Evangelion - Disc 1",
            "titles": [{"index": 0, "duration_sec": 10151}],
            "identification": {"feature_duration_sec": 10151},
        },
    )
    ctx = media_match.build_media_match_context(scan)
    assert ctx.shape is media_match.DiscShape.MOVIE


def test_few_tvmaze_hits_on_long_disc_one_stays_movie(tmp_path: Path, monkeypatch) -> None:
    """A 2-title TVMaze collision is not enough to call a 2h Disc 1 a season play-all."""
    monkeypatch.setattr(
        "ripknife.tvmaze.fetch_season_episode_names",
        lambda *_args, **_kwargs: [(1, "Pilot"), (2, "Next")],
    )
    monkeypatch.setattr(
        "ripknife.media_match.fetch_movie_hint",
        lambda *_args, **_kwargs: None,
    )
    scan = _write_scan(
        tmp_path / "avatar-disc-1.scan.json",
        {
            "disc_name": "Avatar - Disc 1",
            "titles": [{"index": 0, "duration_sec": 10151}],
            "identification": {"feature_duration_sec": 10151},
        },
    )
    ctx = media_match.build_media_match_context(scan)
    assert ctx.shape is media_match.DiscShape.MOVIE
