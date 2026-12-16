"""Lightweight Windows launcher that runs RocketStats from the external `src/` folder.

This file is compiled once into `RocketStats.exe` (with the embedded Python +
PySide6 runtime inside `_internal/`). Because `src/` lives in plain `.py` files
next to `RocketStats.exe`, you can edit any Python module in `src/` and restart
`RocketStats.exe` WITHOUT recompiling the `.exe`.
"""

from __future__ import annotations

# Keep explicit imports of runtime dependencies so PyInstaller bundles them into
# `_internal/` even though `src/` itself is excluded and loaded live from disk.
import argparse  # noqa: F401
import collections.abc  # noqa: F401
import configparser  # noqa: F401
import copy  # noqa: F401
import csv  # noqa: F401
import ctypes
import ctypes.wintypes  # noqa: F401
import dataclasses  # noqa: F401
import datetime  # noqa: F401
import enum  # noqa: F401
import functools  # noqa: F401
import importlib
import itertools  # noqa: F401
import json  # noqa: F401
import logging  # noqa: F401
import logging.handlers  # noqa: F401
import math  # noqa: F401
import os  # noqa: F401
import queue  # noqa: F401
import random  # noqa: F401
import re  # noqa: F401
import shutil  # noqa: F401
import signal  # noqa: F401
import socket  # noqa: F401
import sqlite3  # noqa: F401
import statistics  # noqa: F401
import subprocess  # noqa: F401
import sys
import tempfile  # noqa: F401
import threading  # noqa: F401
import time  # noqa: F401
import traceback
import typing  # noqa: F401
import urllib.parse  # noqa: F401
import urllib.request  # noqa: F401
import uuid  # noqa: F401
from pathlib import Path

if sys.platform == "win32":
    import winreg  # noqa: F401

import PySide6.QtCore  # noqa: F401
import PySide6.QtGui  # noqa: F401
import PySide6.QtWidgets  # noqa: F401


def _show_error_box(title: str, message: str) -> None:
    if sys.platform == "win32":
        ctypes.windll.user32.MessageBoxW(None, message, title, 0x10)  # MB_ICONERROR
    else:
        print(f"[{title}]\n{message}", file=sys.stderr, flush=True)


def _resolve_base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def run_launcher() -> int:
    base_dir = _resolve_base_dir()
    src_entry = base_dir / "src" / "main.py"

    if not src_entry.exists():
        _show_error_box(
            "RocketStats — Carpeta src no encontrada",
            (
                f"No se encontró la carpeta 'src' junto a RocketStats.exe:\n{src_entry}\n\n"
                "Asegúrate de descomprimir TODO el contenido de RocketStats.zip "
                "en la misma carpeta antes de abrir RocketStats.exe."
            ),
        )
        return 1

    base_str = str(base_dir)
    if base_str not in sys.path:
        sys.path.insert(0, base_str)

    try:
        app_main = importlib.import_module("src.main")
        return int(app_main.main())
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 0
    except Exception:
        _show_error_box(
            "RocketStats — Error al cargar src/",
            (
                "Se produjo un error al ejecutar el código en la carpeta 'src/':\n\n"
                + traceback.format_exc()
            ),
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(run_launcher())
