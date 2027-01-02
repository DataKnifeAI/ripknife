"""ffmpeg split and chapter extraction helpers."""

from __future__ import annotations

import json
import logging
import re
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

from ripknife.logging_setup import log_debug
from ripknife.models import SplitConfig, SplitOutput

logger = logging.getLogger("ripknife")

_BLACK_DURATION_RE = re.compile(r"black_duration:(\d+(?:\.\d+)?)")
_SILENCE_DURATION_RE = re.compile(r"silence_duration:\s*(\d+(?:\.\d+)?)")


def probe_duration(path: Path) -> int:
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "format=duration",
        "-of",
        "csv=p=0",
        str(path),
    ]
    log_debug("$ %s", " ".join(cmd))
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        check=True,
    )
    duration = int(float(proc.stdout.strip()))
    log_debug("ffprobe duration=%ss (%s)", duration, path.name)
    return duration


def set_container_title(path: Path, title: str, *, dry_run: bool = False) -> None:
    """Replace the MakeMKV disc-volume title so Plex matches the episode name."""
    cleaned = title.strip()
    if not cleaned or not path.is_file():
        return
    tool = shutil.which("mkvpropedit")
    if tool is None:
        local = Path.home() / ".local" / "bin" / "mkvpropedit"
        tool = str(local) if local.is_file() else None
    if tool is None:
        logger.warning("mkvpropedit not found; leaving container title on %s", path.name)
        return
    cmd = [tool, str(path), "--set", f"title={cleaned}"]
    log_debug("$ %s", " ".join(cmd))
    if dry_run:
        return
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()
        detail = err.splitlines()[-1] if err else f"exit {proc.returncode}"
        logger.warning("mkvpropedit title failed on %s: %s", path.name, detail)


STILL_OFFSET_SEC = 420  # 7 min: past recap + main-title cards over the cold open


def extract_still(path: Path, *, offset_sec: int = STILL_OFFSET_SEC) -> bytes:
    """JPEG frame for episode still-verify. Empty bytes if ffmpeg fails."""
    if not path.is_file():
        return b""
    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-ss",
        str(offset_sec),
        "-i",
        str(path),
        "-frames:v",
        "1",
        "-f",
        "image2pipe",
        "-vcodec",
        "mjpeg",
        "pipe:1",
    ]
    log_debug("$ %s", " ".join(cmd))
    try:
        proc = subprocess.run(cmd, capture_output=True, check=False)
    except FileNotFoundError:
        return b""
    if proc.returncode != 0 or not proc.stdout:
        return b""
    return bytes(proc.stdout)


def extract_still_cluster(
    path: Path,
    *,
    center_sec: int = STILL_OFFSET_SEC,
    deltas: tuple[int, ...] = (-8, 0, 8),
) -> bytes:
    """A few frames around the mark; skip tiny transitions; stay out of recap/preview."""
    from ripknife.identity import first_solid_jpeg, still_center

    try:
        duration = float(probe_duration(path))
    except (OSError, RuntimeError, TypeError, ValueError, subprocess.CalledProcessError):
        duration = -1.0
    if duration <= 0:
        center = float(center_sec)
        frames = [
            extract_still(path, offset_sec=max(0, int(center + d))) for d in deltas
        ]
        return first_solid_jpeg(frames)
    center = still_center(duration, preferred=float(center_sec))
    recap = 90.0
    frames = []
    for d in deltas:
        off = int(max(0.0, min(duration or center, center + d)))
        if duration > recap * 2:
            off = int(max(recap, min(duration - recap, center + d)))
        frames.append(extract_still(path, offset_sec=off))
    return first_solid_jpeg(frames)


