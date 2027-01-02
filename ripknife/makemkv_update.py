"""Check and install the MakeMKV CLI ripknife runs (``~/.local/bin/makemkvcon``)."""

from __future__ import annotations

import re
import shutil
import urllib.request
from pathlib import Path

from ripknife.paths import MAKEMKV_BIN
from ripknife.recover import makemkvcon_pids

HISTORY_URL = "https://www.makemkv.com/download/history"
_INSTALLED_RE = re.compile(r"MakeMKV v(\d+\.\d+\.\d+)")
_LATEST_RE = re.compile(r"MakeMKV v(\d+\.\d+\.\d+)\s*\(")


def parse_installed_version(banner: str) -> str | None:
    match = _INSTALLED_RE.search(banner)
    return match.group(1) if match else None


def parse_latest_version(html: str) -> str | None:
    match = _LATEST_RE.search(html)
    return match.group(1) if match else None


def installed_version(bin_path: Path | None = None) -> str | None:
    path = bin_path or MAKEMKV_BIN
    if not path.is_file():
        return None
    try:
        data = path.read_bytes()
    except OSError:
        return None
    text = data.replace(b"\x00", b" ").decode("latin-1", errors="replace")
    return parse_installed_version(text)


def latest_version(url: str = HISTORY_URL) -> str | None:
    try:
        with urllib.request.urlopen(url, timeout=30) as resp:
            html = resp.read().decode("utf-8", errors="replace")
    except (OSError, TimeoutError, ValueError, TypeError):
        return None
    return parse_latest_version(html)


def install_binary(src: Path, dest: Path) -> None:
    pids = makemkvcon_pids()
    if pids:
        listed = ", ".join(str(p) for p in pids)
        raise RuntimeError(f"makemkvcon is running (pids {listed})")
    if not src.is_file():
        raise FileNotFoundError(src)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".new")
    shutil.copy2(src, tmp)
    tmp.chmod(0o755)
    tmp.replace(dest)
