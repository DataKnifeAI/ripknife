"""Cuehash lookup and light map — no OpenRouter, no remux of named titles."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ripknife.discdb import HOUR_MIN_SEC, join_titles, lookup_local, save_record
from ripknife.identity import still_md5
from ripknife.models import TvDiscManifest

_EPISODE_RE = re.compile(
    r"(?:^|[^\w])(?:[sS](\d{1,2})[eE](\d{1,3})|(\d{1,2})x(\d{1,3}))(?:[^\w]|$)"
)
_PLACEHOLDER_TITLE = re.compile(r"(?i)^episode\s+\d+$")


def real_episode_title(*candidates: str | None) -> str | None:
    """First non-empty title that is not ``Episode N``."""
    for raw in candidates:
        name = str(raw or "").strip()
        if name and not _PLACEHOLDER_TITLE.fullmatch(name):
            return name
    return None


def eng_channels(row: dict[str, Any]) -> int:
    """Best English channel count on a MakeMKV title (0 if none)."""
    best = 0
    for audio in row.get("audio") or []:
        if not isinstance(audio, dict):
            continue
        lang = str(audio.get("language") or "").lower()
        if not lang.startswith("eng"):
            continue
        try:
            best = max(best, int(audio.get("channels") or 0))
        except (TypeError, ValueError):
            continue
    return best


def parse_episode_filename(name: str) -> dict[str, Any] | None:
    stem = Path(name).stem
    match = _EPISODE_RE.search(stem)
    if not match:
        return None
    season = int(match.group(1) or match.group(3))
    episode = int(match.group(2) or match.group(4))
    title = stem
    for sep in (" - ", " – "):
        if sep in stem:
            title = stem.split(sep)[-1].strip()
            break
    return {"season": season, "episode": episode, "title": title}


def library_mkv_paths(root: Path) -> list[Path]:
    if not root.is_dir():
        return []
    return sorted(
        p
        for p in root.rglob("*.mkv")
        if p.is_file() and "/_rerip-" not in p.as_posix()
    )


def cached_library_index(
    root: Path,
    cache: Path,
    hasher: Callable[[Path], bytes],
    *,
    md5_of: Callable[[bytes], str] = still_md5,
) -> dict[str, list[str]]:
    """JPEG MD5 → filenames. Skip ffmpeg when path+mtime+size are unchanged."""
    prev_files: dict[str, Any] = {}
    if cache.is_file():
        try:
            raw = json.loads(cache.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and isinstance(raw.get("files"), dict):
                prev_files = dict(raw["files"])
        except (OSError, json.JSONDecodeError, TypeError, ValueError):
            prev_files = {}

    def index_from(files: dict[str, Any]) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        for key, meta in files.items():
            if not isinstance(meta, dict):
                continue
            digest = str(meta.get("md5") or "")
            if digest:
                out.setdefault(digest, []).append(Path(key).name)
        return out

    if not root.is_dir():
        return index_from(prev_files)
    paths = library_mkv_paths(root)
    if not paths:
        return index_from(prev_files)
    files_state: dict[str, Any] = {}
    index: dict[str, list[str]] = {}
    for path in library_mkv_paths(root):
        key = str(path)
        try:
            st = path.stat()
        except OSError:
            continue
        mtime, size = int(st.st_mtime), int(st.st_size)
        old = prev_files.get(key) if isinstance(prev_files.get(key), dict) else {}
        digest = str(old.get("md5") or "")
        if not (old.get("mtime") == mtime and old.get("size") == size and digest):
            jpeg = hasher(path)
            digest = md5_of(jpeg) if jpeg else ""
        files_state[key] = {"mtime": mtime, "size": size, "md5": digest}
        if digest:
            index.setdefault(digest, []).append(path.name)
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(
        json.dumps({"files": files_state}, indent=2) + "\n",
        encoding="utf-8",
    )
    return index


def assignments_from_stills(
    titles: list[dict[str, Any]],
    stills: dict[int, bytes],
    index: dict[str, list[str]],
    *,
    md5_of: Callable[[bytes], str] = still_md5,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for row in titles:
        try:
            idx = int(row["index"])
        except (KeyError, TypeError, ValueError):
            continue
        jpeg = stills.get(idx) or b""
        if not jpeg:
            continue
        names = {Path(n).name for n in (index.get(md5_of(jpeg)) or [])}
        if len(names) != 1:
            continue
        parsed = parse_episode_filename(next(iter(names)))
        if not parsed:
            continue
        out.append(
            {
                "title_id": idx,
                "season": parsed["season"],
                "episode": parsed["episode"],
                "name": parsed["title"],
                "source_file": row.get("source_file"),
            }
        )
    return out


def tv_payload_from_assignments(
    *,
    disc_id: str,
    disc_name: str,
    show: str,
    season: int,
    nas_share: str,
    titles: list[dict[str, Any]],
    assignments: list[dict[str, Any]],
    missing_episodes: set[int] | None = None,
    episode_names: dict[int, str] | None = None,
) -> dict[str, Any]:
    by_id = {
        int(row["title_id"]): row
        for row in assignments
        if row.get("episode") is not None and "title_id" in row
    }
    tracks: list[dict[str, Any]] = []
    skips: list[dict[str, Any]] = []
    seen_ep: set[tuple[int, int]] = set()
    unmatched: list[int] = []
    slot = 1
    season_n = int(season)
    names = episode_names or {}
    track_by_ep: dict[tuple[int, int], dict[str, Any]] = {}
    by_scan = {}
    for row in titles:
        try:
            by_scan[int(row["index"])] = row
        except (KeyError, TypeError, ValueError):
            continue
    for row in titles:
        try:
            idx = int(row["index"])
            dur = int(row.get("duration_sec") or 0)
        except (KeyError, TypeError, ValueError):
            continue
        hit = by_id.get(idx)
        if hit:
            ep = int(hit["episode"])
            key = (int(hit.get("season") or season_n), ep)
            if key in seen_ep:
                existing = track_by_ep.get(key)
                if existing is not None:
                    try:
                        old_idx = int(existing["makemkv_title"])
                    except (KeyError, TypeError, ValueError):
                        old_idx = -1
                    old_row = by_scan.get(old_idx, {})
                    if eng_channels(row) > eng_channels(old_row):
                        if old_idx >= 0:
                            skips.append(
                                {
                                    "makemkv_title": old_idx,
                                    "reason": f"weaker mix of episode {ep:02d}",
                                }
                            )
                        existing["makemkv_title"] = idx
                        new_title = real_episode_title(
                            hit.get("name"), names.get(ep), existing.get("title")
                        )
                        if new_title:
                            existing["title"] = new_title
                        continue
                skips.append(
                    {"makemkv_title": idx, "reason": f"twin of episode {ep:02d}"}
                )
                continue
            title = real_episode_title(hit.get("name"), names.get(ep))
            if not title:
                skips.append(
                    {"makemkv_title": idx, "reason": "cuehash title missing from filename"}
                )
                continue
            seen_ep.add(key)
            track = {
                "slot": slot,
                "makemkv_title": idx,
                "episode": f"{ep:02d}",
                "title": title,
            }
            tracks.append(track)
            track_by_ep[key] = track
            slot += 1
            continue
        if dur >= HOUR_MIN_SEC:
            unmatched.append(idx)
        else:
            skips.append({"makemkv_title": idx, "reason": "extra"})
    missing = sorted(set(missing_episodes or ()) - {ep for _s, ep in seen_ep})
    if len(unmatched) == 1 and len(missing) == 1:
        ep = missing[0]
        title = real_episode_title(names.get(ep))
        if title:
            tracks.append(
                {
                    "slot": slot,
                    "makemkv_title": unmatched[0],
                    "episode": f"{ep:02d}",
                    "title": title,
                }
            )
            slot += 1
        else:
            skips.append(
                {"makemkv_title": unmatched[0], "reason": "cuehash unlabeled hour title"}
            )
    else:
        for idx in unmatched:
            skips.append(
                {"makemkv_title": idx, "reason": "cuehash unlabeled hour title"}
            )
    if not tracks:
        return {}
    return {
        "kind": "tv_disc",
        "meta": {
            "id": disc_id,
            "disc_name": disc_name,
            "show": show,
            "season": season,
            "minlength": 300,
        },
        "output": {"season_dir": f"Season {season}", "dir": f"Shows/{show}"},
        "nas": {
            "share": nas_share,
            "movies": False,
            "subdir": f"Season {season}",
        },
        "post": {
            "eject": True,
            "copy_to_nas": True,
            "delete_local_after_nas": False,
        },
        "stream_defaults": {"audio_default": "eng", "keep_all_tracks": True},
        "tracks": tracks,
        "skips": skips,
    }


def media_from_record(record: dict[str, Any]) -> tuple[str, int | None]:
    media = record.get("media") if isinstance(record.get("media"), dict) else {}
    show = str(media.get("title") or "").strip()
    season = media.get("season") if isinstance(media.get("season"), int) else None
    if season is None:
        for title in record.get("titles") or []:
            item = title.get("item") if isinstance(title, dict) else None
            if isinstance(item, dict) and isinstance(item.get("season"), int):
                season = item["season"]
                break
    return show, season


def try_cuehash_payload(
    *,
    disc_id: str,
    disc_name: str,
    titles: list[dict[str, Any]],
    disc_hash: str | None,
    nas_share: str,
    stills: dict[int, bytes] | None = None,
    library_index: dict[str, list[str]] | None = None,
    record: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a tv_disc payload from Cuehash or unique library stills. Empty = miss."""
    rec = record
    if rec is None and disc_hash:
        rec = lookup_local(disc_hash)
    assignments: list[dict[str, Any]] = []
    show = ""
    season: int | None = None
    if rec:
        assignments = join_titles(titles, rec)
        show, season = media_from_record(rec)
    if not assignments and stills and library_index:
        assignments = assignments_from_stills(titles, stills, library_index)
        if assignments:
            season = int(assignments[0]["season"])
            show = show or Path(nas_share).name
    if not assignments or season is None:
        return {}
    if not show:
        show = Path(nas_share).name or "Unknown"
    present: set[int] = set()
    for path in library_mkv_paths(Path(nas_share) / f"Season {season}"):
        parsed = parse_episode_filename(path.name)
        if parsed and parsed["season"] == season:
            present.add(int(parsed["episode"]))
    nums = [int(a["episode"]) for a in assignments]
    missing = set(range(min(nums), max(nums) + 1)) - present if nums else set()
    episode_names: dict[int, str] = {}
    query = show or disc_name
    try:
        from ripknife.tvmaze import fetch_season_episode_names, show_query_from_disc_name

        q = show if show else (show_query_from_disc_name(query) or query)
        for pair in fetch_season_episode_names(q, int(season)):
            if not isinstance(pair, (tuple, list)) or len(pair) < 2:
                continue
            n, t = pair[0], pair[1]
            if isinstance(n, int) and isinstance(t, str) and t.strip():
                episode_names[n] = t.strip()
    except (OSError, TimeoutError, ValueError, TypeError, ImportError, AttributeError):
        episode_names = {}
    return tv_payload_from_assignments(
        disc_id=disc_id,
        disc_name=disc_name,
        show=show,
        season=season,
        nas_share=nas_share,
        titles=titles,
        assignments=assignments,
        missing_episodes=missing,
        episode_names=episode_names,
    )


