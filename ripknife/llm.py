"""OpenRouter client for disc mapping and the three capped disc decisions.

The recovery ladder, speeds, retries, filenames, and NAS copy stay in code.
Each call returns strict JSON. Anything outside that schema, including a
missing ``OPENROUTER_API_KEY``, is ``stop``. This module does not rip and
does not start a shell.
"""

from __future__ import annotations

import base64
import json
import os
import re
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from ripknife.identify import is_generic_disc_name
from ripknife.skills import load_skill

OPENROUTER_CHAT_URL = "https://openrouter.ai/api/v1/chat/completions"
# Defaults (OpenRouter, ZDR-capable, strict JSON). Map used to pin
# deepseek/deepseek-v3.2; that slug has no ZDR endpoints (HTTP 404).
# Failure/gap/verify stay on the same flash id. Per-call env overrides;
# RIPKNIFE_LLM_MODEL overrides calls that do not set their own
# (including map — set RIPKNIFE_LLM_MAP_MODEL to pick a different map id).
DEFAULT_MODEL = "deepseek/deepseek-v4.1-flash-1017"
DEFAULT_MAP_MODEL = "deepseek/deepseek-v4.1-flash-1017"
ENV_API_KEY = "OPENROUTER_API_KEY"
ENV_MODEL = "RIPKNIFE_LLM_MODEL"
ENV_MAP_MODEL = "RIPKNIFE_LLM_MAP_MODEL"
ENV_FAILURE_MODEL = "RIPKNIFE_LLM_FAILURE_MODEL"
ENV_GAP_MODEL = "RIPKNIFE_LLM_GAP_MODEL"
ENV_VERIFY_MODEL = "RIPKNIFE_LLM_VERIFY_MODEL"
ENV_VISION_MODEL = "RIPKNIFE_LLM_VISION_MODEL"
ENV_STILL_MODEL = "RIPKNIFE_LLM_STILL_MODEL"
DEFAULT_STILL_MODEL = "z-ai/glm-5.3-flash"
STOP = "stop"
HTTP_TIMEOUT_SEC = 20
# Map HTTP budget is longer than the 20s decision-call timeout. A TV-disc
# write plus scan/skill prefill often exceeds that 20s budget.
MAP_HTTP_TIMEOUT_SEC = 120
MAP_MAX_TOKENS = 2048
MAP_ACTIONS = ("write", "stop", "ambiguous")
# Tool-calling map loop: classify → catalog → submit (with validation retries).
MAP_TOOL_MAX_ROUNDS = 12
MAP_TOOL_ROUND_TIMEOUT_SEC = 90
# OpenRouter 429: cool down and retry before the map call fails the insert.
# attempts = initial try + retries (4 → up to 3 sleeps).
MAP_RATE_LIMIT_ATTEMPTS = 4
MAP_RATE_LIMIT_COOLDOWN_SEC = 15.0
MAP_RATE_LIMIT_MAX_COOLDOWN_SEC = 90.0
# Decision calls stay short; one cool-down retry only.
DECISION_RATE_LIMIT_ATTEMPTS = 2
DECISION_RATE_LIMIT_COOLDOWN_SEC = 5.0
Sleeper = Callable[[float], None]
_CALL_MODEL_ENV = {
    "map": ENV_MAP_MODEL,
    "failure": ENV_FAILURE_MODEL,
    "gap": ENV_GAP_MODEL,
    "verify": ENV_VERIFY_MODEL,
    "vision": ENV_VISION_MODEL,
    "still": ENV_STILL_MODEL,
}

FAILURE_ACTIONS = (
    "bad_sectors",
    "wrong_title",
    "empty_slot",
    "ambiguous_map",
    "tooling",
    STOP,
)
GAP_ACTIONS = (
    "another_disc",
    "another_drive",
    "accept_gap",
    STOP,
)
VERIFY_ACTIONS = (
    "keep",
    "discard",
    STOP,
)
STILL_ACTIONS = (
    "keep",
    "discard",
)

_IMAGE_TYPES = frozenset({"image/jpeg", "image/png", "image/webp", "image/gif"})
_PLACEHOLDER_COMPACT = frozenset({"UNKOWN"})
Opener = Callable[..., Any]


def label_needs_jacket(volume_label: str | None) -> bool:
    """True when the label is a placeholder and jacket art may be sent.

    ``UNKNOWN`` is already generic. ``UNKOWN`` is the one-letter typo MakeMKV
    stamped on a disc whose bdmt name was also ``UNKNOWN``.
    """
    if is_generic_disc_name(volume_label):
        return True
    compact = re.sub(r"[^A-Za-z0-9]", "", volume_label or "").upper()
    return compact in _PLACEHOLDER_COMPACT


