"""Deterministic disc shape + catalog lookups for the map tool loop.

Classify from scan structure, then fetch TVMaze (TV) or TMDB/OMDb (movies).
The LLM calls these via OpenRouter tools; it does not invent catalog facts.
Ambiguous shape without a strong title fails closed (eject — no user prompt).
"""

from __future__ import annotations

import itertools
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
_DISC_PACKAGING_RE = re.compile(
    r"\bdisc\s+(\d+|one|two|three|four|five|six|seven|eight|nine|ten)\b",
    re.IGNORECASE,
)
_LABEL_YEAR_RE = re.compile(r"\((?:19|20)\d{2}\)")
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
    # Episode number → seconds already in the season folder. A new title is
    # not that episode when the file duration disagrees.
    library_episode_sec: dict[int, int] = field(default_factory=dict)
    movie_hint: MovieMatchHint | None = None
    notes: list[str] = field(default_factory=list)
    fail_closed: bool = False
    fail_reason: str | None = None
    discdb_assignments: list[dict[str, Any]] = field(default_factory=list)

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
            "discdb_assignments": list(self.discdb_assignments),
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


def has_disc_packaging(label: str) -> bool:
    """True when the label numbers a disc (``Show - Disc 1`` / ``Disc One``)."""
    return bool(_DISC_PACKAGING_RE.search(label_words(label)))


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
    """Title nearest the feature length.

    When two titles are that long and one has a better feature mix, that
    one is the main program. A longer stereo, commentary, or documentary
    playlist loses to the surround or lossless mix.
    """
    if feature_sec is None:
        return None
    near: list[dict[str, Any]] = []
    for row in title_rows(scan):
        if not isinstance(row, dict) or "index" not in row:
            continue
        try:
            int(row["index"])
            dur = int(row.get("duration_sec") or 0)
        except (TypeError, ValueError):
            continue
        if abs(dur - feature_sec) > 60:
            continue
        near.append(row)
    if not near:
        return None
    ranks = [_feature_audio_rank(row) for row in near]
    known = [rank for rank in ranks if rank is not None]
    if len(known) >= 2 and max(known) > min(known):
        best = max(
            near,
            key=lambda row: (
                _feature_audio_rank(row) or (-1, -1, -1),
                -abs(int(row.get("duration_sec") or 0) - feature_sec),
                -int(row["index"]),
            ),
        )
        return int(best["index"])
    closest: tuple[int, int] | None = None
    for row in near:
        idx = int(row["index"])
        delta = abs(int(row.get("duration_sec") or 0) - feature_sec)
        if closest is None or delta < closest[0]:
            closest = (delta, idx)
    return closest[1] if closest else None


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
# A single title belongs to a slot only inside this distance of the full
# catalog length or the commercial cut. Twelve minutes keeps a 57-minute
# HBO episode on a 60-minute slot and rejects a 29-minute extra.
_MATCH_SLACK_SEC = 12 * 60
# Disc order stands when a later slot is only a few minutes closer. A
# 58-minute episode is still not a 68-minute pilot.
_EARLY_MARGIN_SEC = 6 * 60
# A library file and the title it came from agree to about a second.
_PRESENT_MATCH_SEC = 3


def _duration_fits_slot(duration_sec: int, runtime_min: int) -> bool:
    """True when a title can be one episode of this catalog slot."""
    if runtime_min <= 0:
        return False
    floor = runtime_min * 20  # one third of the slot
    ceiling = runtime_min * 60 + _SLOT_CEILING_SLACK_SEC
    return floor <= duration_sec <= ceiling


# Commentary, documentary, and non-program mixes are not the feature.
_NON_FEATURE_RE = re.compile(
    r"commentary|documentary|descriptive|isolated(?:\s+score)?|"
    r"music\s*(?:&|and)\s*effects",
    re.IGNORECASE,
)
_LOSSLESS_RE = re.compile(r"truehd|dts-hd|dts hd|flac|lpcm|pcm|mlp", re.IGNORECASE)


def _is_non_feature_name(name: str) -> bool:
    return bool(_NON_FEATURE_RE.search(name))


