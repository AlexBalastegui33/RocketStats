"""Unit tests for the portable RocketStatsInstaller / Updater engine."""

from __future__ import annotations

import sys
import zipfile
from pathlib import Path

import pytest

from installer.updater_core import (
    ReleaseAsset,
    ReleaseInfo,
    apply_zip_update,
    choose_update_plan,
    is_protected_user_path,
    parse_runtime_version,
    read_installed_info,
)
from src.config import default_app_data_dir


def test_portable_default_app_data_dir_when_frozen(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fake_exe = tmp_path / "MyPortableFolder" / "RocketStats.exe"
    fake_exe.parent.mkdir(parents=True)
    fake_exe.write_bytes(b"")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(fake_exe))

    assert default_app_data_dir() == fake_exe.parent.resolve()


def test_is_protected_user_path_blocks_user_data_and_traversal() -> None:
    assert is_protected_user_path(Path("data/tracker.db")) is True
    assert is_protected_user_path(Path("data/tracker.db-wal")) is True
    assert is_protected_user_path(Path("logs/rocketstats.log")) is True
    assert is_protected_user_path(Path("config.json")) is True
    assert is_protected_user_path(Path("RocketStatsInstaller.exe")) is True
    assert is_protected_user_path(Path("../evil.txt")) is True

    assert is_protected_user_path(Path("RocketStats.exe")) is False
    assert is_protected_user_path(Path("src/main.py")) is False
    assert is_protected_user_path(Path("_internal/python314.dll")) is False
    assert is_protected_user_path(Path("README.md")) is False


def test_fresh_install_and_update_never_touch_user_data(tmp_path: Path) -> None:
    install_dir = tmp_path / "PortableApp"

    # Build a full ZIP that even tries to smuggle data/tracker.db and config.json!
    full_zip = tmp_path / "RocketStats.zip"
    with zipfile.ZipFile(full_zip, "w") as zf:
        zf.writestr("RocketStats/RocketStats.exe", "EXE_V1")
        zf.writestr("RocketStats/_internal/runtime.dll", "DLL_V1")
        zf.writestr("RocketStats/src/main.py", "VERSION = '1.0.0'\n")
        zf.writestr("RocketStats/assets/ranks/thresholds.json", '{"11": []}')
        zf.writestr("RocketStats/assets/ranks/18.png", "PNG_V1")
        zf.writestr("RocketStats/README.md", "# v1\n")
        # Attempted smuggled user data MUST be skipped by updater_core!
        zf.writestr("RocketStats/data/tracker.db", "POISON_DB")
        zf.writestr("RocketStats/config.json", '{"poison": true}')
        zf.writestr("RocketStats/logs/rocketstats.log", "POISON_LOG")

    # 1) Fresh install
    assert read_installed_info(install_dir) is None
    apply_zip_update(
        full_zip,
        install_dir,
        mode="full",
        release_tag="v1.0.0",
        runtime_version="1",
    )

    assert (install_dir / "RocketStats.exe").read_text() == "EXE_V1"
    assert (install_dir / "_internal" / "runtime.dll").read_text() == "DLL_V1"
    assert (install_dir / "src" / "main.py").read_text() == "VERSION = '1.0.0'\n"
    assert (install_dir / "assets" / "ranks" / "thresholds.json").read_text() == '{"11": []}'
    assert (install_dir / "assets" / "ranks" / "18.png").read_text() == "PNG_V1"
    # Fresh install MUST NOT create data/, logs/, or config.json!
    assert not (install_dir / "data").exists()
    assert not (install_dir / "logs").exists()
    assert not (install_dir / "config.json").exists()

    installed = read_installed_info(install_dir)
    assert installed is not None
    assert installed.version == "v1.0.0"
    assert installed.runtime_version == "1"
    assert installed.has_runtime is True

    # Simulate user running the app and creating their personal DB, config, and logs.
    (install_dir / "data").mkdir()
    (install_dir / "data" / "tracker.db").write_text("USER_MATCHES_SQLITE", encoding="utf-8")
    (install_dir / "logs").mkdir()
    (install_dir / "logs" / "rocketstats.log").write_text("USER_LOGS", encoding="utf-8")
    (install_dir / "config.json").write_text('{"local_player_name": "Amigo"}', encoding="utf-8")

    # 2) Fast src-only update to v1.0.1 (same runtime_version='1')
    src_zip = tmp_path / "RocketStats-src.zip"
    with zipfile.ZipFile(src_zip, "w") as zf:
        zf.writestr("src/main.py", "VERSION = '1.0.1'\n")
        zf.writestr("src/new_feature.py", "X = 42\n")
        zf.writestr("assets/ranks/thresholds.json", '{"11": [1, 2, 3]}')
        zf.writestr("assets/ranks/18.png", "PNG_V2")
        zf.writestr("data/tracker.db", "OVERWRITE_ATTEMPT")
        zf.writestr("config.json", "{}")

    apply_zip_update(
        src_zip,
        install_dir,
        mode="src_only",
        release_tag="v1.0.1",
        runtime_version="1",
    )

    # Code updated, runtime untouched, user data 100% preserved!
    assert (install_dir / "src" / "main.py").read_text() == "VERSION = '1.0.1'\n"
    assert (install_dir / "src" / "new_feature.py").exists()
    assert (install_dir / "assets" / "ranks" / "thresholds.json").read_text() == '{"11": [1, 2, 3]}'
    assert (install_dir / "assets" / "ranks" / "18.png").read_text() == "PNG_V2"
    assert (install_dir / "RocketStats.exe").read_text() == "EXE_V1"
    assert (install_dir / "data" / "tracker.db").read_text() == "USER_MATCHES_SQLITE"
    assert (install_dir / "logs" / "rocketstats.log").read_text() == "USER_LOGS"
    assert (install_dir / "config.json").read_text() == '{"local_player_name": "Amigo"}'

    updated_info = read_installed_info(install_dir)
    assert updated_info is not None
    assert updated_info.version == "v1.0.1"


