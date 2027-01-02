"""Map unknown disc scans to YAML manifests via OpenRouter (Process 1.5).

The model returns strict JSON. Python validates it and writes the manifest.
The model does not get a shell or filesystem write access.
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, TextIO

import yaml
from pydantic import ValidationError

from ripknife import llm, map_tools, media_match
from ripknife.models import MovieManifest, TvDiscManifest, prepare_manifest_dict
from ripknife.paths import (
    LOG_ROOT,
    ROOT,
    archive_generated_manifest,
    config_search_dirs,
    resolve_config_file,
)
from ripknife.skills import read_skill, skill_path
from ripknife.title_verify import dominant_episode_titles_missing, validate_tv_tracks

MAP_LOG = LOG_ROOT / "map.log"
CUEHASH_LOG = LOG_ROOT / "cuehash.log"
READY_DIR = ROOT / "staging" / "ready"
WORKFLOW = skill_path("map")


def registry_path() -> Path:
    """Personal registry first, then the tracked example."""
    return resolve_config_file("registry.yaml")
DEFAULT_TIMEOUT_SEC = llm.MAP_HTTP_TIMEOUT_SEC
QUICK_FAIL_SEC = float(os.environ.get("RIPKNIFE_MAP_QUICK_FAIL_SEC", "8"))

MAP_FAIL_AUTH = "auth"
MAP_FAIL_RESOURCE = "resource_exhausted"
MAP_FAIL_NOT_FOUND = "agent_not_found"
MAP_FAIL_OTHER = "failed"
MAP_FAIL_AMBIGUOUS = "ambiguous"
MAP_EXIT_AMBIGUOUS = 2
MAP_EXIT_AUTH = 3
MAP_EXIT_RESOURCE = 4

_SLUG_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")

# HTTP / provider strings. A missing key never reaches the network.
_AUTH_RE = re.compile(
    r"authentication required"
    r"|unauthenticated"
    r"|unauthorized"
    r"|invalid api key",
    re.IGNORECASE,
)
_RESOURCE_RE = re.compile(
    r"resource[_ ]exhausted"
    r"|RESOURCE_EXHAUSTED"
    r"|rate.?limit(?:ed)?"
    r"|quota.?exceeded",
    re.IGNORECASE,
)
# Line-start only, so the prompt's mention of the token is not a failure.
_AMBIGUOUS_RE = re.compile(r"(?m)^MAP_AMBIGUOUS:")
# Numeric (s1-d2 / season-1-disc-2) and word (season-one-disc-two) suffixes.
_SEASON_TOKEN = r"(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten)"
# A disc suffix without a season token still names the series:
# "neon-genesis-evangelion-disc-2" continues "neon-genesis-evangelion".
_SERIES_SUFFIX_RE = re.compile(
    rf"(?:-(?:s\d+|season-{_SEASON_TOKEN})"
    rf"(?:-(?:d\d+|disc-{_SEASON_TOKEN}))?|-(?:d\d+|disc-{_SEASON_TOKEN}))"
    rf"(?:-.*)?$",
    re.IGNORECASE,
)
# Prompt allows staging/ready/<identified-slug>.yaml instead of {disc_id}.yaml
_READY_SLUG_RE = re.compile(r"staging/ready/([A-Za-z0-9][A-Za-z0-9._-]*)\.yaml")


def merge_repo_env(base: dict[str, str] | None = None) -> dict[str, str]:
    """Copy ``base`` (default: ``os.environ``) and fill missing keys from ``.env``.

    Existing keys win so systemd ``EnvironmentFile`` / the shell stay authoritative.
    Used so a map can see ``OPENROUTER_API_KEY`` from ``.env`` when the parent
    watcher was started before that file existed (do not restart mid-rip).
    """
    env = dict(os.environ if base is None else base)
    env_file = ROOT / ".env"
    if not env_file.is_file():
        return env
    try:
        lines = env_file.read_text(encoding="utf-8").splitlines()
    except OSError:
        return env
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if not key or key in env:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
            value = value[1:-1]
        env[key] = value
    return env


def _utc_log_line(message: str) -> str:
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return f"{ts} {message}"


def cuehash_sample_line(
    idx: int,
    status: str,
    *,
    current: int,
    total: int,
    elapsed_sec: float | None = None,
) -> str:
    extra = ""
    if elapsed_sec is not None and status != "mux":
        from ripknife.logging_setup import _format_elapsed

        extra = f" [+{_format_elapsed(elapsed_sec)}]"
    return f"CUEHASH sample {current}/{total} title={idx} {status}{extra}"


def append_map_log(message: str) -> None:
    MAP_LOG.parent.mkdir(parents=True, exist_ok=True)
    with MAP_LOG.open("a", encoding="utf-8") as handle:
        handle.write(_utc_log_line(message) + "\n")


def append_cuehash_log(message: str) -> None:
    """Cuehash lookup/light-map: cuehash.log, map.log, and pipeline.log."""
    line = _utc_log_line(message)
    append_map_log(message)
    CUEHASH_LOG.parent.mkdir(parents=True, exist_ok=True)
    with CUEHASH_LOG.open("a", encoding="utf-8") as handle:
        handle.write(line + "\n")
    try:
        from ripknife.logging_setup import PROCESS_INSERT, log_progress, log_stage

        if message.startswith("CUEHASH sample "):
            rest = message.removeprefix("CUEHASH sample ").strip()
            parts = rest.split(" ", 1)
            frac = parts[0] if parts else ""
            detail = parts[1] if len(parts) > 1 else rest
            current, total = 0, 0
            if "/" in frac:
                a, b = frac.split("/", 1)
                try:
                    current, total = int(a), int(b)
                except ValueError:
                    current, total = 0, 0
                    detail = rest
            log_progress(
                "CUEHASH",
                current,
                total,
                process=PROCESS_INSERT,
                detail=detail,
            )
            return
        stage = "CUEHASH"
        if message.startswith("CUEHASH_MAP"):
            stage = "CUEHASH_MAP"
        elif message.startswith("CUEHASH_MISS"):
            stage = "CUEHASH_MISS"
        log_stage(stage, process=PROCESS_INSERT, detail=message)
    except (OSError, RuntimeError, ImportError, TypeError, ValueError):
        return


def agent_output_log_path(disc_id: str) -> Path:
    """Per-disc map response log (safe for concurrent maps)."""
    return LOG_ROOT / f"map-{disc_id}.log"


def classify_map_failure(text: str) -> str | None:
    """Classify a map response as auth, quota, or ambiguous, or None."""
    if not text or not text.strip():
        return None
    if _AMBIGUOUS_RE.search(text):
        return MAP_FAIL_AMBIGUOUS
    if _AUTH_RE.search(text):
        return MAP_FAIL_AUTH
    if _RESOURCE_RE.search(text):
        return MAP_FAIL_RESOURCE
    return None


def map_alert_code(kind: str) -> str:
    if kind == MAP_FAIL_AUTH:
        return "MAP_AGENT_AUTH"
    if kind == MAP_FAIL_AMBIGUOUS:
        return "MAP_AMBIGUOUS"
    return "MAP_FAILED"


def series_prefix(disc_id: str) -> str:
    """Strip season/disc suffix: ``example-show-s4-d1`` → ``example-show``."""
    slug = disc_id.strip().lower()
    stripped = _SERIES_SUFFIX_RE.sub("", slug)
    return stripped or slug


def find_similar_series_manifests(
    disc_id: str,
    *,
    search_roots: list[Path] | None = None,
) -> list[Path]:
    """Prior-season YAML for the same show. Never copy these — alert only."""
    prefix = series_prefix(disc_id)
    if not prefix:
        return []
    roots = search_roots or [
        *config_search_dirs(),
        READY_DIR,
        ROOT / "staging" / "done",
    ]
    hits: list[Path] = []
    needle = disc_id.strip().lower()
    for root in roots:
        if not root.is_dir():
            continue
        for path in root.rglob("*.yaml"):
            stem = path.stem.lower()
            if stem == needle:
                continue
            if series_prefix(stem) == prefix:
                hits.append(path)
    hits.sort(key=lambda p: str(p))
    return hits


def _json_disc_name(path: Path | None) -> str | None:
    if path is None or not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    name = data.get("disc_name")
    return str(name).strip() if name else None


def _yaml_meta_disc_name(path: Path) -> str | None:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return None
    if not isinstance(data, dict):
        return None
    meta = data.get("meta") or {}
    if not isinstance(meta, dict):
        return None
    name = meta.get("disc_name")
    return str(name).strip() if name else None


def _is_ready_or_claimed_manifest(path: Path) -> bool:
    name = path.name
    return name.endswith(".yaml") or ".yaml.claimed-" in name


def _iter_ready_manifests() -> list[Path]:
    if not READY_DIR.is_dir():
        return []
    return sorted(
        path
        for path in READY_DIR.iterdir()
        if path.is_file() and _is_ready_or_claimed_manifest(path)
    )


def _claimed_ready_yaml(disc_id: str) -> Path | None:
    """Exact slug already claimed by a rip worker (``*.yaml.claimed-<drive>``)."""
    if not READY_DIR.is_dir():
        return None
    prefix = f"{disc_id}.yaml.claimed-"
    hits = sorted(
        path
        for path in READY_DIR.iterdir()
        if path.is_file() and path.name.startswith(prefix)
    )
    return hits[0] if hits else None


def find_ready_yaml(disc_id: str, *, scan_json: Path | None = None) -> Path | None:
    """Ready YAML for this disc — exact slug or the identified-slug filename.

    Python writes ``staging/ready/<identified-slug>.yaml`` when the volume
    label is not the work title (e.g. ``example-force-ww`` →
    ``example-force-1973.yaml``). Success checks must accept that file.

    Rip-watcher may claim the YAML (rename to ``*.yaml.claimed-<drive>``) before
    the map monitor thread exits. That is still a successful map.
    """
    exact = READY_DIR / f"{disc_id}.yaml"
    if exact.is_file():
        return exact
    claimed_exact = _claimed_ready_yaml(disc_id)
    if claimed_exact is not None:
        return claimed_exact
    disc_name = _json_disc_name(scan_json)
    if not disc_name:
        pending_meta = ROOT / "staging" / "pending" / f"{disc_id}.meta.json"
        if scan_json is not None:
            sibling = Path(scan_json).parent / f"{disc_id}.meta.json"
            disc_name = _json_disc_name(sibling)
        if not disc_name:
            disc_name = _json_disc_name(pending_meta)
    if disc_name:
        needle = disc_name.lower()
        for path in _iter_ready_manifests():
            yaml_name = _yaml_meta_disc_name(path)
            if yaml_name and yaml_name.lower() == needle:
                return path
    output = read_agent_output(disc_id)
    for match in _READY_SLUG_RE.finditer(output):
        slug = match.group(1)
        candidate = READY_DIR / f"{slug}.yaml"
        if candidate.is_file():
            return candidate
        claimed = _claimed_ready_yaml(slug)
        if claimed is not None:
            return claimed
    return None


def ambiguous_reason_from_scan(scan_json: Path | None) -> str | None:
    """Reason to refuse a map, or None when this scan may be mapped."""
    if scan_json is None or not Path(scan_json).is_file():
        return None
    try:
        data = json.loads(Path(scan_json).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    ident = data.get("identification")
    if not isinstance(ident, dict) or not ident.get("ambiguous"):
        return None
    reason = ident.get("ambiguous_reason")
    if isinstance(reason, str) and reason.strip():
        return reason.strip()
    return "generic volume label; runtime collision"


def _clear_bdmt_blocks_ambiguous(scan_data: dict[str, Any]) -> bool:
    """True when a clear bdmt/fingerprint title means film-collision ambiguous is wrong."""
    return media_match.clear_title_blocks_ambiguous(scan_data)


def _quarantine_ambiguous_yaml(
    disc_id: str,
    *,
    scan_json: Path | None = None,
    output: str | None = None,
) -> list[str]:
    """Move an unclaimed guessed manifest out of ``staging/ready``.

    Rip-watcher only consumes ``ready/*.yaml``. ``staging/ambiguous/`` is not
    retried. A ``*.yaml.claimed-*`` file is a rip already in flight — leave it.
    """
    text = output if output is not None else read_agent_output(disc_id)
    paths: list[Path] = []
    exact = READY_DIR / f"{disc_id}.yaml"
    if exact.is_file():
        paths.append(exact)
    for match in _READY_SLUG_RE.finditer(text or ""):
        candidate = READY_DIR / f"{match.group(1)}.yaml"
        if candidate.is_file():
            paths.append(candidate)
    found = find_ready_yaml(disc_id, scan_json=scan_json)
    if found is not None and found.is_file() and ".yaml.claimed-" not in found.name:
        paths.append(found)
    moved: list[str] = []
    seen: set[Path] = set()
    dest_dir = ROOT / "staging" / "ambiguous"
    for path in paths:
        try:
            key = path.resolve()
        except OSError:
            key = path
        if key in seen or not path.is_file() or ".yaml.claimed-" in path.name:
            continue
        seen.add(key)
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / path.name
        if dest.exists():
            dest = dest_dir / f"{path.stem}.ambiguous.yaml"
        path.rename(dest)
        append_map_log(f"MAP_AMBIGUOUS: moved {path.name} -> {dest}")
        moved.append(path.name)
    if found is not None and ".yaml.claimed-" in found.name:
        append_map_log(
            f"MAP_AMBIGUOUS: leave claimed manifest {found.name} (rip in flight)"
        )
    return moved


def read_agent_output(disc_id: str) -> str:
    """Latest agent-output section (after last AGENT_OUTPUT_BEGIN), or the whole file."""
    path = agent_output_log_path(disc_id)
    if not path.is_file():
        return ""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    marker = "AGENT_OUTPUT_BEGIN"
    idx = text.rfind(marker)
    return text[idx:] if idx >= 0 else text


def format_map_alert_lines(
    disc_id: str,
    kind: str,
    *,
    similar: list[Path] | None = None,
    detail: str | None = None,
) -> list[str]:
    """User-facing ALERT bodies (no ``=== ALERT ===`` prefix)."""
    code = map_alert_code(kind)
    if kind == MAP_FAIL_AUTH:
        lines = [
            f"{code} — OpenRouter key missing or rejected for disc {disc_id}",
            (
                "Action: set OPENROUTER_API_KEY in .env "
                "(https://openrouter.ai/keys), or hand-write "
                f"staging/ready/{disc_id}.yaml"
            ),
        ]
    elif kind == MAP_FAIL_RESOURCE:
        lines = [
            f"{code} — OpenRouter rate limit for disc {disc_id}",
            (
                "Action: automatic cool-down retries exhausted; wait and rematch, "
                f"or hand-write staging/ready/{disc_id}.yaml"
            ),
        ]
    elif kind == MAP_FAIL_NOT_FOUND:
        lines = [
            f"{code} — map request could not start for disc {disc_id}",
            f"Action: hand-write staging/ready/{disc_id}.yaml",
        ]
    elif kind == MAP_FAIL_AMBIGUOUS:
        lines = [
            (
                f"{code} — generic volume label; runtime matches more than one "
                f"film for disc {disc_id}"
            ),
            (
                "Action: do not rip a guessed title. Need a fingerprint "
                "(duration + size or AACS contentID), a bdmt title, or hand-write "
                "staging/ready/<identified-slug>.yaml"
            ),
        ]
        if detail:
            lines.append(detail)
    else:
        lines = [
            f"{code} — map agent failed for disc {disc_id} (no ready YAML)",
            (
                f"Action: check {agent_output_log_path(disc_id)} and map.log; "
                f"hand-write staging/ready/{disc_id}.yaml"
            ),
        ]
    if similar:
        shown = ", ".join(str(p) for p in similar[:3])
        extra = f" (+{len(similar) - 3} more)" if len(similar) > 3 else ""
        lines.append(f"Similar prior manifest (template only — not copied): {shown}{extra}")
    return lines


def emit_map_alerts(
    disc_id: str,
    kind: str,
    *,
    logger: logging.Logger | None = None,
    device: str | None = None,
    detail: str | None = None,
) -> list[str]:
    """Log ``=== ALERT === MAP_AGENT_AUTH`` / ``MAP_FAILED`` / ``MAP_AMBIGUOUS``."""
    from ripknife.logging_setup import setup_pipeline_logger
    from ripknife.monitor import ALERT_PREFIX

    similar = find_similar_series_manifests(disc_id)
    lines = format_map_alert_lines(disc_id, kind, similar=similar, detail=detail)
    prefixed = [f"{ALERT_PREFIX} {line}" for line in lines]
    pipe = setup_pipeline_logger()
    for msg in prefixed:
        append_map_log(msg)
        if logger:
            logger.error("%s", msg)
        pipe.error("%s", msg)
    record_map_failure_state(device, disc_id, kind, lines[0])
    return prefixed


def record_map_failure_state(
    device: str | None,
    disc_id: str,
    kind: str,
    last_error: str,
) -> None:
    """Persist ``last_error`` on the disc-watcher section for ``make watch-status``."""
    if not device:
        return
    try:
        from ripknife.devices import device_slug
        from ripknife.watcher_util import update_state

        if kind == MAP_FAIL_AUTH:
            status = "map_agent_auth"
        elif kind == MAP_FAIL_AMBIGUOUS:
            status = "map_ambiguous"
        else:
            status = "map_failed"
        update_state(
            f"disc_watcher:{device_slug(device)}",
            {
                "status": status,
                "last_error": last_error,
                "disc_id": disc_id,
                "map_failure": kind,
            },
        )
    except Exception:  # noqa: BLE001 — alerting must not raise
        pass


def _wait_exited(proc: subprocess.Popen[str], timeout_sec: float) -> bool:
    deadline = time.monotonic() + max(0.0, timeout_sec)
    while True:
        if proc.poll() is not None:
            return True
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return proc.poll() is not None
        time.sleep(min(0.2, remaining))


def _monitor_background_map(
    proc: subprocess.Popen[str],
    disc_id: str,
    *,
    logger: logging.Logger | None,
    device: str | None,
    scan_json: Path | None = None,
) -> None:
    """Wait for a still-running map; alert once if it dies with no YAML. No retry."""
    try:
        proc.wait()
    except Exception:  # noqa: BLE001
        return
    output = read_agent_output(disc_id)
    if classify_map_failure(output) == MAP_FAIL_AMBIGUOUS:
        moved = _quarantine_ambiguous_yaml(disc_id, scan_json=scan_json, output=output)
        append_map_log(
            f"ERROR: MAP_AMBIGUOUS for DISC_ID={disc_id} quarantined={moved or 'none'}"
        )
        emit_map_alerts(disc_id, MAP_FAIL_AMBIGUOUS, logger=logger, device=device)
        return
    found = find_ready_yaml(disc_id, scan_json=scan_json)
    if found is not None:
        append_map_log(
            f"SUCCESS: background map wrote ready YAML for {disc_id} -> {found}"
        )
        return
    output = read_agent_output(disc_id)
    kind = classify_map_failure(output) or MAP_FAIL_OTHER
    append_map_log(
        f"ERROR: background map exited {proc.returncode} for DISC_ID={disc_id} kind={kind}"
    )
    emit_map_alerts(disc_id, kind, logger=logger, device=device)


def supervise_background_map(
    disc_id: str,
    scan_json: Path,
    *,
    logger: logging.Logger | None = None,
    device: str | None = None,
    quick_fail_sec: float | None = None,
) -> tuple[bool, str, str | None]:
    """Map a disc; catch a missing key; at most one .env retry.

    Returns ``(ok, message, kind)``. ``ok`` means a ready YAML exists (written
    on this call, or already present). Failures emit ``=== ALERT ===`` and do
    not loop. A still-running legacy process is monitored the same way.
    """
    wait_sec = QUICK_FAIL_SEC if quick_fail_sec is None else quick_fail_sec
    last_kind = MAP_FAIL_OTHER
    last_message = "map agent failed"
    max_attempts = 2  # initial + one retry after .env merge (auth only)

    for attempt in range(max_attempts):
        if find_ready_yaml(disc_id, scan_json=scan_json) is not None:
            return True, "ready manifest already exists", None
        try:
            result = run_map_agent(
                disc_id,
                scan_json,
                background=True,
                logger=logger,
                device=device,
            )
        except FileNotFoundError as exc:
            last_kind = MAP_FAIL_OTHER
            last_message = str(exc)
            append_map_log(f"ERROR: {exc}")
            break
        except OSError as exc:
            last_kind = MAP_FAIL_OTHER
            last_message = str(exc)
            append_map_log(f"ERROR: map launch failed: {exc}")
            break

        if isinstance(result, int):
            if result == 0:
                return True, "manifest written", None
            if result == MAP_EXIT_AMBIGUOUS:
                return False, "MAP_AMBIGUOUS", MAP_FAIL_AMBIGUOUS
            if result == MAP_EXIT_AUTH and attempt == 0:
                append_map_log(f"MAP retry 1/1 after .env merge for DISC_ID={disc_id}")
                if logger:
                    logger.warning(
                        "Map auth failed for %s; retrying once after .env merge",
                        disc_id,
                    )
                continue
            if result == MAP_EXIT_AUTH:
                last_kind = MAP_FAIL_AUTH
            elif result == MAP_EXIT_RESOURCE:
                last_kind = MAP_FAIL_RESOURCE
            else:
                last_kind = MAP_FAIL_OTHER
            last_message = format_map_alert_lines(disc_id, last_kind)[0]
            break

        if not _wait_exited(result, wait_sec):
            thread = threading.Thread(
                target=_monitor_background_map,
                args=(result, disc_id),
                kwargs={
                    "logger": logger,
                    "device": device,
                    "scan_json": scan_json,
                },
                name=f"map-monitor-{disc_id}",
                daemon=True,
            )
            thread.start()
            return True, "background map still running", None

        output = read_agent_output(disc_id)
        last_kind = classify_map_failure(output) or MAP_FAIL_OTHER
        last_message = format_map_alert_lines(disc_id, last_kind)[0]
        append_map_log(
            f"ERROR: map agent died quickly for DISC_ID={disc_id} "
            f"exit={result.returncode} kind={last_kind} attempt={attempt + 1}"
        )
        if last_kind == MAP_FAIL_AUTH and attempt == 0:
            append_map_log(f"MAP retry 1/1 after .env merge for DISC_ID={disc_id}")
            if logger:
                logger.warning(
                    "Map agent auth failed for %s; retrying once after .env merge",
                    disc_id,
                )
            continue
        break

    if last_kind == MAP_FAIL_AMBIGUOUS:
        _quarantine_ambiguous_yaml(disc_id, scan_json=scan_json)
    emit_map_alerts(disc_id, last_kind, logger=logger, device=device)
    return False, last_message, last_kind


def _open_agent_output_log(disc_id: str, *, background: bool) -> tuple[Path, TextIO]:
    path = agent_output_log_path(disc_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("a", encoding="utf-8")
    mode = "background" if background else "foreground"
    handle.write(_utc_log_line(f"AGENT_OUTPUT_BEGIN DISC_ID={disc_id} ({mode})") + "\n")
    handle.flush()
    return path, handle


def _local_mapper_notes() -> str:
    """Operator notes from the personal config dir. Empty when that file is absent."""
    for directory in config_search_dirs():
        path = directory / "mapper-notes.md"
        if path.is_file():
            body = path.read_text(encoding="utf-8").strip()
            if body:
                return "\n\nLocal mapper notes:\n" + body + "\n"
    return ""


def build_map_prompt(
    disc_id: str,
    scan_json: Path,
    *,
    ready_yaml: Path | None = None,
    meta_json: Path | None = None,
) -> str:
    ready_yaml = ready_yaml or READY_DIR / f"{disc_id}.yaml"
    meta_json = meta_json or scan_json.parent / f"{disc_id}.meta.json"
    instruction = read_skill(WORKFLOW).rstrip()
    context = (
        "\n\nDisc context:\n"
        f"- Scan JSON: {scan_json}\n"
        f"- Pending meta: {meta_json} "
        "(title_count, obfuscation, recommended_title, decoy_indices, identification)\n"
        f"- Registry: {registry_path()} — cross-reference similar disc_name matches "
        "for track patterns\n"
        f"- Disc id: {disc_id}\n"
        f"- Python writes the manifest to: {ready_yaml}\n"
    )
    return instruction + context + _local_mapper_notes()


def _prior_manifest_prompt_block(disc_id: str, *, limit: int = 2) -> str:
    """Inline prior same-series YAML so the map model can continue episodes.

    OpenRouter has no filesystem; path-only hints are useless. Prefer
    ``staging/done`` over config copies; one file per stem.
    """
    rows = _prior_manifest_rows(disc_id, limit=limit)
    if not rows:
        return ""
    paths = [Path(path) for path, _body in rows]
    chunks: list[str] = [
        "\n\nPrior same-series manifests (ALREADY RIPPED — template only, not copied). "
        + _prior_continuation_note(disc_id, paths)
        + "Match the track/skip pattern when the disc "
        "layout matches. Use real episode titles for this disc "
        "(official DVD/Blu-ray order). Never paste Episode N placeholders; "
        "never copy the YAML verbatim:\n"
    ]
    for path, body in rows:
        chunks.append(
            f"--- {path} ({_prior_role_label(disc_id, Path(path).stem)}) ---\n{body}\n"
        )
    return "".join(chunks)


# Keep alias for movie-feature validation (same floor as media_match).
_MOVIE_FEATURE_MIN_SEC = media_match.MOVIE_FEATURE_MIN_SEC


def _should_attach_episode_guide(scan_json: Path, meta_json: Path) -> bool:
    """TV season labels get episode tools; movie outliers must not."""
    scan = media_match.load_scan_dict(scan_json)
    meta = media_match.load_meta_dict(meta_json)
    shape = media_match.classify_disc_shape(scan, meta)
    return shape is media_match.DiscShape.TV


def _episode_guide_prompt_block(scan_json: Path, meta_json: Path) -> str:
    """Legacy one-shot hint; tool loop prefers lookup_tv_episodes instead."""
    if not _should_attach_episode_guide(scan_json, meta_json):
        return ""
    from ripknife import tvmaze

    label = media_match.disc_label(
        media_match.load_scan_dict(scan_json),
        media_match.load_meta_dict(meta_json),
    )
    query = tvmaze.show_query_from_disc_name(label)
    if not query:
        return ""
    disc_id = scan_json.name.replace(".scan.json", "")
    season = (
        media_match.season_from_label(label)
        or media_match.season_from_disc_id(disc_id)
        or 1
    )
    episodes = tvmaze.fetch_season_episode_names(query, season)
    return tvmaze.format_episode_guide_block(query, season, episodes)


def _ranked_prior_paths(disc_id: str) -> list[Path]:
    hits = find_similar_series_manifests(disc_id)
    ranked = sorted(
        hits,
        key=lambda p: (0 if "staging/done" in p.as_posix() else 1, str(p)),
    )
    chosen: list[Path] = []
    seen: set[str] = set()
    for path in ranked:
        stem = path.stem.lower()
        if stem in seen:
            continue
        seen.add(stem)
        chosen.append(path)
    return chosen


def _prior_manifest_rows(disc_id: str, *, limit: int = 2) -> list[tuple[str, str]]:
    readable: list[tuple[Path, str]] = []
    for path in _ranked_prior_paths(disc_id):
        try:
            body = path.read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if not body:
            continue
        readable.append((path, body))
    keep = media_match.select_prior_indexes(
        disc_id,
        [path.stem for path, _body in readable],
        limit,
    )
    return [(str(readable[index][0]), readable[index][1]) for index in keep]


def _prompt_with_disc(
    disc_id: str,
    scan_json: Path,
    ready_yaml: Path,
    *,
    tool_loop: bool = True,
) -> str:
    prompt = build_map_prompt(disc_id, scan_json, ready_yaml=ready_yaml)
    meta_json = scan_json.parent / f"{disc_id}.meta.json"
    meta_body = (
        meta_json.read_text(encoding="utf-8") if meta_json.is_file() else "(none)"
    )
    scan_body = scan_json.read_text(encoding="utf-8")
    parts = [prompt]
    if tool_loop:
        parts.append(map_tools.tool_loop_system_addon())
    else:
        parts.append(_prior_manifest_prompt_block(disc_id))
        parts.append(_episode_guide_prompt_block(scan_json, meta_json))
    parts.append("\n\nScan JSON:\n")
    parts.append(scan_body)
    parts.append("\n\nPending meta JSON:\n")
    parts.append(meta_body)
    parts.append("\n")
    return "".join(parts)


def _episode_number(raw: object) -> int | None:
    if isinstance(raw, bool) or raw is None:
        return None
    if isinstance(raw, int):
        return raw if raw >= 1 else None
    if isinstance(raw, str) and raw.strip().isdigit():
        number = int(raw.strip())
        return number if number >= 1 else None
    return None


def _library_episode_is_short(data: dict, episode: object, title: str) -> bool:
    """True when this episode name should not block a later disc.

    A short extra stops the walk. A missing file does too: the episode was
    removed from the season folder and has to be ripped again.
    """
    meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
    nas = data.get("nas") if isinstance(data.get("nas"), dict) else {}
    show = meta.get("show")
    season = meta.get("season")
    share = nas.get("share")
    subdir = nas.get("subdir") or (f"Season {season}" if season else None)
    number = _episode_number(episode)
    if (
        not isinstance(show, str)
        or not isinstance(season, int)
        or isinstance(season, bool)
        or not isinstance(share, str)
        or not subdir
        or number is None
    ):
        return False
    from ripknife.runner import episode_filename

    path = Path(share) / str(subdir) / episode_filename(show, season, str(number), title)
    try:
        size = path.stat().st_size if path.is_file() else None
    except OSError:
        return False
    if size is None:
        return True
    return size < 1_000_000_000


_LIBRARY_EPISODE = re.compile(r" - (\d+)x(\d+) - .+\.mkv\Z", re.IGNORECASE)


def _probe_duration_sec(path: Path) -> int | None:
    try:
        out = subprocess.check_output(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=nw=1:nk=1",
                str(path),
            ],
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    try:
        return int(round(float(out.strip())))
    except ValueError:
        return None


def season_library_folder(disc_id: str, season: int) -> Path | None:
    """Season directory recorded on a prior manifest of this season."""
    for path in find_similar_series_manifests(disc_id):
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except (OSError, yaml.YAMLError):
            continue
        if not isinstance(data, dict):
            continue
        meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
        if meta.get("season") != season:
            continue
        nas = data.get("nas") if isinstance(data.get("nas"), dict) else {}
        share = nas.get("share")
        subdir = nas.get("subdir") or f"Season {season}"
        if isinstance(share, str) and share.strip() and isinstance(subdir, str) and subdir:
            return Path(share) / subdir
    return None


def season_library_durations(disc_id: str, season: int) -> dict[int, int]:
    """Episode number → seconds for files already in this season folder."""
    folder = season_library_folder(disc_id, season)
    if folder is None or not folder.is_dir():
        return {}
    found: dict[int, int] = {}
    for path in sorted(folder.glob("*.mkv")):
        match = _LIBRARY_EPISODE.search(path.name)
        if match is None or int(match.group(1)) != season:
            continue
        duration = _probe_duration_sec(path)
        if duration is None:
            continue
        found[int(match.group(2))] = duration
    return found


def this_disc_episode_numbers(disc_id: str) -> set[int]:
    """Episode numbers last mapped for this disc id (ready then done YAML)."""
    nums: set[int] = set()
    needle = Path(disc_id.strip()).name
    if not needle or needle != disc_id.strip() or not _SLUG_RE.fullmatch(needle):
        return nums
    for root in (READY_DIR, ROOT / "staging" / "done"):
        path = root / f"{needle}.yaml"
        if not path.is_file():
            continue
        try:
            rows, _plain = _episode_rows_from_yaml(path)
        except (OSError, TypeError, ValueError, yaml.YAMLError):
            continue
        nums.update(number for number, _title, _short in rows)
        if nums:
            return nums
    return nums


def still_rejected_titles(disc_id: str) -> set[int]:
    """MakeMKV title indexes that still-verify discarded for this disc."""
    needle = Path(disc_id.strip()).name
    if not needle or needle != disc_id.strip() or not _SLUG_RE.fullmatch(needle):
        return set()
    path = ROOT / "staging" / "pending" / f"{needle}.still-reject.json"
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, TypeError, ValueError, json.JSONDecodeError):
        return set()
    if not isinstance(raw, list):
        return set()
    out: set[int] = set()
    for item in raw:
        try:
            idx = int(item)
        except (TypeError, ValueError):
            continue
        if idx >= 0:
            out.add(idx)
    return out


def record_still_reject(disc_id: str, title_index: int) -> None:
    """Remember a still-mismatch title so remap does not reuse it."""
    needle = Path(disc_id.strip()).name
    if not needle or needle != disc_id.strip() or not _SLUG_RE.fullmatch(needle):
        return
    try:
        idx = int(title_index)
    except (TypeError, ValueError):
        return
    if idx < 0:
        return
    pending = ROOT / "staging" / "pending"
    pending.mkdir(parents=True, exist_ok=True)
    path = pending / f"{needle}.still-reject.json"
    found = still_rejected_titles(needle)
    found.add(idx)
    path.write_text(json.dumps(sorted(found)), encoding="utf-8")


def _episode_rows_from_yaml(
    path: Path,
) -> tuple[list[tuple[int, str, bool]], set[str]]:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return [], set()
    if not isinstance(data, dict):
        return [], set()
    rows: list[tuple[int, str, bool]] = []
    unnumbered: set[str] = set()

    def add(episode: object, title: object) -> None:
        if not isinstance(title, str) or not title.strip():
            return
        name = title.strip()
        short = _library_episode_is_short(data, episode, name)
        number = _episode_number(episode)
        if number is None:
            if not short:
                unnumbered.add(name.casefold())
            return
        rows.append((number, name.casefold(), short))

    for track in data.get("tracks") or []:
        if not isinstance(track, dict):
            continue
        add(track.get("episode"), track.get("title"))
        split = track.get("split")
        if not isinstance(split, dict):
            continue
        for output in split.get("outputs") or []:
            if isinstance(output, dict):
                add(output.get("episode"), output.get("title"))
    return rows, unnumbered


def _trusted_episode_titles(rows: list[tuple[int, str, bool]]) -> set[str]:
    """Titles from episode 1 up to the first gap or short extra.

    A later full file keeps a wrong number when earlier numbers were extras.
    Those names must not block the real episodes. A season continuation disc
    (prior manifest numbered 09-16) has no episode 1 at all: when the walk from
    1 yields nothing, trust the contiguous non-short run from the lowest number.
    """
    by_number: dict[int, list[tuple[str, bool]]] = {}
    for number, title, short in rows:
        by_number.setdefault(number, []).append((title, short))
    if not by_number:
        return set()
    trusted: set[str] = set()
    number = 1
    while number in by_number:
        group = by_number[number]
        if all(short for _title, short in group):
            break
        trusted.update(title for title, short in group if not short)
        number += 1
    if trusted:
        return trusted
    number = min(by_number)
    while number in by_number:
        group = by_number[number]
        if all(short for _title, short in group):
            break
        trusted.update(title for title, short in group if not short)
        number += 1
    return trusted


def _prior_role_label(disc_id: str, stem: str) -> str:
    season = media_match.season_from_disc_id(stem)
    if not media_match.episode_numbering_season(disc_id, stem):
        label = f"season {season}, " if season is not None else ""
        return f"{label}layout only"
    if season is not None:
        return f"season {season}, numbering"
    return "numbering"


def _prior_continuation_note(disc_id: str, paths: list[Path]) -> str:
    """Episode numbers continue only within the current season."""
    current = media_match.season_from_disc_id(disc_id)
    layout = [
        path
        for path in paths
        if not media_match.episode_numbering_season(disc_id, path.stem)
    ]
    numbering = [path for path in paths if path not in layout]
    if layout and not numbering and current is not None:
        return (
            f"These files are other seasons (layout only). Start season {current} "
            "at episode 01. Do not continue their episode numbers. "
            "Their episode titles may be reused. "
        )
    if layout and current is not None:
        return (
            "Do not reuse episode titles from numbering manifests. "
            f"Continue episode numbers after the highest already used in season "
            f"{current} only. Other seasons are layout references, not numbering "
            "references; their episode titles may be reused. "
        )
    return (
        "Do not reuse episode titles from these numbering manifests. "
        "Continue episode numbers after the highest already used. "
    )


def _prior_series_episode_titles(disc_id: str) -> set[str]:
    rows: list[tuple[int, str, bool]] = []
    unnumbered: set[str] = set()
    for path in find_similar_series_manifests(disc_id):
        if not media_match.episode_numbering_season(disc_id, path.stem):
            continue
        file_rows, file_plain = _episode_rows_from_yaml(path)
        rows.extend(file_rows)
        unnumbered |= file_plain
    if not rows:
        return unnumbered
    return _trusted_episode_titles(rows) | unnumbered


def _track_episode_titles(model: TvDiscManifest) -> list[str]:
    titles: list[str] = []
    for track in model.tracks:
        if track.split is not None:
            titles.extend(
                output.title.strip()
                for output in track.split.outputs
                if output.title and output.title.strip()
            )
            continue
        if track.title and track.title.strip():
            titles.append(track.title.strip())
    return titles


def _validated_manifest(
    raw: dict,
    scan_name: str | None,
    scan_data: dict | None = None,
) -> MovieManifest | TvDiscManifest:
    raw = prepare_manifest_dict(raw)
    kind = raw.get("kind")
    if kind == "movie":
        model: MovieManifest | TvDiscManifest = MovieManifest.model_validate(raw)
    elif kind == "tv_disc":
        model = TvDiscManifest.model_validate(raw)
    else:
        raise ValueError(f"unknown kind: {kind!r}")
    if not scan_name or (model.meta.disc_name or "") != scan_name:
        raise ValueError("manifest disc_name does not match the scan")
    if _SLUG_RE.fullmatch(model.meta.id.strip()) is None:
        raise ValueError("manifest id is not a safe slug")
    if isinstance(model, TvDiscManifest):
        if scan_data is not None:
            movie_err = _tv_map_skips_movie_feature(model, scan_data)
            if movie_err:
                raise ValueError(movie_err)
            rejected = still_rejected_titles(model.meta.id)
            missing = dominant_episode_titles_missing(
                model, scan_data, extra_covered=rejected
            )
            if missing:
                listed = ", ".join(str(idx) for idx in missing)
                raise ValueError(
                    "missing episode titles "
                    f"{listed} at the dominant duration; "
                    "those are episodes, not duplicate copies"
                )
            mix_errors = [
                issue.message
                for issue in validate_tv_tracks(model, scan_data)
                if issue.level == "error"
            ]
            if mix_errors:
                raise ValueError("; ".join(mix_errors))
        prior_titles = _prior_series_episode_titles(_library_lookup_id(model, scan_name))
        if prior_titles:
            names = _track_episode_titles(model)
            reused = [title for title in names if title.casefold() in prior_titles]
            new = [title for title in names if title.casefold() not in prior_titles]
            if reused and not new:
                sample = ", ".join(reused[:3])
                raise ValueError(
                    "episode titles already used on a prior disc of this series "
                    f"({sample}); continue with new titles for this disc"
                )
        library_clash = _episode_numbers_in_library(model, scan_name)
        if library_clash:
            sample = ", ".join(f"{number:02d}" for number in library_clash[:4])
            raise ValueError(
                f"episodes {sample} are already in the Season "
                f"{model.meta.season} library folder; those files are earlier "
                "discs — continue numbering after the highest existing episode"
            )
    return model


def _library_lookup_id(model: TvDiscManifest, scan_name: str | None) -> str:
    """Series identity for NAS/prior lookup: volume label, not LLM meta.id.

    The model may label a disc ``show-1995`` or the bare series slug. Priors and
    the season folder are keyed from ``series_prefix(slugify(scan_name))`` so
    Disc 5 still sees Disc 1–4 files. ``meta.id`` is only used when there is no
    scan name, and even then it is prefix-stripped.
    """
    from ripknife.watcher_util import slugify_disc_id

    if scan_name and scan_name.strip():
        slug = slugify_disc_id(scan_name)
        if slug:
            return series_prefix(slug) or slug
    ident = model.meta.id.strip()
    return series_prefix(ident) or ident


def _episode_numbers_in_library(
    model: TvDiscManifest, scan_name: str | None = None
) -> list[int]:
    """Output episode numbers that already exist in the NAS season folder.

    A fresh map never renumbers episodes a previous disc already delivered:
    skip-if-exists would then match those files and silently drop this disc.
    Resume flows do not pass through here — they replay the claimed manifest.
    Lookup uses the scan disc slug so an invented ``meta.id`` cannot hide the
    library.
    """
    season = model.meta.season
    if not isinstance(season, int) or isinstance(season, bool):
        return []
    library = season_library_durations(_library_lookup_id(model, scan_name), season)
    if not library:
        return []
    mapped: list[int] = []
    for track in model.tracks:
        if track.split is None:
            number = _episode_number(track.episode)
            if number is not None and number not in mapped:
                mapped.append(number)
            continue
        for output in track.split.outputs:
            number = _episode_number(output.episode)
            if number is not None and number not in mapped:
                mapped.append(number)
    if any(number not in library for number in mapped):
        return []
    return sorted(mapped)


def _tv_map_skips_movie_feature(
    model: TvDiscManifest, scan_data: dict[str, Any]
) -> str | None:
    """Reject TV maps that skip a theatrical-length feature title.

    When an episode-length cluster exists, a long title is the play-all — skipping
    it is correct. Only reject when the disc looks like a movie feature + extras.
    """
    if any(track.extract_chapter or track.split for track in model.tracks):
        return None
    if media_match.tv_episode_cluster(scan_data):
        return None
    ident = scan_data.get("identification")
    feature = ident.get("feature_duration_sec") if isinstance(ident, dict) else None
    if not isinstance(feature, int) or isinstance(feature, bool):
        return None
    # A multi-hour title on a season disc is the play-all even when MakeMKV
    # did not list enough equal-length episodes to form a cluster.
    if media_match.feature_is_season_play_all(
        scan_data,
        feature,
        season_label=media_match.has_season_packaging(
            media_match.disc_label(scan_data)
        ),
    ):
        return None
    if feature < _MOVIE_FEATURE_MIN_SEC:
        return None
    titles = scan_data.get("titles")
    if not isinstance(titles, list):
        return None
    feature_indices = [
        int(row["index"])
        for row in titles
        if isinstance(row, dict)
        and "index" in row
        and abs(int(row.get("duration_sec") or 0) - feature) <= 60
    ]
    if not feature_indices:
        return None
    tracked = {track.makemkv_title for track in model.tracks}
    if any(idx in tracked for idx in feature_indices):
        return None
    return (
        "scan has a movie-length feature title not mapped as an episode; "
        "use kind movie for theatrical features"
    )

def _write_ready_manifest(model: MovieManifest | TvDiscManifest) -> Path:
    READY_DIR.mkdir(parents=True, exist_ok=True)
    dest = READY_DIR / f"{model.meta.id.strip()}.yaml"
    payload = yaml.safe_dump(
        model.model_dump(mode="json", exclude_none=True),
        sort_keys=False,
        allow_unicode=True,
    )
    tmp = dest.with_name(dest.name + ".tmp")
    tmp.write_text(payload, encoding="utf-8")
    tmp.replace(dest)
    archive_generated_manifest(dest)
    return dest


def _failure_code(reply: llm.MapReply) -> tuple[int, str]:
    if reply.failure == "auth":
        return MAP_EXIT_AUTH, MAP_FAIL_AUTH
    if reply.failure == "resource":
        return MAP_EXIT_RESOURCE, MAP_FAIL_RESOURCE
    return 1, MAP_FAIL_OTHER


def run_map_agent(
    disc_id: str,
    scan_json: Path,
    *,
    background: bool = False,
    timeout_sec: int = DEFAULT_TIMEOUT_SEC,
    logger: logging.Logger | None = None,
    device: str | None = None,
    env: dict[str, str] | None = None,
    opener: llm.Opener | None = None,
) -> subprocess.Popen[str] | int:
    """Map one disc. Returns an exit code. The model does not get a shell.

    ``background`` no longer detaches a process. The watcher still calls this
    function. ``env`` replaces the process environment when set, so tests can
    omit a key without reading the real one.
    """
    scan_json = Path(scan_json)
    if not scan_json.is_file():
        raise FileNotFoundError(f"scan JSON not found: {scan_json}")
    if not WORKFLOW.is_file():
        raise FileNotFoundError(f"workflow doc not found: {WORKFLOW}")

    ready_yaml = READY_DIR / f"{disc_id}.yaml"
    existing = find_ready_yaml(disc_id, scan_json=scan_json)
    if existing is not None:
        append_map_log(f"SKIP: ready manifest already exists: {existing}")
        if logger:
            logger.info("Ready manifest already exists for %s; skipping map", disc_id)
        return 0

    reason = ambiguous_reason_from_scan(scan_json)
    if reason:
        append_map_log(f"MAP_AMBIGUOUS DISC_ID={disc_id}: {reason}")
        emit_map_alerts(
            disc_id,
            MAP_FAIL_AMBIGUOUS,
            logger=logger,
            device=device,
            detail=reason,
        )
        return MAP_EXIT_AMBIGUOUS

    meta_json = scan_json.parent / f"{disc_id}.meta.json"
    match_ctx = media_match.build_media_match_context(scan_json, meta_json)
    if match_ctx.fail_closed:
        detail = match_ctx.fail_reason or "ambiguous disc shape"
        append_map_log(f"MAP_AMBIGUOUS DISC_ID={disc_id}: {detail}")
        emit_map_alerts(
            disc_id,
            MAP_FAIL_AMBIGUOUS,
            logger=logger,
            device=device,
            detail=detail,
        )
        return MAP_EXIT_AMBIGUOUS

    try:
        scan_data = json.loads(scan_json.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        append_map_log(f"ERROR: cannot read scan for DISC_ID={disc_id}: {exc}")
        if not background:
            emit_map_alerts(disc_id, MAP_FAIL_OTHER, logger=logger, device=device)
        return 1

    scan_name = _json_disc_name(scan_json)

    from ripknife import discdb
    from ripknife.cuehash_map import apply_cuehash_map
    from ripknife.nas import nas_share_for

    titles = [t for t in (scan_data.get("titles") or []) if isinstance(t, dict)]
    label = str(scan_data.get("disc_name") or scan_name or "")
    from ripknife.paths import disc_dev

    tray = disc_dev(device or "dev:/dev/sr0")
    if os.environ.get("PYTEST_CURRENT_TEST"):
        mount = discdb.disc_mount_root(label or None)
    else:
        mount = discdb.ensure_tray_mounted(device=tray, label=label or None)
    disc_hash = discdb.content_hash_from_root(mount) if mount else None
    local = discdb.lookup_local(disc_hash) if disc_hash else None
    if disc_hash:
        append_cuehash_log(
            f"CUEHASH hash={disc_hash} mount={mount} lookup={'hit' if local else 'miss'}"
        )
        if local:
            assigns = discdb.join_titles(titles, local)
            append_cuehash_log(f"CUEHASH join assignments={len(assigns)}")
            match_ctx.discdb_assignments = assigns
            match_ctx.notes.append("bd_match_local")
        else:
            found = discdb.find_disc(discdb.query_api(disc_hash), disc_hash)
            if found:
                assigns = discdb.join_titles(titles, found["disc"])
                append_cuehash_log(
                    f"CUEHASH discdb hit title={found['node'].get('title')!r} "
                    f"assignments={len(assigns)}"
                )
                match_ctx.discdb_assignments = assigns
                match_ctx.notes.append("discdb_hit")
            else:
                bundle = discdb.write_contribute_bundle(
                    ROOT / "staging" / "discdb-pending",
                    disc_id=disc_id,
                    content_hash=disc_hash,
                    titles=titles,
                )
                append_cuehash_log(f"CUEHASH discdb miss contribute={bundle}")
                match_ctx.notes.append("discdb_miss")
    else:
        append_cuehash_log("CUEHASH no mount hash (tray not UDF-mounted)")

    show_guess = re.sub(r"\s+season\s+\d+.*", "", label, flags=re.IGNORECASE).strip()
    show_guess = show_guess.replace("_", " ").strip() or "Unknown"
    merged_env = merge_repo_env(None if env is None else dict(env))
    shows_root = Path(
        str(merged_env.get("RIPKNIFE_SHOWS_NAS") or os.environ.get("RIPKNIFE_SHOWS_NAS") or "")
        or "/mnt/tn-sas/Shows"
    )
    try:
        share = nas_share_for(
            kind="tv_disc",
            animated=False,
            show=show_guess,
            shows_root=shows_root,
        )
    except ValueError:
        share = Path("/mnt/tn-sas/Shows") / show_guess

    stills: dict[int, bytes] | None = None
    library_index: dict[str, list[str]] | None = None
    maps_dir = None
    if disc_hash and not os.environ.get("PYTEST_CURRENT_TEST"):
        from ripknife.cuehash_map import cached_library_index
        from ripknife.ffmpeg_ops import extract_still_cluster, write_hour_stills

        assigns = discdb.join_titles(titles, local) if local else []
        if local is None or not assigns:
            still_dir = scan_json.parent / f"{scan_json.stem}.stills"
            hour_idxs: list[int] = []
            for row in titles:
                try:
                    idx = int(row["index"])
                    dur = int(row.get("duration_sec") or 0)
                except (TypeError, ValueError):
                    continue
                if dur >= 20 * 60:
                    hour_idxs.append(idx)
            append_cuehash_log(
                f"CUEHASH light-map {len(hour_idxs)} hour titles (~7 min each) → {still_dir}"
            )
            slot = {idx: n for n, idx in enumerate(hour_idxs, start=1)}
            total = len(hour_idxs)
            t_mux = {"t": 0.0}

            def _on_title(idx: int, status: str) -> None:
                n = slot.get(int(idx), 0)
                elapsed = None
                if status == "mux":
                    t_mux["t"] = time.monotonic()
                elif t_mux["t"]:
                    elapsed = time.monotonic() - t_mux["t"]
                    t_mux["t"] = 0.0
                append_cuehash_log(
                    cuehash_sample_line(
                        int(idx), status, current=n, total=total, elapsed_sec=elapsed
                    )
                )

            try:
                written = write_hour_stills(
                    device or "dev:/dev/sr0",
                    titles,
                    still_dir,
                    on_title=_on_title,
                )
            except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
                append_cuehash_log(f"CUEHASH sample failed: {exc}")
                written = {}
            stills = {}
            for idx, path in written.items():
                try:
                    if path.is_file():
                        stills[idx] = path.read_bytes()
                except OSError:
                    continue
            season_m = re.search(r"season\s+(\d+)", label, flags=re.IGNORECASE)
            lib_root = share / f"Season {int(season_m.group(1))}" if season_m else share
            cache = ROOT / "staging" / "cuehash-library" / f"{show_guess.replace(' ', '-').lower()}.json"
            library_index = cached_library_index(lib_root, cache, extract_still_cluster)
            append_cuehash_log(
                f"CUEHASH library {lib_root} stamps={sum(len(v) for v in library_index.values())} cache={cache}"
            )
            dirs = discdb.db_dirs()
            maps_dir = next((item for item in dirs if item.is_dir()), None)

    dest = None
    if not os.environ.get("PYTEST_CURRENT_TEST"):
        dest = apply_cuehash_map(
            disc_id=disc_id,
            disc_name=label or disc_id,
            titles=titles,
            disc_hash=disc_hash,
            nas_share=str(share),
            write_manifest=_write_ready_manifest,
            stills=stills,
            library_index=library_index,
            record=local,
            maps_dir=maps_dir,
        )
        if dest is not None:
            append_cuehash_log(f"CUEHASH_MAP {dest}")
            return 0
        if disc_hash:
            append_cuehash_log(f"CUEHASH_MISS hash={disc_hash} (no unique library still)")
            if not background:
                emit_map_alerts(
                    disc_id,
                    MAP_FAIL_OTHER,
                    logger=logger,
                    device=device,
                    detail="cuehash miss and no unique library still",
                )
            return 1

    def _validate_for_tools(manifest: dict[str, Any]) -> None:
        _validated_manifest(manifest, scan_name, scan_data)

    session = map_tools.MapToolSession(
        disc_id=disc_id,
        scan_json=scan_json,
        meta_json=meta_json,
        validate_manifest=_validate_for_tools,
        load_priors=lambda did: _prior_manifest_rows(did, limit=4),
        used_episode_titles=_prior_series_episode_titles,
    )
    session.seed_context(match_ctx)

    merged = merge_repo_env(None if env is None else dict(env))
    session.env = merged
    prompt = _prompt_with_disc(disc_id, scan_json, ready_yaml, tool_loop=True)
    append_map_log(f"Starting map for DISC_ID={disc_id} scan={scan_json}")
    append_map_log(
        f"media_match shape={match_ctx.shape.value} "
        f"kind={match_ctx.required_kind or '-'} "
        f"notes={','.join(match_ctx.notes)}"
    )
    append_map_log(f"PROMPT_BEGIN DISC_ID={disc_id}")
    append_map_log(prompt)
    append_map_log(f"PROMPT_END DISC_ID={disc_id}")
    key_state = "set" if str(merged.get(llm.ENV_API_KEY) or "").strip() else "unset"
    append_map_log(
        f"OPENROUTER_API_KEY={key_state} model={llm.resolve_model(merged, call='map')} "
        f"tool_loop=on max_rounds={llm.MAP_TOOL_MAX_ROUNDS}"
    )
    round_timeout = (
        llm.MAP_TOOL_ROUND_TIMEOUT_SEC
        if timeout_sec <= 0
        else min(timeout_sec, llm.MAP_TOOL_ROUND_TIMEOUT_SEC)
    )

    def _rate_limit_sleeper(delay: float) -> None:
        append_map_log(
            f"MAP rate-limit cool-down {delay:.0f}s "
            f"(up to {llm.MAP_RATE_LIMIT_ATTEMPTS} attempts) DISC_ID={disc_id}"
        )
        time.sleep(delay)

    def _on_round(round_i: int, detail: str) -> None:
        append_map_log(f"MAP_TOOL_ROUND {round_i} DISC_ID={disc_id}: {detail}")

    def _run_tool(name: str, arguments: dict[str, Any]) -> map_tools.ToolOutcome:
        outcome = session.run(name, arguments)
        payload = outcome.payload if isinstance(outcome.payload, dict) else {}
        if payload.get("ok") is False:
            err = str(payload.get("error") or payload.get("status") or "failed")
            append_map_log(f"MAP_TOOL_ERROR DISC_ID={disc_id} {name}: {err[:400]}")
        return outcome

    reply = llm.request_map_with_tools(
        prompt,
        tools=map_tools.OPENROUTER_TOOLS,
        run_tool=_run_tool,
        env=merged,
        opener=opener,
        timeout=round_timeout,
        max_rounds=llm.MAP_TOOL_MAX_ROUNDS,
        sleeper=_rate_limit_sleeper,
        on_round=_on_round,
    )
    log_path, log_handle = _open_agent_output_log(disc_id, background=background)
    try:
        log_handle.write(
            f"action={reply.action} failure={reply.failure or '-'}\n"
        )
    finally:
        log_handle.close()
    append_map_log(f"Map output → {log_path}")

    if reply.action == "ambiguous":
        # Film-collision ambiguous is only valid when identify already marked it,
        # or there is no bdmt/fingerprint title. Models often misuse ambiguous on
        # clear TV season discs ("… Season One - Disc One").
        if match_ctx.fail_closed:
            append_map_log(f"MAP_AMBIGUOUS DISC_ID={disc_id}: shape fail_closed")
            emit_map_alerts(
                disc_id,
                MAP_FAIL_AMBIGUOUS,
                logger=logger,
                device=device,
                detail=match_ctx.fail_reason,
            )
            return MAP_EXIT_AMBIGUOUS
        if _clear_bdmt_blocks_ambiguous(scan_data):
            detail = (
                "model returned ambiguous despite clear bluray_title; "
                "eject / retry map (no user prompt)"
            )
            append_map_log(f"ERROR: MAP_FAILED DISC_ID={disc_id}: {detail}")
            if not background:
                emit_map_alerts(
                    disc_id,
                    MAP_FAIL_OTHER,
                    logger=logger,
                    device=device,
                    detail=detail,
                )
            return 1
        append_map_log(f"MAP_AMBIGUOUS DISC_ID={disc_id}: model declined to guess")
        emit_map_alerts(
            disc_id,
            MAP_FAIL_AMBIGUOUS,
            logger=logger,
            device=device,
        )
        return MAP_EXIT_AMBIGUOUS

    if reply.action != "write" or not isinstance(reply.manifest, dict):
        code, kind = _failure_code(reply)
        append_map_log(
            f"ERROR: map stopped for DISC_ID={disc_id} kind={kind} failure={reply.failure or '-'}"
        )
        if not background:
            emit_map_alerts(disc_id, kind, logger=logger, device=device)
        return code

    # Tool-loop submit already validated; re-validate before write for safety.
    try:
        model = _validated_manifest(reply.manifest, scan_name, scan_data)
        dest = _write_ready_manifest(model)
    except (ValidationError, ValueError, OSError) as exc:
        append_map_log(f"ERROR: manifest rejected for DISC_ID={disc_id}: {exc}")
        if not background:
            emit_map_alerts(disc_id, MAP_FAIL_OTHER, logger=logger, device=device)
        return 1

    append_map_log(f"SUCCESS: wrote {dest}")
    return 0


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Map disc scan to YAML via OpenRouter")
    parser.add_argument("disc_id", help="Staging disc id")
    parser.add_argument(
        "scan_json",
        nargs="?",
        help="Scan JSON path (default: staging/pending/<disc_id>.scan.json)",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=DEFAULT_TIMEOUT_SEC,
        help=f"HTTP timeout seconds, capped at {llm.MAP_HTTP_TIMEOUT_SEC}",
    )
    args = parser.parse_args(argv)
    scan_path = (
        Path(args.scan_json)
        if args.scan_json
        else ROOT / "staging" / "pending" / f"{args.disc_id}.scan.json"
    )
    return int(run_map_agent(args.disc_id, scan_path, background=False, timeout_sec=args.timeout))


if __name__ == "__main__":
    raise SystemExit(main())