def resolve_model(env: Mapping[str, str] | None = None, call: str | None = None) -> str:
    """Model id for one call.

    Per-call env wins, then ``RIPKNIFE_LLM_MODEL``, then ``DEFAULT_MAP_MODEL``
    for map / ``DEFAULT_MODEL`` for everything else.
    """
    source = os.environ if env is None else env
    if call:
        specific = _CALL_MODEL_ENV.get(call)
        if specific:
            chosen = str(source.get(specific) or "").strip()
            if chosen:
                return chosen
        if call == "still":
            vision = str(source.get(ENV_VISION_MODEL) or "").strip()
            if vision:
                return vision
            return DEFAULT_STILL_MODEL
    chosen = str(source.get(ENV_MODEL) or "").strip()
    if chosen:
        return chosen
    if call == "map":
        return DEFAULT_MAP_MODEL
    return DEFAULT_MODEL


def classify_disc_failure(
    text: str,
    *,
    volume_label: str | None = None,
    jacket: bytes | None = None,
    jacket_media_type: str = "image/jpeg",
    env: Mapping[str, str] | None = None,
    opener: Opener | None = None,
) -> str:
    """Bad sectors, wrong title, empty slot, ambiguous map, or tooling.

    Jacket bytes are attached only when ``volume_label`` is a placeholder.
    """
    image = jacket if label_needs_jacket(volume_label) else None
    media = jacket_media_type if image else None
    label = volume_label if volume_label else "(none)"
    prompt = (
        load_skill("failure").rstrip()
        + f"\n\nAllowed: {', '.join(FAILURE_ACTIONS)}.\n"
        + f"Volume label: {label}\n"
        + f"Log:\n{text}"
    )
    return _decide(
        prompt,
        FAILURE_ACTIONS,
        call="vision" if image else "failure",
        image=image,
        image_media_type=media,
        env=env,
        opener=opener,
    )


def choose_gap_action(
    text: str,
    *,
    env: Mapping[str, str] | None = None,
    opener: Opener | None = None,
) -> str:
    """Another owned disc, a different-brand drive, or accept the gap."""
    prompt = (
        load_skill("gap").rstrip()
        + f"\n\nAllowed: {', '.join(GAP_ACTIONS)}.\n"
        + f"Situation:\n{text}"
    )
    return _decide(prompt, GAP_ACTIONS, call="gap", env=env, opener=opener)


def choose_verify_action(
    text: str,
    *,
    env: Mapping[str, str] | None = None,
    opener: Opener | None = None,
) -> str:
    """Keep a failed verify for review, or discard it. Never a NAS copy."""
    prompt = (
        load_skill("verify").rstrip()
        + f"\n\nAllowed: {', '.join(VERIFY_ACTIONS)}.\n"
        + f"Situation:\n{text}"
    )
    return _decide(prompt, VERIFY_ACTIONS, call="verify", env=env, opener=opener)


def verify_episode_still(
    label: str,
    image: bytes,
    *,
    env: Mapping[str, str] | None = None,
    opener: Opener | None = None,
) -> str:
    """Keep a matching still, or discard a wrong episode. Never a NAS copy."""
    if not image:
        return "keep"
    if not _api_key(env):
        return "keep"
    prompt = (
        load_skill("still").rstrip()
        + f"\n\nAllowed: {', '.join(STILL_ACTIONS)}.\n"
        + f"Labeled episode:\n{label}"
    )
    action = _decide(
        prompt,
        STILL_ACTIONS,
        call="still",
        image=image,
        image_media_type="image/jpeg",
        env=env,
        opener=opener,
    )
    if action == STOP:
        return "discard"
    return action


def _api_key(env: Mapping[str, str] | None) -> str:
    source = os.environ if env is None else env
    return str(source.get(ENV_API_KEY) or "").strip()


@dataclass(frozen=True)
class MapReply:
    """Parsed map response. ``failure`` is set when nothing should be written."""

    action: str
    manifest: dict[str, Any] | None = None
    failure: str | None = None


@dataclass(frozen=True)
class _HttpResult:
    payload: dict[str, Any] | None = None
    failure: str | None = None
    retry_after_sec: float | None = None


def _schema(actions: tuple[str, ...]) -> dict[str, Any]:
    return {
        "type": "json_schema",
        "json_schema": {
            "name": "disc_action",
            "strict": True,
            "schema": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "action": {"type": "string", "enum": list(actions)},
                },
                "required": ["action"],
            },
        },
    }


