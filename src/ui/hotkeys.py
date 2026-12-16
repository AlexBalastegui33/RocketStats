"""EAC-safe global hotkeys using Windows RegisterHotKey + QAbstractNativeEventFilter.

Does NOT install low-level keyboard hooks (SetWindowsHookEx) and does NOT
require administrator privileges.
"""

from __future__ import annotations

import ctypes
import sys
from collections.abc import Callable
from ctypes import wintypes

from PySide6.QtCore import QAbstractNativeEventFilter, QObject, Signal

WM_HOTKEY = 0x0312

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

_SPECIAL_VK_MAP: dict[str, int] = {
    **{f"F{i}": 0x6F + i for i in range(1, 25)},  # F1=0x70 .. F24=0x87
    "INSERT": 0x2D,
    "DELETE": 0x2E,
    "HOME": 0x24,
    "END": 0x23,
    "PAGEUP": 0x21,
    "PAGEDOWN": 0x22,
    "SPACE": 0x20,
    "TAB": 0x09,
    "ESC": 0x1B,
    "ESCAPE": 0x1B,
}

_MODIFIER_MAP: dict[str, int] = {
    "ALT": MOD_ALT,
    "CTRL": MOD_CONTROL,
    "CONTROL": MOD_CONTROL,
    "SHIFT": MOD_SHIFT,
    "WIN": MOD_WIN,
}


def parse_hotkey_spec(spec: str) -> tuple[int, int]:
    """Parse a human-readable hotkey like 'F8' or 'Ctrl+Shift+F9' into (mods, vk)."""
    parts = [part.strip().upper() for part in spec.split("+") if part.strip()]
    if not parts:
        raise ValueError(f"Atajo de teclado inválido: {spec!r}")

    modifiers = MOD_NOREPEAT
    key_token = parts[-1]
    for token in parts[:-1]:
        if token not in _MODIFIER_MAP:
            raise ValueError(f"Modificador desconocido {token!r} en {spec!r}")
        modifiers |= _MODIFIER_MAP[token]

    if key_token in _SPECIAL_VK_MAP:
        vk = _SPECIAL_VK_MAP[key_token]
    elif len(key_token) == 1 and ("A" <= key_token <= "Z" or "0" <= key_token <= "9"):
        vk = ord(key_token)
    else:
        raise ValueError(f"Tecla no soportada {key_token!r} en {spec!r}")

    return modifiers, vk


class _WinHotkeyEventFilter(QAbstractNativeEventFilter):
    """Receives native Win32 WM_HOTKEY messages directly from Qt's event loop."""

    def __init__(self, on_hotkey_id: Callable[[int], None]) -> None:
        super().__init__()
        self._on_hotkey_id = on_hotkey_id

    def nativeEventFilter(self, eventType: object, message: object) -> tuple[bool, int]:
        if sys.platform != "win32":
            return False, 0

        event_name = bytes(eventType) if hasattr(eventType, "__bytes__") else eventType
        if event_name not in (b"windows_generic_MSG", "windows_generic_MSG"):
            return False, 0

        try:
            addr = int(message)  # type: ignore[arg-type]
            msg = ctypes.cast(addr, ctypes.POINTER(wintypes.MSG)).contents
        except (TypeError, ValueError, OSError):
            return False, 0

        if msg.message == WM_HOTKEY:
            hotkey_id = int(msg.wParam)
            self._on_hotkey_id(hotkey_id)
            return True, 0

        return False, 0


class GlobalHotkeyManager(QObject):
    """Registers and manages native Windows hotkeys via user32.RegisterHotKey."""

    hotkey_triggered = Signal(str)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._next_id = 1
        self._callbacks: dict[int, tuple[str, Callable[[], None]]] = {}
        self._registered_ids: set[int] = set()
        self._filter = _WinHotkeyEventFilter(self._dispatch_hotkey_id)
        self._installed_app: object | None = None

    def install(self, app: object) -> None:
        """Install the native event filter onto the QApplication instance."""
        if self._installed_app is not None:
            return
        if hasattr(app, "installNativeEventFilter"):
            app.installNativeEventFilter(self._filter)  # type: ignore[attr-defined]
            self._installed_app = app

    def register(self, name: str, key_spec: str, callback: Callable[[], None]) -> bool:
        """Register a global hotkey with Windows user32.RegisterHotKey."""
        if sys.platform != "win32":
            return False

        modifiers, vk = parse_hotkey_spec(key_spec)
        hotkey_id = self._next_id
        self._next_id += 1

        user32 = ctypes.windll.user32
        ok = bool(user32.RegisterHotKey(None, hotkey_id, modifiers, vk))
        if ok:
            self._callbacks[hotkey_id] = (name, callback)
            self._registered_ids.add(hotkey_id)
        return ok

    def unregister_all(self) -> None:
        """Unregister every registered hotkey and remove the native event filter."""
        if sys.platform == "win32":
            user32 = ctypes.windll.user32
            for hotkey_id in list(self._registered_ids):
                user32.UnregisterHotKey(None, hotkey_id)
        self._registered_ids.clear()
        self._callbacks.clear()

        if self._installed_app is not None and hasattr(
            self._installed_app, "removeNativeEventFilter"
        ):
            self._installed_app.removeNativeEventFilter(self._filter)  # type: ignore[attr-defined]
            self._installed_app = None

    def _dispatch_hotkey_id(self, hotkey_id: int) -> None:
        entry = self._callbacks.get(hotkey_id)
        if entry is None:
            return
        name, callback = entry
        self.hotkey_triggered.emit(name)
        callback()
