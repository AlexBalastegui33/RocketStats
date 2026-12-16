"""Windows per-user autostart management via HKCU Run registry key (no admin)."""

from __future__ import annotations

import sys
from pathlib import Path

from src.config import PROJECT_ROOT

RUN_KEY_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
APP_RUN_VALUE_NAME = "RocketStats"


def build_autostart_command(project_root: Path | None = None) -> str:
    """Build a silent launch command for Windows startup.

    - Packaged `.exe`: launches `RocketStats.exe` directly.
    - Source / PyCharm: launches `pythonw.exe main.py` (no console window).
    """
    if getattr(sys, "frozen", False):
        return f'"{Path(sys.executable).resolve()}"'
    root = project_root if project_root is not None else PROJECT_ROOT
    exe = Path(sys.executable)
    pythonw = exe.with_name("pythonw.exe")
    runner = pythonw if pythonw.exists() else exe
    entry = root / "main.py"
    return f'"{runner}" "{entry}"'


def is_autostart_enabled(value_name: str = APP_RUN_VALUE_NAME) -> bool:
    """Return True if RocketStats is registered in HKCU Run."""
    if sys.platform != "win32":
        return False
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_READ) as key:
            val, _reg_type = winreg.QueryValueEx(key, value_name)
            return bool(str(val).strip())
    except FileNotFoundError:
        return False
    except OSError:
        return False


def set_autostart(
    enabled: bool,
    *,
    command: str | None = None,
    value_name: str = APP_RUN_VALUE_NAME,
) -> bool:
    """Enable or disable automatic launch at Windows user logon (no admin required)."""
    if sys.platform != "win32":
        return False
    import winreg

    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            RUN_KEY_PATH,
            0,
            winreg.KEY_SET_VALUE,
        ) as key:
            if enabled:
                cmd = command if command is not None else build_autostart_command()
                winreg.SetValueEx(key, value_name, 0, winreg.REG_SZ, cmd)
            else:
                try:
                    winreg.DeleteValue(key, value_name)
                except FileNotFoundError:
                    pass
        return True
    except OSError:
        return False
