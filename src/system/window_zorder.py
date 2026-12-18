"""EAC-safe Z-order synchronization so overlays stay above Rocket League,
yet naturally go BEHIND any other window the user places over Rocket League.

Uses only passive Win32 `user32` windowing APIs (`GetForegroundWindow`,
`GetWindow`, `IsIconic`, `IsWindowVisible`, `GetWindowLongW`, `SetWindowPos`).
NEVER installs hooks, NEVER calls `OpenProcess`, NEVER attaches input queues.
"""

from __future__ import annotations

import ctypes
import sys
from collections.abc import Callable
from ctypes import wintypes
from typing import Protocol

from PySide6.QtCore import QObject, QTimer

from src.system.game_watcher import find_rocket_league_hwnd

HWND_TOP = 0
HWND_TOPMOST = -1
HWND_NOTOPMOST = -2

SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOACTIVATE = 0x0010
_SWP_ZORDER_FLAGS = SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE

GW_HWNDPREV = 3
GWL_EXSTYLE = -20
WS_EX_TOPMOST = 0x00000008

_MAX_ZORDER_WALK = 512


class ZOrderBackend(Protocol):
    """Minimal Win32 windowing interface (injectable for deterministic unit tests)."""

    def is_window(self, hwnd: int) -> bool: ...
    def is_window_visible(self, hwnd: int) -> bool: ...
    def is_iconic(self, hwnd: int) -> bool: ...
    def get_foreground_window(self) -> int | None: ...
    def get_prev_window(self, hwnd: int) -> int | None: ...
    def is_topmost(self, hwnd: int) -> bool: ...
    def set_window_pos(self, hwnd: int, insert_after: int) -> None: ...


class Win32ZOrderBackend:
    """Native Windows `user32.dll` implementation of ZOrderBackend."""

    def __init__(self) -> None:
        self._user32 = ctypes.windll.user32
        self._user32.IsWindow.argtypes = [wintypes.HWND]
        self._user32.IsWindow.restype = wintypes.BOOL
        self._user32.IsWindowVisible.argtypes = [wintypes.HWND]
        self._user32.IsWindowVisible.restype = wintypes.BOOL
        self._user32.IsIconic.argtypes = [wintypes.HWND]
        self._user32.IsIconic.restype = wintypes.BOOL
        self._user32.GetForegroundWindow.argtypes = []
        self._user32.GetForegroundWindow.restype = wintypes.HWND
        self._user32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
        self._user32.GetWindow.restype = wintypes.HWND
        self._user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
        self._user32.GetWindowLongW.restype = wintypes.LONG
        self._user32.SetWindowPos.argtypes = [
            wintypes.HWND,
            wintypes.HWND,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.UINT,
        ]
        self._user32.SetWindowPos.restype = wintypes.BOOL

    def is_window(self, hwnd: int) -> bool:
        return bool(self._user32.IsWindow(wintypes.HWND(hwnd)))

    def is_window_visible(self, hwnd: int) -> bool:
        return bool(self._user32.IsWindowVisible(wintypes.HWND(hwnd)))

    def is_iconic(self, hwnd: int) -> bool:
        return bool(self._user32.IsIconic(wintypes.HWND(hwnd)))

    def get_foreground_window(self) -> int | None:
        fg = self._user32.GetForegroundWindow()
        return int(fg) if fg else None

    def get_prev_window(self, hwnd: int) -> int | None:
        prev = self._user32.GetWindow(wintypes.HWND(hwnd), GW_HWNDPREV)
        return int(prev) if prev else None

    def is_topmost(self, hwnd: int) -> bool:
        ex_style = int(self._user32.GetWindowLongW(wintypes.HWND(hwnd), GWL_EXSTYLE))
        return bool(ex_style & WS_EX_TOPMOST)

    def set_window_pos(self, hwnd: int, insert_after: int) -> None:
        self._user32.SetWindowPos(
            wintypes.HWND(hwnd),
            wintypes.HWND(insert_after),
            0,
            0,
            0,
            0,
            _SWP_ZORDER_FLAGS,
        )


def _find_non_topmost_window_above(
    target_hwnd: int,
    own_hwnds: set[int],
    backend: ZOrderBackend,
) -> tuple[int, list[int]]:
    """Find the first non-topmost window directly above `target_hwnd` (skipping `own_hwnds`).

    Returns `(insert_after_hwnd, own_hwnds_immediately_above_target)` where
    `insert_after_hwnd` is `HWND_TOP` if `target_hwnd` is already at the top of the
    non-topmost Z-order band.
    """
    immediately_above_own: list[int] = []
    seen_foreign = False
    visited: set[int] = {target_hwnd}
    curr = backend.get_prev_window(target_hwnd)

    for _ in range(_MAX_ZORDER_WALK):
        if not curr or curr in visited:
            break
        visited.add(curr)
        if curr in own_hwnds:
            if not seen_foreign and not backend.is_topmost(curr):
                immediately_above_own.append(curr)
            curr = backend.get_prev_window(curr)
            continue
        if backend.is_topmost(curr):
            # Never insert a non-topmost overlay directly after a topmost window.
            curr = backend.get_prev_window(curr)
            continue
        return curr, immediately_above_own

    return HWND_TOP, immediately_above_own


