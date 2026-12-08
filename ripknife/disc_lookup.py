"""Signature web lookup for generic-label discs.

Uses the OpenRouter key already configured for mapping (web plugin), or
``RIPKNIFE_LOOKUP_URL`` when a local proxy owns that call. A hit is accepted
only when a page's runtime matches the feature. One title is ``unique``,
two or more are ``ambiguous``, and anything else is ``none``. A unique hit
is cached and, when size or a content id is known, written to
``fingerprints.yaml`` so the next insert does not search again.
"""

from __future__ import annotations

import http.client
import ipaddress
import json
import logging
import os
import re
import socket
import threading
import urllib.error
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import yaml

from ripknife import identify, llm

logger = logging.getLogger("ripknife.disc_lookup")

LOOKUP_ENV_URL = "RIPKNIFE_LOOKUP_URL"
LOOKUP_ENV_MODEL = "RIPKNIFE_LLM_LOOKUP_MODEL"
DURATION_MATCH_SEC = 15
CACHE_NAME = "disc-lookup-cache.json"
FINGERPRINT_HEADER = (
    "# Pressed-disc fingerprints. Duration alone never matches.\n"
)
# A parenthetical release year at the end of a title. A bare title such as
# "1917" is the film name, not the year.
_YEAR_SUFFIX_RE = re.compile(r"[\(\[]\s*((?:19|20)\d{2})\s*[\)\]]\s*$")
_EDITION_RE = re.compile(
    r"\b(?:3d|4k|uhd|ultra hd|blu-?ray)\b",
    re.IGNORECASE,
)
_CLOCK_TOKEN_RE = re.compile(r"(?<!\d)(\d{1,2}):(\d{2})(?::(\d{2}))?(?!\d)")
_FINGERPRINT_LOCK = threading.Lock()


@dataclass(frozen=True)
class DiscSignature:
    """Measurements that identify a pressed disc without using its label."""

    label: str
    feature_duration_sec: int
    feature_size_bytes: int | None
    extra_durations_sec: tuple[int, ...]
    content_id: str | None

    def cache_key(self) -> str:
        extras = ",".join(str(item) for item in self.extra_durations_sec)
        cid = _compact_content_id(self.content_id) or "-"
        size = self.feature_size_bytes if self.feature_size_bytes else 0
        return f"{cid}|{self.feature_duration_sec}|{size}|{extras}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "label": self.label,
            "feature_duration_sec": self.feature_duration_sec,
            "feature_size_bytes": self.feature_size_bytes,
            "extra_durations_sec": list(self.extra_durations_sec),
            "content_id": self.content_id,
        }


@dataclass(frozen=True)
class DiscHit:
    title: str
    year: int | None
    url: str
    duration_sec: int
    matched: tuple[str, ...]
    animated: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "year": self.year,
            "url": self.url,
            "duration_sec": self.duration_sec,
            "matched": list(self.matched),
            "animated": self.animated,
        }


@dataclass(frozen=True)
class DiscLookupResult:
    status: str
    hits: tuple[DiscHit, ...]
    cached: bool = False
    source: str = ""
    cacheable: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "cached": self.cached,
            "source": self.source,
            "hits": [hit.to_dict() for hit in self.hits],
        }


def signature_from_scan(
    scan: dict[str, Any],
    meta: dict[str, Any] | None = None,
) -> DiscSignature | None:
    """Build a signature from a scan. ``None`` when no feature duration exists."""
    meta = meta or {}
    titles = scan.get("titles") if isinstance(scan.get("titles"), list) else []
    feature = identify.feature_duration_sec(titles)
    ident = scan.get("identification") if isinstance(scan.get("identification"), dict) else {}
    recorded = ident.get("feature_duration_sec") if isinstance(ident, dict) else None
    if isinstance(recorded, int) and not isinstance(recorded, bool) and recorded > 0:
        feature = recorded
    if not isinstance(feature, int) or feature <= 0:
        return None
    extras: list[int] = []
    for row in titles:
        if not isinstance(row, dict):
            continue
        try:
            dur = int(row.get("duration_sec") or 0)
        except (TypeError, ValueError):
            continue
        if dur > 0 and abs(dur - feature) > identify.DEFAULT_RUNTIME_TOLERANCE_SEC:
            extras.append(dur)
    label = str(scan.get("disc_name") or meta.get("disc_name") or "").strip()
    content_id = ident.get("aacs_content_id") if isinstance(ident, dict) else None
    if not isinstance(content_id, str) or not content_id.strip():
        content_id = None
    return DiscSignature(
        label=label,
        feature_duration_sec=feature,
        feature_size_bytes=identify.feature_size_bytes(titles),
        extra_durations_sec=tuple(extras),
        content_id=content_id,
    )


