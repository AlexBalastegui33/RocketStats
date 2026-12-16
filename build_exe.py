"""Build script for RocketStats distributable ZIP (`RocketStats.exe` + editable `src/`).

Modes:
- Full build (compile `RocketStats.exe` + `_internal/`, copy `src/`, create `dist/RocketStats.zip`):
      python build_exe.py
- Fast code update (NO recompiling `.exe` — only syncs `src/` and refreshes `dist/RocketStats.zip` in <1s):
      python build_exe.py --update-only
"""

from __future__ import annotations

import argparse
import shutil
import struct
import subprocess
import sys
import zipfile
from pathlib import Path

from PySide6.QtCore import QBuffer, QIODevice, QPointF, Qt
from PySide6.QtGui import QColor, QGuiApplication, QPainter, QPainterPath, QPen, QPixmap

PROJECT_ROOT = Path(__file__).resolve().parent
ASSETS_DIR = PROJECT_ROOT / "assets"
ICON_PATH = ASSETS_DIR / "rocketstats.ico"
DIST_ROOT = PROJECT_ROOT / "dist"
BUNDLE_DIR = DIST_ROOT / "RocketStats"
ZIP_PATH = DIST_ROOT / "RocketStats.zip"

# Exclude `src` so Python code is ALWAYS loaded live from the editable `src/`
# folder next to RocketStats.exe, plus exclude heavy unused Qt6 modules.
EXCLUDED_MODULES: tuple[str, ...] = (
    "src",
    "PySide6.Qt3DAnimation",
    "PySide6.Qt3DCore",
    "PySide6.Qt3DExtras",
    "PySide6.Qt3DInput",
    "PySide6.Qt3DLogic",
    "PySide6.Qt3DRender",
    "PySide6.QtBluetooth",
    "PySide6.QtCharts",
    "PySide6.QtConcurrent",
    "PySide6.QtDataVisualization",
    "PySide6.QtDBus",
    "PySide6.QtDesigner",
    "PySide6.QtGraphs",
    "PySide6.QtGraphsWidgets",
    "PySide6.QtHelp",
    "PySide6.QtHttpServer",
    "PySide6.QtLocation",
    "PySide6.QtMultimedia",
    "PySide6.QtMultimediaWidgets",
    "PySide6.QtNetwork",
    "PySide6.QtNetworkAuth",
    "PySide6.QtNfc",
    "PySide6.QtOpenGL",
    "PySide6.QtOpenGLWidgets",
    "PySide6.QtPdf",
    "PySide6.QtPdfWidgets",
    "PySide6.QtPositioning",
    "PySide6.QtPrintSupport",
    "PySide6.QtQml",
    "PySide6.QtQuick",
    "PySide6.QtQuick3D",
    "PySide6.QtQuickControls2",
    "PySide6.QtQuickWidgets",
    "PySide6.QtRemoteObjects",
    "PySide6.QtScxml",
    "PySide6.QtSensors",
    "PySide6.QtSerialBus",
    "PySide6.QtSerialPort",
    "PySide6.QtSpatialAudio",
    "PySide6.QtSql",
    "PySide6.QtStateMachine",
    "PySide6.QtSvg",
    "PySide6.QtSvgWidgets",
    "PySide6.QtTest",
    "PySide6.QtTextToSpeech",
    "PySide6.QtUiTools",
    "PySide6.QtWebChannel",
    "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineQuick",
    "PySide6.QtWebEngineWidgets",
    "PySide6.QtWebSockets",
    "PySide6.QtXml",
    "pytest",
    "tkinter",
    "unittest",
    "pydoc",
)


def _render_png_bytes(size: int) -> bytes:
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)

    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.scale(size / 64.0, size / 64.0)

    bg_path = QPainterPath()
    bg_path.addRoundedRect(4.0, 4.0, 56.0, 56.0, 14.0, 14.0)
    painter.fillPath(bg_path, QColor(15, 23, 42))
    painter.setPen(QPen(QColor(56, 189, 248), 3.0))
    painter.drawPath(bg_path)

    line_path = QPainterPath()
    line_path.moveTo(QPointF(14.0, 44.0))
    line_path.lineTo(QPointF(26.0, 34.0))
    line_path.lineTo(QPointF(35.0, 39.0))
    line_path.lineTo(QPointF(50.0, 20.0))

    pen = QPen(QColor(16, 185, 129), 5.0)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.drawPath(line_path)

    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(248, 250, 252))
    painter.drawEllipse(QPointF(50.0, 20.0), 4.2, 4.2)
    painter.end()

    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    pixmap.save(buf, "PNG")
    return bytes(buf.data())