def apply_cuehash_map(
    *,
    disc_id: str,
    disc_name: str,
    titles: list[dict[str, Any]],
    disc_hash: str | None,
    nas_share: str,
    write_manifest: Callable[[TvDiscManifest], Path],
    stills: dict[int, bytes] | None = None,
    library_index: dict[str, list[str]] | None = None,
    record: dict[str, Any] | None = None,
    maps_dir: Path | None = None,
) -> Path | None:
    payload = try_cuehash_payload(
        disc_id=disc_id,
        disc_name=disc_name,
        titles=titles,
        disc_hash=disc_hash,
        nas_share=nas_share,
        stills=stills,
        library_index=library_index,
        record=record,
    )
    dest = write_if_mapped(payload, write_manifest)
    if dest is None:
        return None
    if maps_dir is not None and disc_hash and stills and library_index and record is None:
        assignments = assignments_from_stills(titles, stills, library_index)
        show, season = Path(nas_share).name, 1
        if assignments:
            season = int(assignments[0]["season"])
            show = show or disc_name
            persist_light_record(
                maps_dir,
                content_hash=disc_hash,
                volume=disc_name,
                titles=titles,
                assignments=assignments,
                show=show,
                season=season,
            )
    return dest


def write_if_mapped(payload: dict[str, Any], write_manifest: Callable[[TvDiscManifest], Path]) -> Path | None:
    if not payload:
        return None
    model = TvDiscManifest.model_validate(payload)
    return write_manifest(model)


