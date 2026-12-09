"""Pydantic models for YAML rip manifests."""

from __future__ import annotations

import re
from enum import Enum
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ripknife.identify import is_generic_disc_name
from ripknife.paths import DEFAULT_DEVICE


class Kind(str, Enum):
    TV_DISC = "tv_disc"
    MOVIE = "movie"


class SkipEntry(BaseModel):
    makemkv_title: int
    reason: str = ""

    @model_validator(mode="before")
    @classmethod
    def index_is_makemkv_title(cls, value: object) -> object:
        """Scan titles use ``index``. A map reply may copy that key onto a skip."""
        if not isinstance(value, dict) or "makemkv_title" in value or "index" not in value:
            return value
        return {**value, "makemkv_title": value["index"]}


class SplitOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    episode: str
    title: str


class SplitConfig(BaseModel):
    at_seconds: float | None = None
    cuts: list[float] | None = None
    outputs: list[SplitOutput]

    def boundaries(self) -> list[float]:
        """Cut points, one before each episode after the first."""
        if self.cuts:
            return list(self.cuts)
        if self.at_seconds is not None:
            return [self.at_seconds]
        return []

    @model_validator(mode="after")
    def cuts_match_outputs(self) -> SplitConfig:
        if len(self.outputs) < 2:
            raise ValueError("split.outputs must contain at least 2 episodes")
        bounds = self.boundaries()
        if len(bounds) != len(self.outputs) - 1:
            raise ValueError("split needs one cut before each episode after the first")
        if any(bound <= 0 for bound in bounds) or bounds != sorted(bounds):
            raise ValueError("split cuts must increase")
        return self


class ExtractChapterConfig(BaseModel):
    chapter_index: int = Field(
        ge=0, description="0-based ffprobe chapter start index (inclusive)"
    )
    chapter_end: int | None = Field(
        default=None,
        ge=0,
        description=(
            "0-based ffprobe chapter end index (inclusive). "
            "Omit for a single chapter; set for multi-chapter episodes from play-all. "
            "Must be < chapter count (last valid index is count-1), never equal to count."
        ),
    )

    @model_validator(mode="after")
    def chapter_end_ge_start(self) -> ExtractChapterConfig:
        if self.chapter_end is not None and self.chapter_end < self.chapter_index:
            raise ValueError("extract_chapter.chapter_end must be >= chapter_index")
        return self


class TvTrack(BaseModel):
    model_config = ConfigDict(extra="forbid")

    slot: int = Field(ge=1)
    makemkv_title: int = Field(ge=0)
    episode: str | None = None
    title: str | None = None
    season: int | None = Field(
        default=None,
        ge=1,
        description="Override meta.season for this track (output path and NAS subdir)",
    )
    split: SplitConfig | None = None
    extract_chapter: ExtractChapterConfig | None = None

    @model_validator(mode="after")
    def validate_track_mode(self) -> TvTrack:
        modes = [self.split is not None, self.extract_chapter is not None]
        if sum(modes) > 1:
            raise ValueError("track cannot combine split and extract_chapter")
        if self.split:
            if self.episode or self.title:
                raise ValueError("split tracks must not set episode/title on parent")
            return self
        if self.extract_chapter:
            if not self.episode or not self.title:
                raise ValueError("extract_chapter tracks require episode and title")
            return self
        if not self.episode or not self.title:
            raise ValueError("direct rip tracks require episode and title")
        return self


class MetaBase(BaseModel):
    id: str = Field(min_length=1)
    device: str = DEFAULT_DEVICE
    minlength: int = Field(default=300, ge=0)
    disc_name: str | None = Field(
        default=None,
        description="Expected MakeMKV disc name for watcher verification",
    )


class TvMeta(MetaBase):
    show: str = Field(min_length=1)
    season: int = Field(ge=1)
    min_episode_sec: int | None = Field(
        default=None,
        ge=0,
        description=(
            "Minimum duration for a standalone TV track during title validation. "
            "Default (when omitted) is 480s (~8 min). Set lower for theatrical "
            "cartoon shorts (~6–8 min), e.g. 360."
        ),
    )


