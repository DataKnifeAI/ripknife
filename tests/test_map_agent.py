"""Tests for ripknife.map_agent."""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from ripknife import map_agent, paths


def _patch_map_paths(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> Path:
    log_root = tmp_path / "logs"
    monkeypatch.setattr(paths, "LOG_ROOT", log_root)
    monkeypatch.setattr(map_agent, "LOG_ROOT", log_root)
    monkeypatch.setattr(map_agent, "MAP_LOG", log_root / "map.log")
    monkeypatch.setattr(map_agent, "ROOT", tmp_path)
    monkeypatch.setattr(map_agent, "READY_DIR", tmp_path / "staging" / "ready")
    return log_root


def test_agent_output_log_path_uses_disc_id() -> None:
    assert map_agent.agent_output_log_path("example-show-s2p1") == (
        map_agent.LOG_ROOT / "map-example-show-s2p1.log"
    )


def _movie_shaped_scan() -> dict:
    return {
        "disc_name": "TEST",
        "titles": [
            {"index": 0, "duration_sec": 200},
            {"index": 1, "duration_sec": 6000},
        ],
        "identification": {
            "bluray_title": "Test Film",
            "feature_duration_sec": 6000,
        },
    }


def test_background_run_calls_openrouter_not_agent(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from ripknife import llm

    log_root = _patch_map_paths(monkeypatch, tmp_path)
    scan_json = tmp_path / "staging" / "pending" / "test-disc.scan.json"
    scan_json.parent.mkdir(parents=True)
    scan_json.write_text(json.dumps(_movie_shaped_scan()), encoding="utf-8")

    def boom(*args, **kwargs):
        raise AssertionError(f"subprocess started: {args!r} {kwargs!r}")

    monkeypatch.setattr(map_agent.subprocess, "Popen", boom)
    monkeypatch.setattr(map_agent.subprocess, "run", boom)
    captured: list[object] = []

    def opener(req, timeout=None):
        captured.append(req)
        body = json.dumps(
            {"choices": [{"message": {"content": '{"action":"stop","manifest":null}'}}]}
        ).encode()

        class _Resp:
            def read(self) -> bytes:
                return body

            def __enter__(self) -> _Resp:
                return self

            def __exit__(self, *_exc: object) -> None:
                return None

        assert timeout == llm.MAP_TOOL_ROUND_TIMEOUT_SEC
        return _Resp()

    rc = map_agent.run_map_agent(
        "test-disc",
        scan_json,
        background=True,
        env={llm.ENV_API_KEY: "test-openrouter-key"},
        opener=opener,
    )
    assert rc == 1
    assert len(captured) >= 1
    assert captured[0].get_full_url() == llm.OPENROUTER_CHAT_URL
    sent = json.loads(captured[0].data.decode("utf-8"))
    assert sent["model"] == llm.DEFAULT_MAP_MODEL
    assert sent["model"] == "deepseek/deepseek-v4.1-flash-1017"
    assert "tools" in sent
    assert "--force" not in sent["messages"][0]["content"]
    assert "classify_disc" in sent["messages"][0]["content"]
    assert not (tmp_path / "staging" / "ready" / "test-disc.yaml").exists()
    agent_log = log_root / "map-test-disc.log"
    assert "action=stop" in agent_log.read_text(encoding="utf-8")


def test_find_ready_yaml_accepts_identified_slug(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_map_paths(monkeypatch, tmp_path)
    ready = tmp_path / "staging" / "ready"
    ready.mkdir(parents=True)
    scan_json = tmp_path / "staging" / "pending" / "example-force-ww.scan.json"
    scan_json.parent.mkdir(parents=True)
    scan_json.write_text(
        '{"disc_name": "EXAMPLE_FORCE_WW", "titles": []}', encoding="utf-8"
    )
    identified = ready / "example-force-1973.yaml"
    identified.write_text(
        "kind: movie\nmeta:\n  id: example-force-1973\n  disc_name: EXAMPLE_FORCE_WW\n",
        encoding="utf-8",
    )
    (ready / "unrelated-1971.yaml").write_text(
        "kind: movie\nmeta:\n  id: unrelated-1971\n  disc_name: OTHER_DISC\n",
        encoding="utf-8",
    )
    found = map_agent.find_ready_yaml("example-force-ww", scan_json=scan_json)
    assert found == identified


def test_find_ready_yaml_prefers_exact_slug(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_map_paths(monkeypatch, tmp_path)
    ready = tmp_path / "staging" / "ready"
    ready.mkdir(parents=True)
    exact = ready / "example-force-ww.yaml"
    exact.write_text("kind: movie\nmeta:\n  disc_name: EXAMPLE_FORCE_WW\n", encoding="utf-8")
    (ready / "example-force-1973.yaml").write_text(
        "kind: movie\nmeta:\n  disc_name: EXAMPLE_FORCE_WW\n", encoding="utf-8"
    )
    assert map_agent.find_ready_yaml("example-force-ww") == exact


def test_find_ready_yaml_accepts_claimed_identified_slug(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Rip-watcher may claim the identified-slug YAML before map monitor exits."""
    _patch_map_paths(monkeypatch, tmp_path)
    ready = tmp_path / "staging" / "ready"
    ready.mkdir(parents=True)
    scan_json = tmp_path / "staging" / "pending" / "logical-volume-id.scan.json"
    scan_json.parent.mkdir(parents=True)
    scan_json.write_text(
        '{"disc_name": "LOGICAL_VOLUME_ID", "titles": []}', encoding="utf-8"
    )
    claimed = ready / "north-film-1987.yaml.claimed-sr0"
    claimed.write_text(
        "kind: movie\nmeta:\n  id: north-film-1987\n"
        "  disc_name: LOGICAL_VOLUME_ID\n",
        encoding="utf-8",
    )
    found = map_agent.find_ready_yaml("logical-volume-id", scan_json=scan_json)
    assert found == claimed


def test_find_ready_yaml_uses_agent_log_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    log_root = _patch_map_paths(monkeypatch, tmp_path)
    ready = tmp_path / "staging" / "ready"
    ready.mkdir(parents=True)
    log_root.mkdir(parents=True, exist_ok=True)
    identified = ready / "example-film-1971.yaml"
    identified.write_text("kind: movie\nmeta:\n  id: example-film-1971\n", encoding="utf-8")
    (log_root / "map-example-film-ww.log").write_text(
        "AGENT_OUTPUT_BEGIN DISC_ID=example-film-ww (background)\n"
        "I wrote the manifest to `staging/ready/example-film-1971.yaml`\n",
        encoding="utf-8",
    )
    assert map_agent.find_ready_yaml("example-film-ww") == identified


def test_monitor_background_map_success_on_identified_slug(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    log_root = _patch_map_paths(monkeypatch, tmp_path)
    ready = tmp_path / "staging" / "ready"
    ready.mkdir(parents=True)
    scan_json = tmp_path / "staging" / "pending" / "example-force-ww.scan.json"
    scan_json.parent.mkdir(parents=True)
    scan_json.write_text('{"disc_name": "EXAMPLE_FORCE_WW"}', encoding="utf-8")
    (ready / "example-force-1973.yaml").write_text(
        "kind: movie\nmeta:\n  disc_name: EXAMPLE_FORCE_WW\n", encoding="utf-8"
    )
    mock = MagicMock()
    mock.returncode = 0
    monkeypatch.setattr(
        map_agent,
        "emit_map_alerts",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("no alert")),
    )
    map_agent._monitor_background_map(
        mock, "example-force-ww", logger=None, device=None, scan_json=scan_json
    )
    text = (log_root / "map.log").read_text(encoding="utf-8")
    assert "SUCCESS: background map wrote ready YAML for example-force-ww" in text
    assert "example-force-1973.yaml" in text


def test_monitor_background_map_success_on_claimed_identified_slug(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    log_root = _patch_map_paths(monkeypatch, tmp_path)
    ready = tmp_path / "staging" / "ready"
    ready.mkdir(parents=True)
    scan_json = tmp_path / "staging" / "pending" / "logical-volume-id.scan.json"
    scan_json.parent.mkdir(parents=True)
    scan_json.write_text('{"disc_name": "LOGICAL_VOLUME_ID"}', encoding="utf-8")
    (ready / "north-film-1987.yaml.claimed-sr0").write_text(
        "kind: movie\nmeta:\n  disc_name: LOGICAL_VOLUME_ID\n", encoding="utf-8"
    )
    mock = MagicMock()
    mock.returncode = 0
    monkeypatch.setattr(
        map_agent,
        "emit_map_alerts",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("no alert")),
    )
    map_agent._monitor_background_map(
        mock, "logical-volume-id", logger=None, device=None, scan_json=scan_json
    )
    text = (log_root / "map.log").read_text(encoding="utf-8")
    assert "SUCCESS: background map wrote ready YAML for logical-volume-id" in text
    assert "north-film-1987.yaml.claimed-sr0" in text


def test_run_map_agent_refuses_ambiguous_scan(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    log_root = _patch_map_paths(monkeypatch, tmp_path)
    scan_json = tmp_path / "staging" / "pending" / "bdrom.scan.json"
    scan_json.parent.mkdir(parents=True)
    scan_json.write_text(
        json.dumps(
            {
                "disc_name": "BDROM",
                "identification": {
                    "ambiguous": True,
                    "ambiguous_reason": (
                        "generic volume label; 2 films share ~6572s "
                        "(North Film (1987), South Film (2006))"
                    ),
                },
            }
        ),
        encoding="utf-8",
    )
    alerts: list[tuple[str, str]] = []

    def _alert(disc_id: str, kind: str, **kwargs: object) -> list[str]:
        alerts.append((disc_id, kind))
        assert kwargs.get("device") == "dev:/dev/sr0"
        assert "South Film" in str(kwargs.get("detail"))
        return ["alert"]

    monkeypatch.setattr(map_agent, "emit_map_alerts", _alert)
    rc = map_agent.run_map_agent(
        "bdrom", scan_json, background=True, device="dev:/dev/sr0"
    )
    assert rc == map_agent.MAP_EXIT_AMBIGUOUS
    assert alerts == [("bdrom", map_agent.MAP_FAIL_AMBIGUOUS)]
    text = (log_root / "map.log").read_text(encoding="utf-8")
    assert "MAP_AMBIGUOUS DISC_ID=bdrom" in text
    assert not (tmp_path / "staging" / "ready").exists() or not list(
        (tmp_path / "staging" / "ready").glob("*.yaml")
    )


def test_user_yaml_still_wins_when_scan_is_ambiguous(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_map_paths(monkeypatch, tmp_path)
    ready = tmp_path / "staging" / "ready"
    ready.mkdir(parents=True)
    (ready / "north-film-1987.yaml").write_text(
        "kind: movie\nmeta:\n  disc_name: BDROM\n", encoding="utf-8"
    )
    scan_json = tmp_path / "staging" / "pending" / "bdrom.scan.json"
    scan_json.parent.mkdir(parents=True)
    scan_json.write_text(
        '{"disc_name": "BDROM", "identification": {"ambiguous": true}}',
        encoding="utf-8",
    )
    monkeypatch.setattr(
        map_agent,
        "emit_map_alerts",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("no alert")),
    )
    rc = map_agent.run_map_agent("bdrom", scan_json, background=False)
    assert rc == 0
    assert (ready / "north-film-1987.yaml").is_file()


def test_monitor_quarantines_guessed_yaml_on_map_ambiguous(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    log_root = _patch_map_paths(monkeypatch, tmp_path)
    log_root.mkdir(parents=True)
    ready = tmp_path / "staging" / "ready"
    ready.mkdir(parents=True)
    scan_json = tmp_path / "staging" / "pending" / "bdrom.scan.json"
    scan_json.parent.mkdir(parents=True)
    scan_json.write_text('{"disc_name": "BDROM"}', encoding="utf-8")
    guessed = ready / "example-film-2006.yaml"
    guessed.write_text(
        "kind: movie\nmeta:\n  disc_name: BDROM\n", encoding="utf-8"
    )
    (log_root / "map-bdrom.log").write_text(
        "AGENT_OUTPUT_BEGIN DISC_ID=bdrom (background)\n"
        "MAP_AMBIGUOUS: North Film (1987), South Film (2006) at 6572s\n"
        "staging/ready/example-film-2006.yaml\n",
        encoding="utf-8",
    )
    alerts: list[str] = []
    monkeypatch.setattr(
        map_agent,
        "emit_map_alerts",
        lambda _disc, kind, **_k: alerts.append(kind) or ["alert"],
    )
    mock = MagicMock()
    mock.returncode = 0
    map_agent._monitor_background_map(
        mock, "bdrom", logger=None, device=None, scan_json=scan_json
    )
    assert not guessed.exists()
    quarantined = tmp_path / "staging" / "ambiguous" / "example-film-2006.yaml"
    assert quarantined.is_file()
    assert alerts == [map_agent.MAP_FAIL_AMBIGUOUS]
    text = (log_root / "map.log").read_text(encoding="utf-8")
    assert "SUCCESS" not in text
    assert "quarantined=" in text


def test_monitor_leaves_claimed_yaml_when_map_ambiguous(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    log_root = _patch_map_paths(monkeypatch, tmp_path)
    log_root.mkdir(parents=True)
    ready = tmp_path / "staging" / "ready"
    ready.mkdir(parents=True)
    scan_json = tmp_path / "staging" / "pending" / "logical-volume-id.scan.json"
    scan_json.parent.mkdir(parents=True)
    scan_json.write_text('{"disc_name": "LOGICAL_VOLUME_ID"}', encoding="utf-8")
    claimed = ready / "north-film-1987.yaml.claimed-sr0"
    claimed.write_text(
        "kind: movie\nmeta:\n  disc_name: LOGICAL_VOLUME_ID\n", encoding="utf-8"
    )
    (log_root / "map-logical-volume-id.log").write_text(
        "AGENT_OUTPUT_BEGIN\nMAP_AMBIGUOUS: runtime collision\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        map_agent, "emit_map_alerts", lambda *_a, **_k: ["alert"]
    )
    mock = MagicMock()
    mock.returncode = 0
    map_agent._monitor_background_map(
        mock, "logical-volume-id", logger=None, device=None, scan_json=scan_json
    )
    assert claimed.is_file()
    assert "SUCCESS" not in (log_root / "map.log").read_text(encoding="utf-8")
    assert "leave claimed manifest" in (log_root / "map.log").read_text(encoding="utf-8")


def test_run_map_agent_skips_when_identified_slug_exists(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    log_root = _patch_map_paths(monkeypatch, tmp_path)
    ready = tmp_path / "staging" / "ready"
    ready.mkdir(parents=True)
    (ready / "example-force-1973.yaml").write_text(
        "kind: movie\nmeta:\n  disc_name: EXAMPLE_FORCE_WW\n", encoding="utf-8"
    )
    scan_json = tmp_path / "staging" / "pending" / "example-force-ww.scan.json"
    scan_json.parent.mkdir(parents=True)
    scan_json.write_text('{"disc_name": "EXAMPLE_FORCE_WW", "titles": []}', encoding="utf-8")
    rc = map_agent.run_map_agent("example-force-ww", scan_json, background=False)
    assert rc == 0
    assert "SKIP: ready manifest already exists" in (log_root / "map.log").read_text(
        encoding="utf-8"
    )
    assert "example-force-1973.yaml" in (log_root / "map.log").read_text(encoding="utf-8")


def test_run_map_agent_skips_when_ready_exists(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    log_root = _patch_map_paths(monkeypatch, tmp_path)
    ready = tmp_path / "staging" / "ready"
    ready.mkdir(parents=True)
    (ready / "test-disc.yaml").write_text("kind: movie\n", encoding="utf-8")

    scan_json = tmp_path / "staging" / "pending" / "test-disc.scan.json"
    scan_json.parent.mkdir(parents=True)
    scan_json.write_text('{"disc_name": "TEST", "titles": []}', encoding="utf-8")

    launched = {"n": 0}

    def boom(*args, **kwargs):
        launched["n"] += 1
        raise AssertionError("subprocess")

    monkeypatch.setattr(map_agent.subprocess, "run", boom)
    monkeypatch.setattr(map_agent.subprocess, "Popen", boom)

    rc = map_agent.run_map_agent("test-disc", scan_json, background=False)
    assert rc == 0
    assert launched["n"] == 0
    assert "SKIP: ready manifest already exists" in (log_root / "map.log").read_text(
        encoding="utf-8"
    )


def test_merge_repo_env_fills_missing_openrouter_key(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _patch_map_paths(monkeypatch, tmp_path)
    (tmp_path / ".env").write_text(
        "# comment\nexport OPENROUTER_API_KEY='test-openrouter-key'\nALREADY=from-file\n",
        encoding="utf-8",
    )
    merged = map_agent.merge_repo_env({"ALREADY": "from-parent", "HOME": "/home/user"})
    assert merged["OPENROUTER_API_KEY"] == "test-openrouter-key"
    assert merged["ALREADY"] == "from-parent"
    assert merged["HOME"] == "/home/user"


def test_map_reads_openrouter_key_from_dotenv(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from ripknife import llm

    _patch_map_paths(monkeypatch, tmp_path)
    (tmp_path / ".env").write_text("OPENROUTER_API_KEY=test-openrouter-key\n", encoding="utf-8")
    scan_json = tmp_path / "staging" / "pending" / "test-disc.scan.json"
    scan_json.parent.mkdir(parents=True)
    scan_json.write_text(json.dumps(_movie_shaped_scan()), encoding="utf-8")
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    captured: list[object] = []

    def opener(req, timeout=None):
        captured.append(req)
        body = json.dumps(
            {"choices": [{"message": {"content": '{"action":"stop","manifest":null}'}}]}
        ).encode()

        class _Resp:
            def read(self) -> bytes:
                return body

            def __enter__(self) -> _Resp:
                return self

            def __exit__(self, *_exc: object) -> None:
                return None

        return _Resp()

    map_agent.run_map_agent("test-disc", scan_json, background=True, env={}, opener=opener)
    assert captured[0].get_header("Authorization") == "Bearer test-openrouter-key"
    assert llm.ENV_API_KEY not in captured[0].data.decode("utf-8")


def test_run_map_agent_rejects_ambiguous_when_bdmt_clear(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Clear season bdmt titles are not film-collision ambiguous (post-tool safety net)."""
    from ripknife import llm

    log_root = _patch_map_paths(monkeypatch, tmp_path)
    (tmp_path / ".env").write_text("OPENROUTER_API_KEY=test-openrouter-key\n", encoding="utf-8")
    scan_json = tmp_path / "staging" / "pending" / "season-disc.scan.json"
    scan_json.parent.mkdir(parents=True)
    scan_json.write_text(
        json.dumps(
            {
                "disc_name": "DAN DA DAN: Season One - Disc One",
                "identification": {
                    "ambiguous": False,
                    "bluray_title": "DAN DA DAN: Season One - Disc One",
                },
            }
        ),
        encoding="utf-8",
    )
    alerts: list[tuple[str, str]] = []

    def _alert(disc_id: str, kind: str, **kwargs: object) -> list[str]:
        alerts.append((disc_id, kind))
        assert "bluray_title" in str(kwargs.get("detail"))
        return ["alert"]

    monkeypatch.setattr(map_agent, "emit_map_alerts", _alert)
    monkeypatch.setattr(
        map_agent.llm,
        "request_map_with_tools",
        lambda *_a, **_k: llm.MapReply("ambiguous", None, None),
    )

    rc = map_agent.run_map_agent(
        "season-disc",
        scan_json,
        background=False,
        env={},
        opener=lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("no HTTP")),
        device="dev:/dev/sr0",
    )
    assert rc == 1
    assert alerts == [("season-disc", map_agent.MAP_FAIL_OTHER)]
    text = (log_root / "map.log").read_text(encoding="utf-8")
    assert "clear bluray_title" in text
    assert "MAP_AMBIGUOUS DISC_ID=season-disc" not in text


def test_build_map_prompt_routes_cartoons_to_anime(tmp_path: Path) -> None:
    scan_json = tmp_path / "foo.scan.json"
    scan_json.write_text("{}", encoding="utf-8")
    prompt = map_agent.build_map_prompt("foo", scan_json)
    assert "cartoon OR animation" in prompt
    assert "nas.share: /path/to/library/Anime/<Show>" in prompt
    assert "Example Cartoon → /path/to/library/Anime/Example Cartoon  (NOT Shows)" in prompt
    assert "Animated movies / cartoon features → Anime/Movies" in prompt
    assert "nas.share: /path/to/library/Anime/Movies" in prompt
    assert "Live-action movies → /path/to/library/Movies" in prompt
    assert "Japanese anime: keep_all_tracks true, audio_default jpn" in prompt


def test_build_map_prompt_shorts_compilations_use_volume_seasons(
    tmp_path: Path,
) -> None:
    scan_json = tmp_path / "foo.scan.json"
    scan_json.write_text("{}", encoding="utf-8")
    prompt = map_agent.build_map_prompt("foo", scan_json)
    assert "Theatrical shorts compilations" in prompt
    assert "unique show name" in prompt
    assert "plex.local: true" in prompt
    assert "Season N = collection volume N" in prompt
    assert "Vol 1 D1 = 01–25, D2 = 26–50" in prompt
    assert "meta.min_episode_sec: 360" in prompt
    assert 'title: "Zip, Zap"' in prompt


def test_build_map_prompt_warns_title_index_not_episode_order(tmp_path: Path) -> None:
    scan_json = tmp_path / "foo.scan.json"
    scan_json.write_text("{}", encoding="utf-8")
    prompt = map_agent.build_map_prompt("foo", scan_json)
    assert "title index is NOT episode order" in prompt
    assert "Do not assign episode 09 because the title is t9" in prompt
    assert "playlist/title name, duration, chapter cards" in prompt
    assert "TheTVDB DVD order" in prompt


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "Authentication required. Please set a key",
            map_agent.MAP_FAIL_AUTH,
        ),
        (
            "Error: Authentication required.",
            map_agent.MAP_FAIL_AUTH,
        ),
        ("401 Unauthorized", map_agent.MAP_FAIL_AUTH),
        ("unauthenticated: invalid api key", map_agent.MAP_FAIL_AUTH),
        ("Error: resource_exhausted", map_agent.MAP_FAIL_RESOURCE),
        ("RESOURCE_EXHAUSTED: quota exceeded", map_agent.MAP_FAIL_RESOURCE),
        ("rate limited by provider", map_agent.MAP_FAIL_RESOURCE),
        ("helper not found", None),
        ("bash: tool: command not found", None),
        ("Wrote staging/ready/foo.yaml", None),
        ("", None),
        ("   \n", None),
        (
            "MAP_AMBIGUOUS: North Film (1987), South Film (2006) at 6572s",
            map_agent.MAP_FAIL_AMBIGUOUS,
        ),
        ("The reply must be MAP_AMBIGUOUS: when titles collide", None),
    ],
)
def test_classify_map_failure_detects_agent_errors(text: str, expected: str | None) -> None:
    assert map_agent.classify_map_failure(text) == expected


def test_map_alert_code_auth_vs_failed() -> None:
    assert map_agent.map_alert_code(map_agent.MAP_FAIL_AUTH) == "MAP_AGENT_AUTH"
    assert map_agent.map_alert_code(map_agent.MAP_FAIL_RESOURCE) == "MAP_FAILED"
    assert map_agent.map_alert_code(map_agent.MAP_FAIL_NOT_FOUND) == "MAP_FAILED"
    assert map_agent.map_alert_code(map_agent.MAP_FAIL_OTHER) == "MAP_FAILED"
    assert map_agent.map_alert_code(map_agent.MAP_FAIL_AMBIGUOUS) == "MAP_AMBIGUOUS"


def test_series_prefix_strips_season_disc() -> None:
    assert map_agent.series_prefix("example-show-s4-d1") == "example-show"
    assert map_agent.series_prefix("example-show-s3-d1") == "example-show"
    assert map_agent.series_prefix("example-movie-1983") == "example-movie-1983"
    assert map_agent.series_prefix("dan-da-dan-season-one-disc-two") == "dan-da-dan"
    assert map_agent.series_prefix("dan-da-dan-season-one-disc-one") == "dan-da-dan"
    assert map_agent.series_prefix("neon-genesis-evangelion-disc-2") == (
        "neon-genesis-evangelion"
    )
    assert map_agent.series_prefix("86-eighty-six-disc-3") == "86-eighty-six"
    assert map_agent.series_prefix("example-show-disc-12-extras") == "example-show"




def test_episode_guide_skipped_for_movie_feature(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_map_paths(monkeypatch, tmp_path)
    pending = tmp_path / "staging" / "pending"
    pending.mkdir(parents=True)
    scan = pending / "the-bad-guys.scan.json"
    meta = pending / "the-bad-guys.meta.json"
    payload = {
        "disc_name": "The Bad Guys",
        "titles": [
            {"index": 0, "duration_sec": 330, "name": "x"},
            {"index": 1, "duration_sec": 6007, "name": "x"},
            {"index": 2, "duration_sec": 416, "name": "x"},
        ],
        "identification": {
            "bluray_title": "The Bad Guys",
            "feature_duration_sec": 6007,
        },
    }
    scan.write_text(json.dumps(payload), encoding="utf-8")
    meta.write_text(json.dumps({"id": "the-bad-guys", "disc_name": "The Bad Guys"}), encoding="utf-8")
    assert map_agent._should_attach_episode_guide(scan, meta) is False
    assert map_agent._episode_guide_prompt_block(scan, meta) == ""


def test_episode_guide_attached_for_season_disc_label(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_map_paths(monkeypatch, tmp_path)
    pending = tmp_path / "staging" / "pending"
    pending.mkdir(parents=True)
    scan = pending / "show.scan.json"
    meta = pending / "show.meta.json"
    scan.write_text(
        json.dumps(
            {
                "disc_name": "Show: Season One - Disc Two",
                "identification": {"bluray_title": "Show: Season One - Disc Two"},
            }
        ),
        encoding="utf-8",
    )
    meta.write_text("{}", encoding="utf-8")
    calls: list[tuple[str, int]] = []

    def fake_fetch(query: str, season: int, **_k):
        calls.append((query, season))
        return [(7, "Ep Seven")]

    monkeypatch.setattr(
        "ripknife.tvmaze.fetch_season_episode_names", fake_fetch
    )
    block = map_agent._episode_guide_prompt_block(scan, meta)
    assert calls == [("Show", 1)]
    assert "07. Ep Seven" in block


def test_validated_manifest_rejects_tv_skipping_movie_feature() -> None:
    scan = {
        "disc_name": "The Bad Guys",
        "titles": [
            {"index": 0, "duration_sec": 330},
            {"index": 1, "duration_sec": 6007},
        ],
        "identification": {"feature_duration_sec": 6007},
    }
    raw = {
        "kind": "tv_disc",
        "meta": {
            "id": "the-bad-guys",
            "disc_name": "The Bad Guys",
            "show": "The Bad Guys",
            "season": 1,
        },
        "output": {"season_dir": "The Bad Guys/Season 1"},
        "nas": {"share": "/mnt/tn-sas/Anime/The Bad Guys"},
        "tracks": [
            {"slot": 1, "makemkv_title": 0, "episode": "01", "title": "Extra"},
        ],
    }
    with pytest.raises(ValueError, match="kind movie"):
        map_agent._validated_manifest(raw, "The Bad Guys", scan)


def test_validated_manifest_allows_skipping_season_play_all_without_cluster() -> None:
    """A season play-all with only some episode titles listed may be skipped."""
    scan = {
        "disc_name": "Fringe_Season_1",
        "titles": [
            {"index": 0, "duration_sec": 13929, "duration": "3:52:09"},
            {"index": 1, "duration_sec": 3027, "duration": "0:50:27"},
            {"index": 2, "duration_sec": 4898, "duration": "1:21:38"},
            {"index": 3, "duration_sec": 731, "duration": "0:12:11"},
        ],
        "identification": {
            "bluray_title": "Fringe_Season_1",
            "feature_duration_sec": 13929,
        },
    }
    raw = {
        "kind": "tv_disc",
        "meta": {
            "id": "fringe-season-1",
            "disc_name": "Fringe_Season_1",
            "show": "Fringe",
            "season": 1,
        },
        "output": {"season_dir": "Fringe/Season 1"},
        "nas": {"share": "/mnt/tn-sas/Shows/Fringe"},
        "tracks": [
            {
                "slot": 1,
                "makemkv_title": 2,
                "episode": "01",
                "title": "Pilot",
            },
            {
                "slot": 2,
                "makemkv_title": 1,
                "episode": "02",
                "title": "The Same Old Story",
            },
        ],
        "skips": [
            {"makemkv_title": 0, "reason": "play-all"},
            {"makemkv_title": 3, "reason": "extra"},
        ],
    }
    model = map_agent._validated_manifest(raw, "Fringe_Season_1", scan)
    assert model.kind == "tv_disc"
    assert [track.makemkv_title for track in model.tracks] == [2, 1]


def test_validated_manifest_allows_skipping_tv_play_all() -> None:
    """A play-all playlist is not a theatrical feature. Mapping the episodes is valid."""
    scan = {
        "disc_name": "Example Show",
        "titles": [
            {"index": 0, "duration_sec": 8640},
            *[{"index": idx, "duration_sec": 1440} for idx in range(1, 7)],
        ],
        "identification": {"feature_duration_sec": 8640},
    }
    raw = {
        "kind": "tv_disc",
        "meta": {
            "id": "example-show-s1-d1",
            "disc_name": "Example Show",
            "show": "Example Show",
            "season": 1,
        },
        "output": {"season_dir": "Example Show/Season 1"},
        "tracks": [
            {
                "slot": idx,
                "makemkv_title": idx,
                "episode": f"{idx:02d}",
                "title": f"Story {idx}",
            }
            for idx in range(1, 7)
        ],
    }
    model = map_agent._validated_manifest(raw, "Example Show", scan)
    assert model.kind == "tv_disc"


def test_trusted_titles_cover_a_continuation_run() -> None:
    """A prior disc numbered 09-16 is trusted even though episode 1 is absent."""
    rows = [(number, f"story {number}", False) for number in range(9, 17)]
    assert map_agent._trusted_episode_titles(rows) == {
        f"story {number}" for number in range(9, 17)
    }


def test_validated_manifest_rejects_episodes_already_in_library(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A fresh map may not renumber episodes the season folder already holds."""
    monkeypatch.setattr(
        map_agent, "season_library_durations", lambda disc_id, season: {
            number: 1440 for number in range(1, 7)
        }
    )
    scan = {
        "disc_name": "Example Show - Disc 2",
        "titles": [
            {"index": idx, "duration_sec": 1440, "size_bytes": idx * 1_000_000}
            for idx in range(1, 7)
        ],
        "identification": {"feature_duration_sec": 1440},
    }
    raw = {
        "kind": "tv_disc",
        "meta": {
            "id": "example-show-disc-2",
            "disc_name": "Example Show - Disc 2",
            "show": "Example Show",
            "season": 1,
        },
        "output": {"season_dir": "Example Show/Season 1"},
        "tracks": [
            {
                "slot": idx,
                "makemkv_title": idx,
                "episode": f"{idx:02d}",
                "title": f"Story {idx}",
            }
            for idx in range(1, 7)
        ],
    }
    with pytest.raises(ValueError, match="already in the Season 1 library"):
        map_agent._validated_manifest(raw, "Example Show - Disc 2", scan)


def test_validated_manifest_allows_numbers_past_the_library(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Continuation numbering past the highest library episode stays valid."""
    monkeypatch.setattr(
        map_agent,
        "season_library_durations",
        lambda disc_id, season: {number: 1440 for number in range(1, 9)},
    )
    scan = {
        "disc_name": "Example Show - Disc 2",
        "titles": [
            {"index": 0, "duration_sec": 8640},
            *[
                {"index": idx, "duration_sec": 1440}
                for idx in range(1, 7)
            ],
        ],
        "identification": {"feature_duration_sec": 8640},
    }
    raw = {
        "kind": "tv_disc",
        "meta": {
            "id": "example-show-disc-2",
            "disc_name": "Example Show - Disc 2",
            "show": "Example Show",
            "season": 1,
        },
        "output": {"season_dir": "Example Show/Season 1"},
        "tracks": [
            {
                "slot": idx,
                "makemkv_title": idx,
                "episode": f"{idx + 8:02d}",
                "title": f"Story {idx + 8}",
            }
            for idx in range(1, 7)
        ],
    }
    model = map_agent._validated_manifest(raw, "Example Show - Disc 2", scan)
    assert model.kind == "tv_disc"


def test_validated_manifest_allows_library_overlap_when_new_episodes_exist(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A play-all that repeats 19-23 may still deliver 24-26."""
    monkeypatch.setattr(
        map_agent,
        "season_library_durations",
        lambda disc_id, season: {number: 1246 for number in range(1, 24)},
    )
    monkeypatch.setattr(map_agent, "_prior_series_episode_titles", lambda _id: {
        f"story {number}" for number in range(1, 24)
    })
    scan = {
        "disc_name": "Example Show - Disc 4",
        "titles": [
            {"index": 0, "duration_sec": 1246},
            {"index": 6, "duration_sec": 9762},
        ],
        "identification": {"feature_duration_sec": 9762},
    }
    raw = {
        "kind": "tv_disc",
        "meta": {
            "id": "example-show-disc-4",
            "disc_name": "Example Show - Disc 4",
            "show": "Example Show",
            "season": 1,
        },
        "output": {"season_dir": "Example Show/Season 1"},
        "tracks": [
            {
                "slot": 1,
                "makemkv_title": 6,
                "split": {
                    "cuts": [1220.0, 2440.0, 3660.0, 4880.0, 6100.0, 7320.0, 8540.0],
                    "outputs": [
                        {"episode": f"{number:02d}", "title": f"Story {number}"}
                        for number in range(19, 27)
                    ],
                },
            }
        ],
    }
    model = map_agent._validated_manifest(raw, "Example Show - Disc 4", scan)
    assert model.kind == "tv_disc"


def test_validated_manifest_library_guard_uses_scan_slug_not_invented_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """LLM meta.id neon-genesis-evangelion-1995 must not hide the NAS library.

    Priors and season_library_durations key off the scan disc slug, not the
    invented year suffix, or skip-if-exists closes Disc 5 as already_ripped.
    """
    seen: list[str] = []

    def fake_library(disc_id: str, season: int) -> dict[int, int]:
        seen.append(disc_id)
        return {number: 1240 for number in range(1, 27)}

    monkeypatch.setattr(map_agent, "season_library_durations", fake_library)
    monkeypatch.setattr(map_agent, "_prior_series_episode_titles", lambda _id: set())
    scan = {
        "disc_name": "Example Show - Disc 5",
        "titles": [
            {"index": 2, "duration_sec": 9684, "size_bytes": 40_000_000_000},
            {"index": 0, "duration_sec": 1612, "size_bytes": 1_400_000_000},
        ],
        "identification": {"feature_duration_sec": 9684},
    }
    raw = {
        "kind": "tv_disc",
        "meta": {
            "id": "example-show-1995",
            "disc_name": "Example Show - Disc 5",
            "show": "Example Show",
            "season": 1,
        },
        "output": {"season_dir": "Example Show/Season 1"},
        "tracks": [
            {
                "slot": 1,
                "makemkv_title": 2,
                "split": {
                    "cuts": [1220.0, 2440.0, 3660.0, 4880.0, 6100.0, 7320.0, 8540.0],
                    "outputs": [
                        {"episode": f"{number:02d}", "title": f"Story {number}"}
                        for number in range(1, 9)
                    ],
                },
            }
        ],
    }
    with pytest.raises(ValueError, match="already in the Season 1 library"):
        map_agent._validated_manifest(raw, "Example Show - Disc 5", scan)
    assert seen == ["example-show"]


def test_prior_titles_stay_inside_the_current_season(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_map_paths(monkeypatch, tmp_path)
    done = tmp_path / "staging" / "done"
    done.mkdir(parents=True)
    (done / "cr-season-scope-show-s1-d1.yaml").write_text(
        "kind: tv_disc\ntracks:\n- title: Home\n",
        encoding="utf-8",
    )
    (done / "cr-season-scope-show-s2-d1.yaml").write_text(
        "kind: tv_disc\ntracks:\n- title: Away\n",
        encoding="utf-8",
    )
    season_two = map_agent._prior_series_episode_titles("cr-season-scope-show-s2-d2")
    assert season_two == {"away"}
    season_one = map_agent._prior_series_episode_titles("cr-season-scope-show-s1-d2")
    assert season_one == {"home"}


def test_prior_titles_stop_at_a_gap_or_short_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A missing file or a short extra drops that episode and every later name."""
    _patch_map_paths(monkeypatch, tmp_path)
    done = tmp_path / "staging" / "done"
    done.mkdir(parents=True)
    share = tmp_path / "library"
    season = share / "Season 1"
    season.mkdir(parents=True)
    for name in ("Show - 1x01 - Pilot.mkv", "Show - 1x02 - Next.mkv"):
        path = season / name
        path.write_bytes(b"")
        os.truncate(path, 1_000_000_000)
    (season / "Show - 1x09 - Extra.mkv").write_bytes(b"x" * 100)
    (done / "cr-gap-show-s1-d1.yaml").write_text(
        "kind: tv_disc\n"
        "meta:\n  show: Show\n  season: 1\n"
        "nas:\n  share: " + str(share) + "\n  subdir: Season 1\n"
        "tracks:\n- episode: '01'\n  title: Pilot\n- episode: '02'\n  title: Next\n"
        "- episode: '03'\n  title: Gone\n",
        encoding="utf-8",
    )
    (done / "cr-gap-show-s1-d2.yaml").write_text(
        "kind: tv_disc\n"
        "meta:\n  show: Show\n  season: 1\n"
        "nas:\n  share: " + str(share) + "\n  subdir: Season 1\n"
        "tracks:\n- episode: '09'\n  title: Extra\n- episode: '12'\n  title: Later\n",
        encoding="utf-8",
    )
    (done / "cr-gap-show-s1-d4.yaml").write_text(
        "kind: tv_disc\ntracks:\n- episode: '04'\n  title: Skipped\n",
        encoding="utf-8",
    )
    trusted = map_agent._prior_series_episode_titles("cr-gap-show-s1-d3")
    assert trusted == {"pilot", "next"}


def test_prior_prompt_does_not_continue_other_seasons(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_map_paths(monkeypatch, tmp_path)
    done = tmp_path / "staging" / "done"
    done.mkdir(parents=True)
    (done / "cr-season-scope-show-s1-d1.yaml").write_text(
        "kind: tv_disc\ntracks:\n- episode: '12'\n  title: Home\n",
        encoding="utf-8",
    )
    pending = tmp_path / "staging" / "pending"
    pending.mkdir(parents=True)
    scan = pending / "cr-season-scope-show-s2-d1.scan.json"
    scan.write_text("{}", encoding="utf-8")
    ready = tmp_path / "staging" / "ready" / "cr-season-scope-show-s2-d1.yaml"
    legacy = map_agent._prompt_with_disc(
        "cr-season-scope-show-s2-d1", scan, ready, tool_loop=False
    )
    assert "layout only" in legacy
    assert "episode 01" in legacy
    assert "highest already used" not in legacy
    assert "may be reused" in legacy
    assert "do not reuse their episode titles" not in legacy.casefold()


def test_prompt_with_disc_tool_loop_defers_priors_to_tool(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_map_paths(monkeypatch, tmp_path)
    done = tmp_path / "staging" / "done"
    done.mkdir(parents=True)
    prior = done / "dan-da-dan-season-one-disc-one.yaml"
    prior.write_text(
        "kind: tv_disc\nmeta:\n  show: DAN DA DAN\ntracks:\n"
        "- episode: '06'\n  title: A Dangerous Woman Arrives\n",
        encoding="utf-8",
    )
    pending = tmp_path / "staging" / "pending"
    pending.mkdir(parents=True)
    scan = pending / "dan-da-dan-season-one-disc-two.scan.json"
    scan.write_text('{"disc_name": "DAN DA DAN: Season One - Disc Two"}', encoding="utf-8")
    ready = tmp_path / "staging" / "ready" / "dan-da-dan-season-one-disc-two.yaml"
    prompt = map_agent._prompt_with_disc(
        "dan-da-dan-season-one-disc-two", scan, ready, tool_loop=True
    )
    assert "get_prior_series_manifests" in prompt
    assert "A Dangerous Woman Arrives" not in prompt
    rows = map_agent._prior_manifest_rows("dan-da-dan-season-one-disc-two")
    assert rows
    assert "A Dangerous Woman Arrives" in rows[0][1]
    legacy = map_agent._prompt_with_disc(
        "dan-da-dan-season-one-disc-two", scan, ready, tool_loop=False
    )
    assert "Prior same-series manifests" in legacy
    assert "A Dangerous Woman Arrives" in legacy
    assert str(prior) in legacy
    assert "highest already used" in legacy
    assert "layout only" not in legacy


def test_find_similar_series_manifests_does_not_copy(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_map_paths(monkeypatch, tmp_path)
    done = tmp_path / "staging" / "done"
    done.mkdir(parents=True)
    prior = done / "example-show-s3-d1.yaml"
    prior.write_text("kind: tv_disc\n", encoding="utf-8")
    ready = tmp_path / "staging" / "ready"
    ready.mkdir(parents=True)

    hits = map_agent.find_similar_series_manifests(
        "example-show-s4-d1",
        search_roots=[tmp_path / "configs", ready, done],
    )
    assert prior in hits
    assert not (ready / "example-show-s4-d1.yaml").exists()
    assert list(ready.glob("*.yaml")) == []


def test_find_similar_series_manifests_bare_slug_finds_disc_siblings(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A bare series id still sees its own disc manifests — NGE disc 4 case.

    The LLM labels the manifest with the identified slug (no -disc-N tail);
    priors and the NAS numbering guard must still load for that id.
    """
    _patch_map_paths(monkeypatch, tmp_path)
    done = tmp_path / "staging" / "done"
    done.mkdir(parents=True)
    prior = done / "example-show-disc-2.yaml"
    prior.write_text("kind: tv_disc\n", encoding="utf-8")
    other = done / "other-show.yaml"
    other.write_text("kind: tv_disc\n", encoding="utf-8")

    hits = map_agent.find_similar_series_manifests(
        "example-show", search_roots=[done]
    )
    assert prior in hits
    assert other not in hits


def test_prior_rows_keep_current_season_under_limit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_map_paths(monkeypatch, tmp_path)
    done = tmp_path / "staging" / "done"
    done.mkdir(parents=True)
    for name, title in (
        ("cr-season-scope-show-s1-d1.yaml", "Home"),
        ("cr-season-scope-show-s1-d2.yaml", "Away"),
        ("cr-season-scope-show-s2-d1.yaml", "Start"),
    ):
        (done / name).write_text(
            f"kind: tv_disc\ntracks:\n- title: {title}\n",
            encoding="utf-8",
        )
    rows = map_agent._prior_manifest_rows("cr-season-scope-show-s2-d2", limit=2)
    stems = [Path(path).stem for path, _body in rows]
    assert "cr-season-scope-show-s2-d1" in stems
    assert len(rows) == 2


def test_format_map_alert_mentions_recovery_and_similar() -> None:
    lines = map_agent.format_map_alert_lines(
        "example-show-s4-d1",
        map_agent.MAP_FAIL_AUTH,
        similar=[Path("staging/done/example-show-s3-d1.yaml")],
    )
    assert lines[0].startswith("MAP_AGENT_AUTH —")
    assert "OPENROUTER_API_KEY" in lines[1]
    assert "hand-write" in lines[1]
    assert "not copied" in lines[2]
    assert "example-show-s3-d1" in lines[2]


def test_supervise_auth_fail_retries_once_then_alerts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    log_root = _patch_map_paths(monkeypatch, tmp_path)
    scan_json = tmp_path / "staging" / "pending" / "test-disc.scan.json"
    scan_json.parent.mkdir(parents=True)
    scan_json.write_text('{"disc_name": "TEST", "titles": []}', encoding="utf-8")
    launches = {"n": 0}

    def dead_proc() -> MagicMock:
        mock = MagicMock()
        mock.poll.return_value = 1
        mock.returncode = 1
        return mock

    def fake_run(*_a, **_k):
        launches["n"] += 1
        path = log_root / "map-test-disc.log"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            "AGENT_OUTPUT_BEGIN DISC_ID=test-disc (background)\n"
            "Authentication required\n",
            encoding="utf-8",
        )
        return dead_proc()

    monkeypatch.setattr(map_agent, "run_map_agent", fake_run)
    alerts: list[str] = []
    monkeypatch.setattr(
        map_agent,
        "emit_map_alerts",
        lambda disc_id, kind, **_k: alerts.append(f"{disc_id}:{kind}") or ["alert"],
    )

    ok, message, kind = map_agent.supervise_background_map(
        "test-disc", scan_json, quick_fail_sec=0.05
    )
    assert ok is False
    assert kind == map_agent.MAP_FAIL_AUTH
    assert launches["n"] == 2
    assert alerts == ["test-disc:auth"]
    assert "MAP_AGENT_AUTH" in message or "auth" in message.lower()
    assert not (tmp_path / "staging" / "ready" / "test-disc.yaml").exists()


def test_supervise_still_running_does_not_alert(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_map_paths(monkeypatch, tmp_path)
    scan_json = tmp_path / "staging" / "pending" / "test-disc.scan.json"
    scan_json.parent.mkdir(parents=True)
    scan_json.write_text("{}", encoding="utf-8")

    mock = MagicMock()
    mock.poll.return_value = None
    monkeypatch.setattr(map_agent, "run_map_agent", lambda *_a, **_k: mock)
    monkeypatch.setattr(map_agent, "emit_map_alerts", lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("no alert")))
    started: list[str] = []
    monkeypatch.setattr(
        map_agent.threading,
        "Thread",
        lambda **kw: type("T", (), {"start": lambda self: started.append("ok")})(),
    )

    ok, message, kind = map_agent.supervise_background_map(
        "test-disc", scan_json, quick_fail_sec=0.01
    )
    assert ok is True
    assert kind is None
    assert message == "background map still running"
    assert started == ["ok"]


def test_supervise_resource_exhausted_alerts_without_retry(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    log_root = _patch_map_paths(monkeypatch, tmp_path)
    scan_json = tmp_path / "staging" / "pending" / "test-disc.scan.json"
    scan_json.parent.mkdir(parents=True)
    scan_json.write_text("{}", encoding="utf-8")
    launches = {"n": 0}

    def fake_run(*_a, **_k):
        launches["n"] += 1
        path = log_root / "map-test-disc.log"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            "AGENT_OUTPUT_BEGIN DISC_ID=test-disc (background)\nresource_exhausted\n",
            encoding="utf-8",
        )
        mock = MagicMock()
        mock.poll.return_value = 1
        mock.returncode = 1
        return mock

    monkeypatch.setattr(map_agent, "run_map_agent", fake_run)
    kinds: list[str] = []
    monkeypatch.setattr(
        map_agent, "emit_map_alerts", lambda _d, kind, **_k: kinds.append(kind) or ["x"]
    )

    ok, _message, kind = map_agent.supervise_background_map(
        "test-disc", scan_json, quick_fail_sec=0.01
    )
    assert ok is False
    assert kind == map_agent.MAP_FAIL_RESOURCE
    assert launches["n"] == 1
    assert kinds == [map_agent.MAP_FAIL_RESOURCE]


def test_supervise_missing_scan_alerts_without_retry(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_map_paths(monkeypatch, tmp_path)
    scan_json = tmp_path / "staging" / "pending" / "test-disc.scan.json"
    scan_json.parent.mkdir(parents=True)
    scan_json.write_text("{}", encoding="utf-8")
    launches = {"n": 0}

    def boom(*_a, **_k):
        launches["n"] += 1
        raise FileNotFoundError("scan JSON not found")

    monkeypatch.setattr(map_agent, "run_map_agent", boom)
    kinds: list[str] = []
    monkeypatch.setattr(
        map_agent, "emit_map_alerts", lambda _d, kind, **_k: kinds.append(kind) or ["x"]
    )

    ok, _message, kind = map_agent.supervise_background_map(
        "test-disc", scan_json, quick_fail_sec=0.01
    )
    assert ok is False
    assert kind == map_agent.MAP_FAIL_OTHER
    assert launches["n"] == 1
    assert kinds == [map_agent.MAP_FAIL_OTHER]


def test_emit_map_alerts_sets_watcher_last_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from ripknife import watcher_util

    _patch_map_paths(monkeypatch, tmp_path)
    state_path = tmp_path / "watcher-state.json"
    monkeypatch.setattr(watcher_util, "STATE_PATH", state_path)
    monkeypatch.setattr(map_agent, "find_similar_series_manifests", lambda *_a, **_k: [])

    from ripknife import logging_setup

    monkeypatch.setattr(logging_setup, "setup_pipeline_logger", lambda: logging.getLogger("pipe"))

    lines = map_agent.emit_map_alerts(
        "foo-s1-d1",
        map_agent.MAP_FAIL_AUTH,
        device="dev:/dev/sr0",
    )
    assert any("=== ALERT === MAP_AGENT_AUTH" in line for line in lines)
    section = watcher_util.read_state()["disc_watcher:sr0"]
    assert section["status"] == "map_agent_auth"
    assert section["last_error"].startswith("MAP_AGENT_AUTH")
    assert section["map_failure"] == "auth"


def test_this_disc_episode_numbers_reads_done_yaml(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_map_paths(monkeypatch, tmp_path)
    done = tmp_path / "staging" / "done"
    done.mkdir(parents=True)
    (done / "fringe-season-2-disc-3.yaml").write_text(
        "meta:\n  id: fringe-season-2-disc-3\ntracks:\n"
        "  - {episode: 13, title: A}\n"
        "  - {episode: 18, title: B}\n",
        encoding="utf-8",
    )
    assert map_agent.this_disc_episode_numbers("fringe-season-2-disc-3") == {13, 18}
    assert map_agent.this_disc_episode_numbers("../etc/passwd") == set()
    assert map_agent.this_disc_episode_numbers("fringe-season-2-disc-3/../x") == set()


def test_still_reject_roundtrip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_map_paths(monkeypatch, tmp_path)
    assert map_agent.still_rejected_titles("fringe-season-2-disc-2") == set()
    map_agent.record_still_reject("fringe-season-2-disc-2", 3)
    map_agent.record_still_reject("fringe-season-2-disc-2", 3)
    assert map_agent.still_rejected_titles("fringe-season-2-disc-2") == {3}
    assert map_agent.still_rejected_titles("../etc/passwd") == set()