def _channels_from_name(name: str) -> int:
    folded = name.casefold()
    if "7.1" in folded or "atmos" in folded:
        return 8
    if "5.1" in folded or "surround" in folded:
        return 6
    if "stereo" in folded:
        return 2
    if "mono" in folded:
        return 1
    return 0


def _feature_audio_rank(row: dict[str, Any]) -> tuple[int, int, int] | None:
    """Best feature mix on this title: channels, lossless, then bitrate.

    ``None`` means the scan did not list audio. ``(0, 0, 0)`` means every
    listed mix is commentary, documentary, or otherwise not the program.
    """
    audio = row.get("audio")
    if not isinstance(audio, list) or not audio:
        return None
    best: tuple[int, int, int] | None = None
    saw = False
    for item in audio:
        if not isinstance(item, dict):
            continue
        saw = True
        name = str(item.get("name") or "")
        if _is_non_feature_name(name):
            continue
        channels = item.get("channels")
        if not isinstance(channels, int) or isinstance(channels, bool) or channels <= 0:
            channels = _channels_from_name(name)
        bitrate = item.get("bitrate_kbps")
        if not isinstance(bitrate, int) or isinstance(bitrate, bool) or bitrate <= 0:
            bitrate = 0
        codec = str(item.get("codec") or "")
        lossless = 1 if _LOSSLESS_RE.search(codec) or _LOSSLESS_RE.search(name) else 0
        rank = (int(channels), lossless, int(bitrate))
        if best is None or rank > best:
            best = rank
    if not saw:
        return None
    return best if best is not None else (0, 0, 0)


def _non_feature_title(row: dict[str, Any]) -> bool:
    """True when the playlist or every audio stream is commentary/documentary."""
    title = str(row.get("name") or "")
    if title and _is_non_feature_name(title):
        return True
    audio = row.get("audio")
    if not isinstance(audio, list) or not audio:
        return False
    names = [
        str(item.get("name") or "")
        for item in audio
        if isinstance(item, dict)
    ]
    return bool(names) and all(_is_non_feature_name(name) for name in names)


def _title_size_bytes(row: dict[str, Any]) -> int:
    try:
        return int(row.get("size_bytes") or 0)
    except (TypeError, ValueError):
        return 0


def _same_cut(row: dict[str, Any], other: dict[str, Any]) -> bool:
    """True when two titles are copies of one program, not two episodes.

    Fringe commentary playlists match the feature duration *and* byte size.
    Another episode at the same runtime has a different size.
    """
    try:
        dur = int(row.get("duration_sec") or 0)
        other_dur = int(other.get("duration_sec") or 0)
    except (TypeError, ValueError):
        return False
    if abs(other_dur - dur) > _PRESENT_MATCH_SEC:
        return False
    left = _title_size_bytes(row)
    right = _title_size_bytes(other)
    if left > 0 and right > 0:
        return left == right
    return True


def weaker_mix_twin_index(
    row: dict[str, Any], rows: list[dict[str, Any]]
) -> int | None:
    """Index of a same-length title with a strictly better feature mix.

    MakeMKV often labels commentary ``DD`` with 2 channels. That copy is
    not the episode when a surround or lossless twin exists.
    """
    rank = _feature_audio_rank(row)
    if rank is None:
        return None
    try:
        idx = int(row["index"])
    except (KeyError, TypeError, ValueError):
        return None
    best: tuple[tuple[int, int, int], int] | None = None
    for other in rows:
        if not isinstance(other, dict) or "index" not in other:
            continue
        try:
            other_idx = int(other["index"])
        except (TypeError, ValueError):
            continue
        if other_idx == idx or not _same_cut(row, other):
            continue
        if _non_feature_title(other):
            continue
        other_rank = _feature_audio_rank(other)
        if other_rank is None or other_rank <= rank:
            continue
        if best is None or other_rank > best[0] or (
            other_rank == best[0] and other_idx < best[1]
        ):
            best = (other_rank, other_idx)
    return best[1] if best else None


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
    *,
    cuts: list[float] | None = None,
) -> dict[str, Any]:
    parts = [
        {"episode": number, "title": name, "runtime_min": runtime_min}
        for number, name, runtime_min in chosen
    ]
    if cuts is None:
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