def _content(
    prompt: str,
    *,
    image: bytes | None,
    image_media_type: str | None,
) -> str | list[dict[str, Any]]:
    if not image or image_media_type not in _IMAGE_TYPES:
        return prompt
    encoded = base64.standard_b64encode(image).decode("ascii")
    return [
        {"type": "text", "text": prompt},
        {
            "type": "image_url",
            "image_url": {"url": f"data:{image_media_type};base64,{encoded}"},
        },
    ]


def _map_schema() -> dict[str, Any]:
    return {
        "type": "json_schema",
        "json_schema": {
            "name": "disc_manifest",
            "strict": True,
            "schema": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "action": {"type": "string", "enum": list(MAP_ACTIONS)},
                    "manifest": {"type": ["object", "null"]},
                },
                "required": ["action", "manifest"],
            },
        },
    }


def request_map(
    prompt: str,
    *,
    env: Mapping[str, str] | None = None,
    opener: Opener | None = None,
    timeout: float = MAP_HTTP_TIMEOUT_SEC,
    sleeper: Sleeper | None = None,
) -> MapReply:
    """One-shot map JSON (no tools). Prefer ``request_map_with_tools`` for mapping."""
    key = _api_key(env)
    if not key:
        return MapReply(STOP, None, "auth")
    body = {
        "model": resolve_model(env, call="map"),
        "temperature": 0,
        "max_tokens": MAP_MAX_TOKENS,
        "reasoning": {"effort": "none"},
        # json_object (not strict json_schema): Anthropic strict mode often
        # returns write+empty manifest {}; DeepSeek sometimes wraps fences
        # (stripped in _parse_map).
        "response_format": {"type": "json_object"},
        "messages": [{"role": "user", "content": prompt}],
    }
    result = _post(
        body,
        api_key=key,
        opener=opener,
        timeout=timeout,
        rate_limit_attempts=MAP_RATE_LIMIT_ATTEMPTS,
        rate_limit_cooldown_sec=MAP_RATE_LIMIT_COOLDOWN_SEC,
        sleeper=sleeper,
    )
    if result.payload is None:
        return MapReply(STOP, None, result.failure or "transport")
    return _parse_map(_message_text(result.payload))


ToolRunner = Callable[[str, dict[str, Any]], Any]


def request_map_with_tools(
    prompt: str,
    *,
    tools: list[dict[str, Any]],
    run_tool: ToolRunner,
    env: Mapping[str, str] | None = None,
    opener: Opener | None = None,
    timeout: float = MAP_TOOL_ROUND_TIMEOUT_SEC,
    max_rounds: int = MAP_TOOL_MAX_ROUNDS,
    sleeper: Sleeper | None = None,
    on_round: Callable[[int, str], None] | None = None,
) -> MapReply:
    """Map via an OpenRouter tool loop. ``run_tool`` returns a ToolOutcome-like
    object (``.payload`` dict, optional ``.final`` MapReply) or a plain dict.
    """
    key = _api_key(env)
    if not key:
        return MapReply(STOP, None, "auth")
    if not tools:
        return request_map(
            prompt, env=env, opener=opener, timeout=timeout, sleeper=sleeper
        )

    messages: list[dict[str, Any]] = [{"role": "user", "content": prompt}]
    model = resolve_model(env, call="map")
    rounds = max(1, max_rounds)

    for round_i in range(rounds):
        if on_round is not None:
            on_round(round_i + 1, "request")
        body: dict[str, Any] = {
            "model": model,
            "temperature": 0,
            "max_tokens": MAP_MAX_TOKENS,
            "reasoning": {"effort": "none"},
            "tools": tools,
            "tool_choice": "auto",
            "messages": messages,
        }
        result = _post(
            body,
            api_key=key,
            opener=opener,
            timeout=timeout,
            rate_limit_attempts=MAP_RATE_LIMIT_ATTEMPTS,
            rate_limit_cooldown_sec=MAP_RATE_LIMIT_COOLDOWN_SEC,
            sleeper=sleeper,
        )
        if result.payload is None:
            return MapReply(STOP, None, result.failure or "transport")

        message = _assistant_message(result.payload)
        if message is None:
            return MapReply(STOP, None, "invalid")

        tool_calls = _tool_calls(message)
        # Persist the assistant turn (including tool_calls) for the next round.
        messages.append(_assistant_message_for_history(message))

        if not tool_calls:
            # Plain content: route through submit_map so kind/shape/validation run.
            text = _content_text(message.get("content"))
            if on_round is not None:
                on_round(round_i + 1, "content_fallback")
            parsed = _parse_map(text)
            if parsed.failure is None:
                submit_args: dict[str, Any] = {"action": parsed.action}
                if parsed.action == "write" and isinstance(parsed.manifest, dict):
                    submit_args["manifest"] = parsed.manifest
                outcome = run_tool("submit_map", submit_args)
                payload, final = _unpack_tool_outcome(outcome)
                if final is not None:
                    return final
                err = payload.get("error") if isinstance(payload, dict) else None
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            "submit_map rejected bare content"
                            + (f": {err}" if err else "")
                            + ". Fix and call submit_map (do not return bare JSON)."
                        ),
                    }
                )
                continue
            messages.append(
                {
                    "role": "user",
                    "content": (
                        "Use the submit_map tool to finish. "
                        "Do not return bare JSON in content."
                    ),
                }
            )
            continue

        if on_round is not None:
            names = ",".join(
                str((tc.get("function") or {}).get("name") or "?") for tc in tool_calls
            )
            on_round(round_i + 1, f"tools:{names}")

        for call in tool_calls:
            call_id = str(call.get("id") or "")
            fn = call.get("function") if isinstance(call.get("function"), dict) else {}
            name = str(fn.get("name") or "")
            args = _tool_arguments(fn.get("arguments"))
            outcome = run_tool(name, args)
            payload, final = _unpack_tool_outcome(outcome)
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call_id,
                    "name": name,
                    "content": json.dumps(payload, ensure_ascii=False),
                }
            )
            if final is not None:
                return final

    return MapReply(STOP, None, "max_rounds")


