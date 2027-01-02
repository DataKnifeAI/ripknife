"""Check / update the MakeMKV binary ripknife actually runs."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from ripknife.cli import app

runner = CliRunner()


def test_installed_version_reads_binary_without_strings(tmp_path: Path) -> None:
    from ripknife.makemkv_update import installed_version

    fake = tmp_path / "makemkvcon"
    fake.write_bytes(b"junk\x00MakeMKV v2.1.0 linux(x64-release)\x00more")
    assert installed_version(fake) == "2.1.0"


def test_parse_installed_version_from_robot_banner() -> None:
    from ripknife.makemkv_update import parse_installed_version

    banner = 'MSG:1005,0,1,"MakeMKV v2.1.0 linux(x64-release) started","%1 started","MakeMKV v2.1.0 linux(x64-release)"\n'
    assert parse_installed_version(banner) == "2.1.0"


def test_parse_latest_version_from_history() -> None:
    from ripknife.makemkv_update import parse_latest_version

    html = "<h2>Revision history</h2>\n<ul>\n<li>MakeMKV v2.1.0 (8.12.2026)</li>\n<li>MakeMKV v2.0.0 (20.9.2026)</li>\n"
    assert parse_latest_version(html) == "2.1.0"


def test_latest_version_returns_none_on_network_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ripknife import makemkv_update

    def boom(_url: str, timeout: int = 30):  # noqa: ARG001
        raise OSError("offline")

    monkeypatch.setattr(makemkv_update.urllib.request, "urlopen", boom)
    assert makemkv_update.latest_version() is None
    from ripknife import makemkv_update

    monkeypatch.setattr(makemkv_update, "installed_version", lambda: "1.18.4")
    monkeypatch.setattr(makemkv_update, "latest_version", lambda: "2.1.0")
    result = runner.invoke(app, ["makemkv", "check"])
    assert result.exit_code == 2
    assert "1.18.4" in result.output
    assert "2.1.0" in result.output


def test_update_refuses_while_makemkvcon_running(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from ripknife import makemkv_update

    monkeypatch.setattr(makemkv_update, "makemkvcon_pids", lambda: [99])
    dest = tmp_path / "makemkvcon"
    dest.write_bytes(b"old")
    monkeypatch.setattr(makemkv_update, "MAKEMKV_BIN", dest)
    with pytest.raises(RuntimeError, match="makemkvcon is running"):
        makemkv_update.install_binary(tmp_path / "new", dest)


def test_install_binary_replaces_dest(tmp_path: Path) -> None:
    from ripknife.makemkv_update import install_binary

    src = tmp_path / "src"
    src.write_bytes(b"newbin")
    dest = tmp_path / "bin" / "makemkvcon"
    dest.parent.mkdir()
    dest.write_bytes(b"old")
    install_binary(src, dest)
    assert dest.read_bytes() == b"newbin"