def overlay_still_identities(
    assigned: list[dict[str, Any]],
    still_ids: dict[int, int],
    episodes: list[tuple],
) -> list[dict[str, Any]]:
    """Move a title onto the episode its still matched. Drop the old holder."""
    from ripknife.tvmaze import episode_fields

    if not still_ids:
        return assigned
    names: dict[int, tuple[str, int]] = {}
    for episode in episodes:
        number, name, runtime = episode_fields(episode)
        names[number] = (name, int(runtime or 0))
    claimed_eps = set(still_ids.values())
    claimed_idx = set(still_ids)
    out: list[dict[str, Any]] = []
    by_index: dict[int, dict[str, Any]] = {}
    for row in assigned:
        try:
            idx = int(row["index"])
        except (KeyError, TypeError, ValueError):
            continue
        by_index[idx] = row
        ep = int(row.get("episode") or 0)
        if idx in claimed_idx or ep in claimed_eps:
            continue
        out.append(row)
    for idx, number in still_ids.items():
        meta = names.get(number)
        if meta is None:
            continue
        name, runtime = meta
        prior = by_index.get(idx)
        duration = int(prior["duration_sec"]) if prior else 0
        out.append(_assignment_row(idx, duration, [(number, name, runtime)]))
    out.sort(key=lambda row: int(row["index"]))
    return out


def still_ids_for_unused(
    stills_dir: Path,
    unused: list[tuple],
    *,
    verify: Any | None = None,
    assigned: list[dict[str, Any]] | None = None,
) -> dict[int, int]:
    """Title index → episode number when exactly one still keeps that unused name."""
    from ripknife.tvmaze import episode_fields

    if verify is None:
        from ripknife import llm

        if not str(__import__("os").environ.get("OPENROUTER_API_KEY") or "").strip():
            return {}
        verify = llm.verify_episode_still
    if not stills_dir.is_dir():
        return {}
    unused_nums = {episode_fields(episode)[0] for episode in unused}
    locked: dict[int, int] = {}
    for row in assigned or []:
        try:
            idx = int(row["index"])
            ep = int(row.get("episode") or 0)
        except (KeyError, TypeError, ValueError):
            continue
        if ep in unused_nums:
            locked[idx] = ep
    stills: dict[int, bytes] = {}
    for path in stills_dir.glob("*.jpg"):
        if not path.stem.isdigit():
            continue
        try:
            jpeg = path.read_bytes()
        except OSError:
            continue
        if len(jpeg) < 4 or jpeg[:2] != b"\xff\xd8":
            continue
        stills[int(path.stem)] = jpeg
    found: dict[int, int] = {}

    def _keep(name: str, jpeg: bytes) -> bool:
        try:
            return verify(name, jpeg) == "keep"
        except (OSError, TimeoutError, ValueError, TypeError):
            return False

    for episode in unused:
        number, name, _runtime = episode_fields(episode)
        hits = [
            idx
            for idx, jpeg in stills.items()
            if idx not in found
            and locked.get(idx, number) == number
            and _keep(name, jpeg)
        ]
        if len(hits) == 1:
            found[hits[0]] = number
    return found


def _mixed_span_count(
    duration_sec: int,
    episodes: list[tuple[int, str, int]],
) -> int:
    """How many catalog episodes, in order, this title holds.

    Lengths may differ. A pilot plus hour-long episodes still matches when
    their program lengths add up to the file.
    """
    if not episodes:
        return 0
    acc = 0
    matched = 0
    for count, episode in enumerate(episodes, start=1):
        acc += _typical_program_sec(int(episode[2]))
        slack = 120 * count
        if abs(duration_sec - acc) <= slack:
            matched = count
        if acc > duration_sec + slack:
            break
    return matched


def _scaled_cuts(duration_sec: int, pieces: list[int]) -> list[float]:
    total = sum(pieces)
    if total <= 0 or len(pieces) < 2:
        return []
    scale = duration_sec / total
    acc = 0.0
    cuts: list[float] = []
    for piece in pieces[:-1]:
        acc += piece * scale
        cuts.append(round(acc, 1))
    return cuts