def extract_disc_still(
    device: str,
    title_index: int,
    *,
    staging: Path | None = None,
    wait_sec: float = 480,
    min_bytes: int = 8_000_000,
) -> bytes:
    """JPEG from a short MakeMKV sample of a disc title. Empty if it cannot sample."""
    from ripknife.makemkv import MAKEMKV_BIN

    own = staging is None
    if staging is None:
        staging = Path(tempfile.mkdtemp(prefix=".disc-still."))
    staging.mkdir(parents=True, exist_ok=True)
    for stale in staging.glob("*.mkv"):
        stale.unlink(missing_ok=True)
    cmd = [
        str(MAKEMKV_BIN),
        "mkv",
        "-r",
        "--minlength=300",
        device,
        str(title_index),
        str(staging),
    ]
    log_debug("$ %s", " ".join(cmd))
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except FileNotFoundError:
        if own:
            shutil.rmtree(staging, ignore_errors=True)
        return b""
    mkv: Path | None = None
    jpeg = b""
    try:
        deadline = time.monotonic() + wait_sec
        while time.monotonic() < deadline:
            mkv = _largest_mkv(staging)
            if mkv is not None:
                try:
                    size = mkv.stat().st_size
                except OSError:
                    size = 0
                if size >= min_bytes:
                    try:
                        dur = probe_duration(mkv)
                    except (OSError, TimeoutError, ValueError, TypeError, subprocess.SubprocessError):
                        dur = 0
                    if identity_sample_ready(dur):
                        jpeg = extract_still_cluster(mkv, center_sec=IDENTITY_STILL_SEC)
                        if jpeg:
                            break
            if proc.poll() is not None:
                break
            time.sleep(0.2)
        if not jpeg:
            mkv = _largest_mkv(staging)
            if mkv is not None:
                jpeg = extract_still_cluster(mkv, center_sec=IDENTITY_STILL_SEC)
        return jpeg
    except (OSError, TimeoutError, ValueError, TypeError, subprocess.SubprocessError):
        return b""
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    pass
        if own:
            shutil.rmtree(staging, ignore_errors=True)


def _largest_mkv(staging: Path) -> Path | None:
    found: list[Path] = []
    for path in staging.glob("*.mkv"):
        try:
            if path.is_file():
                found.append(path)
        except OSError:
            continue
    if not found:
        return None

    def size_of(path: Path) -> int:
        try:
            return path.stat().st_size
        except OSError:
            return 0

    found.sort(key=size_of, reverse=True)
    return found[0]


_HOUR_STILL_MIN_SEC = 20 * 60
IDENTITY_SAMPLE_MIN_SEC = 430.0
IDENTITY_STILL_SEC = 420


def identity_sample_ready(duration_sec: float) -> bool:
    """True when a MakeMKV sample is long enough for the 7 min identity stamp."""
    return duration_sec >= IDENTITY_SAMPLE_MIN_SEC


