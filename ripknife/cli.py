"""Ripknife CLI."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Annotated, Optional

import typer
from pydantic import ValidationError
from rich.console import Console
from rich.table import Table

from ripknife.logging_setup import (
    log_exception,
    log_scan,
    setup_scan_logger,
    setup_session_logger,
)
from ripknife.makemkv import (
    check_libredrive,
    format_libredrive_status,
    scan,
    scan_to_json,
)
from ripknife.models import MovieManifest, TvDiscManifest, load_manifest
from ripknife.monitor import MakeMkvError
from ripknife.movie import rip_movie
from ripknife.paths import configure_process_tmp
from ripknife.post_rip_verify import warn_title_count_explosion
from ripknife.recover import recover_app
from ripknife.runner import TvRipResult, rip_tv_disc
from ripknife.sample_verify import preview_title, scan_and_preview
from ripknife.title_verify import (
    format_title_issues,
    scan_title_hints,
    titles_from_scan_result,
    validate_manifest_titles,
)
from ripknife.youtube import youtube_app

app = typer.Typer(no_args_is_help=True, help="Config-driven MakeMKV disc ripping")
app.add_typer(recover_app, name="recover")
makemkv_app = typer.Typer(no_args_is_help=True, help="Check or update ~/.local/bin/makemkvcon")
app.add_typer(makemkv_app, name="makemkv")
discdb_app = typer.Typer(no_args_is_help=True, help="TheDiscDB lookup and contribute export")
app.add_typer(discdb_app, name="discdb")
# No name: flatten so the command is `ripknife youtube URL`, not a nested group.
app.add_typer(youtube_app)
console = Console(stderr=True)


def _format_cli_partial(result: TvRipResult) -> str:
    failed = ", ".join(f"slot {f.slot} ({f.episode})" for f in result.stats.failed_slots)
    ok = ", ".join(result.stats.episodes_written) or "none"
    return f"failed {failed}; episodes ok: {ok}"


def _load(path: Path) -> TvDiscManifest | MovieManifest:
    if not path.is_file():
        raise typer.BadParameter(f"Config not found: {path}")
    try:
        return load_manifest(path)
    except ValidationError as exc:
        console.print("[red]Validation failed:[/red]")
        console.print(exc)
        raise typer.Exit(code=1) from exc


@app.command()
def validate(
    config: Annotated[Path, typer.Argument(help="Path to YAML manifest")],
    with_scan: Annotated[
        bool,
        typer.Option(
            "--with-scan",
            help="Scan inserted disc and verify makemkv_title indices against scan",
        ),
    ] = False,
    scan_json: Annotated[
        Optional[Path],
        typer.Option(
            "--scan-json",
            help="Validate titles against saved scan JSON (from scan --json)",
        ),
    ] = None,
) -> None:
    """Validate a YAML manifest without touching the drive (unless --with-scan)."""
    manifest = _load(config)
    console.print(f"[green]OK[/green] {config} ({manifest.kind})")
    if isinstance(manifest, TvDiscManifest):
        console.print(f"  {manifest.meta.show} S{manifest.meta.season}: {len(manifest.tracks)} tracks")
        if manifest.skips:
            console.print(f"  skips: {len(manifest.skips)} documented")
    else:
        console.print(f"  {manifest.meta.title}")

    scan_data: dict | None = None
    if scan_json is not None:
        if not scan_json.is_file():
            console.print(f"[red]Scan JSON not found:[/red] {scan_json}")
            raise typer.Exit(code=1)
        scan_data = json.loads(scan_json.read_text(encoding="utf-8"))
    elif with_scan:
        device = manifest.meta.device
        minlength = manifest.meta.minlength
        setup_scan_logger(config, console=True)
        console.print(f"Scanning {device} (--minlength={minlength}) for title validation...")
        try:
            result = scan(device, minlength)
        except Exception as exc:
            log_exception(exc, user_message=str(exc))
            console.print(f"[red]Scan failed:[/red] {exc}")
            raise typer.Exit(code=1) from exc
        scan_data = scan_to_json(result)

    if scan_data is not None:
        issues = validate_manifest_titles(manifest, scan_data)
        errors = [i for i in issues if i.level == "error"]
        warnings = [i for i in issues if i.level == "warn"]
        if warnings:
            for w in warnings:
                console.print(f"[yellow]WARNING:[/yellow] {w.message}")
        if errors:
            console.print("[red]Title validation failed:[/red]")
            console.print(format_title_issues(errors))
            raise typer.Exit(code=1)
        console.print("[green]Title validation OK[/green] against scan")


def _print_scan_table(result, minlength: int) -> None:
    titles = titles_from_scan_result(result)
    hints = scan_title_hints(titles, minlength=minlength)
    table = Table("Idx", "Duration", "Size", "Name", "Notes")
    for t in sorted(result.titles.values(), key=lambda x: x.index):
        size_gb = f"{t.size_bytes / (1024**3):.2f} GB" if t.size_bytes else ""
        note = hints.get(t.index, "")
        log_scan("%s  %s  %s  %s  %s", t.index, t.duration, size_gb, t.name, note)
        table.add_row(str(t.index), t.duration, size_gb, t.name, note)
    log_scan("(full makemkv output in debug.log)")
    console.print(table)


@app.command("scan-device")
def scan_device_cmd(
    as_json: Annotated[bool, typer.Option("--json", help="Emit JSON scan summary")] = False,
    device: Annotated[
        Optional[str],
        typer.Option("--device", help="MakeMKV device (default: env or dev:/dev/sr0)"),
    ] = None,
    minlength: Annotated[
        int,
        typer.Option("--minlength", help="Minimum title length in seconds"),
    ] = 300,
) -> None:
    """Scan the inserted disc without a manifest."""
    target = device or os.environ.get("RIPKNIFE_DEVICE", "dev:/dev/sr0")
    setup_scan_logger(None, console=not as_json)
    log_scan("Scanning %s (--minlength=%s)...", target, minlength)
    if not as_json:
        console.print(f"Scanning {target} (--minlength={minlength})...")
    try:
        result = scan(target, minlength)
    except Exception as exc:
        log_exception(exc, user_message=str(exc))
        console.print(f"[red]Scan failed:[/red] {exc}")
        raise typer.Exit(code=1) from exc
    warn_title_count_explosion(len(result.titles))
    if as_json:
        typer.echo(json.dumps(scan_to_json(result), indent=2))
        return
    disc_name = result.disc_name or "(unknown)"
    log_scan("Disc: %s", disc_name)
    console.print(f"Disc: {disc_name}")
    if result.warnings:
        for w in result.warnings:
            log_scan("WARNING: %s", w)
            console.print(f"[yellow]WARNING:[/yellow] {w}")
    from ripknife.title_verify import analyze_obfuscation, titles_from_scan_result

    obf = analyze_obfuscation(titles_from_scan_result(result))
    if obf.detected:
        msg = (
            f"Obfuscated disc: {obf.duplicate_count} duplicate playlists at "
            f"{obf.dominant_duration_sec}s; recommended title {obf.recommended_title}; "
            f"decoys: {sorted(obf.decoy_indices) or 'none'}"
        )
        log_scan(msg)
        console.print(f"[yellow]{msg}[/yellow]")
    _print_scan_table(result, minlength)


@app.command()
def scan_cmd(
    config: Annotated[Path, typer.Argument(help="Path to YAML manifest")],
    as_json: Annotated[bool, typer.Option("--json", help="Emit JSON scan summary")] = False,
) -> None:
    """Scan the inserted disc using manifest minlength/device."""
    manifest = _load(config)
    device = manifest.meta.device
    minlength = manifest.meta.minlength
    setup_scan_logger(config, console=not as_json)
    log_scan("Scanning %s (--minlength=%s)...", device, minlength)
    if not as_json:
        console.print(f"Scanning {device} (--minlength={minlength})...")
    try:
        result = scan(device, minlength)
    except Exception as exc:
        log_exception(exc, user_message=str(exc))
        console.print(f"[red]Scan failed:[/red] {exc}")
        raise typer.Exit(code=1) from exc
    warn_title_count_explosion(len(result.titles))
    if as_json:
        typer.echo(json.dumps(scan_to_json(result), indent=2))
        return
    disc_name = result.disc_name or "(unknown)"
    log_scan("Disc: %s", disc_name)
    console.print(f"Disc: {disc_name}")
    if result.warnings:
        for w in result.warnings:
            log_scan("WARNING: %s", w)
            console.print(f"[yellow]WARNING:[/yellow] {w}")
    from ripknife.title_verify import analyze_obfuscation, titles_from_scan_result

    obf = analyze_obfuscation(titles_from_scan_result(result))
    if obf.detected:
        msg = (
            f"Obfuscated disc: {obf.duplicate_count} duplicate playlists at "
            f"{obf.dominant_duration_sec}s; recommended title {obf.recommended_title}; "
            f"decoys: {sorted(obf.decoy_indices) or 'none'}"
        )
        log_scan(msg)
        console.print(f"[yellow]{msg}[/yellow]")
    _print_scan_table(result, minlength)


@app.command()
def preview(
    title: Annotated[int, typer.Option("--title", help="MakeMKV title index to preview")],
    seconds: Annotated[
        int,
        typer.Option("--seconds", help="Sample length after offset (default 45)"),
    ] = 45,
    offset: Annotated[
        int,
        typer.Option("--offset", help="Skip into title before sampling (skip FBI loops)"),
    ] = 60,
    device: Annotated[
        Optional[str],
        typer.Option("--device", help="MakeMKV device (default: env or dev:/dev/sr0)"),
    ] = None,
    minlength: Annotated[
        int,
        typer.Option("--minlength", help="MakeMKV minlength (match scan/rip)"),
    ] = 300,
    chapter: Annotated[
        Optional[int],
        typer.Option(
            "--chapter",
            help="Rip only this chapter first (DVD manual mode, e.g. 2 to skip FBI ch1)",
        ),
    ] = None,
    chapter_end: Annotated[
        Optional[int],
        typer.Option("--chapter-end", help="Chapter range end (with --chapter)"),
    ] = None,
    scan_json: Annotated[
        Optional[Path],
        typer.Option("--scan-json", help="Scan JSON for duration context"),
    ] = None,
    config: Annotated[
        Optional[Path],
        typer.Option("--config", help="Manifest YAML (uses its device/minlength)"),
    ] = None,
    keep: Annotated[
        bool,
        typer.Option("--keep", help="Keep sample MKV in staging after check"),
    ] = False,
) -> None:
    """Rip a short title slice and verify it looks like real content (not FBI/menu)."""
    target_device = device or os.environ.get("RIPKNIFE_DEVICE", "dev:/dev/sr0")
    target_minlength = minlength
    scan_data: dict | None = None
    if config is not None:
        manifest = _load(config)
        target_device = manifest.meta.device
        target_minlength = manifest.meta.minlength
    if scan_json is not None:
        if not scan_json.is_file():
            console.print(f"[red]Scan JSON not found:[/red] {scan_json}")
            raise typer.Exit(code=1)
        scan_data = json.loads(scan_json.read_text(encoding="utf-8"))

    setup_scan_logger(config, console=True)
    console.print(
        f"Preview title {title} on {target_device} "
        f"(offset={offset}s, sample={seconds}s"
        + (f", chapter={chapter}" if chapter is not None else "")
        + ")..."
    )
    try:
        if scan_data is None and config is not None and scan_json is None:
            result = scan_and_preview(
                target_device,
                title,
                seconds=seconds,
                offset=offset,
                minlength=target_minlength,
                chapter=chapter,
                chapter_end=chapter_end,
                keep=keep,
            )
        else:
            result = preview_title(
                target_device,
                title,
                seconds=seconds,
                offset=offset,
                minlength=target_minlength,
                chapter=chapter,
                chapter_end=chapter_end,
                scan_data=scan_data,
                keep=keep,
            )
    except Exception as exc:
        log_exception(exc, user_message=str(exc))
        console.print(f"[red]Preview failed:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    if result.duration_sec is not None:
        console.print(f"  sample duration: {result.duration_sec}s")
    if result.black_ratio is not None:
        console.print(f"  black/static ratio: {result.black_ratio:.0%}")
    if result.silence_ratio is not None:
        console.print(f"  silence ratio: {result.silence_ratio:.0%}")
    if result.sample_path is not None:
        console.print(f"  kept sample: {result.sample_path}")

    if result.ok:
        console.print("[green]PASS[/green] — sample looks like real content")
        return
    console.print("[red]FAIL[/red] — sample verification failed:")
    for reason in result.reasons:
        console.print(f"  - {reason}")
    raise typer.Exit(code=1)


@app.command("rip")
def rip_cmd(
    config: Annotated[Path, typer.Argument(help="Path to YAML manifest")],
    dry_run: Annotated[bool, typer.Option("--dry-run", help="Print plan only")] = False,
    start_at: Annotated[
        Optional[int],
        typer.Option("--start-at", help="Resume from episode slot (tv_disc)"),
    ] = None,
    on_stall: Annotated[
        Optional[str],
        typer.Option(
            "--on-stall",
            help="On rip stall: exit (kill makemkv) or warn (default: manifest/env)",
        ),
    ] = None,
    retry: Annotated[
        Optional[int],
        typer.Option(
            "--retry",
            help=(
                "Retries after first failure before user intervention "
                "(default: 3 = 4 total attempts; then eject + exit)"
            ),
        ),
    ] = None,
    retry_delay: Annotated[
        Optional[float],
        typer.Option(
            "--retry-delay",
            help="Seconds to wait before retry (default: 30)",
        ),
    ] = None,
    sample_verify: Annotated[
        bool,
        typer.Option(
            "--sample-verify",
            help="Pre-rip 45s sample per title (slow; off by default)",
        ),
    ] = False,
    sample_seconds: Annotated[
        int,
        typer.Option("--sample-seconds", help="With --sample-verify: sample length"),
    ] = 45,
    sample_offset: Annotated[
        int,
        typer.Option("--sample-offset", help="With --sample-verify: skip into title"),
    ] = 60,
) -> None:
    """Rip a disc from a validated manifest."""
    manifest = _load(config)
    start = start_at
    if start is None and os.environ.get("RIPKNIFE_START_AT"):
        start = int(os.environ["RIPKNIFE_START_AT"])
    if on_stall is not None and on_stall not in ("exit", "warn"):
        console.print("[red]--on-stall must be 'exit' or 'warn'[/red]")
        raise typer.Exit(code=1)
    if retry is not None and retry < 0:
        console.print("[red]--retry must be >= 0[/red]")
        raise typer.Exit(code=1)
    if retry_delay is not None and retry_delay < 0:
        console.print("[red]--retry-delay must be >= 0[/red]")
        raise typer.Exit(code=1)

    setup_session_logger(config)

    try:
        if isinstance(manifest, TvDiscManifest):
            result = rip_tv_disc(
                manifest,
                dry_run=dry_run,
                start_at=start,
                on_stall=on_stall,
                retry=retry,
                retry_delay=retry_delay,
                sample_verify=sample_verify,
                sample_seconds=sample_seconds,
                sample_offset=sample_offset,
            )
            if dry_run:
                table = Table("Slot", "Action", "Title", "Output", "Skip")
                for item in result.plan:
                    table.add_row(
                        str(item.slot),
                        item.action,
                        str(item.makemkv_title),
                        item.output.name,
                        "yes" if item.skip else "",
                    )
                console.print(table)
            elif result.stats.failed_slots:
                console.print(f"[red]Partial rip:[/red] {_format_cli_partial(result)}")
                raise typer.Exit(code=1)
        else:
            rip_movie(
                manifest,
                dry_run=dry_run,
                on_stall=on_stall,
                retry=retry,
                retry_delay=retry_delay,
                sample_verify=sample_verify,
                sample_seconds=sample_seconds,
                sample_offset=sample_offset,
            )
    except (MakeMkvError, RuntimeError, OSError) as exc:
        log_exception(exc, user_message=str(exc))
        console.print(f"[red]Rip failed:[/red] {exc}")
        from ripknife.retry import is_disc_retry_exhaustion_failure

        if is_disc_retry_exhaustion_failure(exc):
            console.print(
                "[yellow]User intervention required:[/yellow] "
                "disc was ejected after retries — clean/re-seat, re-insert, then re-run the rip "
                "(TV: --start-at N to resume)."
            )
        raise typer.Exit(code=1) from exc


@app.command("check-drive")
def check_drive_cmd(
    device: Annotated[
        Optional[str],
        typer.Option("--device", help="MakeMKV device (default: env or dev:/dev/sr0)"),
    ] = None,
    require: Annotated[
        bool,
        typer.Option(
            "--require",
            help="Exit 1 when a disc is loaded but LibreDrive is not detected",
        ),
    ] = False,
    timeout: Annotated[
        int,
        typer.Option("--timeout", help="makemkv info timeout in seconds"),
    ] = 60,
) -> None:
    """Check optical drive and LibreDrive status (insert disc to verify LibreDrive)."""
    target = device or os.environ.get("RIPKNIFE_DEVICE", "dev:/dev/sr0")
    setup_scan_logger(None, console=True)
    try:
        status = check_libredrive(target, timeout_sec=timeout)
    except Exception as exc:
        log_exception(exc, user_message=str(exc))
        console.print(f"[red]Drive check failed:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    text = format_libredrive_status(status)
    console.print(text)
    if status.enabled is True:
        console.print("[green]LibreDrive OK[/green]")
    elif status.state == "no_disc":
        console.print("[dim]Insert a disc to verify LibreDrive[/dim]")
    elif status.enabled is False:
        console.print("[yellow]WARNING:[/yellow] LibreDrive not detected")
        if require:
            raise typer.Exit(code=1)
    elif status.state == "error":
        console.print(f"[red]Error:[/red] {status.message}")
        raise typer.Exit(code=1)


@app.command("identify")
def identify_cmd(
    device: Annotated[
        Optional[str],
        typer.Option("--device", help="MakeMKV device (default: env or dev:/dev/sr0)"),
    ] = None,
    minlength: Annotated[
        int,
        typer.Option("--minlength", help="Minimum title length in seconds"),
    ] = 300,
    scan_json: Annotated[
        Optional[Path],
        typer.Option("--scan-json", help="Use existing scan JSON instead of scanning"),
    ] = None,
    as_json: Annotated[bool, typer.Option("--json", help="Emit identification JSON")] = False,
    no_mount: Annotated[
        bool,
        typer.Option("--no-mount", help="Skip Blu-ray bdmt mount/parse"),
    ] = False,
    no_lookup: Annotated[
        bool,
        typer.Option("--no-lookup", help="Skip TMDb/OMDb runtime lookup"),
    ] = False,
) -> None:
    """Identify a disc: bdmt XML title + runtime DB candidates for generic labels."""
    from ripknife.identify import gather_identification_hints
    from ripknife.makemkv import scan, scan_to_json

    target = device or os.environ.get("RIPKNIFE_DEVICE", "dev:/dev/sr0")
    if scan_json is not None:
        if not scan_json.is_file():
            console.print(f"[red]Scan JSON not found:[/red] {scan_json}")
            raise typer.Exit(code=1)
        scan_data = json.loads(scan_json.read_text(encoding="utf-8"))
    else:
        try:
            scan_data = scan_to_json(scan(target, minlength))
        except Exception as exc:
            console.print(f"[red]Scan failed:[/red] {exc}")
            raise typer.Exit(code=1) from exc

    hints = gather_identification_hints(
        scan_data,
        device=None if no_mount else target,
        try_bluray_mount=not no_mount,
        try_runtime_lookup=not no_lookup,
    )
    payload = {
        "disc_name": scan_data.get("disc_name"),
        "identification": hints.to_dict(),
        "best_title": hints.best_title(),
    }
    if as_json:
        typer.echo(json.dumps(payload, indent=2))
        return
    console.print(f"Disc label: {scan_data.get('disc_name') or '(unknown)'}")
    console.print(f"Generic label: {hints.is_generic_label}")
    if hints.fingerprint_title:
        console.print(f"[green]Fingerprint:[/green] {hints.fingerprint_title}")
    if hints.ambiguous:
        console.print(f"[red]MAP_AMBIGUOUS:[/red] {hints.ambiguous_reason}")
    if hints.feature_duration_sec:
        console.print(f"Feature duration: {hints.feature_duration_sec}s")
    if hints.bluray_title:
        console.print(f"[green]Blu-ray bdmt title:[/green] {hints.bluray_title}")
    if hints.candidates:
        console.print("Runtime candidates:")
        for c in hints.candidates:
            console.print(f"  - {c.display()} [{c.source}]")
    if hints.best_title():
        console.print(f"[bold]Best guess:[/bold] {hints.best_title()}")
    for note in hints.notes:
        console.print(f"[dim]{note}[/dim]")


@app.command()
def plexmatch(
    show_dir: Annotated[
        Path,
        typer.Argument(help="Plex show folder (writes .plexmatch here)"),
    ],
    title: Annotated[str, typer.Option("--title", help="Show title hint")],
    year: Annotated[
        Optional[int],
        typer.Option("--year", help="Series year hint (optional)"),
    ] = None,
) -> None:
    """Write a local-only .plexmatch (title/year, no TVDB/TMDB IDs)."""
    from ripknife.plexmatch import write_local_plexmatch

    path = write_local_plexmatch(show_dir, title=title, year=year)
    console.print(f"[green]OK[/green] {path}")


@makemkv_app.command("check")
def makemkv_check() -> None:
    """Print installed vs latest MakeMKV. Exit 2 when behind."""
    from ripknife.makemkv_update import installed_version, latest_version
    from ripknife.paths import MAKEMKV_BIN

    current = installed_version()
    try:
        latest = latest_version()
    except (OSError, TimeoutError, ValueError, TypeError):
        latest = None
    console.print(f"binary  {MAKEMKV_BIN}")
    console.print(f"installed  {current or 'missing'}")
    console.print(f"latest     {latest or 'unknown'}")
    if current is None:
        raise typer.Exit(code=1)
    if latest is None:
        raise typer.Exit(code=1)
    if current != latest:
        console.print("[yellow]behind[/yellow]")
        raise typer.Exit(code=2)
    console.print("[green]up to date[/green]")


@makemkv_app.command("update")
def makemkv_update_cmd(
    source: Annotated[
        Optional[Path],
        typer.Option("--from", help="makemkvcon binary to install into ~/.local/bin"),
    ] = None,
) -> None:
    """Replace ~/.local/bin/makemkvcon. Refuses while makemkvcon is running."""
    from ripknife.makemkv_update import install_binary, latest_version
    from ripknife.paths import MAKEMKV_BIN

    if source is None:
        try:
            listed = latest_version() or "unknown"
        except (OSError, TimeoutError, ValueError, TypeError):
            listed = "unknown"
        console.print("Pass --from /path/to/makemkvcon (AUR pkg usr/bin/makemkvcon).")
        console.print(f"Latest listed: {listed}")
        raise typer.Exit(code=1)
    try:
        install_binary(source, MAKEMKV_BIN)
    except (OSError, RuntimeError) as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    console.print(f"[green]OK[/green] {MAKEMKV_BIN}")


@discdb_app.command("lookup")
def discdb_lookup(
    content_hash: Annotated[
        Optional[str],
        typer.Option("--hash", help="TheDiscDB ContentHash (MD5 of m2ts sizes)"),
    ] = None,
    mount: Annotated[
        Optional[Path],
        typer.Option("--mount", help="Disc root with BDMV/STREAM (default: auto)"),
    ] = None,
) -> None:
    """Look up a disc. Exit 2 if not in TheDiscDB (writes a contribute bundle)."""
    from ripknife import discdb
    from ripknife.paths import ROOT

    disc_hash = (content_hash or "").strip().upper()
    if not disc_hash:
        root = mount or discdb.disc_mount_root()
        if root is None:
            console.print("No disc mount and no --hash.")
            raise typer.Exit(code=1)
        disc_hash = discdb.content_hash_from_root(root) or ""
        console.print(f"mount  {root}")
    if not disc_hash:
        console.print("Could not hash the disc (no STREAM/VIDEO_TS).")
        raise typer.Exit(code=1)
    console.print(f"hash   {disc_hash}")
    data = discdb.query_api(disc_hash)
    found = discdb.find_disc(data, disc_hash) if data else None
    if not found:
        bundle = discdb.write_contribute_bundle(
            ROOT / "staging" / "discdb-pending",
            disc_id=disc_hash[:12],
            content_hash=disc_hash,
            titles=[],
        )
        console.print("[yellow]not in TheDiscDB[/yellow]")
        console.print(f"bundle {bundle}")
        console.print(f"submit {discdb.CONTRIBUTE_URL}")
        raise typer.Exit(code=2)
    node = found["node"]
    rel = found["release"]
    console.print(f"match  {node.get('title')} ({node.get('year')}) {node.get('type')}")
    console.print(f"release {rel.get('title') or rel.get('slug')}")
    mapped = [t for t in (found["disc"].get("titles") or []) if t.get("item")]
    for row in mapped:
        item = row["item"]
        console.print(
            f"  {row.get('sourceFile')}  s{item.get('season')}e{item.get('episode')}  {item.get('title')}"
        )


@discdb_app.command("library")
def discdb_library(
    shows: Annotated[
        Optional[Path],
        typer.Option("--shows", help="TV library root (default RIPKNIFE_SHOWS_NAS)"),
    ] = None,
) -> None:
    """Compare local show folders to TheDiscDB series titles."""
    from ripknife import discdb
    from ripknife.paths import SHOWS_NAS

    root = shows or SHOWS_NAS
    if not root.is_dir():
        console.print(f"no library at {root}")
        raise typer.Exit(code=1)
    missing = 0
    for path in sorted(p for p in root.iterdir() if p.is_dir() and not p.name.startswith(".")):
        hits = discdb.search_title(path.name)
        if hits:
            console.print(f"IN       {path.name}  ({hits[0].get('title')} {hits[0].get('year')})")
        else:
            missing += 1
            console.print(f"MISSING  {path.name}")
    if missing:
        console.print(f"\n{missing} show(s) have no DiscDB title hit. Contribute: {discdb.CONTRIBUTE_URL}")
        raise typer.Exit(code=2)


@discdb_app.command("contribute")
def discdb_contribute(
    disc_id: Annotated[str, typer.Argument(help="staging disc id (scan stem)")],
) -> None:
    """Write a local DiscDB bundle for a scanned disc. Does not upload."""
    from ripknife import discdb
    from ripknife.paths import ROOT, STAGING_ROOT

    scan_json = STAGING_ROOT / "pending" / f"{disc_id}.scan.json"
    if not scan_json.is_file():
        console.print(f"no scan {scan_json}")
        raise typer.Exit(code=1)
    data = json.loads(scan_json.read_text(encoding="utf-8"))
    mount = discdb.disc_mount_root(str(data.get("disc_name") or ""))
    disc_hash = discdb.content_hash_from_root(mount) if mount else ""
    path = discdb.write_contribute_bundle(
        ROOT / "staging" / "discdb-pending",
        disc_id=disc_id,
        content_hash=disc_hash or "",
        titles=list(data.get("titles") or []),
    )
    console.print(f"bundle {path}")
    console.print(f"submit {discdb.CONTRIBUTE_URL}  (Chrome/Edge, GitHub login, no video)")


CUEHASH_GIT = "https://github.com/DataKnifeAI/cuehash.git"


@discdb_app.command("pull")
def discdb_pull(
    dest: Annotated[
        Optional[Path],
        typer.Option("--dest", help="Checkout path (default: sibling cuehash or RIPKNIFE_CUEHASH)"),
    ] = None,
) -> None:
    """Clone or fast-forward DataKnifeAI/cuehash. Does not upload."""
    import os
    import subprocess

    from ripknife.paths import config_search_dirs

    target = dest
    if target is None:
        raw = str(os.environ.get("RIPKNIFE_CUEHASH") or "").strip()
        target = Path(raw) if raw else None
    if target is None:
        dirs = config_search_dirs()
        target = (dirs[0].parent / "cuehash") if dirs else Path.home() / ".local/share/cuehash"
    if (target / ".git").is_dir():
        proc = subprocess.run(["git", "-C", str(target), "pull", "--ff-only"], check=False)
        if proc.returncode != 0:
            raise typer.Exit(code=1)
    else:
        proc = subprocess.run(["git", "clone", "--depth", "1", CUEHASH_GIT, str(target)], check=False)
        if proc.returncode != 0:
            raise typer.Exit(code=1)
    console.print(f"cuehash {target / 'discs'}")


def main() -> None:
    configure_process_tmp()
    app()


if __name__ == "__main__":
    main()