def _piece_lengths(
    episodes: list[tuple[int, str, int]],
    copies: list[dict[str, Any]],
) -> list[int]:
    """Program length of each episode inside a combined title.

    A separate copy of an episode supplies its real duration. The rest use
    the catalog program length.
    """
    unused = list(copies)
    pieces: list[int] = []
    for episode in episodes:
        typical = _typical_program_sec(int(episode[2]))
        fits = [
            row
            for row in unused
            if _duration_fits_slot(int(row.get("duration_sec") or 0), int(episode[2]))
        ]
        if not fits:
            pieces.append(typical)
            continue
        chosen = min(
            fits,
            key=lambda row: abs(int(row.get("duration_sec") or 0) - typical),
        )
        unused.remove(chosen)
        pieces.append(int(chosen.get("duration_sec") or typical))
    return pieces


def _span_row(
    source: dict[str, Any],
    episodes: list[tuple[int, str, int]],
    copies: list[dict[str, Any]],
) -> dict[str, Any]:
    duration = int(source.get("duration_sec") or 0)
    return _assignment_row(
        int(source["index"]),
        duration,
        episodes,
        cuts=_scaled_cuts(duration, _piece_lengths(episodes, copies)),
    )


def catalog_runtimes_incomplete(episodes: list[tuple]) -> bool:
    """True when a catalog row has no runtime.

    Assignment cannot drop that row without renumbering the ones after it.
    Callers leave the map unenforced instead of stopping.
    """
    from ripknife.tvmaze import episode_fields

    return any(episode_fields(episode)[2] is None for episode in episodes)


def episode_title_assignment(
    scan: dict[str, Any],
    episodes: list[tuple],
    present: dict[int, int] | None = None,
    preferred_nums: set[int] | None = None,
    skip_indices: set[int] | None = None,
) -> list[dict[str, Any]]:
    """Pair episode-length titles with catalog episodes.

    TVMaze stores the broadcast slot. Fringe's pilot is 120 there and about
    82 minutes on the disc, so a title that misses the full slot can match
    the commercial cut. Disc order wins when every title still fits the
    earliest episode run. A file already in the season blocks a different
    title from taking that episode. When every slot is the same, keep disc
    order and episode order.

    A combined title wins when it is the only copy of those episodes, or
    when its feature mix is better than the separate titles. Stereo,
    commentary, and documentary copies of a surround play-all are skipped
    and the play-all is split.
    """
    from ripknife.tvmaze import episode_fields

    parsed = [episode_fields(episode) for episode in episodes]
    if not parsed or any(episode[2] is None for episode in parsed):
        # A missing runtime is still that episode. Dropping it shifts every
        # later title onto the wrong number, so do not enforce a map.
        return []
    feature = feature_duration_sec(scan)
    feat_idx = feature_title_index(scan, feature) if feature is not None else None
    measured: list[tuple[int, int, int]] = []
    kept: list[dict[str, Any]] = []
    for row in title_rows(scan):
        if not isinstance(row, dict) or "index" not in row:
            continue
        try:
            idx = int(row["index"])
            dur = int(row.get("duration_sec") or 0)
            size = int(row.get("size_bytes") or 0)
        except (TypeError, ValueError):
            continue
        if skip_indices and idx in skip_indices:
            continue
        if dur < _MIN_EPISODE_SEC:
            continue
        if _non_feature_title(row):
            continue
        if weaker_mix_twin_index(row, title_rows(scan)) is not None:
            continue
        measured.append((idx, dur, size))
        kept.append(row)
    if not measured:
        return []
    ordered_eps = sorted(parsed, key=lambda episode: episode[0])
    preferred = _play_all_with_better_mix(ordered_eps, kept, present)
    if preferred is not None:
        return preferred
    held = present or {}
    leftover_eps = [episode for episode in ordered_eps if episode[0] not in held]
    hour_titles = [
        item
        for item in measured
        if any(_match_cost(item[1], int(episode[2])) is not None for episode in ordered_eps)
    ]
    nums = [episode[0] for episode in leftover_eps]
    gappy = bool(nums) and nums != list(range(nums[0], nums[0] + len(nums)))
    if gappy:
        window = _best_single_window(
            ordered_eps, len(hour_titles), held, preferred=preferred_nums
        )
        if window is not None:
            leftover_eps = window
            if preferred_nums:
                pinned = _assign_by_runtime(
                    leftover_eps,
                    measured,
                    feat_idx,
                    feature,
                    present,
                    honor_held=False,
                )
                if pinned:
                    return pinned
    assigned = _assign_by_runtime(
        leftover_eps if leftover_eps else ordered_eps,
        measured,
        feat_idx,
        feature,
        present,
    )
    if assigned:
        return assigned
    return _assign_by_runtime(ordered_eps, measured, feat_idx, feature, present)