def sync_overlays_above_target(
    target_hwnd: int | None,
    overlay_hwnds: list[int],
    *,
    force_topmost: bool = False,
    backend: ZOrderBackend | None = None,
) -> bool:
    """Keep overlays directly above `target_hwnd` while yielding to windows above `target_hwnd`.

    Returns `True` when the target window is minimized/hidden (and `force_topmost` is False),
    signaling that locked overlays should stay hidden until Rocket League is restored.
    """
    if backend is None:
        if sys.platform != "win32":
            return False
        backend = Win32ZOrderBackend()

    clean_overlays = [h for h in overlay_hwnds if h and backend.is_window(h)]
    own_set = set(clean_overlays)

    if force_topmost:
        for hwnd in clean_overlays:
            if not backend.is_topmost(hwnd):
                backend.set_window_pos(hwnd, HWND_TOPMOST)
        return False

    if not target_hwnd or not backend.is_window(target_hwnd):
        return False

    if backend.is_iconic(target_hwnd) or not backend.is_window_visible(target_hwnd):
        return True

    if not clean_overlays:
        return False

    fg = backend.get_foreground_window()
    if fg == target_hwnd or (fg is not None and fg in own_set):
        # Rocket League (or our own overlay) has focus -> keep HWND_TOPMOST so DXGI
        # borderless flip-model never covers the overlay.
        for hwnd in clean_overlays:
            if not backend.is_topmost(hwnd):
                backend.set_window_pos(hwnd, HWND_TOPMOST)
        return False

    # Another window is focused -> drop HWND_TOPMOST and slot overlays immediately
    # above Rocket League so any window placed over Rocket League covers the overlays too.
    insert_after, already_in_place = _find_non_topmost_window_above(
        target_hwnd, own_set, backend
    )
    already_set = set(already_in_place)
    if len(already_set) == len(own_set):
        # All visible overlays are already non-topmost and directly above Rocket League.
        return False

    cursor = insert_after
    for hwnd in clean_overlays:
        if backend.is_topmost(hwnd):
            backend.set_window_pos(hwnd, HWND_NOTOPMOST)
        backend.set_window_pos(hwnd, cursor)
        cursor = hwnd

    return False


class OverlayZOrderController(QObject):
    """Lightweight Qt timer controller keeping overlays stacked cleanly above Rocket League."""

    def __init__(
        self,
        *,
        get_overlay_windows: Callable[[], list[object]],
        is_force_topmost: Callable[[], bool],
        on_game_minimized_changed: Callable[[bool], None],
        find_target_hwnd: Callable[[], int | None] = find_rocket_league_hwnd,
        interval_ms: int = 150,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._get_overlay_windows = get_overlay_windows
        self._is_force_topmost = is_force_topmost
        self._on_game_minimized_changed = on_game_minimized_changed
        self._find_target_hwnd = find_target_hwnd
        self._backend: ZOrderBackend | None = (
            Win32ZOrderBackend() if sys.platform == "win32" else None
        )
        self._cached_target_hwnd: int | None = None
        self._last_minimized: bool = False
        self._active: bool = False

        self._timer = QTimer(self)
        self._timer.setInterval(max(80, interval_ms))
        self._timer.timeout.connect(self.sync_now)

    def start(self) -> None:
        if self._active or self._backend is None:
            return
        self._active = True
        self._cached_target_hwnd = None
        self._last_minimized = False
        self.sync_now()
        self._timer.start()

    def stop(self) -> None:
        self._active = False
        self._timer.stop()
        self._cached_target_hwnd = None
        if self._last_minimized:
            self._last_minimized = False
            self._on_game_minimized_changed(False)

    def _resolve_target_hwnd(self) -> int | None:
        assert self._backend is not None
        if self._cached_target_hwnd and self._backend.is_window(self._cached_target_hwnd):
            return self._cached_target_hwnd
        self._cached_target_hwnd = self._find_target_hwnd()
        return self._cached_target_hwnd

    def sync_now(self) -> None:
        if not self._active or self._backend is None:
            return
        try:
            target_hwnd = self._resolve_target_hwnd()
            overlay_hwnds: list[int] = []
            for win in self._get_overlay_windows():
                is_vis = getattr(win, "isVisible", None)
                win_id = getattr(win, "winId", None)
                if callable(is_vis) and callable(win_id) and is_vis():
                    hwnd = int(win_id())
                    if hwnd:
                        overlay_hwnds.append(hwnd)

            minimized = sync_overlays_above_target(
                target_hwnd,
                overlay_hwnds,
                force_topmost=self._is_force_topmost(),
                backend=self._backend,
            )
            if minimized != self._last_minimized:
                self._last_minimized = minimized
                self._on_game_minimized_changed(minimized)
        except Exception:
            pass