def lookup_disc(
    signature: DiscSignature,
    *,
    env: Mapping[str, str] | None = None,
    opener: llm.Opener | None = None,
    cache_path: Path | None = None,
    fingerprint_path: Path | None = None,
    write_fingerprint: bool = True,
) -> DiscLookupResult:
    """Resolve ``signature`` from a fingerprint, the cache, a proxy, or OpenRouter."""
    known = _from_fingerprint(signature)
    if known is not None:
        return known
    cache_file = cache_path if cache_path is not None else _default_cache_path()
    cached = _read_cache(cache_file, signature.cache_key())
    if cached is not None:
        return cached
    source_env = os.environ if env is None else env
    proxy = str(source_env.get(LOOKUP_ENV_URL) or "").strip()
    if proxy:
        result = _lookup_proxy(proxy, signature, opener=opener)
    else:
        result = _lookup_openrouter(signature, env=source_env, opener=opener)
    # An injected opener is a unit test. Production fetches the page and
    # keeps a hit only when that page lists the extra lengths.
    if opener is None and result.hits and result.source in ("web", "proxy"):
        result = _confirmed_on_page(signature, result)
    else:
        result = _collapsed_result(result)
    if result.cacheable:
        _write_cache(cache_file, signature.cache_key(), result)
    if (
        write_fingerprint
        and result.status == "unique"
        and result.hits
        and result.source != "fingerprint"
    ):
        _append_fingerprint(
            signature,
            result.hits[0],
            path=fingerprint_path,
        )
    return result


def judge_candidates(
    signature: DiscSignature,
    raw_candidates: list[dict[str, Any]],
) -> DiscLookupResult:
    """Keep candidates whose stated runtime matches the feature."""
    hits: list[DiscHit] = []
    seen: set[str] = set()
    for row in raw_candidates:
        if not isinstance(row, dict):
            continue
        hit = _hit_from_row(signature, row)
        if hit is None:
            continue
        key = (hit.title.casefold(), hit.year, hit.url)
        if key in seen:
            continue
        seen.add(key)
        hits.append(hit)
    # Keep every runtime match. An extras claim is unverified until the
    # page is fetched, and that page may be the one that lists the clocks.
    return _result_for_hits(hits, source="web")


def _from_fingerprint(signature: DiscSignature) -> DiscLookupResult | None:
    fp = identify.match_known_fingerprint(
        duration_sec=signature.feature_duration_sec,
        size_bytes=signature.feature_size_bytes,
        content_id=signature.content_id,
    )
    if fp is None:
        return None
    return DiscLookupResult(
        status="unique",
        hits=(
            DiscHit(
                title=fp.title,
                year=fp.year,
                url="",
                duration_sec=fp.duration_sec,
                matched=("fingerprint",),
                animated=fp.animated,
            ),
        ),
        cached=True,
        source="fingerprint",
    )


def _hit_from_row(signature: DiscSignature, row: dict[str, Any]) -> DiscHit | None:
    title = str(row.get("title") or "").strip()
    url = str(row.get("url") or "").strip()
    if not title or identify.is_generic_disc_name(title):
        return None
    if not url.startswith(("http://", "https://")):
        return None
    try:
        duration = int(row.get("duration_sec"))
    except (TypeError, ValueError):
        return None
    if abs(duration - signature.feature_duration_sec) > DURATION_MATCH_SEC:
        return None
    matched = ["duration"]
    if row.get("content_id_seen") is True and signature.content_id:
        matched.append("content_id")
    try:
        overlap = int(row.get("extras_overlap") or 0)
    except (TypeError, ValueError):
        overlap = 0
    if overlap > 0 and signature.extra_durations_sec:
        matched.append("extras")
    year = _year(row.get("year"), title)
    return DiscHit(
        title=title,
        year=year,
        url=url,
        duration_sec=duration,
        matched=tuple(matched),
        animated=row.get("animated") is True,
    )


def _base_title(title: str) -> str:
    cleaned = _EDITION_RE.sub(" ", title)
    cleaned = cleaned.replace("(", " ").replace(")", " ")
    return re.sub(r"\s+", " ", cleaned).strip(" -:").casefold()


