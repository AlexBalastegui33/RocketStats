"""EAC-safe hold-to-show input binding support (keyboard + Xbox XInput + PS/generic WinMM).

Uses ONLY standard read-only Windows APIs (`GetAsyncKeyState`, `XInputGetState`,
`winmm.joyGetPosEx`) — zero low-level hooks (`SetWindowsHookEx`), zero memory
reading, and zero DLL injection.
"""

from __future__ import annotations

import ctypes
import sys
from collections.abc import Callable

from PySide6.QtCore import QObject, Qt, QTimer, Signal

# ---- Win32 XInput structures ----
class _XINPUT_GAMEPAD(ctypes.Structure):
    _fields_ = [
        ("wButtons", ctypes.c_ushort),
        ("bLeftTrigger", ctypes.c_ubyte),
        ("bRightTrigger", ctypes.c_ubyte),
        ("sThumbLX", ctypes.c_short),
        ("sThumbLY", ctypes.c_short),
        ("sThumbRX", ctypes.c_short),
        ("sThumbRY", ctypes.c_short),
    ]


class _XINPUT_STATE(ctypes.Structure):
    _fields_ = [
        ("dwPacketNumber", ctypes.c_uint),
        ("Gamepad", _XINPUT_GAMEPAD),
    ]


# ---- WinMM joyGetPosEx structure (covers PlayStation DualSense/DS4 & generic DirectInput pads) ----
class _JOYINFOEX(ctypes.Structure):
    _fields_ = [
        ("dwSize", ctypes.c_uint),
        ("dwFlags", ctypes.c_uint),
        ("dwXpos", ctypes.c_uint),
        ("dwYpos", ctypes.c_uint),
        ("dwZpos", ctypes.c_uint),
        ("dwRpos", ctypes.c_uint),
        ("dwUpos", ctypes.c_uint),
        ("dwVpos", ctypes.c_uint),
        ("dwButtons", ctypes.c_uint),
        ("dwButtonNumber", ctypes.c_uint),
        ("dwPOV", ctypes.c_uint),
        ("dwReserved1", ctypes.c_uint),
        ("dwReserved2", ctypes.c_uint),
    ]


_JOY_RETURNBUTTONS = 0x00000080

# Standard XInput button bitmasks -> friendly labels
XINPUT_BUTTON_NAMES: dict[int, str] = {
    0x0001: "D-Pad Arriba",
    0x0002: "D-Pad Abajo",
    0x0004: "D-Pad Izquierda",
    0x0008: "D-Pad Derecha",
    0x0010: "Start / Menú",
    0x0020: "Back / View",
    0x0040: "L3 (Stick Izq.)",
    0x0080: "R3 (Stick Der.)",
    0x0100: "LB",
    0x0200: "RB",
    0x1000: "A",
    0x2000: "B",
    0x4000: "X",
    0x8000: "Y",
}

# Common Win32 Virtual-Key codes -> friendly labels
VK_KEY_NAMES: dict[int, str] = {
    0x08: "Backspace",
    0x09: "Tab",
    0x0D: "Enter",
    0x10: "Shift",
    0x11: "Ctrl",
    0x12: "Alt",
    0x14: "Bloq Mayús",
    0x20: "Espacio",
    0x21: "Re Pág",
    0x22: "Av Pág",
    0x23: "Fin",
    0x24: "Inicio",
    0x25: "Izquierda",
    0x26: "Arriba",
    0x27: "Derecha",
    0x28: "Abajo",
    0x2D: "Insert",
    0x2E: "Supr",
    0xA0: "Shift Izq.",
    0xA1: "Shift Der.",
    0xA2: "Ctrl Izq.",
    0xA3: "Ctrl Der.",
    0xA4: "Alt Izq.",
    0xA5: "Alt Der.",
    0xBA: "Ñ / ;",
    0xBB: "+",
    0xBC: ",",
    0xBD: "-",
    0xBE: ".",
    0xBF: "/",
    0xC0: "º / `",
    0xDB: "' / [",
    0xDC: "\\",
    0xDD: "¡ / ]",
    0x04: "Botón Central Ratón",
    0x05: "Ratón Lateral 1",
    0x06: "Ratón Lateral 2",
}
for _i in range(1, 13):
    VK_KEY_NAMES[0x6F + _i] = f"F{_i}"
for _c in range(ord("0"), ord("9") + 1):
    VK_KEY_NAMES[_c] = chr(_c)
for _c in range(ord("A"), ord("Z") + 1):
    VK_KEY_NAMES[_c] = chr(_c)