def _unpack_tool_outcome(outcome: Any) -> tuple[dict[str, Any], MapReply | None]:
    if outcome is None:
        return {"ok": False, "error": "empty tool result"}, None
    final = getattr(outcome, "final", None)
    if isinstance(final, MapReply):
        payload = getattr(outcome, "payload", None)
        if isinstance(payload, dict):
            return payload, final
        return {"ok": True}, final
    if isinstance(outcome, dict):
        return outcome, None
    payload = getattr(outcome, "payload", None)
    if isinstance(payload, dict):
        return payload, None
    return {"ok": True, "result": str(outcome)}, None


def _assistant_message(payload: dict[str, Any]) -> dict[str, Any] | None:
    try:
        message = payload["choices"][0]["message"]
    except (KeyError, IndexError, TypeError):
        return None
    return message if isinstance(message, dict) else None


def _assistant_message_for_history(message: dict[str, Any]) -> dict[str, Any]:
    """Copy fields OpenRouter expects when echoing an assistant tool-call turn."""
    out: dict[str, Any] = {"role": "assistant"}
    content = message.get("content")
    if content is None:
        out["content"] = None
    elif isinstance(content, str):
        out["content"] = content
    else:
        out["content"] = _content_text(content)
    tool_calls = message.get("tool_calls")
    if isinstance(tool_calls, list) and tool_calls:
        out["tool_calls"] = tool_calls
    return out


def _tool_calls(message: dict[str, Any]) -> list[dict[str, Any]]:
    raw = message.get("tool_calls")
    if not isinstance(raw, list):
        return []
    return [row for row in raw if isinstance(row, dict)]


def _tool_arguments(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str) or not raw.strip():
        return {}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def _content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and item.get("type") == "text":
                parts.append(str(item.get("text") or ""))
        return "".join(parts)
    return ""


def _decide(
    prompt: str,
    actions: tuple[str, ...],
    *,
    call: str,
    image: bytes | None = None,
    image_media_type: str | None = None,
    env: Mapping[str, str] | None = None,
    opener: Opener | None = None,
    sleeper: Sleeper | None = None,
) -> str:
    key = _api_key(env)
    if not key:
        return STOP
    body = {
        "model": resolve_model(env, call=call),
        "temperature": 0,
        "max_tokens": 256 if image else 128,
        "reasoning": {"effort": "none"},
        "response_format": _schema(actions),
        "messages": [
            {
                "role": "user",
                "content": _content(
                    prompt, image=image, image_media_type=image_media_type
                ),
            }
        ],
    }
    result = _post(
        body,
        api_key=key,
        opener=opener,
        timeout=HTTP_TIMEOUT_SEC,
        rate_limit_attempts=DECISION_RATE_LIMIT_ATTEMPTS,
        rate_limit_cooldown_sec=DECISION_RATE_LIMIT_COOLDOWN_SEC,
        sleeper=sleeper,
    )
    if result.payload is None:
        return STOP
    return _parse_action(_message_text(result.payload), frozenset(actions))


