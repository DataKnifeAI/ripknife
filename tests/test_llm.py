"""OpenRouter disc decisions. No network."""

from __future__ import annotations

import email.message
import json
import urllib.error

import pytest

from ripknife import llm


class _Resp:
    def __init__(self, body: bytes) -> None:
        self._body = body

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> _Resp:
        return self

    def __exit__(self, *_exc: object) -> None:
        return None


def _chat(action: str) -> dict[str, object]:
    return {
        "choices": [
            {"message": {"content": json.dumps({"action": action})}},
        ]
    }


def _opener(payload: dict[str, object], captured: list[object]):
    def open_req(req, timeout=None):
        captured.append(req)
        assert timeout == llm.HTTP_TIMEOUT_SEC
        return _Resp(json.dumps(payload).encode("utf-8"))

    return open_req


def test_requests_use_openrouter_cheap_model_and_env_key() -> None:
    captured: list[object] = []
    env = {llm.ENV_API_KEY: "test-openrouter-key"}
    action = llm.choose_gap_action(
        "bytes still missing",
        env=env,
        opener=_opener(_chat("accept_gap"), captured),
    )
    assert action == "accept_gap"
    assert len(captured) == 1
    req = captured[0]
    assert req.get_full_url() == llm.OPENROUTER_CHAT_URL
    assert req.get_header("Authorization") == "Bearer test-openrouter-key"
    body = json.loads(req.data.decode("utf-8"))
    assert body["model"] == llm.DEFAULT_MODEL
    assert body["model"] == "deepseek/deepseek-v4.1-flash-1017"
    assert body["reasoning"] == {"effort": "none"}
    assert "test-openrouter-key" not in req.data.decode("utf-8")


def test_all_three_calls_use_the_same_model() -> None:
    env = {llm.ENV_API_KEY: "test-openrouter-key"}
    calls = (
        (llm.classify_disc_failure, "bad_sectors", "read error at 9GB"),
        (llm.choose_gap_action, "another_drive", "budget spent"),
        (llm.choose_verify_action, "keep", "duration miss"),
    )
    for fn, action, text in calls:
        captured: list[object] = []
        assert fn(text, env=env, opener=_opener(_chat(action), captured)) == action
        body = json.loads(captured[0].data.decode("utf-8"))
        assert body["model"] == "deepseek/deepseek-v4.1-flash-1017"
        enum = body["response_format"]["json_schema"]["schema"]["properties"]["action"]["enum"]
        assert action in enum


def test_per_call_model_beats_the_global_override() -> None:
    captured: list[object] = []
    env = {
        llm.ENV_API_KEY: "test-openrouter-key",
        llm.ENV_MODEL: "test/global",
        llm.ENV_GAP_MODEL: "test/gap-model",
    }
    action = llm.choose_gap_action(
        "bytes still missing",
        env=env,
        opener=_opener(_chat("accept_gap"), captured),
    )
    assert action == "accept_gap"
    body = json.loads(captured[0].data.decode("utf-8"))
    assert body["model"] == "test/gap-model"


def test_global_override_applies_when_the_call_model_is_unset() -> None:
    captured: list[object] = []
    env = {
        llm.ENV_API_KEY: "test-openrouter-key",
        llm.ENV_MODEL: "test/global",
    }
    action = llm.classify_disc_failure(
        "read error",
        env=env,
        opener=_opener(_chat("tooling"), captured),
    )
    assert action == "tooling"
    body = json.loads(captured[0].data.decode("utf-8"))
    assert body["model"] == "test/global"


def test_action_outside_the_list_stops() -> None:
    captured: list[object] = []
    action = llm.choose_verify_action(
        "verify failed",
        env={llm.ENV_API_KEY: "test-openrouter-key"},
        opener=_opener(_chat("copy_to_nas"), captured),
    )
    assert action == llm.STOP
    assert captured


def test_missing_key_stops_without_a_request() -> None:
    def boom(*_args, **_kwargs):
        raise AssertionError("missing key must not call OpenRouter or start a rip")

    assert llm.classify_disc_failure("L-EC uncorrectable", env={}, opener=boom) == llm.STOP
    assert llm.choose_gap_action("hole remains", env={}, opener=boom) == llm.STOP
    assert llm.choose_verify_action("gap", env={"OPENROUTER_API_KEY": "  "}, opener=boom) == llm.STOP


def test_placeholder_label_sends_jacket_and_a_real_title_does_not() -> None:
    jpeg = b"\xff\xd8\xff\xd9"
    captured: list[object] = []
    env = {llm.ENV_API_KEY: "test-openrouter-key"}
    opener = _opener(_chat("wrong_title"), captured)
    assert (
        llm.classify_disc_failure(
            "generic label",
            volume_label="UNKOWN",
            jacket=jpeg,
            env=env,
            opener=opener,
        )
        == "wrong_title"
    )
    content = json.loads(captured[0].data.decode("utf-8"))["messages"][0]["content"]
    assert isinstance(content, list)
    assert content[1]["type"] == "image_url"
    assert content[1]["image_url"]["url"].startswith("data:image/jpeg;base64,")

    captured.clear()
    assert (
        llm.classify_disc_failure(
            "named disc",
            volume_label="Example Movie",
            jacket=jpeg,
            env=env,
            opener=opener,
        )
        == "wrong_title"
    )
    content = json.loads(captured[0].data.decode("utf-8"))["messages"][0]["content"]
    assert isinstance(content, str)
    assert "image_url" not in content


