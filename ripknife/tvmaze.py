"""Optional TVMaze episode-list hints for the OpenRouter map prompt.

The map model has no shell and no web. When a Blu-ray title clearly names a
show, we fetch that season's episode names over HTTP and inline them in the
prompt so the model does not invent Episode N placeholders or reuse prior-disc
titles. Failures are silent — mapping still runs without the hint.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Any

TVMAZE_SEARCH_URL = "https://api.tvmaze.com/search/shows"
TVMAZE_SHOW_URL = "https://api.tvmaze.com/shows/{show_id}/episodes"
HTTP_TIMEOUT_SEC = 8

Opener = Callable[..., Any]

_DISC_NOISE_RE = re.compile(
    r"\s*[:\-–—]?\s*(?:season|series|cour)\s+(?:\d+|one|two|three|four|five|"
    r"six|seven|eight|nine|ten)\b.*$",
    re.IGNORECASE,
)
_DISC_TAIL_RE = re.compile(
    r"\s*[:\-–—]?\s*disc\s+(?:\d+|one|two|three|four|five|six|seven|eight|"
    r"nine|ten)\b.*$",
    re.IGNORECASE,
)


def show_query_from_disc_name(disc_name: str) -> str:
    """Strip season/disc tails: ``DAN DA DAN: Season One - Disc Two`` → ``DAN DA DAN``."""
    text = (disc_name or "").strip().replace("_", " ")
    if not text:
        return ""
    text = _DISC_NOISE_RE.sub("", text)
    text = _DISC_TAIL_RE.sub("", text)
    return text.strip(" :-–—")


def fetch_season_episode_names(
    show_query: str,
    season: int,
    *,
    opener: Opener | None = None,
    timeout: float = HTTP_TIMEOUT_SEC,
) -> list[tuple[int, str]]:
    """Return ``(episode_number, name)`` for one season, or ``[]`` on failure."""
    query = (show_query or "").strip()
    if not query or season < 1:
        return []
    open_fn = opener if opener is not None else urllib.request.urlopen
    try:
        show_id = _search_show_id(query, open_fn=open_fn, timeout=timeout)
        if show_id is None:
            return []
        episodes = _list_episodes(show_id, open_fn=open_fn, timeout=timeout)
    except (urllib.error.URLError, TimeoutError, OSError, ValueError, json.JSONDecodeError):
        return []
    out: list[tuple[int, str]] = []
    for row in episodes:
        if not isinstance(row, dict):
            continue
        if row.get("season") != season:
            continue
        number = row.get("number")
        name = row.get("name")
        if not isinstance(number, int) or isinstance(number, bool):
            continue
        if not isinstance(name, str) or not name.strip():
            continue
        name = name.strip().replace("`", "'")
        runtime = row.get("runtime")
        runtime_min = (
            runtime
            if isinstance(runtime, int) and not isinstance(runtime, bool) and runtime > 0
            else None
        )
        out.append((number, name.strip(), runtime_min))
    out.sort(key=lambda item: item[0])
    return out


def episode_fields(episode: tuple) -> tuple[int, str, int | None]:
    """``(number, name, runtime_min)``. Runtime is omitted by older callers."""
    number = int(episode[0])
    name = str(episode[1])
    runtime = episode[2] if len(episode) > 2 else None
    if not isinstance(runtime, int) or isinstance(runtime, bool) or runtime <= 0:
        runtime = None
    return number, name, runtime


def format_episode_guide_block(
    show_query: str,
    season: int,
    episodes: list[tuple],
) -> str:
    if not episodes:
        return ""
    lines = [
        "\n\nEpisode guide (TVMaze; use these real titles — do not invent "
        "placeholders; continue from prior discs with the next unused numbers):\n",
        f"Show query: {show_query}\n",
        f"Season {season}:\n",
    ]
    for episode in episodes:
        number, name, runtime_min = episode_fields(episode)
        if runtime_min is None:
            lines.append(f"  {number:02d}. {name}\n")
        else:
            lines.append(f"  {number:02d}. {name} ({runtime_min} min)\n")
    return "".join(lines)


def _query_prefixes(query: str) -> list[str]:
    """Full title, then shorter leading pieces when that search has no hits.

    ``86 EIGHTY-SIX`` is catalogued as ``86``. A one-word stopword is not a
    useful retry.
    """
    words = query.split()
    prefixes = [query]
    for end in range(len(words) - 1, 0, -1):
        shorter = " ".join(words[:end])
        if len(shorter) < 2 or shorter.casefold() in {"the", "a", "an"}:
            continue
        prefixes.append(shorter)
    return prefixes


def _folded_title(text: str) -> str:
    return " ".join(text.casefold().replace("-", " ").split())


def _show_name_fits(name: str, query: str) -> bool:
    """True when a shorter search still landed on this title."""
    folded_name = _folded_title(name)
    folded_query = _folded_title(query)
    if not folded_name:
        return False
    if folded_query == folded_name or folded_query.startswith(folded_name + " "):
        return True
    return folded_name in folded_query.split()


def _show_id_from_hit(item: object) -> int | None:
    if not isinstance(item, dict):
        return None
    show = item.get("show")
    if not isinstance(show, dict):
        return None
    show_id = show.get("id")
    if not isinstance(show_id, int) or isinstance(show_id, bool):
        return None
    return show_id


def _search_show_id(query: str, *, open_fn: Opener, timeout: float) -> int | None:
    query = " ".join(query.split())
    if not query:
        return None
    for index, candidate in enumerate(_query_prefixes(query)):
        url = TVMAZE_SEARCH_URL + "?" + urllib.parse.urlencode({"q": candidate})
        payload = _get_json(url, open_fn=open_fn, timeout=timeout)
        if not isinstance(payload, list) or not payload:
            continue
        for item in payload:
            show_id = _show_id_from_hit(item)
            if show_id is None:
                continue
            if index == 0:
                return show_id
            show = item.get("show") if isinstance(item, dict) else None
            name = show.get("name") if isinstance(show, dict) else None
            if isinstance(name, str) and _show_name_fits(name, query):
                return show_id
    return None


def _list_episodes(show_id: int, *, open_fn: Opener, timeout: float) -> list[Any]:
    url = TVMAZE_SHOW_URL.format(show_id=show_id)
    payload = _get_json(url, open_fn=open_fn, timeout=timeout)
    return payload if isinstance(payload, list) else []


def _get_json(url: str, *, open_fn: Opener, timeout: float) -> Any:
    req = urllib.request.Request(
        url,
        headers={"Accept": "application/json", "User-Agent": "ripknife-map/1.0"},
        method="GET",
    )
    with open_fn(req, timeout=timeout) as resp:
        raw = resp.read()
    return json.loads(raw.decode("utf-8"))