def _collapse_editions(hits: list[DiscHit]) -> list[DiscHit]:
    """One film released as Blu-ray, 3D, and 4K is one title.

    The same name in a different year stays a separate film.
    """
    groups: dict[tuple[str, int | None], list[DiscHit]] = {}
    for hit in hits:
        groups.setdefault((_base_title(hit.title), hit.year), []).append(hit)
    return [
        min(group, key=lambda hit: (len(hit.title), hit.title))
        for group in groups.values()
    ]


def _result_for_hits(
    hits: list[DiscHit],
    *,
    source: str,
    cacheable: bool = True,
) -> DiscLookupResult:
    if len(hits) == 1:
        status = "unique"
    elif len(hits) > 1:
        status = "ambiguous"
    else:
        status = "none"
    return DiscLookupResult(
        status=status,
        hits=tuple(hits),
        source=source,
        cacheable=cacheable,
    )


def _collapsed_result(result: DiscLookupResult) -> DiscLookupResult:
    collapsed = _collapse_editions(list(result.hits))
    return _result_for_hits(
        collapsed,
        source=result.source,
        cacheable=result.cacheable,
    )


def _clock(seconds: int) -> str:
    minutes, sec = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{sec:02d}"
    return f"{minutes}:{sec:02d}"


def _year(value: object, title: str) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and 1880 <= value <= 2100:
        return value
    if isinstance(value, str) and value.strip().isdigit():
        number = int(value.strip())
        if 1880 <= number <= 2100:
            return number
    match = _YEAR_SUFFIX_RE.search(title.strip())
    if match:
        return int(match.group(1))
    return None


def _lookup_openrouter(
    signature: DiscSignature,
    *,
    env: Mapping[str, str],
    opener: llm.Opener | None,
) -> DiscLookupResult:
    key = llm._api_key(env)
    if not key:
        logger.info("disc lookup skipped: no OpenRouter key")
        return DiscLookupResult(status="none", hits=(), source="web", cacheable=False)
    model = str(env.get(LOOKUP_ENV_MODEL) or "").strip() or llm.resolve_model(env, call="map")
    body = {
        "model": model,
        "temperature": 0,
        "max_tokens": 800,
        "plugins": [{"id": "web", "max_results": 5}],
        "messages": [{"role": "user", "content": _search_prompt(signature)}],
    }
    result = llm._post(
        body,
        api_key=key,
        opener=opener,
        timeout=llm.MAP_TOOL_ROUND_TIMEOUT_SEC,
        rate_limit_attempts=2,
        rate_limit_cooldown_sec=llm.MAP_RATE_LIMIT_COOLDOWN_SEC,
    )
    if result.payload is None:
        logger.info("disc lookup web call failed: %s", result.failure)
        return DiscLookupResult(status="none", hits=(), source="web", cacheable=False)
    judged = judge_candidates(signature, _candidates_from_text(llm._message_text(result.payload)))
    logger.info(
        "disc lookup %s duration=%ss hits=%s",
        judged.status,
        signature.feature_duration_sec,
        ", ".join(hit.title for hit in judged.hits) or "-",
    )
    return judged


def _lookup_proxy(
    url: str,
    signature: DiscSignature,
    *,
    opener: llm.Opener | None,
) -> DiscLookupResult:
    data = json.dumps(signature.to_dict()).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    open_fn = opener if opener is not None else urllib.request.urlopen
    try:
        with open_fn(req, timeout=60) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError, ValueError):
        logger.info("disc lookup proxy failed")
        return DiscLookupResult(status="none", hits=(), source="proxy", cacheable=False)
    if not isinstance(payload, dict):
        return DiscLookupResult(status="none", hits=(), source="proxy", cacheable=False)
    rows = payload.get("candidates")
    if not isinstance(rows, list):
        rows = payload.get("hits")
    if not isinstance(rows, list):
        return DiscLookupResult(status="none", hits=(), source="proxy", cacheable=False)
    judged = judge_candidates(signature, [row for row in rows if isinstance(row, dict)])
    return DiscLookupResult(status=judged.status, hits=judged.hits, source="proxy")


