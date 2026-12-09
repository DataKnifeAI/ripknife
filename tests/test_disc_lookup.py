"""Signature web lookup: judge hits, cache, proxy, and fingerprint write-back."""

from __future__ import annotations

import json
import socket
import urllib.error
from dataclasses import replace
from pathlib import Path

import pytest

from ripknife import disc_lookup, identify, map_tools, media_match


@pytest.fixture(autouse=True)
def _no_personal_fingerprints(monkeypatch: pytest.MonkeyPatch) -> None:
    """Lookup tests must not match the operator's fingerprints.yaml."""
    monkeypatch.setattr(identify, "KNOWN_DISC_FINGERPRINTS", ())


def _logical_scan() -> dict:
    return {
        "disc_name": "LOGICAL_VOLUME_ID",
        "titles": [
            {"index": 0, "duration_sec": 5996, "size_bytes": 11397666816},
            {"index": 1, "duration_sec": 812, "size_bytes": 605829120},
            {"index": 2, "duration_sec": 528},
            {"index": 3, "duration_sec": 328},
            {"index": 4, "duration_sec": 424},
        ],
        "identification": {
            "is_generic_label": True,
            "aacs_content_id": "0x80000000000000012CD8000000000002",
            "feature_duration_sec": 5996,
        },
    }


def _signature() -> disc_lookup.DiscSignature:
    signature = disc_lookup.signature_from_scan(_logical_scan())
    assert signature is not None
    return signature


def test_signature_from_generic_disc() -> None:
    signature = _signature()
    assert signature.feature_duration_sec == 5996
    assert signature.feature_size_bytes == 11397666816
    assert signature.extra_durations_sec == (812, 528, 328, 424)
    assert signature.content_id == "0x80000000000000012CD8000000000002"
    assert "12CD8" in signature.cache_key()


def test_judge_unique_ambiguous_and_none() -> None:
    signature = _signature()
    one = disc_lookup.judge_candidates(
        signature,
        [
            {
                "title": "Example Film",
                "year": 2004,
                "url": "https://example.test/film",
                "duration_sec": 5994,
                "extras_overlap": 2,
                "content_id_seen": True,
            }
        ],
    )
    assert one.status == "unique"
    assert one.hits[0].matched == ("duration", "content_id", "extras")

    two = disc_lookup.judge_candidates(
        signature,
        [
            {
                "title": "Example Film",
                "year": 2004,
                "url": "https://example.test/a",
                "duration_sec": 5996,
            },
            {
                "title": "Other Film",
                "year": 2011,
                "url": "https://example.test/b",
                "duration_sec": 6000,
            },
        ],
    )
    assert two.status == "ambiguous"
    assert [hit.title for hit in two.hits] == ["Example Film", "Other Film"]

    dropped = disc_lookup.judge_candidates(
        signature,
        [
            {
                "title": "Too Far",
                "year": 2001,
                "url": "https://example.test/c",
                "duration_sec": 5400,
            },
            {
                "title": "No Page",
                "year": 2001,
                "url": "",
                "duration_sec": 5996,
            },
        ],
    )
    assert dropped.status == "none"


def test_extras_beat_a_runtime_only_page(monkeypatch) -> None:
    signature = _signature()
    judged = disc_lookup.judge_candidates(
        signature,
        [
            {
                "title": "Other Film",
                "year": 2011,
                "url": "https://example.test/other",
                "duration_sec": 6000,
                "extras_overlap": 0,
            },
            {
                "title": "The Polar Express",
                "year": 2004,
                "url": "https://example.test/polar",
                "duration_sec": 6000,
                "extras_overlap": 1,
                "animated": True,
            },
        ],
    )
    assert [hit.title for hit in judged.hits] == ["Other Film", "The Polar Express"]

    def fetch(url: str) -> str:
        if url.endswith("/polar"):
            return "Extras 13:32 and 8:48"
        return "100 minutes"

    monkeypatch.setattr(disc_lookup, "_fetch_page", fetch)
    confirmed = disc_lookup._confirmed_on_page(signature, judged)
    assert confirmed.status == "unique"
    assert confirmed.hits[0].title == "The Polar Express"
    assert confirmed.hits[0].animated is True