def persist_light_record(
    dest_dir: Path,
    *,
    content_hash: str,
    volume: str,
    titles: list[dict[str, Any]],
    assignments: list[dict[str, Any]],
    show: str,
    season: int,
) -> Path:
    by_id = {int(a["title_id"]): a for a in assignments}
    rows = []
    for title in titles:
        try:
            idx = int(title["index"])
        except (KeyError, TypeError, ValueError):
            continue
        hit = by_id.get(idx)
        item: dict[str, Any] = {"type": "episode", "title": "", "season": None, "episode": None}
        ident: dict[str, Any] = {"method": "hash", "confidence": "low", "profile": "series"}
        if hit:
            item = {
                "type": "episode",
                "title": hit.get("name") or "",
                "season": hit.get("season"),
                "episode": hit.get("episode"),
            }
            ident = {
                "method": "hash",
                "confidence": "high",
                "profile": "series",
                "how": "unique JPEG vs library filename",
            }
        rows.append(
            {
                "sourceFile": title.get("source_file") or "",
                "durationSec": title.get("duration_sec"),
                "size": title.get("size_bytes"),
                "item": item,
                "identity": ident,
            }
        )
    record = {
        "schema": "bd-match/1",
        "contentHash": content_hash,
        "volume": volume,
        "media": {"type": "series", "title": show, "season": season},
        "titles": rows,
    }
    return save_record(dest_dir, record)