class MovieMeta(MetaBase):
    title: str = Field(min_length=1)
    disc_pattern: str | None = None
    part: int | None = Field(
        default=None,
        ge=1,
        description="1-based disc part number for multi-disc movies (used with stitch)",
    )


class OutputConfig(BaseModel):
    season_dir: str | None = None
    dir: str | None = None
    filename: str | None = None
    edition: str | None = Field(
        default=None,
        description=(
            "Plex edition label (e.g. Extended Edition, Director's Cut). "
            "When set, movie filenames become Title (Year) {edition-<label>}.mkv"
        ),
    )
    log_file: str | None = Field(
        default=None,
        description=(
            "Deprecated and ignored. Rips append to logs/rip.log (see logging_setup). "
            "Remove from manifests; field kept for backward-compatible parsing only."
        ),
    )

    @field_validator("edition")
    @classmethod
    def empty_edition_is_none(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None


class PlexConfig(BaseModel):
    """Optional Plex match hints written to the NAS show folder."""

    model_config = ConfigDict(extra="forbid")

    local: bool = Field(
        default=False,
        description=(
            "Write a show-folder .plexmatch with title/year only (no tvdb/tmdb/imdb). "
            "Use for curated shorts collections that must not bind TheTVDB numbering."
        ),
    )
    title: str | None = Field(
        default=None,
        description="Override meta.show in .plexmatch (defaults to meta.show)",
    )
    year: int | None = Field(
        default=None,
        ge=1900,
        le=2100,
        description="Series year hint for a curated shorts collection",
    )


class NasConfig(BaseModel):
    share: str | None = Field(
        default=None,
        description=(
            "Library destination path. Cartoons/anime/any animation → "
            "/path/to/library/Anime/<Show> (series) or /path/to/library/Anime/Movies "
            "(animated features). "
            "Live-action TV → /path/to/library/Shows/<Show>. Live-action films → "
            "/path/to/library/Movies. Null or omitted uses paths.NAS_SHARE for tv_disc "
            "or paths.MOVIES_NAS when nas.movies is true. Set the real roots in "
            "the personal config dir (site.env) or RIPKNIFE_* env vars."
        ),
    )
    movies: bool = False
    subdir: str = ""


class PostConfig(BaseModel):
    eject: bool = True
    copy_to_nas: bool = True
    delete_local_after_nas: bool = Field(
        default=False,
        description=(
            "Remove local MKV after verified NAS copy (size match). "
            "Override globally with RIPKNIFE_DELETE_LOCAL_AFTER_NAS=1."
        ),
    )


class MonitorConfig(BaseModel):
    stall_timeout_sec: int = Field(default=900, ge=60)
    open_timeout_sec: int = Field(default=600, ge=60)
    on_stall: Literal["exit", "warn"] = "exit"


class RetryConfig(BaseModel):
    """Extra attempts after first failure before user intervention is required.

    Default ``count=1`` means 1 retry = **2 total attempts** (initial + 1 retry).
    TV: per-slot exhaustion logs an alert and continues remaining episodes.
    Movies: exhaustion still fails the whole rip (and may eject the disc).
    """

    count: int = Field(
        default=1,
        ge=0,
        description="Retries after first failure (1 = 2 total attempts) for disc open / title rip",
    )
    delay_sec: float = Field(default=30.0, ge=0, description="Seconds to wait before retry")
    stall_retry: bool = Field(
        default=True,
        description="Retry the same title after a rip stall timeout (uses retry.count)",
    )
    nas_retries: int = Field(
        default=1,
        ge=0,
        description="Extra rsync attempts after first NAS copy failure",
    )


class StreamDefaultsConfig(BaseModel):
    """MakeMKV stream selection and MKV default track flags."""

    audio_default: str | None = Field(
        default=None,
        description="ISO 639-2 language code for default audio track (e.g. jpn, eng)",
    )
    subtitle_default: str | None = Field(
        default=None,
        description=(
            "ISO 639-2 language code for default subtitle track (e.g. eng). "
            "Omit or null with audio_default to clear/disable subtitle default disposition."
        ),
    )
    keep_all_tracks: bool = Field(
        default=False,
        description="Select all audio and subtitle tracks during MakeMKV rip",
    )

    @model_validator(mode="after")
    def require_at_least_one_option(self) -> StreamDefaultsConfig:
        if not self.keep_all_tracks and not self.audio_default and not self.subtitle_default:
            raise ValueError(
                "stream_defaults requires keep_all_tracks and/or audio_default/subtitle_default"
            )
        return self


# Absolute floor for movie size validation — catches empty/truncated rips, not real features.
MIN_SIZE_FLOOR_BYTES = 1024 * 1024 * 1024  # 1 GiB


class TitleSelection(BaseModel):
    mode: Literal["auto_feature", "fixed"] = "auto_feature"
    title: int | None = None
    min_duration_sec: int = Field(default=80 * 60, ge=0)
    min_size_bytes: int = Field(default=MIN_SIZE_FLOOR_BYTES, ge=0)

    @model_validator(mode="before")
    @classmethod
    def fixed_title_is_title(cls, value: object) -> object:
        """A map reply may name the scan index ``fixed_title``."""
        if not isinstance(value, dict) or "title" in value or "fixed_title" not in value:
            return value
        return {**value, "title": value["fixed_title"]}


class ValidationRules(BaseModel):
    min_duration_sec: int = Field(default=80 * 60, ge=0)
    min_size_bytes: int = Field(default=MIN_SIZE_FLOOR_BYTES, ge=0)


class StitchConfig(BaseModel):
    """Multi-disc movie stitch — runs after all part MKVs exist (post-rip, no makemkv lock)."""

    enabled: bool = False
    expected_parts: int = Field(default=2, ge=2)
    group_id: str | None = Field(
        default=None,
        description="Links part manifests; defaults to meta.id with -discN suffix stripped",
    )
    output_filename: str | None = Field(
        default=None,
        description="Combined MKV filename; defaults to meta.title + .mkv",
    )
    copy_to_nas: bool = Field(
        default=True,
        description="Copy stitched file to NAS after join (per-disc post.copy_to_nas stays false)",
    )
    tolerance_pct: float = Field(
        default=2.0,
        ge=0,
        description="Max duration mismatch percent after stitch",
    )


_SEASON_DIR = re.compile(r"Season\s+(\d+)\b", re.IGNORECASE)


def prepare_manifest_dict(raw: dict) -> dict:
    """Lift ``kind`` out of ``meta`` when a map reply nests it there.

    Also rewrites docs placeholder ``nas.share`` paths (``/path/to/library/...``)
    onto the real ``RIPKNIFE_*_NAS`` / site.env roots before validation.
    """
    if not isinstance(raw, dict):
        return raw
    data = dict(raw)
    meta = data.get("meta")
    if isinstance(meta, dict) and not data.get("kind"):
        kind = meta.get("kind")
        if kind in ("tv_disc", "movie"):
            meta = dict(meta)
            meta.pop("kind", None)
            data["meta"] = meta
            data["kind"] = kind
    nas = data.get("nas")
    if isinstance(nas, dict) and "share" in nas:
        from ripknife.paths import rewrite_placeholder_nas_share

        nas = dict(nas)
        nas["share"] = rewrite_placeholder_nas_share(nas.get("share"))
        data["nas"] = nas
    return data


def _season_from_manifest_paths(data: dict) -> int | None:
    output = data.get("output") if isinstance(data.get("output"), dict) else {}
    nas = data.get("nas") if isinstance(data.get("nas"), dict) else {}
    for text in (output.get("season_dir"), nas.get("subdir")):
        if not isinstance(text, str):
            continue
        match = _SEASON_DIR.search(text)
        if match:
            return int(match.group(1))
    return None


class TvDiscManifest(BaseModel):
    kind: Literal["tv_disc"]
    meta: TvMeta
    output: OutputConfig
    nas: NasConfig = Field(default_factory=NasConfig)
    plex: PlexConfig | None = None
    post: PostConfig = Field(default_factory=PostConfig)
    monitor: MonitorConfig = Field(default_factory=MonitorConfig)
    retry: RetryConfig = Field(default_factory=RetryConfig)
    stream_defaults: StreamDefaultsConfig | None = None
    tracks: list[TvTrack] = Field(min_length=1)
    skips: list[SkipEntry] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def accept_map_reply_shape(cls, value: object) -> object:
        """Fill show, season, slot, and string episode when a map reply omits them."""
        if not isinstance(value, dict):
            return value
        data = dict(value)
        meta = data.get("meta")
        if isinstance(meta, dict):
            meta = dict(meta)
            meta.pop("kind", None)
            title = meta.get("title")
            if not meta.get("show") and isinstance(title, str) and title.strip():
                meta["show"] = title.strip()
            data["meta"] = meta
        tracks = data.get("tracks")
        if isinstance(tracks, list):
            # Resume uses ``slot >= start_at``. Slots must follow list order.
            # If any track omits slot, number every track 1..N in that order.
            missing_slot = any(
                isinstance(track, dict) and "slot" not in track for track in tracks
            )
            normalized: list[object] = []
            position = 0
            for track in tracks:
                if not isinstance(track, dict):
                    normalized.append(track)
                    continue
                track = dict(track)
                episode = track.get("episode")
                if isinstance(episode, int) and not isinstance(episode, bool):
                    track["episode"] = f"{episode:02d}" if episode < 100 else str(episode)
                elif isinstance(episode, str) and episode.strip().isdigit():
                    number = int(episode.strip())
                    track["episode"] = f"{number:02d}" if number < 100 else str(number)
                position += 1
                if missing_slot:
                    track["slot"] = position
                normalized.append(track)
            data["tracks"] = normalized
            if isinstance(data.get("meta"), dict) and "season" not in data["meta"]:
                seasons = {
                    item.get("season")
                    for item in normalized
                    if isinstance(item, dict) and isinstance(item.get("season"), int)
                }
                if len(seasons) == 1:
                    data["meta"]["season"] = seasons.pop()
                else:
                    parsed = _season_from_manifest_paths(data)
                    if parsed is not None:
                        data["meta"]["season"] = parsed
        # Map replies often omit output.season_dir; fill from show + season.
        # json_object replies commonly send season as "1" — coerce before fill.
        meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
        show = meta.get("show")
        season = meta.get("season")
        if isinstance(season, str) and season.strip().isdigit():
            season = int(season.strip())
            meta = dict(meta)
            meta["season"] = season
            data["meta"] = meta
        output = data.get("output")
        output = dict(output) if isinstance(output, dict) else {}
        if (
            not output.get("season_dir")
            and isinstance(show, str)
            and show.strip()
            and isinstance(season, int)
            and not isinstance(season, bool)
            and season >= 1
        ):
            output["season_dir"] = f"{show.strip()}/Season {season}"
            data["output"] = output
        return data

    @model_validator(mode="after")
    def validate_tv_output(self) -> TvDiscManifest:
        if not self.output.season_dir:
            raise ValueError("tv_disc manifests require output.season_dir")
        slots = [t.slot for t in self.tracks]
        if len(slots) != len(set(slots)):
            raise ValueError("track slots must be unique")
        episode_titles: list[str] = []
        for track in self.tracks:
            if track.split is not None:
                episode_titles.extend(
                    output.title.strip()
                    for output in track.split.outputs
                    if output.title and output.title.strip()
                )
                continue
            if track.title and track.title.strip():
                episode_titles.append(track.title.strip())
        lowered = [title.casefold() for title in episode_titles]
        if len(lowered) != len(set(lowered)):
            raise ValueError(
                "episode titles must be unique; "
                "a repeated title usually means the map invented names"
            )
        placeholder = re.compile(r"^episode\s*\d+$", re.IGNORECASE)
        if any(placeholder.fullmatch(title) for title in episode_titles):
            raise ValueError(
                "episode titles must be real names, not Episode N placeholders"
            )
        by_title: dict[int, list[tuple[int, int, int]]] = {}
        for track in self.tracks:
            if track.extract_chapter is None:
                continue
            ch = track.extract_chapter
            end = ch.chapter_index if ch.chapter_end is None else ch.chapter_end
            by_title.setdefault(track.makemkv_title, []).append(
                (track.slot, ch.chapter_index, end)
            )
        for title, ranges in by_title.items():
            ordered = sorted(ranges, key=lambda item: (item[1], item[0]))
            for prev, cur in zip(ordered, ordered[1:]):
                if cur[1] <= prev[2]:
                    raise ValueError(
                        "extract_chapter ranges overlap on makemkv_title "
                        f"{title}: slot {prev[0]} [{prev[1]}-{prev[2]}] vs "
                        f"slot {cur[0]} [{cur[1]}-{cur[2]}]"
                    )
        return self

class MovieManifest(BaseModel):
    kind: Literal["movie"]
    meta: MovieMeta
    output: OutputConfig
    nas: NasConfig = Field(default_factory=lambda: NasConfig(movies=True))
    post: PostConfig = Field(default_factory=PostConfig)
    monitor: MonitorConfig = Field(default_factory=MonitorConfig)
    retry: RetryConfig = Field(default_factory=RetryConfig)
    stream_defaults: StreamDefaultsConfig | None = None
    title_selection: TitleSelection = Field(default_factory=TitleSelection)
    validation: ValidationRules = Field(default_factory=ValidationRules)
    skips: list[SkipEntry] = Field(default_factory=list)
    stitch: StitchConfig | None = None

    @model_validator(mode="before")
    @classmethod
    def accept_map_reply_shape(cls, value: object) -> object:
        """Fill meta.title from disc_name when a map reply omits it."""
        if not isinstance(value, dict):
            return value
        data = dict(value)
        meta = data.get("meta")
        meta = dict(meta) if isinstance(meta, dict) else {}
        title = meta.get("title")
        if not (isinstance(title, str) and title.strip()):
            disc_name = meta.get("disc_name")
            if (
                isinstance(disc_name, str)
                and disc_name.strip()
                and not is_generic_disc_name(disc_name)
            ):
                # Collapse bdmt newlines; strip colon for Plex-safe titles.
                cleaned = " ".join(disc_name.split())
                meta["title"] = cleaned.replace(":", " -")
                data["meta"] = meta
        return data

    @model_validator(mode="after")
    def validate_movie_output(self) -> MovieManifest:
        if not self.output.dir:
            self.output.dir = "Movies"
        if not self.output.filename and self.meta.title.strip():
            self.output.filename = f"{self.meta.title.strip()}.mkv"
        if not self.output.dir or not self.output.filename:
            raise ValueError("movie manifests require output.dir and output.filename")
        if self.title_selection.mode == "fixed" and self.title_selection.title is None:
            raise ValueError("title_selection.mode=fixed requires title_selection.title")
        if self.stitch and self.stitch.enabled:
            if self.meta.part is None:
                raise ValueError("stitch.enabled requires meta.part (1-based disc number)")
            if self.meta.part > self.stitch.expected_parts:
                raise ValueError("meta.part cannot exceed stitch.expected_parts")
        return self


def load_manifest(path: Path) -> TvDiscManifest | MovieManifest:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    kind = data.get("kind")
    if kind == "tv_disc":
        return TvDiscManifest.model_validate(data)
    if kind == "movie":
        return MovieManifest.model_validate(data)
    raise ValueError(f"Unknown manifest kind: {kind!r}")


def track_season(manifest: TvDiscManifest, track: TvTrack) -> int:
    return track.season if track.season is not None else manifest.meta.season


def _season_path(base: str, default_season: int, season: int) -> str:
    if season == default_season:
        return base
    return re.sub(rf"Season {default_season}\b", f"Season {season}", base)


def tv_output_dir(manifest: TvDiscManifest, season: int | None = None) -> Path:
    from ripknife.paths import OUTPUT_ROOT

    target = season if season is not None else manifest.meta.season
    season_dir = _season_path(manifest.output.season_dir, manifest.meta.season, target)
    return OUTPUT_ROOT / season_dir


def tv_nas_season_dir(manifest: TvDiscManifest, season: int | None = None) -> str:
    """Relative season folder on the NAS share (may differ from local output.season_dir)."""
    target = season if season is not None else manifest.meta.season
    base = manifest.nas.subdir or manifest.output.season_dir
    return _season_path(base, manifest.meta.season, target)


_DISC_ID_SUFFIX = re.compile(r"-disc\d+$", re.IGNORECASE)
_PART_FILENAME = re.compile(r" - Disc (\d+)\.mkv$", re.IGNORECASE)
_UNSAFE_EDITION_CHARS = re.compile(r'[{}\[\]/\\<>:"|*?\x00-\x1f]')
_HAS_EDITION_TAG = re.compile(r"\{edition-", re.IGNORECASE)


def sanitize_edition(edition: str) -> str:
    """Strip braces and filesystem-unsafe characters from a Plex edition label."""
    cleaned = _UNSAFE_EDITION_CHARS.sub("", edition)
    return " ".join(cleaned.split()).strip(" .")


def _strip_plain_edition_suffix(stem: str, label: str) -> str:
    """Drop a trailing plain edition phrase so NAS files use ``{edition-X}`` only."""
    suffix = f" {label}"
    if stem.lower().endswith(suffix.lower()):
        return stem[: -len(suffix)].rstrip()
    return stem


def apply_edition_to_filename(filename: str, edition: str | None) -> str:
    """Insert ``{edition-X}`` before `` - Disc N`` or the file extension.

    No-op when *edition* is empty or the filename already contains ``{edition-``.
    Strips a trailing plain copy of the edition label (e.g. ``Extended Edition``)
    so Plex files never use that phrase as a suffix instead of the tag.
    """
    if not edition or not edition.strip():
        return filename
    if _HAS_EDITION_TAG.search(filename):
        return filename
    label = sanitize_edition(edition)
    if not label:
        return filename
    token = f"{{edition-{label}}}"
    match = _PART_FILENAME.search(filename)
    if match:
        stem = _strip_plain_edition_suffix(filename[: match.start()].rstrip(), label)
        return f"{stem} {token} - Disc {match.group(1)}.mkv"
    suffix = Path(filename).suffix
    if suffix:
        stem = _strip_plain_edition_suffix(filename[: -len(suffix)].rstrip(), label)
        return f"{stem} {token}{suffix}"
    return f"{_strip_plain_edition_suffix(filename.rstrip(), label)} {token}"


def movie_output_filename(manifest: MovieManifest) -> str:
    return apply_edition_to_filename(
        manifest.output.filename or "",
        manifest.output.edition,
    )


def movie_output_path(manifest: MovieManifest) -> Path:
    from ripknife.paths import OUTPUT_ROOT

    return OUTPUT_ROOT / manifest.output.dir / movie_output_filename(manifest)


def stitch_group_id(manifest: MovieManifest) -> str | None:
    if not manifest.stitch or not manifest.stitch.enabled:
        return None
    if manifest.stitch.group_id:
        return manifest.stitch.group_id
    return _DISC_ID_SUFFIX.sub("", manifest.meta.id)


def stitch_output_filename(manifest: MovieManifest) -> str:
    """Plex-facing stitch name: ``Title (Year) [{edition-X}].mkv`` (never ``- Disc N``)."""
    assert manifest.stitch is not None
    if manifest.stitch.output_filename:
        name = manifest.stitch.output_filename
    else:
        name = f"{manifest.meta.title}.mkv"
    name = _PART_FILENAME.sub(".mkv", name)
    return apply_edition_to_filename(name, manifest.output.edition)


def stitch_output_path(manifest: MovieManifest) -> Path:
    from ripknife.paths import OUTPUT_ROOT

    assert manifest.output.dir
    return OUTPUT_ROOT / manifest.output.dir / stitch_output_filename(manifest)


def part_filename_for(manifest: MovieManifest, part: int) -> str:
    """Expected per-disc output filename: ``Title (Year) [{edition-X} ]- Disc N.mkv``."""
    raw = manifest.output.filename or ""
    if _PART_FILENAME.search(raw):
        name = _PART_FILENAME.sub(f" - Disc {part}.mkv", raw)
    else:
        name = f"{manifest.meta.title} - Disc {part}.mkv"
    return apply_edition_to_filename(name, manifest.output.edition)