def test_page_must_list_extra_clocks(monkeypatch) -> None:
    signature = _signature()
    hit = disc_lookup.DiscHit(
        title="Hudson Hawk",
        year=1991,
        url="https://example.test/hawk",
        duration_sec=6000,
        matched=("duration",),
    )
    result = disc_lookup.DiscLookupResult(status="unique", hits=(hit,), source="web")
    monkeypatch.setattr(disc_lookup, "_fetch_page", lambda _url: "100 minutes")
    assert disc_lookup._confirmed_on_page(signature, result).status == "none"

    polar = disc_lookup.DiscHit(
        title="The Polar Express",
        year=2004,
        url="https://example.test/polar",
        duration_sec=6000,
        matched=("duration",),
        animated=True,
    )
    listed = disc_lookup.DiscLookupResult(status="unique", hits=(polar,), source="web")
    monkeypatch.setattr(
        disc_lookup,
        "_fetch_page",
        lambda _url: "Feature 100 min. Extras 13:32, 8:48, 5:28, 7:04.",
    )
    confirmed = disc_lookup._confirmed_on_page(signature, listed)
    assert confirmed.status == "unique"
    assert confirmed.hits[0].title == "The Polar Express"
    assert "extras" in confirmed.hits[0].matched


def test_same_film_across_editions_is_unique() -> None:
    signature = _signature()
    judged = disc_lookup.judge_candidates(
        signature,
        [
            {
                "title": "The Polar Express",
                "year": 2004,
                "url": "https://example.test/bd",
                "duration_sec": 6000,
                "extras_overlap": 4,
                "animated": True,
            },
            {
                "title": "The Polar Express 3D",
                "year": 2004,
                "url": "https://example.test/3d",
                "duration_sec": 6000,
                "extras_overlap": 4,
                "animated": True,
            },
            {
                "title": "The Polar Express 4K",
                "year": 2004,
                "url": "https://example.test/4k",
                "duration_sec": 6000,
                "extras_overlap": 4,
                "animated": True,
            },
        ],
    )
    assert [hit.url for hit in judged.hits] == [
        "https://example.test/bd",
        "https://example.test/3d",
        "https://example.test/4k",
    ]
    collapsed = disc_lookup._collapsed_result(judged)
    assert collapsed.status == "unique"
    assert collapsed.hits[0].title == "The Polar Express"


def test_same_title_different_years_stay_separate() -> None:
    signature = _signature()
    judged = disc_lookup.judge_candidates(
        signature,
        [
            {
                "title": "The Polar Express",
                "year": 2004,
                "url": "https://example.test/2004",
                "duration_sec": 6000,
                "extras_overlap": 4,
            },
            {
                "title": "The Polar Express",
                "year": 1991,
                "url": "https://example.test/1991",
                "duration_sec": 6000,
                "extras_overlap": 4,
            },
        ],
    )
    assert judged.status == "ambiguous"
    assert {hit.year for hit in judged.hits} == {2004, 1991}


def test_confirmation_keeps_a_readable_edition(monkeypatch) -> None:
    signature = _signature()
    short = disc_lookup.DiscHit(
        title="The Polar Express",
        year=2004,
        url="https://example.test/bd",
        duration_sec=6000,
        matched=("duration",),
        animated=True,
    )
    four_k = disc_lookup.DiscHit(
        title="The Polar Express 4K",
        year=2004,
        url="https://example.test/4k",
        duration_sec=6000,
        matched=("duration",),
        animated=True,
    )
    listed = disc_lookup.DiscLookupResult(
        status="ambiguous",
        hits=(short, four_k),
        source="web",
    )

    def fetch(url: str) -> str:
        if url.endswith("/4k"):
            return "Extras 13:32 and 8:48"
        return ""

    monkeypatch.setattr(disc_lookup, "_fetch_page", fetch)
    confirmed = disc_lookup._confirmed_on_page(signature, listed)
    assert confirmed.status == "unique"
    assert confirmed.hits[0].title == "The Polar Express 4K"
    assert confirmed.cacheable is True


