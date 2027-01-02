"""TheDiscDB lookup (advisory) and local contribute export.

Lookups fail open. Join titles on ``.mpls`` source file, never MakeMKV index.
Contributions are a local JSON bundle plus the public contribute URL — nothing
is uploaded automatically.
"""

from __future__ import annotations

import hashlib
import json
import re
import struct
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

CONTRIBUTE_URL = "https://thediscdb.com/contribute"
DEFAULT_ENDPOINT = "https://thediscdb.com/graphql/"
DEFAULT_TIMEOUT = 4
MISS_TTL = 7 * 24 * 3600
HOUR_MIN_SEC = 20 * 60

_QUERY = """
query($hash: String) {
  mediaItems(where: { releases: { some: { discs: { some: {
      contentHash: { eq: $hash } } } } } }) {
    nodes {
      title year type
      externalids { tmdb imdb }
      releases {
        slug title upc year
        discs(order: { index: ASC }) {
          index name format contentHash
          titles(order: { index: ASC }) {
            sourceFile segmentMap duration size
            item { title season episode type }
          }
        }
      }
    }
  }
}
""".strip()

_TITLE_SEARCH = """
query($name: String) {
  mediaItems(where: { title: { contains: $name } }) {
    nodes { title year type }
  }
}
""".strip()


def content_hash_from_sizes(files: list[tuple[str, int]]) -> str:
    """MD5 of little-endian int64 sizes, sorted by filename (TheDiscDB)."""
    h = hashlib.md5()
    for _name, size in sorted(files, key=lambda row: row[0]):
        h.update(struct.pack("<q", int(size)))
    return h.hexdigest().upper()


def content_hash_from_root(root: Path) -> str | None:
    stream, video_ts = root / "BDMV" / "STREAM", root / "VIDEO_TS"
    try:
        if stream.is_dir():
            files = sorted(stream.glob("*.m2ts"), key=lambda p: p.name)
        elif video_ts.is_dir():
            files = sorted((p for p in video_ts.iterdir() if p.is_file()), key=lambda p: p.name)
        else:
            return None
        if not files:
            return None
        return content_hash_from_sizes([(p.name, p.stat().st_size) for p in files])
    except OSError:
        return None


def disc_mount_root(label: str | None = None) -> Path | None:
    """Best-effort UDF mount of the tray disc (Linux)."""
    import os

    user = os.environ.get("USER") or os.environ.get("LOGNAME") or ""
    candidates: list[Path] = []
    if label:
        candidates.extend(
            [
                Path("/run/media") / user / label,
                Path("/media") / user / label,
                Path("/media") / label,
            ]
        )
    for base in (Path("/run/media") / user, Path("/media") / user, Path("/media")):
        if base.is_dir():
            candidates.extend(sorted(base.iterdir()) if base.exists() else [])
    seen: set[Path] = set()
    for path in candidates:
        if path in seen or not path.is_dir():
            continue
        seen.add(path)
        if (path / "BDMV" / "STREAM").is_dir() or (path / "VIDEO_TS").is_dir():
            return path
    return None