def write_hour_stills(
    device: str,
    titles: list[dict],
    dest_dir: Path,
    on_title: object | None = None,
) -> dict[int, Path]:
    """JPEG sidecars for episode-length titles. Skips extras under 20 minutes."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    written: dict[int, Path] = {}
    for row in titles:
        if not isinstance(row, dict) or "index" not in row:
            continue
        try:
            idx = int(row["index"])
            dur = int(row.get("duration_sec") or 0)
        except (TypeError, ValueError):
            continue
        if dur < _HOUR_STILL_MIN_SEC:
            continue
        dest = dest_dir / f"{idx}.jpg"
        if dest.is_file() and dest.stat().st_size >= 4:
            written[idx] = dest
            if callable(on_title):
                on_title(idx, "cached")
            continue
        if callable(on_title):
            on_title(idx, "mux")
        jpeg = extract_disc_still(device, idx, wait_sec=480)
        if not jpeg:
            if callable(on_title):
                on_title(idx, "empty")
            continue
        dest.write_bytes(jpeg)
        written[idx] = dest
        if callable(on_title):
            on_title(idx, "ok")
    return written


def _probe_streams(path: Path) -> list[dict]:
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-show_streams",
        "-of",
        "json",
        str(path),
    ]
    log_debug("$ %s", " ".join(cmd))
    proc = subprocess.run(cmd, capture_output=True, text=True, check=True)
    return json.loads(proc.stdout)["streams"]


_COMMENTARY_RE = re.compile(r"commentary", re.IGNORECASE)
_LOSSLESS_MARKERS = ("truehd", "dts", "flac", "pcm")


def _stream_language(stream: dict) -> str:
    tags = stream.get("tags") or {}
    return str(tags.get("language", "")).lower()


def _stream_label(stream: dict) -> str:
    tags = stream.get("tags") or {}
    return " ".join(str(tags.get(key) or "") for key in ("title", "handler_name"))


def _is_commentary(stream: dict) -> bool:
    return _COMMENTARY_RE.search(_stream_label(stream)) is not None


def _pick_default_stream(
    streams: list[dict],
    lang: str,
    *,
    prefer_lossless: bool = False,
) -> int:
    """Return index into streams list for the feature mix, not a commentary."""
    lang = lang.lower()
    matches = [i for i, stream in enumerate(streams) if _stream_language(stream).startswith(lang[:3])]
    if not matches:
        raise RuntimeError(f"No {lang} stream found in {streams[0].get('codec_type', 'unknown')} tracks")
    feature = [idx for idx in matches if not _is_commentary(streams[idx])]
    pool = feature or matches

    def rank(idx: int) -> tuple[int, int, int]:
        stream = streams[idx]
        channels = int(stream.get("channels") or 0)
        codec = str(stream.get("codec_name", "")).lower()
        lossless = 1 if prefer_lossless and any(marker in codec for marker in _LOSSLESS_MARKERS) else 0
        return (channels, lossless, -idx)

    return max(pool, key=rank)


def _audio_output_order(audio_streams: list[dict], default_idx: int) -> list[int]:
    """Feature mix first, then the other audio streams in their original order."""
    return [default_idx] + [idx for idx in range(len(audio_streams)) if idx != default_idx]


def apply_stream_defaults(
    src: Path,
    dest: Path,
    *,
    audio_lang: str | None = None,
    subtitle_lang: str | None = None,
    dry_run: bool = False,
) -> None:
    """Remux MKV to set default audio/subtitle tracks without removing streams.

    When ``audio_lang`` is set and ``subtitle_lang`` is omitted/None, all subtitle
    default dispositions are cleared (no forced default subtitle track).
    """
    if not audio_lang and not subtitle_lang:
        if src != dest:
            shutil.move(str(src), str(dest))
        return

    streams = _probe_streams(src)
    audio_streams = [s for s in streams if s.get("codec_type") == "audio"]
    subtitle_streams = [s for s in streams if s.get("codec_type") == "subtitle"]

    cmd = [
        "ffmpeg",
        "-y",
        "-i",
        str(src),
        "-map",
        "0:v",
        "-c",
        "copy",
        "-map_metadata",
        "0",
        "-map_chapters",
        "0",
    ]
    if audio_lang and audio_streams:
        default_idx = _pick_default_stream(audio_streams, audio_lang, prefer_lossless=True)
        order = _audio_output_order(audio_streams, default_idx)
        for rel_idx in order:
            cmd.extend(["-map", f"0:a:{rel_idx}"])
        for out_idx in range(len(order)):
            flag = "default" if out_idx == 0 else "0"
            cmd.extend([f"-disposition:a:{out_idx}", flag])
    else:
        cmd.extend(["-map", "0:a?"])
    if subtitle_lang:
        default_idx = _pick_default_stream(subtitle_streams, subtitle_lang)
        for rel_idx in range(len(subtitle_streams)):
            flag = "default" if rel_idx == default_idx else "0"
            cmd.extend([f"-disposition:s:{rel_idx}", flag])
    elif subtitle_streams:
        # Omitting subtitle_default while remuxing → disable subtitle default flag
        for rel_idx in range(len(subtitle_streams)):
            cmd.extend([f"-disposition:s:{rel_idx}", "0"])
    if subtitle_streams:
        cmd.extend(["-map", "0:s"])
    cmd.extend(["-map", "0:d?"])
    cmd.append(str(dest))
    log_debug("$ %s", " ".join(cmd))
    if dry_run:
        return
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()
        detail = err.splitlines()[-1] if err else f"exit {proc.returncode}"
        raise RuntimeError(f"ffmpeg stream defaults remux failed: {detail}")
    if src != dest and src.exists():
        src.unlink()


def apply_stream_defaults_or_keep(
    src: Path,
    dest: Path,
    *,
    audio_lang: str | None = None,
    subtitle_lang: str | None = None,
    dry_run: bool = False,
) -> Path:
    """Remux with stream defaults; on failure keep original and log WARNING."""
    if not audio_lang and not subtitle_lang:
        if src != dest:
            shutil.move(str(src), str(dest))
            return dest
        return src
    try:
        apply_stream_defaults(
            src,
            dest,
            audio_lang=audio_lang,
            subtitle_lang=subtitle_lang,
            dry_run=dry_run,
        )
        return dest if not dry_run else src
    except Exception as exc:
        logger.warning(
            "WARNING: ffmpeg stream defaults failed — keeping original rip (%s): %s",
            src.name,
            exc,
        )
        if dest.exists() and dest != src:
            dest.unlink(missing_ok=True)
        return src


def _probe_chapter_lines(path: Path) -> list[str]:
    proc = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "chapter=start_time,end_time",
            "-of",
            "csv=p=0",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return [ln for ln in proc.stdout.strip().splitlines() if ln]


def _chapter_range_error(
    path: Path,
    chapter_index: int,
    end_index: int,
    chapter_count: int,
    *,
    slot: int | None = None,
) -> RuntimeError:
    """Build a clear out-of-range error for inclusive 0-based chapter indices."""
    where = f"slot {slot} " if slot is not None else ""
    last = chapter_count - 1
    hint = ""
    if chapter_count > 0 and end_index == chapter_count:
        hint = (
            f" chapter_end is inclusive — use {last} for the last chapter, "
            f"not {chapter_count} (chapter count)."
        )
    elif chapter_count > 0 and end_index > last:
        hint = f" Valid inclusive indices are 0..{last}."
    return RuntimeError(
        f"{where}Chapter range {chapter_index}-{end_index} out of range "
        f"({chapter_count} chapters in {path.name}).{hint}"
    )


def chapter_bounds(
    path: Path,
    chapter_index: int,
    chapter_end: int | None = None,
) -> tuple[float, float]:
    """Return (start, end) seconds for one chapter or an inclusive chapter range."""
    lines = _probe_chapter_lines(path)
    end_index = chapter_index if chapter_end is None else chapter_end
    if chapter_index < 0 or end_index < chapter_index or end_index >= len(lines):
        raise _chapter_range_error(path, chapter_index, end_index, len(lines))
    start_s = lines[chapter_index].split(",")[0]
    end_s = lines[end_index].split(",")[1]
    return float(start_s), float(end_s)


def validate_extract_chapter_ranges(
    path: Path,
    ranges: list[tuple[int, int, int]],
) -> int:
    """Fail-fast check that inclusive chapter ranges fit the ripped title.

    ``ranges`` items are ``(slot, chapter_index, chapter_end)`` with inclusive ends.
    Returns the probed chapter count.
    """
    lines = _probe_chapter_lines(path)
    count = len(lines)
    for slot, chapter_index, end_index in ranges:
        if chapter_index < 0 or end_index < chapter_index or end_index >= count:
            raise _chapter_range_error(
                path, chapter_index, end_index, count, slot=slot
            )
    return count


def parse_ffmpeg_out_time_us(line: str) -> int | None:
    """Parse ``out_time_us=`` from ffmpeg ``-progress`` output."""
    stripped = line.strip()
    if not stripped.startswith("out_time_us="):
        return None
    raw = stripped.split("=", 1)[1]
    try:
        return int(raw)
    except ValueError:
        return None


def ffmpeg_time_pct(out_time_us: int, duration_us: int) -> int:
    if duration_us <= 0:
        return 0
    return max(0, min(100, int(100 * out_time_us / duration_us)))


def extract_chapter(
    src: Path,
    chapter_index: int,
    dest: Path,
    dry_run: bool = False,
    chapter_end: int | None = None,
    on_progress: Callable[[int], None] | None = None,
) -> None:
    start, end = chapter_bounds(src, chapter_index, chapter_end=chapter_end)
    cmd = [
        "ffmpeg",
        "-y",
        "-i",
        str(src),
        "-ss",
        str(start),
        "-to",
        str(end),
        "-map",
        "0",
        "-map",
        "-0:d",
        "-c",
        "copy",
        "-reset_timestamps",
        "1",
        str(dest),
    ]
    if dry_run:
        return
    if on_progress is None:
        subprocess.run(cmd, capture_output=True, check=True)
        return
    progress_cmd = ["ffmpeg", "-y", "-nostats", "-progress", "pipe:1", *cmd[2:]]
    duration_us = max(1, int((end - start) * 1_000_000))
    proc = subprocess.Popen(
        progress_cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    last = -1
    try:
        assert proc.stdout is not None
        for raw in proc.stdout:
            us = parse_ffmpeg_out_time_us(raw)
            if us is not None:
                pct = ffmpeg_time_pct(us, duration_us)
                if pct != last:
                    on_progress(pct)
                    last = pct
                continue
            if raw.strip() == "progress=end" and last < 100:
                on_progress(100)
                last = 100
        proc.wait()
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    if proc.returncode != 0:
        raise subprocess.CalledProcessError(proc.returncode or -1, progress_cmd)


def split_at(src: Path, config: SplitConfig, dest_dir: Path, dry_run: bool = False) -> list[Path]:
    dest_dir.mkdir(parents=True, exist_ok=True)
    if len(config.outputs) != 2 or config.cuts:
        return _split_many(src, config, dest_dir, dry_run=dry_run)
    first, second = config.outputs
    out1 = dest_dir / f"part_{first.episode}.mkv"
    out2 = dest_dir / f"part_{second.episode}.mkv"
    split_at_sec = config.at_seconds
    if dry_run:
        return [out1, out2]
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-i",
            str(src),
            "-map",
            "0",
            "-map",
            "-0:d",
            "-c",
            "copy",
            "-reset_timestamps",
            "1",
            "-to",
            str(split_at_sec),
            str(out1),
        ],
        capture_output=True,
        check=True,
    )
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-i",
            str(src),
            "-ss",
            str(split_at_sec),
            "-map",
            "0",
            "-map",
            "-0:d",
            "-c",
            "copy",
            "-reset_timestamps",
            "1",
            str(out2),
        ],
        capture_output=True,
        check=True,
    )
    return [out1, out2]


def _split_many(
    src: Path,
    config: SplitConfig,
    dest_dir: Path,
    *,
    dry_run: bool = False,
) -> list[Path]:
    """Remux one file into N episode files at ``config.boundaries()``."""
    points = [0.0, *config.boundaries()]
    paths: list[Path] = []
    for index, output in enumerate(config.outputs):
        dest = dest_dir / f"part_{output.episode}.mkv"
        paths.append(dest)
        if dry_run:
            continue
        start = points[index]
        cmd = ["ffmpeg", "-y"]
        if start > 0:
            cmd += ["-ss", str(start)]
        cmd += ["-i", str(src), "-map", "0", "-map", "-0:d", "-c", "copy", "-reset_timestamps", "1"]
        if index + 1 < len(points):
            cmd += ["-t", str(points[index + 1] - start)]
        cmd.append(str(dest))
        subprocess.run(cmd, capture_output=True, check=True)
    return paths


def extract_slice(
    src: Path,
    dest: Path,
    *,
    offset_sec: float = 0,
    duration_sec: float,
    dry_run: bool = False,
) -> None:
    """Remux a time slice from ``src`` without re-encoding."""
    cmd = [
        "ffmpeg",
        "-y",
        "-ss",
        str(offset_sec),
        "-i",
        str(src),
        "-t",
        str(duration_sec),
        "-map",
        "0",
        "-map",
        "-0:d",
        "-c",
        "copy",
        "-reset_timestamps",
        "1",
        str(dest),
    ]
    log_debug("$ %s", " ".join(cmd))
    if dry_run:
        return
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()
        detail = err.splitlines()[-1] if err else f"exit {proc.returncode}"
        raise RuntimeError(f"ffmpeg slice extract failed: {detail}")


def _filter_stderr_duration(stderr: str, pattern: re.Pattern[str]) -> float:
    total = 0.0
    for match in pattern.finditer(stderr):
        total += float(match.group(1))
    return total


def black_duration_ratio(path: Path) -> float | None:
    """Fraction of runtime flagged as black/static by ffmpeg blackdetect."""
    cmd = [
        "ffmpeg",
        "-v",
        "error",
        "-i",
        str(path),
        "-vf",
        "blackdetect=d=0.12:pix_th=0.10",
        "-an",
        "-f",
        "null",
        "-",
    ]
    log_debug("$ %s", " ".join(cmd))
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        return None
    duration = probe_duration(path)
    if duration <= 0:
        return None
    black_sec = _filter_stderr_duration(proc.stderr, _BLACK_DURATION_RE)
    return min(1.0, black_sec / duration)


def silence_duration_ratio(path: Path) -> float | None:
    """Fraction of runtime flagged as silent by ffmpeg silencedetect."""
    cmd = [
        "ffmpeg",
        "-v",
        "error",
        "-i",
        str(path),
        "-af",
        "silencedetect=noise=-35dB:d=0.25",
        "-f",
        "null",
        "-",
    ]
    log_debug("$ %s", " ".join(cmd))
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        return None
    duration = probe_duration(path)
    if duration <= 0:
        return None
    silent_sec = _filter_stderr_duration(proc.stderr, _SILENCE_DURATION_RE)
    return min(1.0, silent_sec / duration)


def split_outputs_to_paths(
    config: SplitConfig,
    dest_dir: Path,
    season: int,
    show: str,
) -> list[tuple[SplitOutput, Path]]:
    from ripknife.runner import episode_filename

    paths: list[tuple[SplitOutput, Path]] = []
    for out in config.outputs:
        filename = episode_filename(show, season, out.episode, out.title)
        paths.append((out, dest_dir / filename))
    return paths
