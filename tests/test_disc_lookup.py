"""Signature web lookup: judge hits, cache, proxy, and fingerprint write-back."""

from __future__ import annotations

import json
from pathlib import Path

from ripknife import disc_lookup, identify, map_tools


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


def test_extras_beat_a_runtime_only_page() -> None:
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
                "url": "https://www.blu-ray.com/movies/The-Polar-Express-Blu-ray/390/",
                "duration_sec": 6000,
                "extras_overlap": 4,
                "animated": True,
            },
        ],
    )
    assert judged.status == "unique"
    assert judged.hits[0].title == "The Polar Express"
    assert judged.hits[0].animated is True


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
    assert judged.status == "unique"
    assert judged.hits[0].title == "The Polar Express"


def test_search_prompt_leads_with_extra_clocks() -> None:
    prompt = disc_lookup._search_prompt(_signature())
    assert "13:32" in prompt
    assert "8:48" in prompt
    assert "5:28" in prompt
    assert "7:04" in prompt
    assert "1:39:56" in prompt
    assert "1991" not in prompt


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