def _retry_after_sec(exc: urllib.error.HTTPError) -> float | None:
    """Parse ``Retry-After`` seconds when the provider sends them."""
    headers = getattr(exc, "headers", None)
    if headers is None:
        return None
    raw = headers.get("Retry-After")
    if raw is None:
        return None
    try:
        return max(0.0, float(str(raw).strip()))
    except ValueError:
        return None


def _rate_limit_delay_sec(
    attempt: int,
    *,
    cooldown_sec: float,
    retry_after_sec: float | None,
) -> float:
    """Backoff for rate-limit attempt ``attempt`` (0 = first retry after 429).

    Prefer the provider ``Retry-After`` when present; otherwise exponential
    cool-down from ``cooldown_sec``. Always capped.
    """
    if retry_after_sec is not None:
        return min(MAP_RATE_LIMIT_MAX_COOLDOWN_SEC, max(0.0, retry_after_sec))
    exponential = cooldown_sec * (2**attempt)
    return min(MAP_RATE_LIMIT_MAX_COOLDOWN_SEC, max(cooldown_sec, exponential))


def _post(
    body: dict[str, Any],
    *,
    api_key: str,
    opener: Opener | None,
    timeout: float,
    rate_limit_attempts: int = 1,
    rate_limit_cooldown_sec: float = MAP_RATE_LIMIT_COOLDOWN_SEC,
    sleeper: Sleeper | None = None,
) -> _HttpResult:
    """POST once, or cool down and retry on HTTP 429 up to ``rate_limit_attempts``."""
    sleep_fn = sleeper if sleeper is not None else time.sleep
    attempts = max(1, rate_limit_attempts)
    last = _HttpResult(None, "transport")
    for attempt in range(attempts):
        last = _post_once(body, api_key=api_key, opener=opener, timeout=timeout)
        if last.failure != "resource" or attempt + 1 >= attempts:
            return last
        delay = _rate_limit_delay_sec(
            attempt,
            cooldown_sec=rate_limit_cooldown_sec,
            retry_after_sec=last.retry_after_sec,
        )
        sleep_fn(delay)
    return last


def _post_once(
    body: dict[str, Any],
    *,
    api_key: str,
    opener: Opener | None,
    timeout: float,
) -> _HttpResult:
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        OPENROUTER_CHAT_URL,
        data=data,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
        method="POST",
    )
    open_fn = opener if opener is not None else urllib.request.urlopen
    try:
        with open_fn(req, timeout=timeout) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        failure = (
            "auth"
            if exc.code in (401, 403)
            else "resource"
            if exc.code == 429
            else "http"
        )
        retry_after = _retry_after_sec(exc) if failure == "resource" else None
        exc.close()
        return _HttpResult(None, failure, retry_after_sec=retry_after)
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return _HttpResult(None, "transport")
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return _HttpResult(None, "invalid")
    if not isinstance(parsed, dict):
        return _HttpResult(None, "invalid")
    return _HttpResult(parsed, None)


def _message_text(payload: dict[str, Any]) -> str:
    try:
        content = payload["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and item.get("type") == "text":
                parts.append(str(item.get("text") or ""))
        return "".join(parts)
    return ""


_FENCE_RE = re.compile(
    r"^\s*```(?:json|JSON)?\s*\r?\n(?P<body>.*?)\r?\n```\s*$",
    re.DOTALL,
)


def _json_payload(text: str) -> str:
    """Strip optional markdown fences models wrap around strict JSON."""
    stripped = text.strip()
    match = _FENCE_RE.match(stripped)
    return match.group("body").strip() if match else stripped


def _parse_map(text: str) -> MapReply:
    try:
        data = json.loads(_json_payload(text))
    except json.JSONDecodeError:
        return MapReply(STOP, None, "invalid")
    if not isinstance(data, dict):
        return MapReply(STOP, None, "invalid")
    action = data.get("action")
    if not isinstance(action, str) or action not in MAP_ACTIONS:
        return MapReply(STOP, None, "action")
    if action != "write":
        return MapReply(action, None, None)
    manifest = data.get("manifest")
    if not isinstance(manifest, dict):
        return MapReply(STOP, None, "manifest")
    return MapReply("write", manifest, None)


def _parse_action(text: str, allowed: frozenset[str]) -> str:
    try:
        data = json.loads(_json_payload(text))
    except json.JSONDecodeError:
        return STOP
    if not isinstance(data, dict):
        return STOP
    action = data.get("action")
    if not isinstance(action, str) or action not in allowed:
        return STOP
    return action