def _confirmed_on_page(
    signature: DiscSignature,
    result: DiscLookupResult,
) -> DiscLookupResult:
    """Drop hits whose page does not list the extra lengths.

    A runtime within 15 seconds of a 100-minute feature matches many films.
    The extra clock times are what make one page unique.
    """
    distinct = _distinct_durations(signature.extra_durations_sec)
    need = _extra_need(len(distinct))
    content_id = _compact_content_id(signature.content_id)
    kept: list[DiscHit] = []
    readable = 0
    for hit in result.hits:
        text = _fetch_page(hit.url)
        if not text:
            logger.info("disc lookup dropped %s: page unreadable", hit.title)
            continue
        readable += 1
        found = _matched_extra_count(text, distinct)
        compact = re.sub(r"[^0-9A-Fa-f]", "", text).upper()
        cid_seen = bool(content_id) and content_id in compact
        if found < need and not cid_seen:
            logger.info(
                "disc lookup dropped %s: page lists %s/%s extras",
                hit.title,
                found,
                need,
            )
            continue
        matched = ["duration"]
        if cid_seen:
            matched.append("content_id")
        if found:
            matched.append("extras")
        kept.append(replace(hit, matched=tuple(matched)))
    # Every listing failed to load: retry next time instead of caching none.
    cacheable = readable > 0
    return _collapsed_result(
        DiscLookupResult(
            status="none",
            hits=tuple(kept),
            source=result.source,
            cacheable=cacheable,
        )
    )


def _extra_need(count: int) -> int:
    """How many distinct extra lengths a page must list. One needs that one."""
    return 1 if count == 1 else 2


def _distinct_durations(durations: tuple[int, ...]) -> tuple[int, ...]:
    seen: list[int] = []
    for item in durations:
        if item not in seen:
            seen.append(item)
    return tuple(seen)


def _clock_seconds(match: re.Match[str]) -> int:
    tail = match.group(3)
    if tail is None:
        return int(match.group(1)) * 60 + int(match.group(2))
    return int(match.group(1)) * 3600 + int(match.group(2)) * 60 + int(tail)


def _matched_extra_count(text: str, durations: tuple[int, ...]) -> int:
    """How many distinct required lengths appear as whole clock tokens.

    One ``5:28`` on the page satisfies a single 328-second extra. It does not
    also satisfy a second 328-second extra, or the digits inside ``15:28``.
    """
    available: dict[int, int] = {}
    for match in _CLOCK_TOKEN_RE.finditer(text):
        seconds = _clock_seconds(match)
        available[seconds] = available.get(seconds, 0) + 1
    found = 0
    for seconds in durations:
        count = available.get(seconds, 0)
        if count <= 0:
            continue
        available[seconds] = count - 1
        found += 1
    return found


def _page_lists_duration(text: str, seconds: int) -> bool:
    """True when ``text`` contains ``seconds`` as a whole clock token.

    ``5:28`` must not match inside ``15:28``.
    """
    for match in _CLOCK_TOKEN_RE.finditer(text):
        hours = match.group(3)
        if hours is None:
            found = int(match.group(1)) * 60 + int(match.group(2))
        else:
            found = (
                int(match.group(1)) * 3600
                + int(match.group(2)) * 60
                + int(hours)
            )
        if found == seconds:
            return True
    return False


class _PublicRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse a redirect onto a private or local address."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _public_http_url(newurl):
            raise urllib.error.URLError("refusing non-public redirect")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _public_targets(url: str) -> tuple[str, int, tuple[str, ...]] | None:
    """Hostname, port, and public addresses for ``url``.

    ``None`` when the URL is malformed or any resolved address is loopback,
    private, link-local, or otherwise not global. A bad port does not raise.
    """
    try:
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            return None
        port = parsed.port
    except ValueError:
        return None
    host = parsed.hostname
    if port is None:
        port = 443 if parsed.scheme == "https" else 80
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is not None:
        if not literal.is_global:
            return None
        return host, port, (host,)
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError, OSError, ValueError):
        return None
    addresses: list[str] = []
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0])
        except ValueError:
            return None
        if not ip.is_global:
            return None
        if info[4][0] not in addresses:
            addresses.append(info[4][0])
    if not addresses:
        return None
    return host, port, tuple(addresses)


def _public_http_url(url: str) -> bool:
    """True when ``url`` is http(s) and every resolved address is public."""
    return _public_targets(url) is not None