def test_choose_update_plan_selects_src_only_when_runtime_matches() -> None:
    full_asset = ReleaseAsset("RocketStats.zip", "https://example/full.zip", "", 48_000_000)
    src_asset = ReleaseAsset("RocketStats-src.zip", "https://example/src.zip", "", 55_000)
    rel = ReleaseInfo(
        tag_name="v1.1.0",
        name="v1.1.0",
        body="Notes\n<!-- runtime_version:1 -->",
        runtime_version=parse_runtime_version("Notes\n<!-- runtime_version:1 -->"),
        full_zip=full_asset,
        src_zip=src_asset,
    )

    # Fresh install -> full
    plan_fresh = choose_update_plan(None, rel)
    assert plan_fresh.mode == "full"
    assert plan_fresh.asset == full_asset

    # Existing install with matching runtime -> fast src_only (~55 KB)
    from installer.updater_core import InstalledInfo

    inst_same = InstalledInfo(version="v1.0.0", runtime_version="1", has_runtime=True)
    plan_fast = choose_update_plan(inst_same, rel)
    assert plan_fast.mode == "src_only"
    assert plan_fast.asset == src_asset

    # Existing install with older runtime -> full upgrade
    inst_old = InstalledInfo(version="v0.9.0", runtime_version="0", has_runtime=True)
    plan_upgrade = choose_update_plan(inst_old, rel)
    assert plan_upgrade.mode == "full"
    assert plan_upgrade.asset == full_asset


def test_update_checker_version_comparison_and_local_installer(tmp_path: Path) -> None:
    from src.system.update_checker import (
        find_local_installer,
        get_installed_version,
        is_newer_version,
    )

    assert is_newer_version("v0.1", "v0.2") is True
    assert is_newer_version("v0.1", "v0.1.1") is True
    assert is_newer_version("v0.1", "v0.1") is False
    assert is_newer_version("v0.2", "v0.1") is False
    assert is_newer_version("v1.0", "v1.0.0") is False

    app_dir = tmp_path / "RocketStats"
    app_dir.mkdir()
    (app_dir / "version.json").write_text('{"version": "v0.1"}\n', encoding="utf-8")
    assert get_installed_version(app_dir) == "v0.1"
    assert find_local_installer(app_dir) is None

    installer_exe = app_dir / "RocketStatsInstaller.exe"
    installer_exe.write_bytes(b"")
    assert find_local_installer(app_dir) == installer_exe


def test_installer_cli_args_support_auto_update_and_install_dir() -> None:
    from installer.installer_gui import parse_installer_args

    default_args = parse_installer_args([])
    assert default_args.auto_update is False
    assert default_args.install_dir is None

    auto_args = parse_installer_args(["--auto-update", "--install-dir", r"C:\Apps\RocketStats"])
    assert auto_args.auto_update is True
    assert auto_args.install_dir == r"C:\Apps\RocketStats"


def test_resolve_install_dir_creates_rocketstats_subfolder_unless_already_named(
    tmp_path: Path,
) -> None:
    from installer.updater_core import resolve_install_dir

    # Generic parent folder -> appends RocketStats subfolder
    parent = tmp_path / "Juegos"
    parent.mkdir()
    assert resolve_install_dir(parent) == parent / "RocketStats"

    # Folder already named RocketStats (any case) -> stays in root (no RocketStats/RocketStats)
    already_named = tmp_path / "RocketStats"
    already_named.mkdir()
    assert resolve_install_dir(already_named) == already_named

    lower_named = tmp_path / "rocketstats"
    assert resolve_install_dir(lower_named) == lower_named

    # Custom folder that already contains RocketStats.exe -> updates in place
    custom_existing = tmp_path / "MiOverlayRL"
    custom_existing.mkdir()
    (custom_existing / "RocketStats.exe").write_bytes(b"")
    assert resolve_install_dir(custom_existing) == custom_existing


def test_start_menu_shortcut_creates_valid_lnk_in_programs_dir(tmp_path: Path) -> None:
    import sys

    from src.system.start_menu import (
        build_shortcut_powershell_script,
        ensure_start_menu_shortcut,
    )

    fake_exe = tmp_path / "RocketStats" / "RocketStats.exe"
    fake_exe.parent.mkdir(parents=True)
    fake_exe.write_bytes(b"MZ")
    programs_dir = tmp_path / "StartMenuPrograms"

    script = build_shortcut_powershell_script(
        shortcut_path=programs_dir / "RocketStats.lnk",
        target_exe=fake_exe,
        working_dir=fake_exe.parent,
        icon_location=f"{fake_exe},0",
    )
    assert "WScript.Shell" in script
    assert "RocketStats.exe" in script

    if sys.platform == "win32":
        ok, lnk_path = ensure_start_menu_shortcut(fake_exe, programs_dir=programs_dir)
        assert ok is True
        assert lnk_path == programs_dir / "RocketStats.lnk"
        assert lnk_path.is_file()
        assert lnk_path.stat().st_size > 100