_XINPUT_DLL: ctypes.WinDLL | None = None
_XINPUT_LOOKED_UP = False


def _get_xinput_dll() -> ctypes.WinDLL | None:
    global _XINPUT_DLL, _XINPUT_LOOKED_UP
    if _XINPUT_LOOKED_UP:
        return _XINPUT_DLL
    _XINPUT_LOOKED_UP = True
    if sys.platform != "win32":
        return None
    for name in ("xinput1_4.dll", "xinput1_3.dll", "xinput9_1_0.dll"):
        try:
            _XINPUT_DLL = ctypes.WinDLL(name)
            return _XINPUT_DLL
        except OSError:
            continue
    return None


def _read_xinput_buttons_union() -> int:
    """Return bitwise OR of currently pressed XInput buttons across controllers 0..3."""
    dll = _get_xinput_dll()
    if dll is None:
        return 0
    combined = 0
    state = _XINPUT_STATE()
    for idx in range(4):
        try:
            res = dll.XInputGetState(idx, ctypes.byref(state))
        except OSError:
            continue
        if res == 0:  # ERROR_SUCCESS
            combined |= int(state.Gamepad.wButtons)
    return combined


def _read_winmm_buttons_union() -> int:
    """Return bitwise OR of currently pressed WinMM joystick buttons across pads 0..3."""
    if sys.platform != "win32":
        return 0
    try:
        winmm = ctypes.windll.winmm
    except OSError:
        return 0
    combined = 0
    info = _JOYINFOEX()
    info.dwSize = ctypes.sizeof(_JOYINFOEX)
    info.dwFlags = _JOY_RETURNBUTTONS
    for idx in range(4):
        try:
            res = winmm.joyGetPosEx(idx, ctypes.byref(info))
        except OSError:
            continue
        if res == 0:  # JOYERR_NOERROR
            combined |= int(info.dwButtons)
    return combined


def _is_vk_pressed(vk_code: int) -> bool:
    if sys.platform != "win32" or vk_code <= 0 or vk_code > 255:
        return False
    try:
        return bool(ctypes.windll.user32.GetAsyncKeyState(int(vk_code)) & 0x8000)
    except OSError:
        return False


def parse_binding(binding: str) -> tuple[str, int] | None:
    """Parse a persisted binding string ('key:<vk>' | 'xinput:<mask>' | 'joy:<idx>')."""
    raw = binding.strip().lower()
    if not raw or ":" not in raw:
        return None
    kind, val_str = raw.split(":", 1)
    kind = kind.strip()
    if kind not in ("key", "xinput", "joy"):
        return None
    try:
        val = int(val_str.strip(), 0)
    except ValueError:
        return None
    if val < 0:
        return None
    if kind == "key" and not (1 <= val <= 255):
        return None
    if kind == "xinput" and val == 0:
        return None
    if kind == "joy" and not (0 <= val <= 31):
        return None
    return (kind, val)


def is_binding_pressed(binding: str) -> bool:
    """Return True if the configured keyboard key or gamepad button is currently held down."""
    parsed = parse_binding(binding)
    if parsed is None:
        return False
    kind, value = parsed
    if kind == "key":
        return _is_vk_pressed(value)
    if kind == "xinput":
        return bool(_read_xinput_buttons_union() & value)
    if kind == "joy":
        return bool(_read_winmm_buttons_union() & (1 << value))
    return False


def format_binding_label(binding: str) -> str:
    """Return a clean human-readable Spanish label for a persisted binding string."""
    parsed = parse_binding(binding)
    if parsed is None:
        return "Sin asignar"
    kind, value = parsed
    if kind == "key":
        name = VK_KEY_NAMES.get(value, f"Tecla {value}")
        return f"Teclado · {name}"
    if kind == "xinput":
        name = XINPUT_BUTTON_NAMES.get(value, f"Botón 0x{value:X}")
        return f"Mando · {name}"
    if kind == "joy":
        return f"Mando · Botón {value + 1}"
    return "Sin asignar"