def generate_ico(output_path: Path) -> Path:
    """Generate a multi-resolution Windows .ico file (PNG-encoded entries)."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    app = QGuiApplication.instance() or QGuiApplication([])
    del app

    sizes = (16, 32, 48, 64, 128, 256)
    images = [(sz, _render_png_bytes(sz)) for sz in sizes]

    header = struct.pack("<HHH", 0, 1, len(images))
    dir_entries = bytearray()
    offset = 6 + 16 * len(images)
    payload = bytearray()

    for sz, png_data in images:
        dim = 0 if sz >= 256 else sz
        dir_entries.extend(
            struct.pack(
                "<BBBBHHII",
                dim,
                dim,
                0,
                0,
                1,
                32,
                len(png_data),
                offset,
            )
        )
        payload.extend(png_data)
        offset += len(png_data)

    output_path.write_bytes(header + bytes(dir_entries) + bytes(payload))
    return output_path


def sync_editable_src(bundle_dir: Path = BUNDLE_DIR) -> None:
    """Copy clean `src/` Python files and README into `dist/RocketStats/`."""
    dst_src = bundle_dir / "src"
    if dst_src.exists():
        shutil.rmtree(dst_src)
    shutil.copytree(
        PROJECT_ROOT / "src",
        dst_src,
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"),
    )
    readme = PROJECT_ROOT / "README.md"
    if readme.exists():
        shutil.copy2(readme, bundle_dir / "README.md")


def create_release_zip(bundle_dir: Path = BUNDLE_DIR, zip_path: Path = ZIP_PATH) -> Path:
    """Package `dist/RocketStats/` into `dist/RocketStats.zip` ready to share."""
    if zip_path.exists():
        zip_path.unlink()
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for file_path in sorted(bundle_dir.rglob("*")):
            if file_path.is_dir():
                continue
            if "__pycache__" in file_path.parts or file_path.suffix in (".pyc", ".pyo"):
                continue
            arcname = Path(bundle_dir.name) / file_path.relative_to(bundle_dir)
            zf.write(file_path, arcname.as_posix())
    return zip_path


def build_bundle(*, update_only: bool = False) -> int:
    if update_only:
        exe_path = BUNDLE_DIR / "RocketStats.exe"
        if not exe_path.exists():
            print(
                "[Build] No existe dist/RocketStats/RocketStats.exe todavía. "
                "Ejecuta primero `python build_exe.py` sin --update-only.",
                flush=True,
            )
            return 1
        print("[Build] Sincronizando carpeta editable src/ (sin recompilar el .exe)...", flush=True)
        sync_editable_src(BUNDLE_DIR)
        zip_out = create_release_zip(BUNDLE_DIR, ZIP_PATH)
        size_mb = zip_out.stat().st_size / (1024 * 1024)
        print(f"[Build] ¡Actualizado! ZIP listo en: {zip_out} ({size_mb:.1f} MB)", flush=True)
        return 0

    # Clean old single-file dist\RocketStats.exe if it exists from an earlier build.
    old_onefile = DIST_ROOT / "RocketStats.exe"
    if old_onefile.exists() and old_onefile.is_file():
        old_onefile.unlink()

    print("[Build] Generando icono assets/rocketstats.ico ...", flush=True)
    generate_ico(ICON_PATH)

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onedir",
        "--windowed",
        "--name",
        "RocketStats",
        "--icon",
        str(ICON_PATH),
    ]
    for mod in EXCLUDED_MODULES:
        cmd.extend(["--exclude-module", mod])
    cmd.append(str(PROJECT_ROOT / "launcher.py"))

    print("[Build] Compilando lanzador RocketStats.exe (--onedir)...", flush=True)
    result = subprocess.run(cmd, cwd=str(PROJECT_ROOT), check=False)
    if result.returncode != 0:
        return result.returncode

    print("[Build] Copiando carpeta editable src/ junto a RocketStats.exe...", flush=True)
    sync_editable_src(BUNDLE_DIR)

    print("[Build] Generando paquete ZIP distribuible dist/RocketStats.zip...", flush=True)
    zip_out = create_release_zip(BUNDLE_DIR, ZIP_PATH)
    size_mb = zip_out.stat().st_size / (1024 * 1024)
    print(
        f"[Build] ¡Listo!\n"
        f"  - Carpeta ejecutable: {BUNDLE_DIR}\n"
        f"  - Código editable:    {BUNDLE_DIR / 'src'}\n"
        f"  - ZIP para compartir: {zip_out} ({size_mb:.1f} MB)",
        flush=True,
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Empaqueta RocketStats en ZIP con .exe + src/ editable.")
    parser.add_argument(
        "--update-only",
        action="store_true",
        help="Solo copia tus cambios de src/ y regenera RocketStats.zip sin recompilar el .exe.",
    )
    args = parser.parse_args(argv)
    return build_bundle(update_only=args.update_only)


if __name__ == "__main__":
    raise SystemExit(main())