class _PinnedHTTPConnection(http.client.HTTPConnection):
    """HTTP connection that dials ``pin`` while keeping the original Host."""

    def __init__(self, host: str, port: int | None = None, *, pin: str, **kwargs: Any):
        super().__init__(host, port, **kwargs)
        self._pin = pin

    def connect(self) -> None:
        sock = socket.create_connection((self._pin, self.port), self.timeout, self.source_address)
        try:
            _require_public_peer(sock)
        except BaseException:
            sock.close()
            raise
        self.sock = sock


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """HTTPS connection that dials ``pin`` and uses the hostname for TLS."""

    def __init__(self, host: str, port: int | None = None, *, pin: str, **kwargs: Any):
        super().__init__(host, port, **kwargs)
        self._pin = pin

    def connect(self) -> None:
        sock = socket.create_connection((self._pin, self.port), self.timeout, self.source_address)
        try:
            _require_public_peer(sock)
            self.sock = self._context.wrap_socket(sock, server_hostname=self.host)
        except BaseException:
            sock.close()
            raise


def _require_public_peer(sock: socket.socket) -> None:
    peer = ipaddress.ip_address(sock.getpeername()[0])
    if not peer.is_global:
        raise OSError("connected peer is not public")


class _SafeHTTPHandler(urllib.request.HTTPHandler):
    """Open HTTP after pinning a public address from this request."""

    def http_open(self, req: urllib.request.Request):
        targets = _public_targets(req.full_url)
        if targets is None:
            raise urllib.error.URLError("refusing non-public url")
        _host, _port, addresses = targets
        pin = addresses[0]

        def factory(host: str, timeout: float = socket._GLOBAL_DEFAULT_TIMEOUT, **kwargs: Any):
            return _PinnedHTTPConnection(host, timeout=timeout, pin=pin, **kwargs)

        return self.do_open(factory, req)


class _SafeHTTPSHandler(urllib.request.HTTPSHandler):
    """Open HTTPS after pinning a public address from this request."""

    def https_open(self, req: urllib.request.Request):
        targets = _public_targets(req.full_url)
        if targets is None:
            raise urllib.error.URLError("refusing non-public url")
        _host, _port, addresses = targets
        pin = addresses[0]

        def factory(host: str, timeout: float = socket._GLOBAL_DEFAULT_TIMEOUT, **kwargs: Any):
            return _PinnedHTTPSConnection(host, timeout=timeout, pin=pin, **kwargs)

        return self.do_open(factory, req, context=self._context)


def _fetch_page(url: str) -> str:
    # Empty ProxyHandler replaces the default one. These fetches dial the
    # listing host directly, so ambient proxy credentials must not be sent there.
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        _SafeHTTPHandler,
        _SafeHTTPSHandler,
        _PublicRedirect,
    )
    try:
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": "ripknife/disc-lookup",
                "Accept": "text/html,application/json",
            },
            method="GET",
        )
        with opener.open(req, timeout=20) as resp:
            raw = resp.read(1_000_000)
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return ""
    return raw.decode("utf-8", "replace")


def _search_prompt(signature: DiscSignature) -> str:
    distinct = _distinct_durations(signature.extra_durations_sec)
    quoted = " ".join(f'"{_clock(item)}"' for item in distinct)
    feature_clock = _clock(signature.feature_duration_sec)
    # The example year used to be 1991, and the web plugin searched that year
    # instead of the extra lengths. Keep the example free of a real year.
    return (
        f"Search query: Blu-ray {quoted}\n"
        "The volume label is not a title. Return JSON only.\n"
        '{"candidates":[{"title":"","year":null,"url":"https://",'
        '"duration_sec":0,"animated":false}]}\n'
        f"Feature length is {feature_clock} ({signature.feature_duration_sec} "
        "seconds). Include a candidate only when the page lists at least "
        f"{_extra_need(len(distinct))} "
        "of those extra clock times and its runtime is within "
        f"{DURATION_MATCH_SEC} seconds of {signature.feature_duration_sec}. "
        "duration_sec is that page runtime in seconds. animated is true for a "
        "cartoon or animated feature. If two films fit, return both. If none, "
        'return {"candidates":[]}.'
    )


def _candidates_from_text(text: str) -> list[dict[str, Any]]:
    raw = llm._json_payload(text)
    data = _load_json_object(raw)
    if data is None:
        start = raw.find("{")
        end = raw.rfind("}")
        if start >= 0 and end > start:
            data = _load_json_object(raw[start : end + 1])
    if not isinstance(data, dict):
        return []
    rows = data.get("candidates")
    if not isinstance(rows, list):
        return []
    return [row for row in rows if isinstance(row, dict)]


def _load_json_object(text: str) -> dict[str, Any] | None:
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def _compact_content_id(content_id: str | None) -> str:
    if not content_id:
        return ""
    text = content_id.strip()
    if text[:2].lower() == "0x":
        text = text[2:]
    return re.sub(r"[^0-9A-Fa-f]", "", text).upper()