def qt_key_to_vk(qt_key: int, native_vk: int = 0) -> int | None:
    """Convert a Qt KeyEvent key + nativeVirtualKey into a Win32 VK code."""
    if 1 <= native_vk <= 255:
        return int(native_vk)
    qt_map: dict[int, int] = {
        int(Qt.Key.Key_Tab): 0x09,
        int(Qt.Key.Key_Backtab): 0x09,
        int(Qt.Key.Key_Backspace): 0x08,
        int(Qt.Key.Key_Return): 0x0D,
        int(Qt.Key.Key_Enter): 0x0D,
        int(Qt.Key.Key_Shift): 0x10,
        int(Qt.Key.Key_Control): 0x11,
        int(Qt.Key.Key_Alt): 0x12,
        int(Qt.Key.Key_CapsLock): 0x14,
        int(Qt.Key.Key_Space): 0x20,
        int(Qt.Key.Key_Left): 0x25,
        int(Qt.Key.Key_Up): 0x26,
        int(Qt.Key.Key_Right): 0x27,
        int(Qt.Key.Key_Down): 0x28,
        int(Qt.Key.Key_Insert): 0x2D,
        int(Qt.Key.Key_Delete): 0x2E,
        int(Qt.Key.Key_Home): 0x24,
        int(Qt.Key.Key_End): 0x23,
        int(Qt.Key.Key_PageUp): 0x21,
        int(Qt.Key.Key_PageDown): 0x22,
    }
    if qt_key in qt_map:
        return qt_map[qt_key]
    if int(Qt.Key.Key_F1) <= qt_key <= int(Qt.Key.Key_F12):
        return 0x70 + (qt_key - int(Qt.Key.Key_F1))
    if int(Qt.Key.Key_0) <= qt_key <= int(Qt.Key.Key_9):
        return ord("0") + (qt_key - int(Qt.Key.Key_0))
    if int(Qt.Key.Key_A) <= qt_key <= int(Qt.Key.Key_Z):
        return ord("A") + (qt_key - int(Qt.Key.Key_A))
    return None


def detect_pressed_gamepad_binding() -> str | None:
    """Detect the first currently pressed gamepad button (prefers XInput, falls back to WinMM)."""
    xi_mask = _read_xinput_buttons_union()
    if xi_mask:
        for bit in sorted(XINPUT_BUTTON_NAMES.keys()):
            if xi_mask & bit:
                return f"xinput:{bit}"
        lowest_bit = xi_mask & -xi_mask
        return f"xinput:{lowest_bit}"

    joy_mask = _read_winmm_buttons_union()
    if joy_mask:
        for idx in range(32):
            if joy_mask & (1 << idx):
                return f"joy:{idx}"
    return None


def is_rocket_league_foreground() -> bool:
    """Return True if the current foreground Windows HWND belongs to Rocket League."""
    if sys.platform != "win32":
        return True
    try:
        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return False
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return False
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        return "rocket league" in buf.value.strip().lower()
    except OSError:
        return False


class HoldButtonWatcher(QObject):
    """Lightweight timer polling a single hold-to-show binding only while active in a match."""

    pressed_changed = Signal(bool)

    def __init__(
        self,
        *,
        binding: str = "",
        poll_interval_ms: int = 33,
        is_pressed_fn: Callable[[str], bool] | None = None,
        is_foreground_fn: Callable[[], bool] | None = None,
        require_foreground: bool = True,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._binding = binding.strip()
        self._active = False
        self._pressed = False
        self._require_foreground = require_foreground
        self._is_pressed_fn = is_pressed_fn or is_binding_pressed
        self._is_foreground_fn = is_foreground_fn or is_rocket_league_foreground

        self._timer = QTimer(self)
        self._timer.setInterval(max(16, int(poll_interval_ms)))
        self._timer.timeout.connect(self._poll)

    @property
    def binding(self) -> str:
        return self._binding

    @property
    def is_pressed(self) -> bool:
        return self._pressed

    def set_binding(self, binding: str) -> None:
        cleaned = binding.strip()
        if cleaned == self._binding:
            return
        self._binding = cleaned
        self._sync_timer()

    def set_active(self, active: bool) -> None:
        val = bool(active)
        if val == self._active:
            return
        self._active = val
        self._sync_timer()

    def stop(self) -> None:
        self.set_active(False)

    def _sync_timer(self) -> None:
        should_run = self._active and parse_binding(self._binding) is not None
        if should_run:
            if not self._timer.isActive():
                self._timer.start()
        else:
            if self._timer.isActive():
                self._timer.stop()
            if self._pressed:
                self._pressed = False
                self.pressed_changed.emit(False)

    def _poll(self) -> None:
        if not self._active or parse_binding(self._binding) is None:
            self._sync_timer()
            return
        fg_ok = (not self._require_foreground) or bool(self._is_foreground_fn())
        now_pressed = fg_ok and bool(self._is_pressed_fn(self._binding))
        if now_pressed != self._pressed:
            self._pressed = now_pressed
            self.pressed_changed.emit(now_pressed)
