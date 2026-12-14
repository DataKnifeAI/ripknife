"""TVMaze episode-guide helpers. No network."""

from __future__ import annotations

import json

from ripknife import tvmaze


class _Resp:
    def __init__(self, body: bytes) -> None:
        self._body = body

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> _Resp:
        return self

    def __exit__(self, *_exc: object) -> None:
        return None


def test_show_query_strips_season_disc() -> None:
    assert (
        tvmaze.show_query_from_disc_name("DAN DA DAN: Season One - Disc Two")
        == "DAN DA DAN"
    )
    assert tvmaze.show_query_from_disc_name("Fringe_Season_1") == "Fringe"


def test_fetch_season_episode_names_uses_search_then_episodes() -> None:
    calls: list[str] = []

    def open_req(req, timeout=None):
        url = req.full_url if hasattr(req, "full_url") else req.get_full_url()
        calls.append(url)
        if "search/shows" in url:
            body = [{"score": 1.0, "show": {"id": 73023, "name": "Dandadan"}}]
        else:
            body = [
                {"season": 1, "number": 7, "name": "To a Kinder World"},
                {"season": 1, "number": 8, "name": "I've Got This Funny Feeling"},
                {"season": 2, "number": 1, "name": "Other Season"},
            ]
        return _Resp(json.dumps(body).encode("utf-8"))

    episodes = tvmaze.fetch_season_episode_names(
        "DAN DA DAN", 1, opener=open_req
    )
    assert episodes == [
        (7, "To a Kinder World", None),
        (8, "I've Got This Funny Feeling", None),
    ]
    assert any("search/shows" in url for url in calls)
    assert any("/shows/73023/episodes" in url for url in calls)


def test_fetch_retries_a_shorter_title_when_the_disc_name_misses() -> None:
    """``86 EIGHTY-SIX`` is catalogued as ``86``."""
    calls: list[str] = []

    def open_req(req, timeout=None):
        url = req.full_url if hasattr(req, "full_url") else req.get_full_url()
        calls.append(url)
        if "search/shows" in url and "EIGHTY" in url:
            body: object = []
        elif "search/shows" in url:
            body = [
                {"score": 0.5, "show": {"id": 9, "name": "Deutschland"}},
                {"score": 0.8, "show": {"id": 53961, "name": "86"}},
            ]
        else:
            body = [
                {"season": 1, "number": 1, "name": "Undertaker", "runtime": 30},
                {"season": 1, "number": 3, "name": "I Don`t Want to Die", "runtime": 30},
            ]
        return _Resp(json.dumps(body).encode("utf-8"))

    episodes = tvmaze.fetch_season_episode_names(
        "86 EIGHTY-SIX", 1, opener=open_req
    )
    assert episodes == [
        (1, "Undertaker", 30),
        (3, "I Don't Want to Die", 30),
    ]
    assert sum("search/shows" in url for url in calls) == 2


def test_format_episode_guide_block_lists_titles() -> None:
    block = tvmaze.format_episode_guide_block(
        "DAN DA DAN",
        1,
        [(7, "To a Kinder World"), (8, "I've Got This Funny Feeling")],
    )
    assert "07. To a Kinder World" in block
    assert "08. I've Got This Funny Feeling" in block