def _titles_inside(
    duration_sec: int,
    episodes: list[tuple[int, str, int]],
    rows: list[dict[str, Any]],
    source_index: int,
) -> list[dict[str, Any]]:
    """Episode-length titles covered by a combined file, excluding copies of it."""
    covered: list[dict[str, Any]] = []
    for row in rows:
        if int(row["index"]) == source_index:
            continue
        dur = int(row.get("duration_sec") or 0)
        if abs(dur - duration_sec) <= 60:
            continue
        if any(_duration_fits_slot(dur, int(episode[2])) for episode in episodes):
            covered.append(row)
    return covered


def _play_all_episode_window(
    duration_sec: int,
    episodes: list[tuple[int, str, int]],
    present: dict[int, int] | None,
) -> list[tuple[int, str, int]] | None:
    """Contiguous catalog span that fills this play-all.

    Prefix matching would always take 01-N. A later disc whose play-all is
    the unused tail (19-26 after 01-23 on the share) must win.
    """
    windows: list[list[tuple[int, str, int]]] = []
    for start in range(len(episodes)):
        span = _mixed_span_count(duration_sec, episodes[start:])
        if span >= 2:
            windows.append(episodes[start : start + span])
    if not windows:
        return None
    held = present or {}

    def score(window: list[tuple[int, str, int]]) -> tuple[int, int]:
        new = sum(1 for episode in window if episode[0] not in held)
        return (new, window[0][0])

    return max(windows, key=score)


def _best_single_window(
    episodes: list[tuple[int, str, int]],
    count: int,
    present: dict[int, int] | None,
    preferred: set[int] | None = None,
) -> list[tuple[int, str, int]] | None:
    """Contiguous catalog span of ``count`` slots with the most unused numbers.

    Later starts win a tie so a remake disc maps 19-23, not 10 plus 18-20.
    When ``preferred`` is this disc's prior episode numbers, that window wins
    even if a later disc has more missing files.
    """
    if count < 2 or len(episodes) < count:
        return None
    held = present or {}
    want = preferred or set()
    windows = [episodes[start : start + count] for start in range(len(episodes) - count + 1)]

    def score(window: list[tuple[int, str, int]]) -> tuple[int, int, int]:
        nums = [episode[0] for episode in window]
        overlap = sum(1 for number in nums if number in want)
        new = sum(1 for number in nums if number not in held)
        return (overlap, new, nums[0])

    best = max(windows, key=score)
    if score(best)[1] < 1 and not want:
        return None
    if score(best)[1] < 1 and score(best)[0] < 1:
        return None
    return best


def _play_all_tail(
    episodes: list[tuple[int, str, int]],
    covered: list[tuple[int, str, int]],
    present: dict[int, int] | None,
) -> list[tuple[int, str, int]]:
    """Catalog rows this play-all did not cover, excluding already-held numbers."""
    covered_nums = {episode[0] for episode in covered}
    held = present or {}
    return [
        episode
        for episode in episodes
        if episode[0] not in covered_nums and episode[0] not in held
    ]


