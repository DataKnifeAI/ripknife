"""OpenRouter tool schemas + deterministic runners for the map agent loop.

The model decides which tools to call and when to submit. Python owns catalog
lookups, shape classification, prior-manifest reads, and validation. Failures
return tool errors for another round; exhausted rounds stop (eject), never ask.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ripknife import disc_lookup, identify, media_match, tvmaze
from ripknife.llm import MAP_ACTIONS, MapReply

ManifestValidator = Callable[[dict[str, Any]], None]
PriorManifestLoader = Callable[[str], list[tuple[str, str]]]
UsedEpisodeTitles = Callable[[str], set[str]]

MAP_TOOL_MAX_ROUNDS = 12

TOOL_CLASSIFY = "classify_disc"
TOOL_TV = "lookup_tv_episodes"
TOOL_MOVIE = "lookup_movie"
TOOL_DISC = "lookup_disc"
TOOL_PRIORS = "get_prior_series_manifests"
TOOL_STILL = "check_title_still"
TOOL_SUBMIT = "submit_map"

OPENROUTER_TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": TOOL_CLASSIFY,
            "description": (
                "Classify this disc from scan structure (tv / movie / ambiguous). "
                "Call this first. Returns required_kind, feature index, episode "
                "cluster, and fail_closed when the shape cannot be decided."
            ),
            "parameters": {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": TOOL_TV,
            "description": (
                "Fetch TVMaze episode names for a season disc. Use only when "
                "classify_disc says tv. Prefer the returned titles over inventing "
                "Episode N placeholders."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "show_query": {
                        "type": "string",
                        "description": "Show name without season/disc tails",
                    },
                    "season": {
                        "type": "integer",
                        "description": "Season number (default from disc label)",
                        "minimum": 1,
                    },
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": TOOL_MOVIE,
            "description": (
                "Look up Title (Year) via OMDb/TMDb for a movie-shaped disc that "
                "already has a real title. Generic labels use lookup_disc instead. "
                "Also reports animated vs live-action for Anime/Movies vs Movies."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "title_query": {
                        "type": "string",
                        "description": "Movie title to search",
                    },
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": TOOL_DISC,
            "description": (
                "Identify a generic-label movie from its pressed-disc signature "
                "(feature seconds, extra seconds, size, AACS content ID). "
                "Call this instead of lookup_movie when there is no Blu-ray title "
                "or fingerprint. status=unique names one title; ambiguous means "
                "more than one film fits; none means stop."
            ),
            "parameters": {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": TOOL_PRIORS,
            "description": (
                "Load prior same-series manifests already ripped. Continue episode "
                "numbers after the highest used in this season. Never reuse episode "
                "titles from role=numbering manifests; other seasons are layout only."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "limit": {
                        "type": "integer",
                        "description": "Max manifests to return (default 2)",
                        "minimum": 1,
                        "maximum": 4,
                    },
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": TOOL_STILL,
            "description": (
                "When assignment is unsure, check a ~90s JPEG of makemkv_title "
                "against the claimed episode name. discard means pick a different "
                "title. unavailable means no still yet — submit from duration."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "makemkv_title": {
                        "type": "integer",
                        "description": "MakeMKV title index",
                        "minimum": 0,
                    },
                    "episode_title": {
                        "type": "string",
                        "description": "Claimed episode name",
                    },
                },
                "required": ["makemkv_title", "episode_title"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": TOOL_SUBMIT,
            "description": (
                "Finish the map. action=write with a full manifest, or stop / "
                "ambiguous with manifest null. ambiguous is valid when "
                "classify_disc fail_closed is true, or when lookup_disc "
                "status=ambiguous. A usable bluray_title / fingerprint must "
                "use write. A generic volume label is not a usable title. "
                "On validation errors, fix and submit again — do not ask a human."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": list(MAP_ACTIONS),
                    },
                    "manifest": {
                        "description": "Full manifest object when action=write",
                    },
                    "reason": {
                        "type": "string",
                        "description": "Short reason when action is stop or ambiguous",
                    },
                },
                "required": ["action"],
                "additionalProperties": False,
            },
        },
    },
]


@dataclass
class ToolOutcome:
    """Result of one tool call. ``final`` ends the map loop."""

    payload: dict[str, Any]
    final: MapReply | None = None


def _usable_movie_hint(hint: media_match.MovieMatchHint | None) -> bool:
    """True when the hint names a film rather than a generic volume label."""
    if hint is None:
        return False
    if hint.source == "fingerprint":
        return True
    return not identify.is_generic_disc_name(hint.title)


@dataclass
class MapToolSession:
    """Bound tool runner for one disc map."""

    disc_id: str
    scan_json: Path
    meta_json: Path
    validate_manifest: ManifestValidator | None = None
    load_priors: PriorManifestLoader | None = None
    used_episode_titles: UsedEpisodeTitles | None = None
    env: Mapping[str, str] | None = None
    _ctx: media_match.MediaMatchContext | None = field(default=None, init=False, repr=False)
    _tv_catalog: list[tuple] = field(default_factory=list, init=False, repr=False)
    _tv_held: dict[int, int] = field(default_factory=dict, init=False, repr=False)
    _preferred_eps: set[int] = field(default_factory=set, init=False, repr=False)

    def classify(self) -> media_match.MediaMatchContext:
        if self._ctx is None:
            self._ctx = media_match.build_media_match_context(
                self.scan_json, self.meta_json
            )
        return self._ctx

    def seed_context(self, ctx: media_match.MediaMatchContext) -> None:
        self._ctx = ctx

    def _unused_episodes(self, episodes: list[tuple]) -> list[tuple]:
        """Drop catalog titles already ripped on an earlier disc of this season."""
        if self.used_episode_titles is None:
            return list(episodes)
        used = {
            title.strip().casefold()
            for title in self.used_episode_titles(self.disc_id)
            if isinstance(title, str) and title.strip()
        }
        if not used:
            return list(episodes)
        kept: list[tuple] = []
        for episode in episodes:
            _number, name, _runtime = tvmaze.episode_fields(episode)
            if name.strip().casefold() in used:
                continue
            kept.append(episode)
        return kept

    def run(self, name: str, arguments: dict[str, Any]) -> ToolOutcome:
        if name == TOOL_CLASSIFY:
            return self._classify()
        if name == TOOL_TV:
            return self._lookup_tv(arguments)
        if name == TOOL_MOVIE:
            return self._lookup_movie(arguments)
        if name == TOOL_DISC:
            return self._lookup_disc()
        if name == TOOL_PRIORS:
            return self._priors(arguments)
        if name == TOOL_STILL:
            return self._check_title_still(arguments)
        if name == TOOL_SUBMIT:
            return self._submit(arguments)
        return ToolOutcome({"ok": False, "error": f"unknown tool: {name}"})

    def _still_sidecar(self, title_index: int) -> Path:
        return self.scan_json.parent / f"{self.scan_json.stem}.stills" / f"{title_index}.jpg"

    def _check_title_still(self, arguments: dict[str, Any]) -> ToolOutcome:
        from ripknife import llm

        try:
            title_index = int(arguments.get("makemkv_title"))
        except (TypeError, ValueError):
            return ToolOutcome({"ok": False, "error": "makemkv_title must be an int"})
        label = str(arguments.get("episode_title") or "").strip()
        if not label:
            return ToolOutcome({"ok": False, "error": "episode_title is required"})
        jpeg_path = self._still_sidecar(title_index)
        if not jpeg_path.is_file() or jpeg_path.stat().st_size < 4:
            return ToolOutcome(
                {
                    "ok": True,
                    "available": False,
                    "action": "unavailable",
                    "makemkv_title": title_index,
                }
            )
        try:
            jpeg = jpeg_path.read_bytes()
            action = llm.verify_episode_still(label, jpeg, env=self.env)
        except (OSError, TimeoutError, ValueError, TypeError):
            return ToolOutcome(
                {
                    "ok": True,
                    "available": False,
                    "action": "unavailable",
                    "makemkv_title": title_index,
                }
            )
        return ToolOutcome(
            {
                "ok": True,
                "available": True,
                "action": action,
                "makemkv_title": title_index,
                "episode_title": label,
            }
        )

    def _classify(self) -> ToolOutcome:
        ctx = self.classify()
        payload = ctx.to_dict()
        payload["ok"] = not ctx.fail_closed
        if ctx.fail_closed:
            payload["instruction"] = (
                "Shape is ambiguous with no strong title. Call submit_map with "
                "action=ambiguous (eject). Do not invent a title."
            )
        elif ctx.shape is media_match.DiscShape.TV:
            payload["instruction"] = (
                "Map as tv_disc. Call lookup_tv_episodes next, then "
                "get_prior_series_manifests if multi-disc, then submit_map."
            )
        elif ctx.shape is media_match.DiscShape.MOVIE:
            if not _usable_movie_hint(ctx.movie_hint):
                ctx.movie_hint = None
                found = self._lookup_disc()
                for key in ("status", "hits", "match", "cached"):
                    if key in found.payload:
                        payload[key] = found.payload[key]
                payload["movie_hint"] = (
                    ctx.movie_hint.to_dict() if ctx.movie_hint else None
                )
                payload["instruction"] = (
                    found.payload.get("instruction")
                    or found.payload.get("error")
                    or "submit_map action=stop"
                )
            else:
                payload["instruction"] = (
                    "Map as kind movie. Call lookup_movie next, then submit_map "
                    "with the feature title only."
                )
        return ToolOutcome(payload)

    def _lookup_tv(self, arguments: dict[str, Any]) -> ToolOutcome:
        ctx = self.classify()
        if ctx.shape is media_match.DiscShape.MOVIE:
            return ToolOutcome(
                {
                    "ok": False,
                    "error": "disc is movie-shaped; use lookup_movie, not TVMaze",
                }
            )
        # TV shape already decided a long title is a play-all or season episode.
        # Blocking it here leaves no lookup: lookup_movie rejects TV contexts.
        if (
            ctx.shape is not media_match.DiscShape.TV
            and ctx.feature_duration_sec is not None
            and ctx.feature_duration_sec >= media_match.MOVIE_FEATURE_MIN_SEC
            and ctx.feature_title_index is not None
        ):
            return ToolOutcome(
                {
                    "ok": False,
                    "error": (
                        "scan has a theatrical-length feature title; "
                        "map as kind movie (lookup_movie), not TV episodes"
                    ),
                    "feature_title_index": ctx.feature_title_index,
                    "feature_duration_sec": ctx.feature_duration_sec,
                }
            )
        label = ctx.label
        query = str(arguments.get("show_query") or "").strip()
        if not query:
            query = tvmaze.show_query_from_disc_name(label) or label
        season_raw = arguments.get("season")
        if isinstance(season_raw, int) and not isinstance(season_raw, bool) and season_raw >= 1:
            season = season_raw
        elif isinstance(season_raw, str) and season_raw.strip().isdigit():
            season = int(season_raw.strip())
        else:
            season = (
                ctx.season
                or media_match.season_from_label(label)
                or media_match.season_from_disc_id(self.disc_id)
                or 1
            )
        episodes = tvmaze.fetch_season_episode_names(query, season)
        unused = self._unused_episodes(episodes)
        self._tv_catalog = list(episodes)
        ctx.tv_episodes = unused
        ctx.season = season
        listed = []
        for episode in unused:
            number, name, runtime_min = tvmaze.episode_fields(episode)
            row = {"number": number, "name": name}
            if runtime_min is not None:
                row["runtime_min"] = runtime_min
            listed.append(row)
        scan = media_match.load_scan_dict(self.scan_json)
        from ripknife.map_agent import (
            season_library_durations,
            still_rejected_titles,
            this_disc_episode_numbers,
        )

        ctx.library_episode_sec = season_library_durations(self.disc_id, season)
        unused_nums = {tvmaze.episode_fields(episode)[0] for episode in unused}
        held = dict(ctx.library_episode_sec)
        for episode in episodes:
            number = tvmaze.episode_fields(episode)[0]
            if number not in unused_nums:
                held.setdefault(number, 1)
        self._tv_held = held
        preferred = this_disc_episode_numbers(self.disc_id)
        self._preferred_eps = preferred
        assignment = media_match.episode_title_assignment(
            scan,
            episodes,
            held,
            preferred_nums=preferred,
            skip_indices=still_rejected_titles(self.disc_id),
        )
        stills_dir = self.scan_json.parent / f"{self.scan_json.stem}.stills"
        still_ids = media_match.still_ids_for_unused(
            stills_dir, unused, assigned=assignment
        )
        assignment = media_match.overlay_still_identities(assignment, still_ids, episodes)
        if not episodes:
            instruction = (
                "Use these episode names. Continue numbering across discs. "
                "If empty, submit_map action=stop — do not invent Episode N."
            )
        elif not unused:
            leftover = media_match.leftover_disc_is_set_film(
                scan,
                media_match.load_meta_dict(self.meta_json),
                unused=[],
                catalog_count=len(episodes),
                feature=ctx.feature_duration_sec,
                cluster=media_match.tv_episode_cluster(scan),
            )
            if leftover:
                instruction = (
                    "Every catalog title is already on a prior disc of this season. "
                    "The leftover long title is a film on this Blu-ray set. "
                    "Call lookup_movie next — do not submit_map stop and do not "
                    "reuse episode numbers."
                )
            else:
                instruction = (
                    "Every catalog title is already on a prior disc of this season. "
                    "submit_map action=stop — do not reuse those titles."
                )
        elif assignment:
            instruction = (
                "Map only these titles, in episode order. One episode is one "
                "track. A line that says split at is one track: set split.outputs "
                "to those episodes in order and split at those seconds. Skip every "
                "title that is not listed. Do not use extract_chapter.\n"
                + _assignment_guide(assignment)
            )
            if len(unused) < len(episodes):
                instruction += (
                    "\nEarlier episode titles from this season are already on "
                    "prior discs; do not map them again."
                )
        elif media_match.catalog_runtimes_incomplete(unused):
            instruction = (
                "Some unused episodes have no catalog runtime. Map every one "
                "of them in order, including those. Do not drop an episode "
                "because its runtime is missing, and do not stop."
            )
        elif _episodes_have_runtimes(unused):
            instruction = (
                "No title on this disc fits an unused episode slot. "
                "submit_map action=stop — do not map extras or the play-all as episodes."
            )
        else:
            instruction = "Wire unused episode titles onto this disc's tracks."
        payload = {
            "ok": True,
            "show_query": query,
            "season": season,
            "episodes": listed,
            "count": len(listed),
            "instruction": instruction,
        }
        if not unused:
            payload["assignment_omitted"] = "catalog_complete"
        if assignment and unused:
            payload["assignment"] = assignment
        return ToolOutcome(payload)

    def _lookup_disc(self) -> ToolOutcome:
        ctx = self.classify()
        if ctx.shape is media_match.DiscShape.TV:
            return ToolOutcome(
                {
                    "ok": False,
                    "error": "disc is TV-shaped; use lookup_tv_episodes, not lookup_disc",
                }
            )
        scan = media_match.load_scan_dict(self.scan_json)
        meta = media_match.load_meta_dict(self.meta_json)
        signature = disc_lookup.signature_from_scan(scan, meta)
        if signature is None:
            return ToolOutcome(
                {
                    "ok": False,
                    "status": "none",
                    "error": "no feature duration; submit_map action=stop",
                }
            )
        result = disc_lookup.lookup_disc(signature, env=self.env)
        if result.status == "unique" and result.hits:
            hit = result.hits[0]
            ctx.movie_hint = media_match.MovieMatchHint(
                title=hit.title,
                year=hit.year,
                runtime_min=max(1, round(hit.duration_sec / 60)),
                animated=hit.animated,
                source=result.source or "disc_lookup",
                external_id=hit.url,
            )
            from ripknife.nas import nas_share_for

            share = str(nas_share_for(kind="movie", animated=hit.animated))
            shown = ctx.movie_hint.display()
            return ToolOutcome(
                {
                    "ok": True,
                    "status": "unique",
                    "match": ctx.movie_hint.to_dict(),
                    "hits": [item.to_dict() for item in result.hits],
                    "cached": result.cached,
                    "nas_share_hint": share,
                    "instruction": (
                        f"submit_map action=write with meta.title {shown!r}. "
                        f"nas.movies true; nas.share = {share}. "
                        "Do not pick a different title."
                    ),
                }
            )
        if result.status == "ambiguous":
            return ToolOutcome(
                {
                    "ok": True,
                    "status": "ambiguous",
                    "hits": [item.to_dict() for item in result.hits],
                    "cached": result.cached,
                    "instruction": (
                        "More than one film matches this signature. "
                        "submit_map action=ambiguous. Do not pick one."
                    ),
                }
            )
        return ToolOutcome(
            {
                "ok": False,
                "status": "none",
                "hits": [item.to_dict() for item in result.hits],
                "cached": result.cached,
                "error": "no signature match; submit_map action=stop",
            }
        )

    def _lookup_movie(self, arguments: dict[str, Any]) -> ToolOutcome:
        ctx = self.classify()
        if ctx.shape is media_match.DiscShape.TV:
            scan = media_match.load_scan_dict(self.scan_json)
            meta = media_match.load_meta_dict(self.meta_json)
            catalog: list[tuple] = list(ctx.tv_episodes or [])
            if not catalog:
                query = tvmaze.show_query_from_disc_name(ctx.label) or ctx.label
                season = ctx.season or 1
                try:
                    catalog = tvmaze.fetch_season_episode_names(query, season)
                except (OSError, TimeoutError, ValueError, TypeError):
                    return ToolOutcome(
                        {
                            "ok": False,
                            "error": (
                                "disc is TV-shaped; catalog fetch failed — "
                                "use lookup_tv_episodes, not movie lookup"
                            ),
                        }
                    )
            leftover_film = media_match.leftover_disc_is_set_film(
                scan,
                meta,
                unused=self._unused_episodes(catalog),
                catalog_count=len(catalog),
                feature=ctx.feature_duration_sec,
                cluster=media_match.tv_episode_cluster(scan),
            )
            if not leftover_film:
                return ToolOutcome(
                    {
                        "ok": False,
                        "error": "disc is TV-shaped; use lookup_tv_episodes, not movie lookup",
                    }
                )
        query = str(arguments.get("title_query") or "").strip()
        if not query:
            query = tvmaze.show_query_from_disc_name(ctx.label) or ctx.label
        hint = media_match.fetch_movie_hint(
            query, feature_duration_sec=ctx.feature_duration_sec
        )
        if hint is None:
            # A generic volume id is not a title. Signature lookup still runs,
            # and a rebuilt context must not put that label back.
            if not _usable_movie_hint(ctx.movie_hint):
                ctx.movie_hint = None
                found = self._lookup_disc()
                if not _usable_movie_hint(ctx.movie_hint):
                    return found
            hint = ctx.movie_hint
        ctx.movie_hint = hint
        if hint is None:
            return ToolOutcome(
                {
                    "ok": False,
                    "error": (
                        "no catalog hit; for a generic label call lookup_disc, "
                        "otherwise submit_map action=stop rather than invent a title"
                    ),
                    "feature_title_index": ctx.feature_title_index,
                    "feature_duration_sec": ctx.feature_duration_sec,
                }
            )
        from ripknife.nas import nas_share_for

        share = str(nas_share_for(kind="movie", animated=bool(hint.animated)))
        return ToolOutcome(
            {
                "ok": True,
                "match": hint.to_dict(),
                "feature_title_index": ctx.feature_title_index,
                "feature_duration_sec": ctx.feature_duration_sec,
                "nas_share_hint": share,
                "instruction": (
                    f"meta.title / filename stem = {hint.display()}. "
                    f"title_selection fixed at index {ctx.feature_title_index}. "
                    f"nas.movies true; nas.share = {share}."
                ),
            }
        )

    def _priors(self, arguments: dict[str, Any]) -> ToolOutcome:
        limit = arguments.get("limit", 2)
        if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1:
            limit = 2
        limit = min(4, limit)
        if self.load_priors is None:
            return ToolOutcome({"ok": True, "manifests": [], "count": 0})
        # Role first, then cap. Path order would otherwise fill the default
        # limit with earlier seasons and drop this season's numbering file.
        candidates = list(self.load_priors(self.disc_id))
        current = media_match.season_from_disc_id(self.disc_id)
        annotated: list[dict[str, Any]] = []
        for path, body in candidates:
            season = media_match.season_from_disc_id(Path(path).stem)
            numbering = media_match.episode_numbering_season(self.disc_id, Path(path).stem)
            annotated.append(
                {
                    "path": path,
                    "yaml": body,
                    "season": season,
                    "role": "numbering" if numbering else "layout",
                }
            )
        keep = media_match.select_prior_indexes(
            self.disc_id,
            [Path(str(item["path"])).stem for item in annotated],
            limit,
        )
        manifests = [annotated[index] for index in keep]
        roles = {item["role"] for item in manifests}
        if "layout" in roles and "numbering" not in roles and current is not None:
            instruction = (
                "These files are other seasons (layout only). "
                f"Start season {current} at episode 01. Do not continue their "
                "episode numbers. Their episode titles may be reused."
            )
        elif "layout" in roles and current is not None:
            instruction = (
                "Do not reuse episode titles from role=numbering manifests. "
                f"Continue episode numbers only after the highest already used "
                f"in season {current}. Manifests with role=layout are other "
                "seasons — layout references only; their episode titles may be reused."
            )
        else:
            instruction = (
                "Do not reuse episode titles from these numbering manifests. "
                "Continue episode numbers after the highest already used."
            )
        return ToolOutcome(
            {
                "ok": True,
                "count": len(manifests),
                "manifests": manifests,
                "instruction": instruction,
            }
        )

    def _submit(self, arguments: dict[str, Any]) -> ToolOutcome:
        action = arguments.get("action")
        if not isinstance(action, str) or action not in MAP_ACTIONS:
            return ToolOutcome(
                {"ok": False, "error": f"action must be one of {MAP_ACTIONS}"}
            )
        reason = arguments.get("reason")
        ctx = self.classify()
        if action == "ambiguous":
            blocked = _ambiguous_blocked(self.scan_json, ctx)
            if blocked is not None:
                error, clear_title = blocked
                return ToolOutcome(
                    {
                        "ok": False,
                        "error": error,
                        "instruction": (
                            "Call submit_map action=write with kind matching "
                            f"required_kind={ctx.required_kind!r} and "
                            f"meta.title={clear_title!r} from identification."
                        ),
                    }
                )
        if action != "write":
            if action == "stop" and ctx.shape is media_match.DiscShape.TV and ctx.tv_episodes:
                from ripknife.map_agent import still_rejected_titles, this_disc_episode_numbers

                preferred = self._preferred_eps or this_disc_episode_numbers(self.disc_id)
                held = _stop_blocked_by_assignment(
                    self.scan_json,
                    self._tv_catalog or list(ctx.tv_episodes or []),
                    self._tv_held or ctx.library_episode_sec,
                    preferred=preferred,
                    skip_indices=still_rejected_titles(self.disc_id),
                )
                if held is not None:
                    return ToolOutcome(
                        {
                            "ok": False,
                            "error": held,
                            "instruction": (
                                "Call submit_map action=write with those tracks only."
                            ),
                        }
                    )
            note = reason if isinstance(reason, str) else None
            payload: dict[str, Any] = {"ok": True, "action": action}
            if note:
                payload["reason"] = note
            return ToolOutcome(payload, final=MapReply(action, None, None))

        manifest = arguments.get("manifest")
        if not isinstance(manifest, dict):
            return ToolOutcome(
                {"ok": False, "error": "action=write requires a manifest object"}
            )
        if ctx.shape is media_match.DiscShape.TV and ctx.tv_episodes:
            try:
                scan = media_match.load_scan_dict(self.scan_json)
            except (OSError, TypeError, ValueError):
                scan = {}
            from ripknife.map_agent import still_rejected_titles

            assign_err = _assignment_error(
                manifest,
                scan,
                self._tv_catalog or list(ctx.tv_episodes or []),
                self._tv_held or ctx.library_episode_sec,
                preferred=self._preferred_eps,
                skip_indices=still_rejected_titles(self.disc_id),
            )
            if assign_err:
                return ToolOutcome(
                    {
                        "ok": False,
                        "error": assign_err,
                        "instruction": "Fix the tracks and call submit_map again.",
                    }
                )
        kind_err = _kind_matches_shape(manifest, ctx)
        if kind_err:
            return ToolOutcome({"ok": False, "error": kind_err})
        if self.validate_manifest is not None:
            try:
                self.validate_manifest(manifest)
            except (ValueError, TypeError) as exc:
                return ToolOutcome(
                    {
                        "ok": False,
                        "error": f"validation failed: {exc}",
                        "instruction": "Fix the manifest and call submit_map again.",
                    }
                )
        return ToolOutcome(
            {"ok": True, "action": "write"},
            final=MapReply("write", manifest, None),
        )


def _episodes_have_runtimes(episodes: list[tuple]) -> bool:
    return any(tvmaze.episode_fields(episode)[2] is not None for episode in episodes)


def _assignment_parts(item: dict[str, Any]) -> list[dict[str, Any]]:
    parts = item.get("parts")
    if isinstance(parts, list) and parts:
        return [part for part in parts if isinstance(part, dict)]
    return [{"episode": item["episode"], "title": item["title"]}]


def _assignment_guide(assigned: list[dict[str, Any]]) -> str:
    lines = []
    for item in assigned:
        parts = _assignment_parts(item)
        if len(parts) == 1:
            part = parts[0]
            lines.append(
                f"title {item['index']} = episode {int(part['episode']):02d} {part['title']}"
            )
            continue
        names = " + ".join(
            f"episode {int(part['episode']):02d} {part['title']}" for part in parts
        )
        cuts = ", ".join(str(int(float(cut))) for cut in item.get("cuts") or [])
        lines.append(f"title {item['index']} = {names} (split at {cuts}s)")
    return "Required tracks: " + "; ".join(lines)


def _stop_blocked_by_assignment(
    scan_json: Path,
    episodes: list[tuple],
    present: dict[int, int] | None = None,
    preferred: set[int] | None = None,
    skip_indices: set[int] | None = None,
) -> str | None:
    """Refuse to stop while a runtime assignment still has episode titles."""
    try:
        scan = media_match.load_scan_dict(scan_json)
    except (OSError, TypeError, ValueError):
        scan = {}
    assigned = media_match.episode_title_assignment(
        scan,
        episodes,
        present,
        preferred_nums=preferred,
        skip_indices=skip_indices,
    )
    if not assigned:
        return None
    return (
        "assigned episode titles are still unmapped; do not stop. "
        + _assignment_guide(assigned)
    )


def _assignment_error(
    manifest: dict[str, Any],
    scan: dict[str, Any],
    episodes: list[tuple],
    present: dict[int, int] | None = None,
    preferred: set[int] | None = None,
    skip_indices: set[int] | None = None,
) -> str | None:
    """Reject tracks that ignore a runtime assignment or invent chapter splits."""
    assigned = media_match.episode_title_assignment(
        scan,
        episodes,
        present,
        preferred_nums=preferred,
        skip_indices=skip_indices,
    )
    if not assigned:
        if media_match.catalog_runtimes_incomplete(episodes):
            return None
        if _episodes_have_runtimes(episodes):
            return (
                "no title fits an unused episode slot. "
                "submit_map action=stop — do not map extras or the play-all as episodes."
            )
        return None
    tracks = manifest.get("tracks")
    if not isinstance(tracks, list):
        return None
    wanted = {int(item["index"]): item for item in assigned}
    guide = _assignment_guide(assigned)
    seen: set[int] = set()
    for track in tracks:
        if not isinstance(track, dict):
            continue
        if track.get("extract_chapter"):
            return "do not extract_chapter; this scan has no chapter list. " + guide
        raw_idx = track.get("makemkv_title")
        if not isinstance(raw_idx, int) or isinstance(raw_idx, bool):
            continue
        if raw_idx in seen:
            return f"title {raw_idx} is mapped more than once. " + guide
        seen.add(raw_idx)
        item = wanted.get(raw_idx)
        if item is None:
            return f"title {raw_idx} is not an episode on this disc. " + guide
        _stamp_assigned_cuts(track, item)
        mismatch = _split_mismatch(track, item)
        if mismatch:
            return mismatch + " " + guide
    missing = [idx for idx in wanted if idx not in seen]
    if missing:
        return "missing assigned episode titles. " + guide
    return None


def _stamp_assigned_cuts(track: dict[str, Any], item: dict[str, Any]) -> None:
    """Use the computed boundaries when the episode list is already right.

    The model has to name the episodes. The cut times are measured from the
    title duration, so a missing or invented cut list is not a different map.
    """
    parts = _assignment_parts(item)
    if len(parts) < 2:
        return
    split = track.get("split")
    if not isinstance(split, dict):
        return
    outputs = split.get("outputs")
    if not isinstance(outputs, list) or len(outputs) != len(parts):
        return
    for output, part in zip(outputs, parts, strict=False):
        if not isinstance(output, dict):
            return
        got = str(output.get("title") or "").strip()
        if got.casefold() != str(part["title"]).casefold():
            return
    cuts = item.get("cuts") or []
    if len(cuts) != len(parts) - 1:
        return
    split.pop("at_seconds", None)
    split["cuts"] = [float(cut) for cut in cuts]


def _episode_number(value: object) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value if value >= 1 else None
    if isinstance(value, str) and value.strip().isdigit():
        number = int(value.strip())
        return number if number >= 1 else None
    return None


def _episode_number_mismatch(got: object, wanted: object, index: object) -> str | None:
    left = _episode_number(got)
    right = _episode_number(wanted)
    if left is not None and right is not None and left == right:
        return None
    label = f"{right:02d}" if right is not None else str(wanted)
    shown = got if got not in (None, "") else "(blank)"
    return f"title {index} is episode {label}, not {shown}."


def _split_mismatch(track: dict[str, Any], item: dict[str, Any]) -> str | None:
    """Return an error when this track does not carry the assigned episodes."""
    parts = _assignment_parts(item)
    index = item["index"]
    if len(parts) == 1:
        if track.get("split"):
            return f"title {index} is one episode; do not split it."
        title = str(track.get("title") or "").strip()
        wanted = str(parts[0]["title"])
        if title.casefold() != wanted.casefold():
            return f"title {index} is {wanted}, not {title or '(blank)'}."
        mismatch = _episode_number_mismatch(
            track.get("episode"), parts[0]["episode"], index
        )
        if mismatch:
            return mismatch
        return None
    split = track.get("split")
    if not isinstance(split, dict):
        return f"title {index} holds {len(parts)} episodes; split it."
    outputs = split.get("outputs")
    if not isinstance(outputs, list) or len(outputs) != len(parts):
        return f"title {index} must split into {len(parts)} episodes."
    for output, part in zip(outputs, parts, strict=False):
        if not isinstance(output, dict):
            return f"title {index} split output is not an episode."
        got = str(output.get("title") or "").strip()
        wanted = str(part["title"])
        if got.casefold() != wanted.casefold():
            return f"title {index} split is {wanted}, not {got or '(blank)'}."
        mismatch = _episode_number_mismatch(output.get("episode"), part["episode"], index)
        if mismatch:
            return mismatch
    cuts = item.get("cuts") or []
    bounds = split.get("cuts")
    if not isinstance(bounds, list) or not bounds:
        at_seconds = split.get("at_seconds")
        bounds = [at_seconds] if at_seconds is not None else []
    if len(bounds) != len(cuts):
        return f"title {index} split cuts do not match the episode boundaries."
    for got, want in zip(bounds, cuts, strict=False):
        try:
            delta = abs(float(got) - float(want))
        except (TypeError, ValueError):
            return f"title {index} split cuts must be seconds."
        if delta > 30:
            return f"title {index} split is off by more than 30 seconds."
    return None


def _kind_matches_shape(
    manifest: dict[str, Any], ctx: media_match.MediaMatchContext
) -> str | None:
    kind = manifest.get("kind")
    if ctx.fail_closed:
        return "shape fail_closed; submit action=ambiguous, not write"
    if ctx.required_kind is None:
        return None
    if kind != ctx.required_kind:
        return (
            f"required kind is {ctx.required_kind} from classify_disc; "
            f"got {kind!r}"
        )
    return None


def _ambiguous_blocked(
    scan_json: Path, ctx: media_match.MediaMatchContext
) -> tuple[str, str] | None:
    """Reject model ambiguous when the disc already has a clear title.

    Returns ``(error, clear_title)`` when blocked.
    """
    if ctx.fail_closed:
        return None
    try:
        scan = media_match.load_scan_dict(scan_json)
    except (OSError, TypeError, ValueError):
        scan = {}
    clear_title = media_match.clear_identification_title(scan)
    if clear_title is None:
        return None
    return (
        "action=ambiguous rejected: identification has a clear bluray_title or "
        "fingerprint_title and is not marked ambiguous. Use action=write.",
        clear_title,
    )


def parse_tool_arguments(raw: str | dict[str, Any] | None) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str) or not raw.strip():
        return {}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def tool_loop_system_addon() -> str:
    return (
        "\n\nTool loop (required):\n"
        "- You have tools. Call classify_disc first.\n"
        "- Then lookup_tv_episodes (TV), lookup_disc (generic-label movie), "
        "or lookup_movie (movie that already has a title).\n"
        "- lookup_disc status=unique: write that title. status=ambiguous: "
        "submit_map action=ambiguous. status=none: submit_map action=stop.\n"
        "- Optionally get_prior_series_manifests for multi-disc TV.\n"
        "- Finish with submit_map. Python validates; on error, fix and resubmit.\n"
        "- Never ask a human. If unsure after tools, submit_map action=stop. "
        "action=ambiguous is valid when classify_disc fail_closed is true, or "
        "when lookup_disc status=ambiguous. Do not invent titles or Episode N "
        "placeholders.\n"
        "- Never submit_map action=ambiguous when identification has a usable "
        "bluray_title or fingerprint_title — write the manifest instead. A "
        "generic volume label is not a usable title.\n"
        "- Do not return a bare JSON object in content while tools are available; "
        "use submit_map.\n"
    )