def test_unreadable_pages_are_not_cached(monkeypatch) -> None:
    signature = _signature()
    hit = disc_lookup.DiscHit(
        title="The Polar Express",
        year=2004,
        url="https://example.test/bd",
        duration_sec=6000,
        matched=("duration",),
    )
    listed = disc_lookup.DiscLookupResult(status="unique", hits=(hit,), source="web")
    monkeypatch.setattr(disc_lookup, "_fetch_page", lambda _url: "")
    confirmed = disc_lookup._confirmed_on_page(signature, listed)
    assert confirmed.status == "none"
    assert confirmed.cacheable is False


def test_clock_token_is_not_a_prefix() -> None:
    assert disc_lookup._page_lists_duration("15:28 and 17:04", 5 * 60 + 28) is False
    assert disc_lookup._page_lists_duration("5:28 and 7:04", 5 * 60 + 28) is True
    assert disc_lookup._page_lists_duration("05:28", 5 * 60 + 28) is True
    repeated = (328, 328, 424, 424)
    assert disc_lookup._matched_extra_count("only 5:28", repeated) == 1
    assert disc_lookup._extra_need(len(disc_lookup._distinct_durations(repeated))) == 2
    assert disc_lookup._matched_extra_count("5:28 and 7:04", repeated) == 2


def test_page_text_does_not_set_animation(monkeypatch) -> None:
    signature = _signature()
    hit = disc_lookup.DiscHit(
        title="Example Film",
        year=2004,
        url="https://example.test/live",
        duration_sec=6000,
        matched=("duration",),
        animated=False,
    )
    listed = disc_lookup.DiscLookupResult(status="unique", hits=(hit,), source="web")
    monkeypatch.setattr(
        disc_lookup,
        "_fetch_page",
        lambda _url: "animated menus. Extras 13:32 and 8:48",
    )
    confirmed = disc_lookup._confirmed_on_page(signature, listed)
    assert confirmed.status == "unique"
    assert confirmed.hits[0].animated is False


def test_private_urls_are_refused() -> None:
    assert disc_lookup._public_http_url("http://127.0.0.1/secret") is False
    assert disc_lookup._public_http_url("http://169.254.169.254/") is False
    assert disc_lookup._public_http_url("http://10.1.2.3/page") is False
    assert disc_lookup._public_http_url("file:///etc/passwd") is False
    assert disc_lookup._public_http_url("https://example.test:bad/page") is False
    try:
        disc_lookup._PublicRedirect().redirect_request(
            None, None, 302, "Found", {}, "http://127.0.0.1/x"
        )
    except urllib.error.URLError:
        return
    raise AssertionError("private redirect was allowed")


def test_search_prompt_leads_with_extra_clocks() -> None:
    prompt = disc_lookup._search_prompt(_signature())
    assert "13:32" in prompt
    assert "8:48" in prompt
    assert "5:28" in prompt
    assert "7:04" in prompt
    assert "1:39:56" in prompt
    assert "1991" not in prompt
    assert "at least 2" in prompt
    one_extra = replace(_signature(), extra_durations_sec=(812,))
    assert "at least 1" in disc_lookup._search_prompt(one_extra)


