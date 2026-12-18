"""Ultra-low-resource, EAC-safe Rocket League window presence detector.

Uses only passive Win32 window title lookups (`FindWindowW` / `EnumWindows`).
NEVER calls `OpenProcess`, NEVER reads process memory, and runs on a
`VeryCoarseTimer` (default 3s) so idle CPU usage stays effectively 0%.
"""

from __future__ import annotations

import ctypes
import sys
from collections.abc import Callable
from ctypes import wintypes

from PySide6.QtCore import QObject, Qt, QTimer, Signal

_UE3_CLASS_NAME = "LaunchUnrealUWindowsClient"


def is_rocket_league_title(title: str) -> bool:
    """Match Rocket League's native game window title while ignoring browsers/editors."""
    normalized = title.strip().lower()
    return normalized == "rocket league" or normalized.startswith("rocket league (")


def _get_window_title(hwnd: int) -> str:
    user32 = ctypes.windll.user32
    length = user32.GetWindowTextLengthW(ctypes.c_void_p(hwnd))
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(ctypes.c_void_p(hwnd), buf, length + 1)
    return buf.value


def find_rocket_league_hwnd() -> int | None:
    """Return the Win32 HWND of the Rocket League game window, or None if not running."""
    if sys.platform != "win32":
        return None

    user32 = ctypes.windll.user32
    user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    user32.FindWindowW.restype = ctypes.c_void_p

    # Fast O(1) path: Unreal Engine 3 window class used by Rocket League.
    hwnd = user32.FindWindowW(_UE3_CLASS_NAME, None)
    if hwnd:
        hwnd_int = int(hwnd)
        if is_rocket_league_title(_get_window_title(hwnd_int)):
            return hwnd_int

    # Safe fallback: scan visible top-level windows for the exact Rocket League title.
    found_hwnd: int | None = None
    enum_proc_type = ctypes.WINFUNCTYPE(wintypes.BOOL, ctypes.c_void_p, wintypes.LPARAM)

    def _callback(win_hwnd: int, _lparam: int) -> bool:
        nonlocal found_hwnd
        if user32.IsWindowVisible(ctypes.c_void_p(win_hwnd)):
            hwnd_int = int(win_hwnd)
            if is_rocket_league_title(_get_window_title(hwnd_int)):
                found_hwnd = hwnd_int
                return False  # Stop enumeration immediately.
        return True

    user32.EnumWindows(enum_proc_type(_callback), 0)
    return found_hwnd


def is_rocket_league_running() -> bool:
    """Return True if a Rocket League game window is currently open on Windows."""
    return find_rocket_league_hwnd() is not None


class GamePresenceWatcher(QObject):
    """Monitors Rocket League open/close transitions using a single coarse QTimer."""

    game_started = Signal()
    game_stopped = Signal()

    def __init__(
        self,
        *,
        poll_interval_ms: int = 3000,
        detector: Callable[[], bool] = is_rocket_league_running,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._detector = detector
        self._is_running = False
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.VeryCoarseTimer)
        self._timer.setInterval(max(1000, poll_interval_ms))
        self._timer.timeout.connect(self.check_now)

    @property
    def is_game_running(self) -> bool:
        return self._is_running

    def start(self) -> bool:
        """Run an immediate presence check and begin coarse periodic polling."""
        initial = self.check_now()
        self._timer.start()
        return initial

    def stop(self) -> None:
        self._timer.stop()

    def check_now(self) -> bool:
        """Poll game presence once and emit transition signals if state changed."""
        currently_running = bool(self._detector())
        if currently_running != self._is_running:
            self._is_running = currently_running
            if currently_running:
                self.game_started.emit()
            else:
                self.game_stopped.emit()
        return currently_running
