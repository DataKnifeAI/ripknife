"""Deterministic disc shape + catalog lookups for the map tool loop.

Classify from scan structure, then fetch TVMaze (TV) or TMDB/OMDb (movies).
The LLM calls these via OpenRouter tools; it does not invent catalog facts.
Ambiguous shape without a strong title fails closed (eject — no user prompt).
"""

from __future__ import annotations

import json
import re
import urllib.parse
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any

from ripknife import identify, tvmaze
from ripknife.makemkv import TitleInfo
from ripknife.title_verify import _MIN_EPISODE_SEC, _tv_episode_cluster_indices

MOVIE_FEATURE_MIN_SEC = 4800  # 80m theatrical floor (matches models movie defaults)
# A season disc whose longest title is this long is a play-all. MakeMKV often
# lists that playlist plus only some episodes, so they are not an equal cluster.
SEASON_PLAY_ALL_MIN_SEC = 3 * 3600
# Near-equal titles at or above this are multiple features, not episodes.
# Independent of MOVIE_FEATURE_MIN_SEC so an 80–89m season set stays a cluster.
EPISODE_CLUSTER_MAX_SEC = 5400
# Season packaging only — bare "Disc One" / "Vol 2" is multi-disc movie, not TV.
_SEASON_PACKAGING_RE = re.compile(
    r"\b(?:season|series|cour)\b",
    re.IGNORECASE,
)
_DISC_ID_SEASON_RE = re.compile(
    r"(?:^|-)"
    r"(?:s(?P<num>\d+)|season-(?P<token>\d+|one|two|three|four|five|six|seven|eight|nine|ten))"
    r"(?:-|$)",
    re.IGNORECASE,
)
_DISC_ID_DISC_RE = re.compile(
    r"(?:^|-)"
    r"(?:d(?P<num>\d+)|disc-(?P<token>\d+|one|two|three|four|five|six|seven|eight|nine|ten))"
    r"(?:-|$)",
    re.IGNORECASE,
)
_TMDB_ANIMATION_GENRE_ID = 16
_SEASON_WORD = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
}
_SEASON_LABEL_RE = re.compile(
    r"(?:season|series|cour)\s+(\d+|one|two|three|four|five|six|seven|eight|nine|ten)\b",
    re.IGNORECASE,
)


class DiscShape(str, Enum):
    TV = "tv"
    MOVIE = "movie"
    AMBIGUOUS = "ambiguous"


@dataclass(frozen=True)
class MovieMatchHint:
    title: str
    year: int | None = None
    runtime_min: int | None = None
    animated: bool = False
    source: str = ""
    external_id: str = ""

    def display(self) -> str:
        if self.year:
            return f"{self.title} ({self.year})"
        return self.title

    def to_dict(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "year": self.year,
            "runtime_min": self.runtime_min,
            "animated": self.animated,
            "source": self.source,
            "external_id": self.external_id,
            "display": self.display(),
        }


@dataclass
class MediaMatchContext:
    shape: DiscShape
    label: str = ""
    feature_duration_sec: int | None = None
    feature_title_index: int | None = None
    episode_cluster: tuple[int, ...] = ()
    season: int | None = None
    tv_episodes: list[tuple[int, str]] = field(default_factory=list)
    movie_hint: MovieMatchHint | None = None
    notes: list[str] = field(default_factory=list)
    fail_closed: bool = False
    fail_reason: str | None = None

    @property
    def required_kind(self) -> str | None:
        if self.shape is DiscShape.TV:
            return "tv_disc"
        if self.shape is DiscShape.MOVIE:
            return "movie"
        return None

    def to_dict(self) -> dict[str, Any]:
        return {
            "shape": self.shape.value,
            "required_kind": self.required_kind,
            "label": self.label,
            "feature_duration_sec": self.feature_duration_sec,
            "feature_title_index": self.feature_title_index,
            "episode_cluster": list(self.episode_cluster),
            "season": self.season,
            "tv_episode_count": len(self.tv_episodes),
            "movie_hint": self.movie_hint.to_dict() if self.movie_hint else None,
            "notes": list(self.notes),
            "fail_closed": self.fail_closed,
            "fail_reason": self.fail_reason,
        }