def _play_all_with_better_mix(
    episodes: list[tuple[int, str, int]],
    rows: list[dict[str, Any]],
    present: dict[int, int] | None = None,
) -> list[dict[str, Any]] | None:
    """Split a combined title when it holds the feature mix.

    Separate titles that already carry that mix stay. A combined title with
    no separate episode titles is still the source. Stereo or commentary
    copies lose to a surround or lossless play-all.
    """
    if not rows:
        return None
    longest = max(
        rows,
        key=lambda row: (int(row.get("duration_sec") or 0), -int(row["index"])),
    )
    duration = int(longest.get("duration_sec") or 0)
    covered_eps = _play_all_episode_window(duration, episodes, present)
    if covered_eps is None:
        return None
    copies = _titles_inside(duration, covered_eps, rows, int(longest["index"]))
    if copies:
        long_rank = _feature_audio_rank(longest)
        if long_rank is None:
            return None
        copy_ranks = [_feature_audio_rank(row) for row in copies]
        if any(rank is None or rank >= long_rank for rank in copy_ranks):
            return None
    used = {int(longest["index"])} | {int(row["index"]) for row in copies}
    assigned = [_span_row(longest, covered_eps, copies)]
    leftover = [row for row in rows if int(row["index"]) not in used]
    tail = _play_all_tail(episodes, covered_eps, present)
    if leftover and tail:
        measured = [
            (
                int(row["index"]),
                int(row.get("duration_sec") or 0),
                int(row.get("size_bytes") or 0),
            )
            for row in leftover
        ]
        assigned.extend(_assign_by_runtime(tail, measured, None, None, present))
    return assigned


def _assign_by_runtime(
    episodes: list[tuple[int, str, int]],
    measured: list[tuple[int, int, int]],
    feat_idx: int | None,
    _feature: int | None,
    present: dict[int, int] | None = None,
    honor_held: bool = True,
) -> list[dict[str, Any]]:
    if not measured or not episodes:
        return []
    measured = _without_short_commercial_outliers(measured, episodes)
    if not measured:
        return []
    if len({episode[2] for episode in episodes}) == 1:
        # Equal catalog slots still differ on disc. Files already saved for
        # earlier episodes push this disc onto the later run. A joined
        # playlist, or a set of short episodes the catalog calls an hour,
        # stays on the even split.
        spans = any(
            _mixed_span_count(duration, episodes) >= 2
            for _index, duration, _size in measured
        )
        one_slot = all(
            any(
                _match_cost(duration, int(episode[2])) is not None
                for episode in episodes
            )
            for _index, duration, _size in measured
        )
        if honor_held and present and one_slot and not spans:
            unique = _drop_duplicate_sizes(measured)
            return _assign_uneven_slots(
                episodes,
                [(index, duration) for index, duration, _size in unique],
                present,
            )
        return _assign_even_episodes(episodes, measured)
    play_all: tuple[int, int] | None = None
    if feat_idx is not None:
        for idx, dur, _size in measured:
            if idx == feat_idx and _mixed_span_count(dur, episodes) >= 2:
                play_all = (idx, dur)
                break
    singles = [
        (idx, dur)
        for idx, dur, _size in measured
        if play_all is None or (idx != play_all[0] and abs(dur - play_all[1]) > 60)
    ]
    return _assign_uneven_slots(episodes, singles, present)


def _fits_full_slot(duration_sec: int, runtime_min: int) -> bool:
    """True when the title is within slack of the full catalog length."""
    if runtime_min <= 0:
        return False
    return abs(duration_sec - runtime_min * 60) <= _MATCH_SLACK_SEC


def _match_cost(duration_sec: int, runtime_min: int) -> int | None:
    """Seconds from the catalog length.

    The commercial cut is the fallback for a title that misses the full slot,
    such as a network hour listed as 60 and stored at about 50. A title that
    reaches the full slot keeps that distance, so a 50-minute episode is not
    treated as a perfect 60-minute commercial cut.
    """
    if _fits_full_slot(duration_sec, runtime_min):
        return abs(duration_sec - runtime_min * 60)
    commercial = abs(duration_sec - _typical_program_sec(runtime_min))
    if commercial <= _MATCH_SLACK_SEC:
        return commercial
    return None