def _personal_config_dir() -> Path | None:
    """First config directory that is not the tracked ``configs/`` tree."""
    from ripknife.paths import INSTALL_ROOT, config_search_dirs

    tracked = (INSTALL_ROOT / "configs").resolve()
    for directory in config_search_dirs():
        if directory.resolve() == tracked:
            continue
        return directory
    return None


def _default_cache_path() -> Path | None:
    directory = _personal_config_dir()
    if directory is None:
        return None
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError:
        return None
    return directory / CACHE_NAME


def _read_cache(path: Path | None, key: str) -> DiscLookupResult | None:
    if path is None or not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    entries = data.get("entries") if isinstance(data, dict) else None
    if not isinstance(entries, dict):
        return None
    row = entries.get(key)
    if not isinstance(row, dict):
        return None
    status = row.get("status")
    if status not in ("unique", "ambiguous", "none"):
        return None
    hits: list[DiscHit] = []
    for item in row.get("hits") or []:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()
        if not title:
            continue
        try:
            duration = int(item.get("duration_sec") or 0)
        except (TypeError, ValueError):
            duration = 0
        year = item.get("year")
        hits.append(
            DiscHit(
                title=title,
                year=year if isinstance(year, int) else None,
                url=str(item.get("url") or ""),
                duration_sec=duration,
                matched=tuple(str(part) for part in item.get("matched") or ()),
                animated=item.get("animated") is True,
            )
        )
    return DiscLookupResult(
        status=status,
        hits=tuple(hits),
        cached=True,
        source=str(row.get("source") or "cache"),
    )


def _write_cache(path: Path | None, key: str, result: DiscLookupResult) -> None:
    if path is None or result.source == "fingerprint":
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        current: dict[str, Any] = {}
        if path.is_file():
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                current = loaded
        entries = current.get("entries")
        if not isinstance(entries, dict):
            entries = {}
        entries[key] = {
            "status": result.status,
            "source": result.source,
            "hits": [hit.to_dict() for hit in result.hits],
            "stored_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        path.write_text(
            json.dumps({"v": 1, "entries": entries}, indent=2) + "\n",
            encoding="utf-8",
        )
    except (OSError, json.JSONDecodeError, TypeError):
        logger.info("disc lookup cache write failed")


def _append_fingerprint(
    signature: DiscSignature,
    hit: DiscHit,
    *,
    path: Path | None,
) -> None:
    if hit.year is None:
        return
    if signature.feature_size_bytes is None and not signature.content_id:
        return
    dest = path if path is not None else _fingerprint_dest()
    if dest is None:
        return
    needle = _compact_content_id(signature.content_id)
    with _FINGERPRINT_LOCK:
        try:
            existing: dict[str, Any] = {}
            if dest.is_file():
                loaded = yaml.safe_load(dest.read_text(encoding="utf-8")) or {}
                if isinstance(loaded, dict):
                    existing = loaded
            items = existing.get("fingerprints")
            if not isinstance(items, list):
                items = []
            for item in items:
                if not isinstance(item, dict):
                    continue
                if str(item.get("title") or "").casefold() != hit.title.casefold():
                    continue
                if int(item.get("year") or 0) == hit.year:
                    return
            record: dict[str, Any] = {
                "title": hit.title,
                "year": hit.year,
                "duration_sec": signature.feature_duration_sec,
            }
            if signature.feature_size_bytes:
                record["size_bytes"] = int(signature.feature_size_bytes)
            else:
                # No measured size: do not let the default 250MB tolerance match
                # unrelated discs. Content-id needles still match.
                record["size_bytes"] = 0
                record["size_tol_bytes"] = 0
            if needle:
                record["content_id_needles"] = [needle]
            if hit.animated:
                record["animated"] = True
            items.append(record)
            existing["fingerprints"] = items
            dest.parent.mkdir(parents=True, exist_ok=True)
            body = yaml.safe_dump(existing, sort_keys=False, allow_unicode=True)
            temporary = dest.with_name(f"{dest.name}.tmp")
            temporary.write_text(FINGERPRINT_HEADER + body, encoding="utf-8")
            os.replace(temporary, dest)
            identify.reload_known_fingerprints(dest)
        except (OSError, yaml.YAMLError, TypeError, ValueError):
            logger.info("fingerprint write failed for %s", hit.title)


def _fingerprint_dest() -> Path | None:
    directory = _personal_config_dir()
    if directory is None:
        return None
    return directory / "fingerprints.yaml"