def load_scan_dict(scan_json: Path) -> dict[str, Any]:
    if not scan_json.is_file():
        return {}
    try:
        data = json.loads(scan_json.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def load_meta_dict(meta_json: Path | None) -> dict[str, Any]:
    if meta_json is None or not meta_json.is_file():
        return {}
    try:
        data = json.loads(meta_json.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def label_words(label: str) -> str:
    """Blu-ray metadata joins words with underscores (``Fringe_Season_1``)."""
    return (label or "").replace("_", " ")


def has_season_packaging(label: str) -> bool:
    """True when the label names a season, series, or cour, including ``Show_Season_1``."""
    return bool(_SEASON_PACKAGING_RE.search(label_words(label)))


def disc_label(scan: dict[str, Any], meta: dict[str, Any] | None = None) -> str:
    meta = meta or {}
    ident = scan.get("identification")
    if isinstance(ident, dict):
        title = ident.get("bluray_title")
        if isinstance(title, str) and title.strip():
            return " ".join(title.split())
    for blob in (meta, scan):
        for key in ("bluray_title", "disc_name"):
            value = blob.get(key)
            if isinstance(value, str) and value.strip():
                return " ".join(value.split())
    return ""


def feature_duration_sec(scan: dict[str, Any], meta: dict[str, Any] | None = None) -> int | None:
    """Recorded feature length, or the longest title when identify did not set one."""
    meta = meta or {}
    for blob in (meta, scan):
        ident = blob.get("identification")
        if isinstance(ident, dict):
            value = ident.get("feature_duration_sec")
            if isinstance(value, int) and not isinstance(value, bool) and value > 0:
                return value
        value = blob.get("feature_duration_sec")
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            return value
    return identify.feature_duration_sec(title_rows(scan))


def title_rows(scan: dict[str, Any]) -> list[dict[str, Any]]:
    titles = scan.get("titles")
    return titles if isinstance(titles, list) else []


def feature_title_index(scan: dict[str, Any], feature_sec: int | None) -> int | None:
    if feature_sec is None:
        return None
    best: tuple[int, int] | None = None
    for row in title_rows(scan):
        if not isinstance(row, dict) or "index" not in row:
            continue
        try:
            idx = int(row["index"])
            dur = int(row.get("duration_sec") or 0)
        except (TypeError, ValueError):
            continue
        delta = abs(dur - feature_sec)
        if delta > 60:
            continue
        if best is None or delta < best[0]:
            best = (delta, idx)
    return best[1] if best else None


def has_movie_feature_outlier(scan: dict[str, Any], meta: dict[str, Any] | None = None) -> bool:
    feature = feature_duration_sec(scan, meta)
    if feature is None or feature < MOVIE_FEATURE_MIN_SEC:
        return False
    durations = [
        int(row.get("duration_sec") or 0)
        for row in title_rows(scan)
        if isinstance(row, dict)
    ]
    if not durations:
        return False
    if not any(abs(dur - feature) <= 60 for dur in durations):
        return False
    others = [dur for dur in durations if abs(dur - feature) > 60]
    if not others:
        return True
    return max(others) < max(MOVIE_FEATURE_MIN_SEC // 2, feature // 2)


def tv_episode_cluster(scan: dict[str, Any]) -> tuple[int, ...]:
    titles: dict[int, TitleInfo] = {}
    for row in title_rows(scan):
        if not isinstance(row, dict) or "index" not in row:
            continue
        try:
            idx = int(row["index"])
            dur = int(row.get("duration_sec") or 0)
        except (TypeError, ValueError):
            continue
        titles[idx] = TitleInfo(
            index=idx,
            name=str(row.get("name") or ""),
            duration=str(row.get("duration") or ""),
            duration_sec=dur,
            size_bytes=int(row.get("size_bytes") or 0),
        )
    cluster = _tv_episode_cluster_indices(titles, min_episode_sec=_MIN_EPISODE_SEC)
    if cluster:
        durs = [titles[i].duration_sec for i in cluster]
        if min(durs) >= EPISODE_CLUSTER_MAX_SEC:
            return ()
    return tuple(sorted(cluster))


def feature_is_episode_play_all(
    scan: dict[str, Any],
    feature: int | None,
    cluster: tuple[int, ...],
) -> bool:
    """True when ``feature`` is the sum of an episode cluster, not a film.

    A theatrical feature plus similar-length extras (Turbo: ~95m feature,
    unrelated shorts and a ~61m pack) does not match. A play-all playlist
    does: its duration tracks the episode titles within a few minutes.
    """
    if feature is None or len(cluster) < 3:
        return False
    feat_idx = feature_title_index(scan, feature)
    members = {idx for idx in cluster if idx != feat_idx}
    if len(members) < 3:
        return False
    total = 0
    found = 0
    for row in title_rows(scan):
        if not isinstance(row, dict) or "index" not in row:
            continue
        try:
            idx = int(row["index"])
            dur = int(row.get("duration_sec") or 0)
        except (TypeError, ValueError):
            continue
        if idx not in members:
            continue
        total += dur
        found += 1
    if found < 3:
        return False
    slack = max(180, feature // 20)
    return abs(total - feature) <= slack


# Ten minutes past the broadcast slot. A second episode joined onto the
# file runs much longer than that.
_SLOT_CEILING_SLACK_SEC = 600


def _duration_fits_slot(duration_sec: int, runtime_min: int) -> bool:
    """True when a title can be one episode of this catalog slot."""
    if runtime_min <= 0:
        return False
    floor = runtime_min * 20  # one third of the slot
    ceiling = runtime_min * 60 + _SLOT_CEILING_SLACK_SEC
    return floor <= duration_sec <= ceiling


def _commentary_only_title(row: dict[str, Any]) -> bool:
    """True when every audio stream on this title is a commentary."""
    audio = row.get("audio")
    if not isinstance(audio, list) or not audio:
        return False
    names = [
        str(item.get("name") or "")
        for item in audio
        if isinstance(item, dict)
    ]
    return bool(names) and all("commentary" in name.casefold() for name in names)


def _typical_program_sec(runtime_min: int) -> int:
    """Disc program is shorter than the broadcast slot.

    An hour-long slot is about 50 minutes on the disc. A 90-minute-or-longer
    slot is a pilot, about two thirds of the listed runtime.
    """
    if runtime_min >= 90:
        return int(runtime_min * 60 * 0.68)
    return runtime_min * 50


def _even_span_length(duration_sec: int, episodes: list[tuple[int, str, int]]) -> int:
    """How many equal-length episodes this title holds.

    One slot uses the loose floor and ceiling. Two or more must be the same
    program length, so a pilot mixed with hour-long episodes is not split
    into equal pieces.
    """
    if not episodes:
        return 0
    if _duration_fits_slot(duration_sec, int(episodes[0][2])):
        return 1
    acc = 0
    matched = 0
    for count, episode in enumerate(episodes, start=1):
        acc += _typical_program_sec(int(episode[2]))
        slack = 120 * count
        if abs(duration_sec - acc) <= slack:
            matched = count
        if acc > duration_sec + slack:
            break
    if matched < 2:
        return 0
    lengths = [_typical_program_sec(int(episode[2])) for episode in episodes[:matched]]
    if max(lengths) - min(lengths) > 120:
        return 0
    return matched


def _assignment_row(
    index: int,
    duration_sec: int,
    chosen: list[tuple[int, str, int]],
) -> dict[str, Any]:
    parts = [
        {"episode": number, "title": name, "runtime_min": runtime_min}
        for number, name, runtime_min in chosen
    ]
    cuts = (
        [round(duration_sec * part / len(parts), 1) for part in range(1, len(parts))]
        if len(parts) > 1
        else []
    )
    first = parts[0]
    return {
        "index": index,
        "duration_sec": duration_sec,
        "episode": first["episode"],
        "title": first["title"],
        "runtime_min": first["runtime_min"],
        "parts": parts,
        "cuts": cuts,
    }


def episode_title_assignment(
    scan: dict[str, Any],
    episodes: list[tuple],
) -> list[dict[str, Any]]:
    """Pair episode-length titles with catalog episodes.

    TVMaze stores the broadcast slot. Fringe's pilot is 120 there and about
    82 minutes on the disc, so a tight runtime match misses it. When slots
    differ, the longest title is the longest episode. When every slot is the
    same, keep disc order and episode order.
    """
    from ripknife.tvmaze import episode_fields

    parsed = [episode_fields(episode) for episode in episodes]
    parsed = [episode for episode in parsed if episode[2] is not None]
    if not parsed:
        return []
    feature = feature_duration_sec(scan)
    feat_idx = feature_title_index(scan, feature) if feature is not None else None
    measured: list[tuple[int, int, int]] = []
    for row in title_rows(scan):
        if not isinstance(row, dict) or "index" not in row:
            continue
        try:
            idx = int(row["index"])
            dur = int(row.get("duration_sec") or 0)
            size = int(row.get("size_bytes") or 0)
        except (TypeError, ValueError):
            continue
        if dur < _MIN_EPISODE_SEC:
            continue
        if _commentary_only_title(row):
            continue
        measured.append((idx, dur, size))
    if not measured:
        return []
    ordered_eps = sorted(parsed, key=lambda episode: episode[0])
    if len({episode[2] for episode in parsed}) == 1:
        return _assign_even_episodes(ordered_eps, measured)
    singles = [
        (idx, dur)
        for idx, dur, _size in measured
        if feat_idx is None or idx != feat_idx
        if feature is None or abs(dur - feature) > 60
    ]
    return _assign_uneven_slots(ordered_eps, singles)


def _assign_uneven_slots(
    episodes: list[tuple[int, str, int]],
    titles: list[tuple[int, int]],
) -> list[dict[str, Any]]:
    """Longest slot takes the longest title. A mixed-length play-all stays out."""
    if not titles:
        return []
    ordered_eps = sorted(episodes, key=lambda episode: (-int(episode[2]), episode[0]))
    remaining = sorted(titles, key=lambda item: (-item[1], item[0]))
    assigned: list[dict[str, Any]] = []
    for episode in ordered_eps:
        choice = next(
            (item for item in remaining if _duration_fits_slot(item[1], int(episode[2]))),
            None,
        )
        if choice is None:
            continue
        remaining.remove(choice)
        assigned.append(_assignment_row(choice[0], choice[1], [episode]))
    assigned.sort(key=lambda item: int(item["episode"]))
    return assigned


def _assign_even_episodes(
    episodes: list[tuple[int, str, int]],
    titles: list[tuple[int, int, int]],
) -> list[dict[str, Any]]:
    """Split a joined file when it is the only copy of those episodes.

    A play-all that merely repeats titles already listed on their own is
    skipped. A play-all that is longer than those titles is the source for
    every episode on the disc, including the ones MakeMKV did not break out.
    Separate episodes of the same length stay. A later title with the same
    byte size is a second copy of an earlier one.
    """
    if not titles:
        return []
    longest = max(titles, key=lambda item: (item[1], -item[0]))
    play_count = _even_span_length(longest[1], episodes)
    if play_count < 2:
        return _assign_single_episodes(episodes, titles)
    unique = [
        item
        for item in titles
        if item[0] == longest[0] or abs(item[1] - longest[1]) > 60
    ]
    others = [item for item in unique if item[0] != longest[0]]
    covered = [item for item in others if _even_span_length(item[1], episodes) >= 1]
    covered_sum = sum(dur for _idx, dur, _size in covered)
    one_program = _typical_program_sec(int(episodes[0][2]))
    if play_count >= 2 and abs(covered_sum - longest[1]) <= 180:
        sources = covered
    elif play_count >= 2 and covered_sum < longest[1] - one_program // 2:
        sources = [longest]
    elif play_count >= 2 and not covered:
        sources = [longest]
    else:
        sources = covered
    sources = [(index, duration) for index, duration, _size in sources]
    sources.sort(key=lambda item: item[0])
    remaining = list(episodes)
    assigned: list[dict[str, Any]] = []
    for index, duration in sources:
        count = _even_span_length(duration, remaining)
        if count < 1:
            continue
        assigned.append(_assignment_row(index, duration, remaining[:count]))
        remaining = remaining[count:]
    return assigned


def _assign_single_episodes(
    episodes: list[tuple[int, str, int]],
    titles: list[tuple[int, int, int]],
) -> list[dict[str, Any]]:
    """One catalog slot per episode-length title, in disc order."""
    seen_sizes: set[int] = set()
    sources: list[tuple[int, int]] = []
    for index, duration, size in sorted(titles, key=lambda item: item[0]):
        if _even_span_length(duration, episodes) != 1:
            continue
        if size > 0 and size in seen_sizes:
            continue
        if size > 0:
            seen_sizes.add(size)
        sources.append((index, duration))
    remaining = list(episodes)
    assigned: list[dict[str, Any]] = []
    for index, duration in sources:
        if not remaining:
            break
        assigned.append(_assignment_row(index, duration, remaining[:1]))
        remaining = remaining[1:]
    return assigned


def feature_is_season_play_all(
    scan: dict[str, Any],
    feature: int | None,
    *,
    season_label: bool,
) -> bool:
    """True when a season label's longest title is a multi-hour playlist.

    ``feature_is_episode_play_all`` needs three near-equal episodes that sum
    to the playlist. A disc can list the play-all, one long pilot, one
    episode, and a short extra — no equal cluster, and the playlist is longer
    than those titles. Three hours on a season disc is not one film.
    """
    if not season_label or feature is None or feature < SEASON_PLAY_ALL_MIN_SEC:
        return False
    for row in title_rows(scan):
        if not isinstance(row, dict):
            continue
        try:
            dur = int(row.get("duration_sec") or 0)
        except (TypeError, ValueError):
            continue
        if abs(dur - feature) <= 60:
            continue
        if dur >= _MIN_EPISODE_SEC:
            return True
    return False


def classify_disc_shape(
    scan: dict[str, Any],
    meta: dict[str, Any] | None = None,
) -> DiscShape:
    meta = meta or {}
    label = disc_label(scan, meta)
    season_label = has_season_packaging(label)
    movie_outlier = has_movie_feature_outlier(scan, meta)
    cluster = tv_episode_cluster(scan)

    feature = feature_duration_sec(scan, meta)
    feat_idx = feature_title_index(scan, feature)
    # Play-all of an episode cluster is TV even when the label omits "Season".
    # Duration alone cannot separate that playlist from a theatrical feature.
    if feature_is_episode_play_all(scan, feature, cluster):
        return DiscShape.TV
    # The long title is one episode in a near-equal set, including 80–89m
    # episodes. A theatrical feature is not part of the shorter-extras cluster.
    if feat_idx is not None and feat_idx in cluster:
        return DiscShape.TV
    # Theatrical feature on a non-season disc wins over short "episode-like"
    # extras (Turbo BD: ~95m feature + bonus shorts + ~61m pack). TVMaze
    # otherwise maps those shorts as a same-named series.
    if (
        not season_label
        and feature is not None
        and feature >= MOVIE_FEATURE_MIN_SEC
        and feat_idx is not None
    ):
        return DiscShape.MOVIE
    if season_label and not movie_outlier:
        return DiscShape.TV
    if movie_outlier and not season_label:
        return DiscShape.MOVIE
    if season_label and movie_outlier:
        if cluster or feature_is_season_play_all(
            scan, feature, season_label=True
        ):
            return DiscShape.TV
        return DiscShape.AMBIGUOUS
    if cluster and not movie_outlier:
        return DiscShape.TV
    if (
        feature is not None
        and feature >= MOVIE_FEATURE_MIN_SEC
        and feat_idx is not None
        and not cluster
    ):
        return DiscShape.MOVIE
    return DiscShape.AMBIGUOUS


def season_from_label(label: str) -> int | None:
    match = _SEASON_LABEL_RE.search(label_words(label))
    if not match:
        return None
    token = match.group(1).casefold()
    if token.isdigit():
        number = int(token)
        return number if number >= 1 else None
    return _SEASON_WORD.get(token)


def season_from_disc_id(disc_id: str) -> int | None:
    """Parse ``show-s2-d1`` / ``show-season-2-disc-1`` / ``show-season-one-disc-two``."""
    match = _DISC_ID_SEASON_RE.search(disc_id or "")
    if not match:
        return None
    token = (match.group("num") or match.group("token") or "").casefold()
    if token.isdigit():
        number = int(token)
        return number if number >= 1 else None
    return _SEASON_WORD.get(token)


def disc_index_from_disc_id(disc_id: str) -> int | None:
    """Parse ``show-s2-d3`` / ``show-season-two-disc-three`` disc index."""
    match = _DISC_ID_DISC_RE.search(disc_id or "")
    if not match:
        return None
    token = (match.group("num") or match.group("token") or "").casefold()
    if token.isdigit():
        number = int(token)
        return number if number >= 1 else None
    return _SEASON_WORD.get(token)


def select_prior_indexes(disc_id: str, stems: list[str], limit: int) -> list[int]:
    """Indexes to keep, in input order, without dropping same-season numbering.

    The cap may still drop extra rows. Numbering rows win over layout rows, and
    when numbering itself exceeds the cap the highest disc indexes stay so a
    later disc is not told to restart at episode 01.
    """
    if limit < 1 or not stems:
        return []
    numbering = [
        index
        for index, stem in enumerate(stems)
        if episode_numbering_season(disc_id, stem)
    ]
    layout = [index for index in range(len(stems)) if index not in set(numbering)]
    if len(numbering) > limit:
        numbering = sorted(
            numbering,
            key=lambda index: (
                disc_index_from_disc_id(stems[index]) is None,
                -(disc_index_from_disc_id(stems[index]) or 0),
                -index,
            ),
        )[:limit]
        keep = set(numbering)
    else:
        keep = set(numbering)
        keep.update(layout[: limit - len(numbering)])
    return [index for index in range(len(stems)) if index in keep]


def episode_numbering_season(disc_id: str, other_slug: str) -> bool:
    """True when ``other_slug`` may continue episode numbers for ``disc_id``.

    A different known season is a layout reference only. Missing season tokens
    stay eligible so priors are not dropped when the id cannot be parsed.
    """
    current = season_from_disc_id(disc_id)
    other = season_from_disc_id(other_slug)
    if current is None or other is None:
        return True
    return current == other


def fetch_movie_hint(
    title_query: str,
    *,
    feature_duration_sec: int | None = None,
) -> MovieMatchHint | None:
    query = " ".join((title_query or "").split())
    if not query or identify.is_generic_disc_name(query):
        return None
    omdb = identify.lookup_omdb_by_title_hint(
        query,
        duration_sec=feature_duration_sec,
        limit=5,
    )
    tmdb = _lookup_tmdb_by_title(query, feature_duration_sec=feature_duration_sec)
    ranked = _rank_movie_hints(omdb, tmdb, feature_duration_sec=feature_duration_sec)
    return ranked[0] if ranked else None


def clear_identification_title(scan: dict[str, Any]) -> str | None:
    """Return bluray/fingerprint title that blocks false ambiguous, else None."""
    ident = scan.get("identification")
    if not isinstance(ident, dict) or ident.get("ambiguous"):
        return None
    for key in ("fingerprint_title", "bluray_title"):
        value = ident.get(key)
        if isinstance(value, str) and value.strip():
            if key == "bluray_title" and identify.is_generic_disc_name(value):
                continue
            return value.strip()
    return None


def clear_title_blocks_ambiguous(scan: dict[str, Any]) -> bool:
    """True when a clear bdmt/fingerprint title means film-collision ambiguous is wrong."""
    return clear_identification_title(scan) is not None


def build_media_match_context(
    scan_json: Path,
    meta_json: Path | None = None,
) -> MediaMatchContext:
    scan = load_scan_dict(scan_json)
    if meta_json is None:
        meta_json = scan_json.with_name(
            scan_json.name.replace(".scan.json", ".meta.json")
        )
    meta = load_meta_dict(meta_json)

    label = disc_label(scan, meta)
    feature = feature_duration_sec(scan, meta)
    shape = classify_disc_shape(scan, meta)
    cluster = tv_episode_cluster(scan)
    feat_idx = feature_title_index(scan, feature)
    notes: list[str] = [f"shape={shape.value}"]

    ident = scan.get("identification") if isinstance(scan.get("identification"), dict) else {}
    fingerprint = ident.get("fingerprint_title") if isinstance(ident, dict) else None
    bluray = ident.get("bluray_title") if isinstance(ident, dict) else None

    ctx = MediaMatchContext(
        shape=shape,
        label=label,
        feature_duration_sec=feature,
        feature_title_index=feat_idx,
        episode_cluster=cluster,
        notes=notes,
    )

    if shape is DiscShape.AMBIGUOUS:
        strong = bool(
            (isinstance(fingerprint, str) and fingerprint.strip())
            or (
                isinstance(bluray, str)
                and bluray.strip()
                and not identify.is_generic_disc_name(bluray)
            )
        )
        if not strong:
            ctx.fail_closed = True
            ctx.fail_reason = (
                "cannot classify disc as TV season vs movie feature from scan "
                "structure; refusing to guess (eject)"
            )
            notes.append("fail_closed")
            return ctx
        notes.append("ambiguous_but_strong_title_hint")
        ctx.movie_hint = _hint_from_recorded_title(
            fingerprint, bluray, allow_generic_bluray=False
        )
        return ctx

    if shape is DiscShape.TV:
        disc_id = scan_json.name.removesuffix(".scan.json")
        season = (
            season_from_label(label)
            or season_from_disc_id(disc_id)
            or 1
        )
        ctx.season = season
        query = tvmaze.show_query_from_disc_name(label) or label
        if query:
            episodes = tvmaze.fetch_season_episode_names(query, season)
            ctx.tv_episodes = episodes
            notes.append(f"tvmaze_episodes={len(episodes)}")
        return ctx

    if shape is DiscShape.MOVIE:
        query = tvmaze.show_query_from_disc_name(label) or label
        hint = fetch_movie_hint(query, feature_duration_sec=feature)
        if hint is None:
            hint = _hint_from_recorded_title(
                fingerprint, bluray, allow_generic_bluray=False
            )
        ctx.movie_hint = hint
        if hint:
            notes.append(f"movie_hint={hint.display()} animated={hint.animated}")
        return ctx

    return ctx


def _hint_from_recorded_title(
    fingerprint: object,
    bluray: object,
    *,
    allow_generic_bluray: bool,
) -> MovieMatchHint | None:
    """Fingerprint wins; otherwise a Blu-ray title already on the scan."""
    if isinstance(fingerprint, str) and fingerprint.strip():
        recorded = fingerprint.strip()
        for known in identify.KNOWN_DISC_FINGERPRINTS:
            if recorded in (known.display(), known.title):
                return MovieMatchHint(
                    title=known.title,
                    year=known.year,
                    animated=known.animated,
                    source="fingerprint",
                )
        return MovieMatchHint(title=recorded, source="fingerprint")
    if not isinstance(bluray, str) or not bluray.strip():
        return None
    if not allow_generic_bluray and identify.is_generic_disc_name(bluray):
        return None
    cleaned = " ".join(bluray.split()).replace(":", " -")
    return MovieMatchHint(title=cleaned, source="bdmt")


def _rank_movie_hints(
    omdb: list[identify.MovieCandidate],
    tmdb: list[MovieMatchHint],
    *,
    feature_duration_sec: int | None,
) -> list[MovieMatchHint]:
    hints: list[MovieMatchHint] = []
    for c in omdb:
        hints.append(
            MovieMatchHint(
                title=c.title,
                year=c.year,
                runtime_min=c.runtime_min,
                animated=_omdb_is_animated(c.external_id),
                source=c.source or "omdb",
                external_id=c.external_id,
            )
        )
    hints.extend(tmdb)
    if not hints:
        return []

    def score(h: MovieMatchHint) -> tuple[int, int, int]:
        runtime_score = 0
        if feature_duration_sec is not None and h.runtime_min is not None:
            delta = abs(h.runtime_min * 60 - feature_duration_sec)
            runtime_score = max(0, 1000 - delta)
        year_score = 1 if h.year else 0
        return (runtime_score, year_score, 1 if h.animated else 0)

    hints.sort(key=score, reverse=True)
    seen: set[str] = set()
    out: list[MovieMatchHint] = []
    for h in hints:
        key = h.display().casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(h)
    return out


def _omdb_is_animated(imdb_id: str) -> bool:
    key = identify.OMDB_API_KEY
    if not key or not imdb_id:
        return False
    params = urllib.parse.urlencode({"apikey": key, "i": imdb_id})
    data = identify._http_get_json(f"https://www.omdbapi.com/?{params}")
    if not isinstance(data, dict) or data.get("Response") == "False":
        return False
    genre = str(data.get("Genre") or "")
    return "animation" in genre.casefold()


def _lookup_tmdb_by_title(
    title_query: str,
    *,
    feature_duration_sec: int | None = None,
    limit: int = 5,
) -> list[MovieMatchHint]:
    key = identify.TMDB_API_KEY
    if not key or not title_query.strip():
        return []
    params = urllib.parse.urlencode(
        {
            "api_key": key,
            "query": title_query.strip(),
            "include_adult": "false",
            "page": 1,
        }
    )
    data = identify._http_get_json(
        f"https://api.themoviedb.org/3/search/movie?{params}"
    )
    if not isinstance(data, dict):
        return []
    out: list[MovieMatchHint] = []
    for row in (data.get("results") or [])[: limit * 2]:
        title = (row.get("title") or row.get("original_title") or "").strip()
        if not title:
            continue
        year = None
        date = row.get("release_date") or ""
        if len(date) >= 4 and date[:4].isdigit():
            year = int(date[:4])
        movie_id = row.get("id")
        runtime_min = None
        animated = _TMDB_ANIMATION_GENRE_ID in (row.get("genre_ids") or [])
        if movie_id is not None and feature_duration_sec is not None:
            detail = identify._http_get_json(
                f"https://api.themoviedb.org/3/movie/{movie_id}?"
                + urllib.parse.urlencode({"api_key": key})
            )
            if isinstance(detail, dict):
                rt = detail.get("runtime")
                if isinstance(rt, int) and not isinstance(rt, bool) and rt > 0:
                    runtime_min = rt
                genres = detail.get("genres") or []
                if any(
                    isinstance(g, dict) and g.get("id") == _TMDB_ANIMATION_GENRE_ID
                    for g in genres
                ):
                    animated = True
            if runtime_min is not None:
                if abs(runtime_min * 60 - feature_duration_sec) > identify.DEFAULT_RUNTIME_TOLERANCE_SEC:
                    continue
        out.append(
            MovieMatchHint(
                title=title,
                year=year,
                runtime_min=runtime_min,
                animated=animated,
                source="tmdb",
                external_id=str(movie_id or ""),
            )
        )
        if len(out) >= limit:
            break
    return out
