"""TheDiscDB lookup, local index, and contribute export."""

from __future__ import annotations

from pathlib import Path

import pytest

from ripknife.discdb import (
    CONTRIBUTE_URL,
    content_hash_from_sizes,
    join_titles,
    mpls_order_assignments,
    parse_episode,
    write_contribute_bundle,
)


def test_content_hash_from_sorted_sizes() -> None:
    import hashlib
    import struct

    sizes = [100, 20]
    names = ["b.m2ts", "a.m2ts"]
    # hash is sorted by filename: a then b
    expected = hashlib.md5()
    expected.update(struct.pack("<q", 20))
    expected.update(struct.pack("<q", 100))
    got = content_hash_from_sizes(list(zip(names, sizes, strict=True)))
    assert got == expected.hexdigest().upper()


def test_join_titles_matches_source_file() -> None:
    ours = [
        {"index": 0, "source_file": "00071.mpls", "duration_sec": 2637},
        {"index": 4, "source_file": "00074.mpls", "duration_sec": 2638},
    ]
    their = {
        "titles": [
            {
                "sourceFile": "00071.mpls",
                "segmentMap": "1",
                "duration": "0:43:57",
                "item": {"title": "Of Human Action", "season": 2, "episode": 7},
            },
            {
                "sourceFile": "00074.mpls",
                "segmentMap": "4",
                "duration": "0:43:58",
                "item": {"title": "Grey Matters", "season": 2, "episode": 10},
            },
        ]
    }
    rows = join_titles(ours, their)
    by_idx = {r["title_id"]: r for r in rows}
    assert by_idx[0]["episode"] == 7
    assert by_idx[4]["episode"] == 10
    assert by_idx[4]["name"] == "Grey Matters"


def test_mpls_order_assigns_first_episode_on_disc() -> None:
    titles = [
        {"index": 0, "source_file": "00071.mpls", "duration_sec": 2637},
        {"index": 3, "source_file": "00072.mpls", "duration_sec": 2637},
        {"index": 4, "source_file": "00074.mpls", "duration_sec": 2638},
        {"index": 5, "source_file": "00055.mpls", "duration_sec": 340},
    ]
    rows = mpls_order_assignments(titles, start_episode=7)
    by_idx = {r["title_id"]: r["episode"] for r in rows}
    assert by_idx == {0: 7, 3: 8, 4: 9}
    assert 5 not in by_idx


def test_parse_episode_rejects_play_all_range() -> None:
    assert parse_episode("12") == (12, 12)
    assert parse_episode("12-13") == (12, 13)
    assert parse_episode("1-23") == (None, None)


def test_write_contribute_bundle(tmp_path: Path) -> None:
    path = write_contribute_bundle(
        tmp_path,
        disc_id="fringe-season-2-disc-2",
        content_hash="ABC",
        titles=[{"index": 4, "source_file": "00074.mpls", "episode": 10}],
    )
    assert path.is_file()
    text = path.read_text(encoding="utf-8")
    assert "00074.mpls" in text
    assert CONTRIBUTE_URL.startswith("https://thediscdb.com")


def test_media_match_context_exposes_discdb_assignments() -> None:
    from ripknife.media_match import DiscShape, MediaMatchContext

    ctx = MediaMatchContext(shape=DiscShape.TV)
    ctx.discdb_assignments = [{"title_id": 4, "episode": 10, "name": "Grey Matters"}]
    assert ctx.to_dict()["discdb_assignments"][0]["episode"] == 10


def test_query_api_returns_none_offline(monkeypatch: pytest.MonkeyPatch) -> None:
    from ripknife import discdb

    def boom(*_a, **_k):
        raise TimeoutError("offline")

    monkeypatch.setattr(discdb.urllib.request, "urlopen", boom)
    assert discdb.query_api("DEADBEEF") is None


def test_local_store_roundtrip_and_lookup(tmp_path: Path) -> None:
    from ripknife.discdb import load_record, lookup_local, save_record

    record = {
        "schema": "bd-match/1",
        "contentHash": "ABC123",
        "format": "blu-ray",
        "media": {"type": "series", "title": "Fringe", "season": 2, "disc": 2},
        "titles": [
            {
                "sourceFile": "00074.mpls",
                "duration": "0:43:58",
                "size": 1,
                "item": {"type": "episode", "title": "Grey Matters", "season": 2, "episode": 10},
            }
        ],
    }
    path = save_record(tmp_path, record)
    assert path.name == "ABC123.json"
    loaded = load_record(path)
    assert loaded["titles"][0]["item"]["episode"] == 10
    hit = lookup_local("abc123", tmp_path)
    assert hit is not None
    assert hit["contentHash"] == "ABC123"
    assert lookup_local("nope", tmp_path) is None


def test_ensure_tray_mounted_calls_udisks_when_unmounted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ripknife import discdb

    calls: list[list[str]] = []
    hits = {"n": 0}

    def fake_root(label: str | None = None) -> Path | None:
        hits["n"] += 1
        return tmp_path if hits["n"] > 1 else None

    def fake_run(cmd, **_kwargs):  # noqa: ANN001
        calls.append(list(cmd))
        return type("P", (), {"returncode": 0})()

    monkeypatch.setattr(discdb, "disc_mount_root", fake_root)
    monkeypatch.setattr("subprocess.run", fake_run)
    got = discdb.ensure_tray_mounted("/dev/sr0", label="FRINGE")
    assert got == tmp_path
    assert calls and calls[0][:3] == ["udisksctl", "mount", "-b"]


def test_db_dirs_env_and_sibling(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from ripknife import discdb

    env_dir = tmp_path / "env-discs"
    env_dir.mkdir()
    monkeypatch.setenv("RIPKNIFE_DISC_DB", str(env_dir))
    monkeypatch.delenv("RIPKNIFE_CUEHASH", raising=False)
    assert discdb.db_dirs()[0] == env_dir