def _without_short_commercial_outliers(
    measured: list[tuple[int, int, int]],
    episodes: list[tuple[int, str, int]],
) -> list[tuple[int, int, int]]:
    """Drop a short extra beside titles that already fit the episode slots.

    A 20-minute bonus is one third of a 60-minute catalog slot, so the
    equal-runtime path counted it as an episode. A 27-minute bonus also
    sits near the commercial length of a 42-minute episode. Leave those
    out when the other titles already match the catalog. A long pilot
    stays, and so does a disc of short episodes the catalog calls an hour.
    """
    full: list[tuple[int, int, int]] = []
    commercial: list[tuple[int, int, int]] = []
    miss: list[tuple[int, int, int]] = []
    for item in measured:
        duration = item[1]
        if any(_fits_full_slot(duration, int(episode[2])) for episode in episodes):
            full.append(item)
        elif any(
            _match_cost(duration, int(episode[2])) is not None for episode in episodes
        ):
            commercial.append(item)
        else:
            miss.append(item)
    if len(full) >= 2 and len(full) > len(commercial) + len(miss):
        cluster = full
    elif len(full) + len(commercial) >= 2 and len(full) + len(commercial) > len(miss):
        cluster = full + commercial
    else:
        return measured
    floor = min(item[1] for item in cluster)
    cluster_ids = {item[0] for item in cluster}
    drop = {
        item[0]
        for item in measured
        if item[0] not in cluster_ids and floor - item[1] > _MATCH_SLACK_SEC
    }
    if not drop:
        return measured
    return [item for item in measured if item[0] not in drop]


def _drop_duplicate_sizes(
    measured: list[tuple[int, int, int]],
) -> list[tuple[int, int, int]]:
    """Keep the first title of a repeated byte size. A later copy is the same file."""
    seen: set[int] = set()
    unique: list[tuple[int, int, int]] = []
    for item in sorted(measured, key=lambda row: row[0]):
        size = item[2]
        if size > 0 and size in seen:
            continue
        if size > 0:
            seen.add(size)
        unique.append(item)
    return unique


def _best_fit(
    duration_sec: int, episodes: list[tuple[int, str, int]]
) -> int | None:
    costs = [
        cost
        for episode in episodes
        if (cost := _match_cost(duration_sec, int(episode[2]))) is not None
    ]
    if not costs:
        return None
    return min(costs)


def _present_matches(duration_sec: int, episode: int, present: dict[int, int]) -> bool:
    """True when this title can take an episode that already has a file."""
    have = present.get(episode)
    if have is None:
        return True
    return abs(duration_sec - have) <= _PRESENT_MATCH_SEC


def _pairs_keep_disc_order(
    pairs: list[tuple[tuple[int, int], tuple[int, str, int]]],
    episodes: list[tuple[int, str, int]],
    present: dict[int, int],
) -> bool:
    """True when each title fits its episode and no other slot is much closer."""
    for title, episode in pairs:
        cost = _match_cost(title[1], int(episode[2]))
        best = _best_fit(title[1], episodes)
        if (
            cost is None
            or best is None
            or not _present_matches(title[1], int(episode[0]), present)
            or cost - best > _EARLY_MARGIN_SEC
        ):
            return False
    return True


def _window_assignment(
    titles: list[tuple[int, int]],
    window: list[tuple[int, str, int]],
    present: dict[int, int],
) -> tuple[int, int, list[tuple[tuple[int, int], tuple[int, str, int]]]] | None:
    """Best pairing of these titles onto one episode window.

    Disc order wins a cost tie. ``None`` when a title fits no episode there
    or would replace a library file of a different length.
    """
    ordered = sorted(titles, key=lambda item: item[0])
    count = len(ordered)
    best_key: tuple[int, int] | None = None
    best_pairs: list[tuple[tuple[int, int], tuple[int, str, int]]] | None = None
    for perm in itertools.permutations(range(count)):
        total = 0
        valid = True
        for slot, title_pos in enumerate(perm):
            title = ordered[title_pos]
            episode = window[slot]
            cost = _match_cost(title[1], int(episode[2]))
            if cost is None or not _present_matches(title[1], int(episode[0]), present):
                valid = False
                break
            total += cost
        if not valid:
            continue
        disorder = sum(abs(perm[slot] - slot) for slot in range(count))
        key = (total, disorder)
        if best_key is None or key < best_key:
            best_key = key
            best_pairs = [(ordered[perm[slot]], window[slot]) for slot in range(count)]
    if best_key is None or best_pairs is None:
        return None
    return best_key[0], best_key[1], best_pairs


