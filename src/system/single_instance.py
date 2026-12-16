"""Single-instance guard using a native Windows named mutex (EAC-safe, no admin)."""

from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes

ERROR_ALREADY_EXISTS = 183


class SingleInstanceLock:
    """Prevents multiple copies of RocketStats.exe from running simultaneously."""

    def __init__(self, name: str = "Local\\RocketStatsOverlay_SingleInstance_v1") -> None:
        self._name = name
        self._handle: int | None = None

    def acquire(self) -> bool:
        """Return True if this process owns the lock, False if another instance is running."""
        if sys.platform != "win32":
            return True

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
        kernel32.CreateMutexW.restype = wintypes.HANDLE

        handle = kernel32.CreateMutexW(None, False, self._name)
        if not handle:
            return True

        last_error = ctypes.get_last_error()
        if last_error == ERROR_ALREADY_EXISTS:
            kernel32.CloseHandle(handle)
            return False

        self._handle = int(handle)
        return True

    def release(self) -> None:
        if sys.platform != "win32" or self._handle is None:
            return
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CloseHandle(wintypes.HANDLE(self._handle))
        self._handle = None
