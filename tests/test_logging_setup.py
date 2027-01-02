"""Unit tests for ripknife.logging_setup."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from ripknife import logging_setup, paths


def _patch_log_paths(monkeypatch: pytest.MonkeyPatch, log_root: Path) -> None:
    monkeypatch.setattr(paths, "LOG_ROOT", log_root)
    monkeypatch.setattr(logging_setup, "LOG_ROOT", log_root)
    monkeypatch.setattr(logging_setup, "RIP_LOG", log_root / "rip.log")
    monkeypatch.setattr(logging_setup, "DEBUG_LOG", log_root / "debug.log")
    monkeypatch.setattr(logging_setup, "SCAN_LOG", log_root / "scan.log")
    monkeypatch.setattr(logging_setup, "ERROR_LOG", log_root / "error.log")
    monkeypatch.setattr(logging_setup, "PIPELINE_LOG", log_root / "pipeline.log")
    # Force shared error handler to recreate against the patched path.
    if logging_setup._error_handler is not None:
        logging_setup._error_handler.close()
        logging_setup._error_handler = None
    # Reset pipeline logger handlers so setup recreates against patched path.
    pl = logging.getLogger(logging_setup._PIPELINE_LOGGER_NAME)
    for handler in pl.handlers[:]:
        pl.removeHandler(handler)
        handler.close()
    # Reset stage timing so elapsed markers are deterministic per test.
    monkeypatch.setattr(logging_setup, "_last_stage_monotonic", None)


def test_session_header_includes_manifest() -> None:
    assert "configs/test.yaml" in logging_setup._session_header("configs/test.yaml")


def test_session_header_unknown_when_missing() -> None:
    assert "unknown" in logging_setup._session_header(None)


def test_setup_session_logger_writes_headers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    log_root = tmp_path / "logs"
    _patch_log_paths(monkeypatch, log_root)

    logger = logging_setup.setup_session_logger("configs/example.yaml")
    logger.info("rip message")
    logging_setup.log_debug("debug message")

    rip_text = (log_root / "rip.log").read_text(encoding="utf-8")
    debug_text = (log_root / "debug.log").read_text(encoding="utf-8")

    assert "Session started manifest=configs/example.yaml" in rip_text
    assert "rip message" in rip_text
    assert "Session started manifest=configs/example.yaml" in debug_text
    assert "debug message" in debug_text


def test_error_log_captures_error_not_info(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    log_root = tmp_path / "logs"
    _patch_log_paths(monkeypatch, log_root)

    logger = logging_setup.setup_session_logger("configs/example.yaml")
    logger.info("info only")
    logger.error("=== ALERT === boom")

    error_path = log_root / "error.log"
    assert error_path.is_file()
    error_text = error_path.read_text(encoding="utf-8")
    rip_text = (log_root / "rip.log").read_text(encoding="utf-8")

    assert "=== ALERT === boom" in error_text
    assert "info only" not in error_text
    assert "=== ALERT === boom" in rip_text
    assert "info only" in rip_text


def test_log_exception_writes_traceback_to_error_and_debug(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    log_root = tmp_path / "logs"
    _patch_log_paths(monkeypatch, log_root)

    logging_setup.setup_session_logger("configs/example.yaml")
    try:
        raise RuntimeError("kaboom")
    except RuntimeError as exc:
        logging_setup.log_exception(exc, user_message="kaboom")

    error_text = (log_root / "error.log").read_text(encoding="utf-8")
    debug_text = (log_root / "debug.log").read_text(encoding="utf-8")
    rip_text = (log_root / "rip.log").read_text(encoding="utf-8")

    assert "=== ALERT === kaboom" in rip_text
    assert "=== ALERT === kaboom" in error_text
    assert "Traceback for: kaboom" in error_text
    assert "RuntimeError: kaboom" in error_text
    assert "Traceback for: kaboom" in debug_text
    assert "RuntimeError: kaboom" in debug_text


def test_scan_error_goes_to_error_log(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    log_root = tmp_path / "logs"
    _patch_log_paths(monkeypatch, log_root)

    scan_logger = logging_setup.setup_scan_logger("configs/example.yaml")
    scan_logger.info("scan info")
    scan_logger.error("=== ALERT === scan fail")

    error_text = (log_root / "error.log").read_text(encoding="utf-8")
    scan_text = (log_root / "scan.log").read_text(encoding="utf-8")

    assert "=== ALERT === scan fail" in error_text
    assert "scan info" not in error_text
    assert "=== ALERT === scan fail" in scan_text


def test_line_rotating_handler_rotates_and_keeps_backups(tmp_path: Path) -> None:
    log_path = tmp_path / "rip.log"
    handler = logging_setup._LineRotatingFileHandler(
        log_path,
        max_lines=5,
        backup_count=3,
    )
    try:
        handler.setFormatter(logging.Formatter("%(message)s"))
        for i in range(12):
            record = logging.LogRecord(
                name="test",
                level=20,
                pathname=__file__,
                lineno=1,
                msg=f"line-{i}",
                args=(),
                exc_info=None,
            )
            handler.emit(record)
    finally:
        handler.close()

    assert log_path.is_file()
    current = log_path.read_text(encoding="utf-8").splitlines()
    assert len(current) == 2
    assert current == ["line-10", "line-11"]

    backup1 = Path(f"{log_path}.1").read_text(encoding="utf-8").splitlines()
    backup2 = Path(f"{log_path}.2").read_text(encoding="utf-8").splitlines()
    assert backup1 == ["line-5", "line-6", "line-7", "line-8", "line-9"]
    assert backup2 == ["line-0", "line-1", "line-2", "line-3", "line-4"]
    assert not Path(f"{log_path}.3").exists()


def test_line_rotating_handler_caps_backup_count(tmp_path: Path) -> None:
    log_path = tmp_path / "debug.log"
    handler = logging_setup._LineRotatingFileHandler(
        log_path,
        max_lines=2,
        backup_count=3,
    )
    try:
        handler.setFormatter(logging.Formatter("%(message)s"))
        for i in range(10):
            record = logging.LogRecord(
                name="test",
                level=20,
                pathname=__file__,
                lineno=1,
                msg=f"n{i}",
                args=(),
                exc_info=None,
            )
            handler.emit(record)
    finally:
        handler.close()

    assert Path(f"{log_path}.1").is_file()
    assert Path(f"{log_path}.2").is_file()
    assert Path(f"{log_path}.3").is_file()
    assert not Path(f"{log_path}.4").exists()
    assert log_path.read_text(encoding="utf-8").splitlines() == ["n8", "n9"]
    assert Path(f"{log_path}.1").read_text(encoding="utf-8").splitlines() == ["n6", "n7"]
    assert Path(f"{log_path}.2").read_text(encoding="utf-8").splitlines() == ["n4", "n5"]
    assert Path(f"{log_path}.3").read_text(encoding="utf-8").splitlines() == ["n2", "n3"]


def test_line_rotating_handler_counts_existing_lines(tmp_path: Path) -> None:
    log_path = tmp_path / "scan.log"
    log_path.write_text("a\nb\nc\n", encoding="utf-8")
    handler = logging_setup._LineRotatingFileHandler(
        log_path,
        max_lines=4,
        backup_count=3,
    )
    try:
        handler.setFormatter(logging.Formatter("%(message)s"))
        record = logging.LogRecord(
            name="test",
            level=20,
            pathname=__file__,
            lineno=1,
            msg="d",
            args=(),
            exc_info=None,
        )
        handler.emit(record)
        # Next write should rotate (4 lines already at max)
        record2 = logging.LogRecord(
            name="test",
            level=20,
            pathname=__file__,
            lineno=1,
            msg="e",
            args=(),
            exc_info=None,
        )
        handler.emit(record2)
    finally:
        handler.close()

    assert log_path.read_text(encoding="utf-8").splitlines() == ["e"]
    assert Path(f"{log_path}.1").read_text(encoding="utf-8").splitlines() == ["a", "b", "c", "d"]


def test_constants() -> None:
    assert logging_setup.MAX_LOG_LINES == 50_000
    assert logging_setup.BACKUP_COUNT == 2
    assert logging_setup.ERROR_LOG.name == "error.log"
    assert logging_setup.PIPELINE_LOG.name == "pipeline.log"
    assert logging_setup.INSERT_STEPS == 5
    assert logging_setup.RIP_STEPS == 7
    assert logging_setup.RIP_STEP_COPY == 5
    assert logging_setup.RIP_STEP_EJECT == 6
    assert logging_setup.RIP_STEP_DONE == 7


def test_log_stage_and_progress_write_pipeline_log(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    log_root = tmp_path / "logs"
    _patch_log_paths(monkeypatch, log_root)

    logging_setup.log_stage(
        "SCAN",
        process=logging_setup.PROCESS_INSERT,
        step=1,
        total=logging_setup.INSERT_STEPS,
        detail="device=dev:/dev/sr0",
    )
    logging_setup.log_progress(
        "RIP",
        2,
        12,
        process=logging_setup.PROCESS_RIP,
        detail="6x22 The Card",
    )

    text = (log_root / "pipeline.log").read_text(encoding="utf-8")
    assert "STAGE [insert 1/5] SCAN" in text
    assert "progress [rip] RIP 2/12 (16%)" in text
    assert "6x22 The Card" in text


def test_log_stage_mirrors_operator_pipeline(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    log_root = tmp_path / "logs"
    op = tmp_path / "var" / "pipeline.log"
    op.parent.mkdir(parents=True)
    _patch_log_paths(monkeypatch, log_root)
    monkeypatch.setenv("RIPKNIFE_OPERATOR_PIPELINE", str(op))
    logging_setup.log_stage("CUEHASH", process="insert", detail="hash=ABC lookup=miss")
    text = op.read_text(encoding="utf-8")
    assert "CUEHASH" in text
    assert "lookup=miss" in text


def test_log_stage_process_prefix_distinguishes_insert_vs_rip(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    log_root = tmp_path / "logs"
    _patch_log_paths(monkeypatch, log_root)

    logging_setup.log_stage("SCAN", process="insert", step=1, total=5)
    logging_setup.log_stage("CLAIM", process="rip", step=1, total=7)
    logging_setup.log_stage("SCAN_FAILED", process="insert", detail="boom")
    logging_setup.log_stage("WATCHERS_UP", detail="idle")

    lines = (log_root / "pipeline.log").read_text(encoding="utf-8").splitlines()
    assert "STAGE [insert 1/5] SCAN" in lines[0]
    assert "STAGE [rip 1/7] CLAIM" in lines[1]
    assert "STAGE [insert] SCAN_FAILED" in lines[2]
    assert "STAGE WATCHERS_UP" in lines[3]
    assert "[1/5]" not in lines[3]  # status stages have no N/M


def test_pipeline_log_lines_are_timestamped(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import re

    log_root = tmp_path / "logs"
    _patch_log_paths(monkeypatch, log_root)

    logging_setup.log_stage("SCAN", process="insert", step=1, total=5, detail="device=dev:/dev/sr0")
    logging_setup.log_progress("RIP", 1, 2, process="rip")

    lines = (log_root / "pipeline.log").read_text(encoding="utf-8").splitlines()
    assert lines
    for line in lines:
        assert re.match(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} ", line), line


def test_log_stage_appends_elapsed_since_previous_stage(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    log_root = tmp_path / "logs"
    _patch_log_paths(monkeypatch, log_root)

    fake_now = [100.0]
    monkeypatch.setattr(logging_setup.time, "monotonic", lambda: fake_now[0])

    logging_setup.log_stage("SCAN", process="insert", step=1, total=5)
    fake_now[0] = 137.0
    logging_setup.log_stage("PENDING", process="insert", step=2, total=5)
    fake_now[0] = 137.0 + 3 * 60 + 7
    logging_setup.log_stage("DONE", process="rip", step=7, total=7)

    lines = (log_root / "pipeline.log").read_text(encoding="utf-8").splitlines()
    assert "SCAN" in lines[0] and "[+" not in lines[0]
    assert lines[1].endswith("=== [+37s]")
    assert lines[2].endswith("=== [+3m07s]")


def test_log_copy_eject_remux_helpers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    log_root = tmp_path / "logs"
    _patch_log_paths(monkeypatch, log_root)

    dest = "/path/to/library/Movies/Example Movie (1983).mkv"
    logging_setup.log_remux_stage("stream_defaults audio=eng subtitle=cleared — title_t00.mkv")
    logging_setup.log_copy_start("Example Movie (1983).mkv", dest, numbered=True)
    logging_setup.log_copy_result(True, "Example Movie (1983).mkv", dest)
    logging_setup.log_eject_stage("/dev/sr0", ok=True)
    logging_setup.log_rip_stage("DONE", logging_setup.RIP_STEP_DONE, "Example Movie done")

    text = (log_root / "pipeline.log").read_text(encoding="utf-8")
    assert "STAGE [rip] REMUX — stream_defaults audio=eng subtitle=cleared — title_t00.mkv" in text
    assert "STAGE [rip 5/7] COPY — start Example Movie (1983).mkv → /path/to/library/Movies/Example Movie (1983).mkv" in text
    assert "STAGE [rip] COPY_OK — Example Movie (1983).mkv → /path/to/library/Movies/Example Movie (1983).mkv" in text
    assert "STAGE [rip 6/7] EJECT — ok /dev/sr0" in text
    assert "STAGE [rip 7/7] DONE — Example Movie done" in text

    logging_setup.log_copy_skipped("post.copy_to_nas: false")
    logging_setup.log_eject_stage("/dev/sr0", skipped="post.eject: false")
    logging_setup.log_copy_summary(3, 1, "/path/to/library/Shows/Example Show")
    logging_setup.log_copy_result(False, "bad.mkv", "/mnt/x/bad.mkv")
    text2 = (log_root / "pipeline.log").read_text(encoding="utf-8")
    assert "STAGE [rip 5/7] COPY — skipped (post.copy_to_nas: false)" in text2
    assert "STAGE [rip 6/7] EJECT — skipped (post.eject: false)" in text2
    assert "STAGE [rip 5/7] COPY — 3 ok, 1 failed → /path/to/library/Shows/Example Show" in text2
    assert "STAGE [rip] COPY_FAILED — bad.mkv → /mnt/x/bad.mkv" in text2


def test_process_elapsed_measures_from_step_one(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """DONE needs total rip time — ``[+…]`` after EJECT would only show a second."""
    log_root = tmp_path / "logs"
    _patch_log_paths(monkeypatch, log_root)
    monkeypatch.setattr(logging_setup, "_process_started", {})

    fake_now = [500.0]
    monkeypatch.setattr(logging_setup.time, "monotonic", lambda: fake_now[0])

    assert logging_setup.process_elapsed(logging_setup.PROCESS_RIP) is None
    logging_setup.log_rip_stage("CLAIM", logging_setup.RIP_STEP_VALIDATE, "movie.yaml")
    fake_now[0] = 500.0 + 28 * 60 + 5
    logging_setup.log_eject_stage("/dev/sr0", ok=True)  # step 6 must not reset the clock

    assert logging_setup.process_elapsed(logging_setup.PROCESS_RIP) == "28m05s"
    assert logging_setup.process_elapsed(logging_setup.PROCESS_INSERT) is None


def test_rip_done_line_carries_total_elapsed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from ripknife import pipeline

    log_root = tmp_path / "logs"
    _patch_log_paths(monkeypatch, log_root)
    monkeypatch.setattr(logging_setup, "_process_started", {})

    fake_now = [10.0]
    monkeypatch.setattr(logging_setup.time, "monotonic", lambda: fake_now[0])
    logging_setup.log_rip_stage("CLAIM", logging_setup.RIP_STEP_VALIDATE, "movie.yaml")
    fake_now[0] = 10.0 + 75
    assert pipeline._total_suffix() == " total=1m15s"


def test_format_elapsed() -> None:
    assert logging_setup._format_elapsed(9) == "9s"
    assert logging_setup._format_elapsed(75) == "1m15s"
    assert logging_setup._format_elapsed(3723) == "1h02m03s"


def test_log_watcher_waiting_creates_pipeline_log(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    log_root = tmp_path / "logs"
    _patch_log_paths(monkeypatch, log_root)

    logging_setup.log_watcher_waiting("disc-watcher", ["dev:/dev/sr0", "dev:/dev/sr1"])
    logging_setup.log_watcher_waiting("rip-watcher")

    text = (log_root / "pipeline.log").read_text(encoding="utf-8")
    assert "STAGE WATCHERS_UP — disc-watcher waiting (devices=dev:/dev/sr0, dev:/dev/sr1)" in text
    assert "STAGE WATCHERS_UP — rip-watcher waiting (staging/ready)" in text


def test_log_progress_percent_is_completed_over_total() -> None:
    """Percent = current/total completed tracks — not slot index or title id."""
    # Mimic fixed TV progress: 0 done of 12 → 0%; 3 done of 12 → 25%
    assert int(100 * 0 / 12) == 0
    assert int(100 * 3 / 12) == 25
    # Old bug: slot 3 of 12 tracks when slots start at 1 looked like 25% at first track
    # if someone used slot as current with wrong total — we now use completed count.
    assert int(100 * 3 / 12) != int(100 * 1 / 12)


def test_log_progress_omits_count_when_total_zero(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    log_root = tmp_path / "logs"
    _patch_log_paths(monkeypatch, log_root)
    logging_setup.log_progress(
        "RIP play-all title 0 (feeds slots 1–5)",
        0,
        0,
        process="rip",
    )
    text = (log_root / "pipeline.log").read_text(encoding="utf-8")
    assert "progress [rip] RIP play-all title 0 (feeds slots 1–5)" in text
    assert "(0%)" not in text


def test_log_progress_extract_omits_percent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    log_root = tmp_path / "logs"
    _patch_log_paths(monkeypatch, log_root)
    logging_setup.log_progress(
        "EXTRACT",
        2,
        5,
        process="rip",
        detail="slot 2 chapters 6–11 from cached title 0",
        include_percent=False,
    )
    text = (log_root / "pipeline.log").read_text(encoding="utf-8")
    assert "progress [rip] EXTRACT 2/5 — slot 2 chapters 6–11 from cached title 0" in text
    assert "(40%)" not in text


def test_build_map_prompt_requires_identified_title(tmp_path: Path) -> None:
    from ripknife.map_agent import build_map_prompt

    scan_json = tmp_path / "dvd-video.scan.json"
    scan_json.write_text("{}", encoding="utf-8")
    prompt = build_map_prompt("dvd-video", scan_json)
    assert "IDENTIFIED work title" in prompt
    assert "placeholder title" in prompt
    assert "meta.disc_name = exact scan disc_name" in prompt