@pytest.mark.parametrize("label", ["UNKNOWN", "UNKOWN", ""])
def test_placeholder_labels_need_jacket(label: str) -> None:
    assert llm.label_needs_jacket(label)


def test_real_title_does_not_need_jacket() -> None:
    assert not llm.label_needs_jacket("Example Movie")


def test_parse_map_accepts_markdown_fenced_json() -> None:
    manifest = {
        "kind": "tv_disc",
        "meta": {"id": "x", "disc_name": "X", "show": "X", "season": 1},
        "tracks": [{"slot": 1, "makemkv_title": 0, "episode": "01", "title": "Pilot"}],
    }
    body = {"action": "write", "manifest": manifest}
    fenced = "```json\n" + json.dumps(body) + "\n```"
    reply = llm._parse_map(fenced)
    assert reply.action == "write"
    assert reply.manifest == manifest
    assert reply.failure is None


def test_parse_map_still_accepts_bare_json() -> None:
    reply = llm._parse_map(json.dumps({"action": "stop", "manifest": None}))
    assert reply.action == "stop"
    assert reply.manifest is None


class _HttpErr(urllib.error.HTTPError):
    def __init__(self, code: int, retry_after: str | None = None) -> None:
        headers = email.message.Message()
        if retry_after is not None:
            headers["Retry-After"] = retry_after
        super().__init__(
            url=llm.OPENROUTER_CHAT_URL,
            code=code,
            msg="rate limit",
            hdrs=headers,
            fp=None,
        )


def test_rate_limit_delay_uses_retry_after_and_caps() -> None:
    assert llm._rate_limit_delay_sec(
        0, cooldown_sec=15.0, retry_after_sec=12.0
    ) == 12.0
    assert llm._rate_limit_delay_sec(
        0, cooldown_sec=15.0, retry_after_sec=30.0
    ) == 30.0
    assert llm._rate_limit_delay_sec(
        2, cooldown_sec=15.0, retry_after_sec=None
    ) == 60.0
    assert llm._rate_limit_delay_sec(
        5, cooldown_sec=15.0, retry_after_sec=None
    ) == llm.MAP_RATE_LIMIT_MAX_COOLDOWN_SEC


def test_request_map_cools_down_and_retries_on_429() -> None:
    sleeps: list[float] = []
    calls = {"n": 0}
    manifest = {
        "kind": "movie",
        "meta": {"id": "x", "title": "X (2001)", "disc_name": "X"},
        "output": {"dir": "Movies", "filename": "X (2001).mkv"},
    }
    ok_body = {"choices": [{"message": {"content": json.dumps({"action": "write", "manifest": manifest})}}]}

    def open_req(req, timeout=None):
        calls["n"] += 1
        if calls["n"] < 3:
            raise _HttpErr(429, retry_after="12")
        return _Resp(json.dumps(ok_body).encode("utf-8"))

    reply = llm.request_map(
        "map please",
        env={llm.ENV_API_KEY: "k"},
        opener=open_req,
        sleeper=sleeps.append,
    )
    assert reply.action == "write"
    assert reply.manifest == manifest
    assert calls["n"] == 3
    assert sleeps == [12.0, 12.0]


def test_request_map_gives_up_after_rate_limit_attempts() -> None:
    sleeps: list[float] = []
    calls = {"n": 0}

    def open_req(req, timeout=None):
        calls["n"] += 1
        raise _HttpErr(429)

    reply = llm.request_map(
        "map please",
        env={llm.ENV_API_KEY: "k"},
        opener=open_req,
        sleeper=sleeps.append,
    )
    assert reply.action == llm.STOP
    assert reply.failure == "resource"
    assert calls["n"] == llm.MAP_RATE_LIMIT_ATTEMPTS
    assert len(sleeps) == llm.MAP_RATE_LIMIT_ATTEMPTS - 1
    assert sleeps[0] == llm.MAP_RATE_LIMIT_COOLDOWN_SEC


def test_verify_episode_still_mismatch_discards() -> None:
    jpeg = b"\xff\xd8\xff\xd9"
    captured: list[object] = []
    payload = {
        "choices": [
            {
                "message": {
                    "content": json.dumps(
                        {
                            "action": "discard",
                            "guess": "S2E22 Over There: Part 1",
                        }
                    )
                }
            }
        ]
    }
    action = llm.verify_episode_still(
        "2x19 The Man from the Other Side",
        jpeg,
        env={llm.ENV_API_KEY: "k"},
        opener=_opener(payload, captured),
    )
    assert action == "discard"
    body = json.loads(captured[0].data.decode("utf-8"))
    assert body["model"] == "z-ai/glm-5.3-flash"
    content = body["messages"][0]["content"]
    assert isinstance(content, list)
    assert content[1]["type"] == "image_url"


def test_verify_episode_still_without_key_keeps() -> None:
    def boom(*_args, **_kwargs):
        raise AssertionError("missing key must not call OpenRouter")

    assert (
        llm.verify_episode_still(
            "Pilot",
            b"\xff\xd8\xff\xd9",
            env={},
            opener=boom,
        )
        == "keep"
    )


def test_verify_episode_still_empty_model_discards() -> None:
    jpeg = b"\xff\xd8\xff\xd9"
    payload = {"choices": [{"message": {"content": None}}]}
    assert (
        llm.verify_episode_still(
            "2x18 White Tulip",
            jpeg,
            env={llm.ENV_API_KEY: "k"},
            opener=_opener(payload, []),
        )
        == "discard"
    )