def ensure_tray_mounted(
    device: str = "/dev/sr0",
    label: str | None = None,
) -> Path | None:
    """Return the UDF root, mounting the tray with udisksctl if needed."""
    import subprocess

    hit = disc_mount_root(label)
    if hit is not None:
        return hit
    try:
        subprocess.run(
            ["udisksctl", "mount", "-b", device],
            check=False,
            capture_output=True,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        return disc_mount_root(label)
    return disc_mount_root(label)


def parse_episode(val: Any) -> tuple[int | None, int | None]:
    if isinstance(val, bool):
        return None, None
    if isinstance(val, int):
        return val, val
    text = str(val or "").strip()
    match = re.match(r"^(\d+)\s*[-–]\s*(\d+)$", text)
    if match:
        start, end = int(match.group(1)), int(match.group(2))
        if end < start:
            start, end = end, start
        if end - start + 1 > 8:
            return None, None
        return start, end
    if text.isdigit():
        n = int(text)
        return n, n
    return None, None


def _norm_source(value: str | None) -> str:
    return (value or "").strip().lower()


def join_titles(our_titles: list[dict[str, Any]], their_disc: dict[str, Any]) -> list[dict[str, Any]]:
    """Map our scan rows onto DiscDB episode assignments by ``source_file``."""
    their = their_disc.get("titles") or []
    by_source: dict[str, list[dict[str, Any]]] = {}
    for row in their:
        by_source.setdefault(_norm_source(row.get("sourceFile")), []).append(row)
    out: list[dict[str, Any]] = []
    for ours in our_titles:
        src = _norm_source(str(ours.get("source_file") or ""))
        cands = by_source.get(src) or []
        if len(cands) != 1:
            continue
        item = cands[0].get("item") or {}
        if not item:
            continue
        start, end = parse_episode(item.get("episode"))
        name = str(item.get("title") or "")
        if start is None or "play all" in name.lower():
            continue
        out.append(
            {
                "title_id": int(ours["index"]),
                "season": item.get("season"),
                "episode": start,
                "episode_end": end if end != start else None,
                "name": name,
                "source_file": ours.get("source_file"),
            }
        )
    return out


def mpls_order_assignments(
    titles: list[dict[str, Any]],
    *,
    start_episode: int,
    min_sec: int = HOUR_MIN_SEC,
) -> list[dict[str, Any]]:
    """Hour titles sorted by ``.mpls`` name → sequential episodes on this disc."""
    hour = [
        row
        for row in titles
        if int(row.get("duration_sec") or 0) >= min_sec and str(row.get("source_file") or "").endswith(".mpls")
    ]
    hour.sort(key=lambda row: str(row.get("source_file") or ""))
    out: list[dict[str, Any]] = []
    for offset, row in enumerate(hour):
        out.append(
            {
                "title_id": int(row["index"]),
                "episode": start_episode + offset,
                "source_file": row.get("source_file"),
                "name": "",
            }
        )
    return out


def query_api(
    disc_hash: str,
    *,
    endpoint: str = DEFAULT_ENDPOINT,
    timeout: float = DEFAULT_TIMEOUT,
) -> dict[str, Any] | None:
    payload = json.dumps({"query": _QUERY, "variables": {"hash": disc_hash}}).encode()
    req = urllib.request.Request(
        endpoint,
        data=payload,
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "ripknife/discdb (+https://github.com/DataKnifeAI/ripknife)",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, ValueError, OSError, json.JSONDecodeError):
        return None
    return body.get("data") if isinstance(body, dict) else None


def search_title(name: str, *, endpoint: str = DEFAULT_ENDPOINT, timeout: float = DEFAULT_TIMEOUT) -> list[dict[str, Any]]:
    payload = json.dumps({"query": _TITLE_SEARCH, "variables": {"name": name}}).encode()
    req = urllib.request.Request(
        endpoint,
        data=payload,
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "ripknife/discdb (+https://github.com/DataKnifeAI/ripknife)",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, ValueError, OSError, json.JSONDecodeError):
        return []
    nodes = (((body or {}).get("data") or {}).get("mediaItems") or {}).get("nodes") or []
    return [n for n in nodes if isinstance(n, dict)]


def find_disc(data: dict[str, Any] | None, disc_hash: str) -> dict[str, Any] | None:
    nodes = (((data or {}).get("mediaItems") or {}).get("nodes")) or []
    want = (disc_hash or "").upper()
    for node in nodes:
        for rel in node.get("releases") or []:
            for disc in rel.get("discs") or []:
                if (disc.get("contentHash") or "").upper() == want:
                    return {"node": node, "release": rel, "disc": disc}
    return None


def write_contribute_bundle(
    dest_dir: Path,
    *,
    disc_id: str,
    content_hash: str,
    titles: list[dict[str, Any]],
    makemkv_log: str | None = None,
) -> Path:
    dest_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "disc_id": disc_id,
        "content_hash": content_hash,
        "contribute_url": CONTRIBUTE_URL,
        "fetched": time.time(),
        "titles": titles,
        "note": "Structure only. Submit via thediscdb.com/contribute (Chrome/Edge). No video uploaded.",
    }
    path = dest_dir / f"{disc_id}.json"
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    if makemkv_log:
        (dest_dir / f"{disc_id}.makemkv.log").write_text(makemkv_log, encoding="utf-8")
    return path


SCHEMA = "bd-match/1"


def db_dirs() -> list[Path]:
    """RIPKNIFE_DISC_DB, sibling cuehash/discs, then <config>/discs."""
    import os

    dirs: list[Path] = []
    raw = str(os.environ.get("RIPKNIFE_DISC_DB") or "").strip()
    if raw:
        dirs.append(Path(raw))
    extra = str(os.environ.get("RIPKNIFE_CUEHASH") or "").strip()
    if extra:
        dirs.append(Path(extra) / "discs")
    try:
        from ripknife.paths import config_search_dirs

        for directory in config_search_dirs():
            dirs.append(directory.parent / "cuehash" / "discs")
            dirs.append(directory / "discs")
    except (OSError, ImportError):
        pass
    seen: set[Path] = set()
    out: list[Path] = []
    for path in dirs:
        if path in seen:
            continue
        seen.add(path)
        out.append(path)
    return out


def load_record(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"disc record must be an object: {path}")
    return data


def save_record(dest_dir: Path, record: dict[str, Any]) -> Path:
    digest = str(record.get("contentHash") or "").strip().upper()
    if not digest:
        raise ValueError("contentHash is required")
    record = dict(record)
    record["schema"] = record.get("schema") or SCHEMA
    record["contentHash"] = digest
    dest_dir.mkdir(parents=True, exist_ok=True)
    path = dest_dir / f"{digest}.json"
    path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    return path


def lookup_local(disc_hash: str, db_dir: Path | None = None) -> dict[str, Any] | None:
    want = (disc_hash or "").strip().upper()
    if not want:
        return None
    roots = [db_dir] if db_dir is not None else db_dirs()
    for root in roots:
        if root is None:
            continue
        path = Path(root) / f"{want}.json"
        if not path.is_file():
            continue
        try:
            data = load_record(path)
        except (OSError, ValueError, json.JSONDecodeError):
            continue
        if str(data.get("contentHash") or "").upper() == want:
            return data
    return None
