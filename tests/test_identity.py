"""High-confidence still identity: JPEG MD5 vs library or Cuehash."""

from __future__ import annotations

import hashlib

from ripknife.identity import decide_identity


def test_library_hash_match_is_keep() -> None:
    jpeg = b"\xff\xd8same"
    assert decide_identity(jpeg, library_jpeg=jpeg) == "keep"


def test_library_hash_mismatch_is_discard() -> None:
    assert decide_identity(b"\xff\xd8a", library_jpeg=b"\xff\xd8b") == "discard"


def test_cuehash_hash_match_is_keep() -> None:
    jpeg = b"\xff\xd8cue"
    digest = hashlib.md5(jpeg).hexdigest()
    assert decide_identity(jpeg, expected_md5=digest) == "keep"


def test_no_reference_is_unknown() -> None:
    assert decide_identity(b"\xff\xd8x") == "unknown"


def test_empty_still_is_unknown() -> None:
    assert decide_identity(b"") == "unknown"