def test_cache_hit_does_not_call_http(tmp_path: Path) -> None:
    signature = _signature()
    cache = tmp_path / "cache.json"
    disc_lookup._write_cache(
        cache,
        signature.cache_key(),
        disc_lookup.DiscLookupResult(
            status="none",
            hits=(),
            source="web",
        ),
    )

    def opener(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("cache hit must not search")

    result = disc_lookup.lookup_disc(
        signature,
        opener=opener,
        cache_path=cache,
        fingerprint_path=tmp_path / "fingerprints.yaml",
        env={},
    )
    assert result.status == "none"
    assert result.cached is True


def test_openrouter_unique_writes_fingerprint(tmp_path: Path) -> None:
    signature = _signature()
    body = {
        "candidates": [
            {
                "title": "Example Film",
                "year": 2004,
                "url": "https://example.test/film",
                "duration_sec": 5996,
                "content_id_seen": True,
            }
        ]
    }
    payload = {"choices": [{"message": {"content": json.dumps(body)}}]}

    class _Resp:
        def read(self) -> bytes:
            return json.dumps(payload).encode()

        def __enter__(self) -> _Resp:
            return self

        def __exit__(self, *_exc: object) -> None:
            return None

    previous = identify.KNOWN_DISC_FINGERPRINTS
    fingerprint = tmp_path / "fingerprints.yaml"
    try:
        result = disc_lookup.lookup_disc(
            signature,
            env={"OPENROUTER_API_KEY": "test-openrouter-key"},
            opener=lambda *_a, **_k: _Resp(),
            cache_path=tmp_path / "cache.json",
            fingerprint_path=fingerprint,
        )
        assert result.status == "unique"
        assert result.hits[0].title == "Example Film"
        text = fingerprint.read_text(encoding="utf-8")
        assert "Example Film" in text
        assert "12CD8000000000002" in text or "80000000000000012CD8" in text
        matched = identify.match_known_fingerprint(
            duration_sec=5996,
            size_bytes=11397666816,
            content_id="0x80000000000000012CD8000000000002",
        )
        assert matched is not None
        assert matched.title == "Example Film"
    finally:
        identify.KNOWN_DISC_FINGERPRINTS = previous


def test_proxy_result_is_judged(tmp_path: Path) -> None:
    signature = _signature()
    seen: dict[str, object] = {}

    class _Resp:
        def read(self) -> bytes:
            return json.dumps(
                {
                    "candidates": [
                        {
                            "title": "Proxy Film",
                            "year": 1999,
                            "url": "https://example.test/proxy",
                            "duration_sec": 5990,
                        }
                    ]
                }
            ).encode()

        def __enter__(self) -> _Resp:
            return self

        def __exit__(self, *_exc: object) -> None:
            return None

    def opener(req: object, timeout: float | None = None) -> _Resp:
        seen["url"] = getattr(req, "full_url", None)
        seen["timeout"] = timeout
        return _Resp()

    result = disc_lookup.lookup_disc(
        signature,
        env={"RIPKNIFE_LOOKUP_URL": "http://lookup.test/identify"},
        opener=opener,
        cache_path=tmp_path / "cache.json",
        fingerprint_path=tmp_path / "fingerprints.yaml",
        write_fingerprint=False,
    )
    assert seen["url"] == "http://lookup.test/identify"
    assert result.status == "unique"
    assert result.source == "proxy"
    assert result.hits[0].title == "Proxy Film"


def test_session_lookup_disc_unique(tmp_path: Path, monkeypatch) -> None:
    pending = tmp_path / "staging" / "pending"
    pending.mkdir(parents=True)
    scan = pending / "logical-volume-id.scan.json"
    meta = pending / "logical-volume-id.meta.json"
    scan.write_text(json.dumps(_logical_scan()), encoding="utf-8")
    meta.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(
        disc_lookup,
        "lookup_disc",
        lambda *_a, **_k: disc_lookup.DiscLookupResult(
            status="unique",
            hits=(
                disc_lookup.DiscHit(
                    title="Example Film",
                    year=2004,
                    url="https://example.test/film",
                    duration_sec=5996,
                    matched=("duration",),
                ),
            ),
            source="web",
        ),
    )
    session = map_tools.MapToolSession("logical-volume-id", scan, meta)
    classified = session.run(map_tools.TOOL_CLASSIFY, {})
    assert classified.payload["status"] == "unique"
    assert "Example Film (2004)" in classified.payload["instruction"]
    out = session.run(map_tools.TOOL_DISC, {})
    assert out.payload["status"] == "unique"
    assert out.payload["match"]["title"] == "Example Film"
    assert "Example Film (2004)" in out.payload["instruction"]


def test_session_passes_mapping_env(tmp_path: Path, monkeypatch) -> None:
    pending = tmp_path / "staging" / "pending"
    pending.mkdir(parents=True)
    scan = pending / "logical-volume-id.scan.json"
    scan.write_text(json.dumps(_logical_scan()), encoding="utf-8")
    seen: dict[str, object] = {}

    def fake(*_args: object, **kwargs: object) -> disc_lookup.DiscLookupResult:
        seen["env"] = kwargs.get("env")
        return disc_lookup.DiscLookupResult(status="none", hits=())

    monkeypatch.setattr(disc_lookup, "lookup_disc", fake)
    session = map_tools.MapToolSession(
        "logical-volume-id",
        scan,
        pending / "missing.meta.json",
        env={"OPENROUTER_API_KEY": "from-dotenv"},
    )
    session.run(map_tools.TOOL_DISC, {})
    assert seen["env"] == {"OPENROUTER_API_KEY": "from-dotenv"}


def test_cache_restores_animated(tmp_path: Path) -> None:
    signature = _signature()
    cache = tmp_path / "cache.json"
    disc_lookup._write_cache(
        cache,
        signature.cache_key(),
        disc_lookup.DiscLookupResult(
            status="unique",
            hits=(
                disc_lookup.DiscHit(
                    title="The Polar Express",
                    year=2004,
                    url="https://example.test/polar",
                    duration_sec=6000,
                    matched=("duration", "extras"),
                    animated=True,
                ),
            ),
            source="web",
        ),
    )
    loaded = disc_lookup._read_cache(cache, signature.cache_key())
    assert loaded is not None
    assert loaded.hits[0].animated is True


def test_transport_failure_is_not_cached(tmp_path: Path) -> None:
    signature = _signature()
    cache = tmp_path / "cache.json"

    def opener(*_args: object, **_kwargs: object) -> None:
        raise urllib.error.URLError("down")

    result = disc_lookup.lookup_disc(
        signature,
        env={"OPENROUTER_API_KEY": "test-openrouter-key"},
        opener=opener,
        cache_path=cache,
        fingerprint_path=tmp_path / "fingerprints.yaml",
        write_fingerprint=False,
    )
    assert result.status == "none"
    assert result.cacheable is False
    assert not cache.exists()


def test_fingerprint_hit_keeps_animated(monkeypatch) -> None:
    known = identify.KnownDiscFingerprint(
        title="The Polar Express",
        year=2004,
        duration_sec=5996,
        size_bytes=11397666816,
        content_id_needles=("80000000000000012CD8000000000002",),
        animated=True,
    )
    monkeypatch.setattr(identify, "match_known_fingerprint", lambda **_kwargs: known)
    found = disc_lookup._from_fingerprint(_signature())
    assert found is not None
    assert found.hits[0].animated is True


def test_bluray_edition_collapses_with_4k() -> None:
    hits = [
        disc_lookup.DiscHit(
            title="Example Film Blu-ray",
            year=2004,
            url="https://example.test/bd",
            duration_sec=6000,
            matched=("duration", "extras"),
        ),
        disc_lookup.DiscHit(
            title="Example Film 4K",
            year=2004,
            url="https://example.test/4k",
            duration_sec=6000,
            matched=("duration", "extras"),
        ),
    ]
    collapsed = disc_lookup._collapse_editions(hits)
    assert len(collapsed) == 1
    assert collapsed[0].title == "Example Film 4K"


def test_numeric_title_is_a_candidate() -> None:
    signature = _signature()
    judged = disc_lookup.judge_candidates(
        signature,
        [
            {
                "title": "1917",
                "year": 2019,
                "url": "https://example.test/1917",
                "duration_sec": 5996,
                "extras_overlap": 2,
            }
        ],
    )
    assert judged.status == "unique"
    assert judged.hits[0].title == "1917"
    assert judged.hits[0].year == 2019
    hint = media_match._hint_from_recorded_title(
        None, "1917", allow_generic_bluray=False
    )
    assert hint is not None
    assert hint.title == "1917"


def test_year_suffix_is_not_a_numeric_title() -> None:
    assert disc_lookup._year(None, "1917") is None
    assert disc_lookup._year(2019, "1917") == 2019
    assert disc_lookup._year(None, "1917 (2019)") == 2019
    assert disc_lookup._year(None, "Example Film (2004)") == 2004
    assert disc_lookup._year("2004", "1917") == 2004


def test_signature_ambiguous_is_allowed() -> None:
    text = map_tools.tool_loop_system_addon()
    assert "lookup_disc status=ambiguous" in text
    assert "generic volume label is not a usable title" in text


def test_malformed_page_url_returns_empty() -> None:
    assert disc_lookup._fetch_page("https://[broken/") == ""


def test_page_fetch_disables_ambient_proxy(monkeypatch) -> None:
    seen: dict[str, object] = {}

    def wrapped(*handlers: object):
        seen["handlers"] = handlers

        class _Boom:
            def open(self, *_args: object, **_kwargs: object) -> None:
                raise urllib.error.URLError("stop")

        return _Boom()

    monkeypatch.setattr(urllib.request, "build_opener", wrapped)
    assert disc_lookup._fetch_page("https://example.test/film") == ""
    handlers = seen["handlers"]
    assert isinstance(handlers, tuple)
    proxies = [item for item in handlers if isinstance(item, urllib.request.ProxyHandler)]
    assert len(proxies) == 1
    assert proxies[0].proxies == {}


def test_fetch_dials_the_checked_address(monkeypatch) -> None:
    dialed: list[tuple[str, int]] = []

    def fake_connect(address, timeout=None, source_address=None):
        dialed.append(address)
        raise OSError("stop before the request")

    monkeypatch.setattr(socket, "create_connection", fake_connect)
    monkeypatch.setattr(
        disc_lookup,
        "_public_targets",
        lambda _url: ("example.test", 443, ("203.0.113.10",)),
    )
    assert disc_lookup._fetch_page("https://example.test/film") == ""
    assert dialed == [("203.0.113.10", 443)]


def test_generic_bluray_title_still_looks_up_disc(tmp_path: Path, monkeypatch) -> None:
    pending = tmp_path / "staging" / "pending"
    pending.mkdir(parents=True)
    scan_data = _logical_scan()
    scan_data["identification"]["bluray_title"] = "LOGICAL_VOLUME_ID"
    scan = pending / "logical-volume-id.scan.json"
    scan.write_text(json.dumps(scan_data), encoding="utf-8")
    called = {"count": 0}

    def fake(*_args: object, **_kwargs: object) -> disc_lookup.DiscLookupResult:
        called["count"] += 1
        return disc_lookup.DiscLookupResult(
            status="unique",
            hits=(
                disc_lookup.DiscHit(
                    title="The Polar Express",
                    year=2004,
                    url="https://example.test/polar",
                    duration_sec=5996,
                    matched=("duration", "extras"),
                    animated=True,
                ),
            ),
            source="web",
        )

    monkeypatch.setattr(disc_lookup, "lookup_disc", fake)
    session = map_tools.MapToolSession(
        "logical-volume-id",
        scan,
        pending / "missing.meta.json",
    )
    classified = session.run(map_tools.TOOL_CLASSIFY, {})
    assert called["count"] == 1
    assert classified.payload["match"]["title"] == "The Polar Express"
    assert classified.payload["movie_hint"]["title"] == "The Polar Express"
    movie = session.run(map_tools.TOOL_MOVIE, {"title_query": "LOGICAL_VOLUME_ID"})
    assert movie.payload["match"]["title"] == "The Polar Express"
    assert called["count"] == 1


def test_lookup_movie_does_not_write_a_generic_volume_id(
    tmp_path: Path, monkeypatch
) -> None:
    pending = tmp_path / "staging" / "pending"
    pending.mkdir(parents=True)
    scan_data = _logical_scan()
    scan_data["identification"]["bluray_title"] = "LOGICAL_VOLUME_ID"
    scan = pending / "logical-volume-id.scan.json"
    scan.write_text(json.dumps(scan_data), encoding="utf-8")
    called = {"count": 0}

    def fake(*_args: object, **_kwargs: object) -> disc_lookup.DiscLookupResult:
        called["count"] += 1
        return disc_lookup.DiscLookupResult(status="none", hits=(), source="web")

    monkeypatch.setattr(disc_lookup, "lookup_disc", fake)
    session = map_tools.MapToolSession(
        "logical-volume-id",
        scan,
        pending / "missing.meta.json",
    )
    out = session.run(map_tools.TOOL_MOVIE, {"title_query": "LOGICAL_VOLUME_ID"})
    assert called["count"] == 1
    assert out.payload["ok"] is False
    assert "LOGICAL_VOLUME_ID" not in json.dumps(out.payload)


def test_personal_dir_named_configs_is_used(tmp_path: Path, monkeypatch) -> None:
    personal = tmp_path / "configs"
    personal.mkdir()
    monkeypatch.setattr(
        "ripknife.paths.config_search_dirs",
        lambda: [personal],
    )
    assert disc_lookup._personal_config_dir() == personal