def _assign_uneven_slots(
    episodes: list[tuple[int, str, int]],
    titles: list[tuple[int, int]],
    present: dict[int, int] | None = None,
) -> list[dict[str, Any]]:
    """Pair each title with the episode length it is.

    The run is the earliest contiguous catalog window those lengths fit in
    disc order. A later window wins only when a title misses that run by
    more than a few minutes, or the file already saved for an episode is a
    different length. A mixed-length play-all stays out.
    """
    if not titles or not episodes:
        return []
    saved = present or {}
    usable = [
        item
        for item in titles
        if any(
            _match_cost(item[1], int(episode[2])) is not None for episode in episodes
        )
    ]
    if not usable:
        return []
    ordered = sorted(episodes, key=lambda episode: episode[0])
    count = len(usable)
    ordered_titles = sorted(usable, key=lambda item: item[0])
    fallback_key: tuple[int, int, int] | None = None
    fallback: list[tuple[tuple[int, int], tuple[int, str, int]]] | None = None
    chosen: list[tuple[tuple[int, int], tuple[int, str, int]]] | None = None
    for start in range(len(ordered) - count + 1):
        window = ordered[start : start + count]
        if int(window[-1][0]) - int(window[0][0]) != count - 1:
            continue
        placed = _window_assignment(usable, window, saved)
        if placed is None:
            continue
        cost, disorder, pairs = placed
        key = (cost, int(window[0][0]), disorder)
        if fallback_key is None or key < fallback_key:
            fallback_key = key
            fallback = pairs
        identity = list(zip(ordered_titles, window))
        if _pairs_keep_disc_order(identity, ordered, saved):
            chosen = identity
            break
        if _pairs_keep_disc_order(pairs, ordered, saved):
            chosen = pairs
            break
    if chosen is None:
        chosen = fallback
    if chosen is None:
        return []
    assigned = [
        _assignment_row(title[0], title[1], [episode]) for title, episode in chosen
    ]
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


def leftover_disc_is_set_film(
    scan: dict[str, Any],
    meta: dict[str, Any] | None,
    *,
    unused: list[int],
    catalog_count: int,
    feature: int | None,
    cluster: tuple[int, ...],
) -> bool:
    """True when a complete season's leftover Disc N title is the set's films.

    Catalog completeness alone is not enough: an episode play-all or cluster
    on a later disc stays TV even if the NAS listing looks full.
    """
    if catalog_count < 6 or unused:
        return False
    if cluster or feature_is_episode_play_all(scan, feature, cluster):
        return False
    if not has_movie_feature_outlier(scan, meta):
        return False
    # A lone multi-hour playlist (season discs 1–4) is still TV, not the films.
    feature_sec = feature or 0
    others = [
        int(row.get("duration_sec") or 0)
        for row in title_rows(scan)
        if isinstance(row, dict)
        and abs(int(row.get("duration_sec") or 0) - feature_sec) > 60
    ]
    return bool(others)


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
        if (
            hint is None
            and not (isinstance(fingerprint, str) and fingerprint.strip())
            and has_disc_packaging(label)
            and query
            and feature is not None
            and feature >= 2 * 3600
            and _LABEL_YEAR_RE.search(label) is None
        ):
            disc_id = scan_json.name.removesuffix(".scan.json")
            season = (
                season_from_label(label)
                or season_from_disc_id(disc_id)
                or 1
            )
            try:
                episodes = tvmaze.fetch_season_episode_names(query, season)
            except (OSError, TimeoutError, ValueError, TypeError):
                episodes = []
            if len(episodes) >= 6:
                notes = [n for n in notes if not n.startswith("shape=")]
                notes.insert(0, "shape=tv")
                notes.append(f"tvmaze_episodes={len(episodes)}")
                return MediaMatchContext(
                    shape=DiscShape.TV,
                    label=label,
                    feature_duration_sec=feature,
                    feature_title_index=feat_idx,
                    episode_cluster=cluster,
                    season=season,
                    tv_episodes=episodes,
                    notes=notes,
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
