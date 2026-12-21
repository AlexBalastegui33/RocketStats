"""Windows Start Menu shortcut helper so RocketStats appears in Windows Search (Win key)."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

SHORTCUT_NAME = "RocketStats.lnk"
SHORTCUT_DESCRIPTION = "RocketStats — Rocket League Overlays & Desktop Analytics"
_CREATE_NO_WINDOW = 0x08000000


def _ps_single_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def start_menu_programs_dir() -> Path:
    """Return the per-user Windows Start Menu Programs directory (no admin required)."""
    appdata = os.environ.get("APPDATA")
    base = Path(appdata) if appdata else (Path.home() / "AppData" / "Roaming")
    return base / "Microsoft" / "Windows" / "Start Menu" / "Programs"


def start_menu_shortcut_path(programs_dir: Path | None = None) -> Path:
    """Return full path to the user's RocketStats Start Menu shortcut (.lnk)."""
    base = programs_dir if programs_dir is not None else start_menu_programs_dir()
    return base / SHORTCUT_NAME


def build_shortcut_powershell_script(
    *,
    shortcut_path: Path,
    target_exe: Path,
    working_dir: Path,
    icon_location: str,
    description: str = SHORTCUT_DESCRIPTION,
) -> str:
    """Build a safe PowerShell one-liner that creates/updates a .lnk only if needed."""
    lnk_q = _ps_single_quote(str(shortcut_path))
    tgt_q = _ps_single_quote(str(target_exe))
    wd_q = _ps_single_quote(str(working_dir))
    ico_q = _ps_single_quote(icon_location)
    desc_q = _ps_single_quote(description)
    return (
        "$ws = New-Object -ComObject WScript.Shell; "
        f"$sc = $ws.CreateShortcut({lnk_q}); "
        f"if ($sc.TargetPath -ne {tgt_q} -or $sc.WorkingDirectory -ne {wd_q} -or $sc.IconLocation -ne {ico_q}) {{ "
        f"$sc.TargetPath = {tgt_q}; "
        f"$sc.WorkingDirectory = {wd_q}; "
        f"$sc.IconLocation = {ico_q}; "
        f"$sc.Description = {desc_q}; "
        "$sc.Save(); "
        "}"
    )


def ensure_start_menu_shortcut(
    target_exe: Path | None = None,
    *,
    programs_dir: Path | None = None,
    timeout: float = 8.0,
) -> tuple[bool, Path]:
    """Create or update `%APPDATA%\\Microsoft\\Windows\\Start Menu\\Programs\\RocketStats.lnk`.

    Safe to call on every startup or after install/update:
    - Requires NO administrator privileges.
    - Never opens a console window (`CREATE_NO_WINDOW`).
    - Updates the shortcut automatically if the portable folder was moved.
    """
    lnk_path = start_menu_shortcut_path(programs_dir)
    if sys.platform != "win32":
        return False, lnk_path

    exe = target_exe.resolve() if target_exe is not None else Path(sys.executable).resolve()
    if not exe.is_file():
        return False, lnk_path

    working_dir = exe.parent
    ico_candidate = working_dir / "assets" / "rocketstats.ico"
    icon_location = str(ico_candidate) if ico_candidate.is_file() else f"{exe},0"

    try:
        lnk_path.parent.mkdir(parents=True, exist_ok=True)
        script = build_shortcut_powershell_script(
            shortcut_path=lnk_path,
            target_exe=exe,
            working_dir=working_dir,
            icon_location=icon_location,
        )
        proc = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
                script,
            ],
            capture_output=True,
            text=True,
            timeout=timeout,
            creationflags=_CREATE_NO_WINDOW,
            check=False,
        )
        return (proc.returncode == 0 and lnk_path.is_file()), lnk_path
    except (OSError, subprocess.SubprocessError):
        return False, lnk_path
