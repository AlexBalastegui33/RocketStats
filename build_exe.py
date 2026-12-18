"""Build script for RocketStats portable bundle, release ZIPs, and RocketStatsInstaller.exe.

Modes:
- Full build (app + ZIPs + RocketStatsInstaller.exe):
      python build_exe.py
- Fast code update (NO recompiling .exe — syncs `src/` + regenerates ZIPs in <1s):
      python build_exe.py --update-only
- Rebuild only the standalone installer/updater `.exe`:
      python build_exe.py --installer-only
"""

from __future__ import annotations

import argparse
import json
import shutil
import struct
import subprocess
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from PySide6.QtCore import QBuffer, QIODevice, QPointF, Qt
from PySide6.QtGui import QColor, QGuiApplication, QPainter, QPainterPath, QPen, QPixmap

from src import RUNTIME_VERSION, __version__

PROJECT_ROOT = Path(__file__).resolve().parent
ASSETS_DIR = PROJECT_ROOT / "assets"
ICON_PATH = ASSETS_DIR / "rocketstats.ico"
DIST_ROOT = PROJECT_ROOT / "dist"
BUNDLE_DIR = DIST_ROOT / "RocketStats"
FULL_ZIP_PATH = DIST_ROOT / "RocketStats.zip"
SRC_ZIP_PATH = DIST_ROOT / "RocketStats-src.zip"
INSTALLER_EXE_PATH = DIST_ROOT / "RocketStatsInstaller.exe"

# User data folders/files MUST NEVER be packaged inside release ZIPs.
EXCLUDED_USER_DATA: frozenset[str] = frozenset(
    {"data", "logs", "config.json", "rocketstatsinstaller.exe"}
)

# Exclude `src` so Python code is ALWAYS loaded live from the editable `src/`
# folder next to RocketStats.exe, plus exclude heavy unused Qt6 modules.
EXCLUDED_APP_MODULES: tuple[str, ...] = (
    "src",
    "installer",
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

# Installer uses pure stdlib + tkinter -> exclude PySide6 completely so it stays tiny (~11 MB)!
EXCLUDED_INSTALLER_MODULES: tuple[str, ...] = (
    "PySide6",
    "shiboken6",
    "src",
    "pytest",
    "unittest",
    "pydoc",
    "sqlite3",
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


def write_version_metadata(bundle_dir: Path, version_tag: str | None = None) -> None:
    tag = version_tag or f"v{__version__}"
    payload = {
        "version": tag,
        "runtime_version": RUNTIME_VERSION,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    (bundle_dir / "version.json").write_text(
        json.dumps(payload, indent=2) + "\n",
        encoding="utf-8",
    )


def sync_editable_src(bundle_dir: Path = BUNDLE_DIR, version_tag: str | None = None) -> None:
    """Copy clean `src/` Python files, README, and version.json into `dist/RocketStats/`."""
    dst_src = bundle_dir / "src"
    if dst_src.exists():
        shutil.rmtree(dst_src)
    shutil.copytree(
        PROJECT_ROOT / "src",
        dst_src,
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"),
    )
    src_ranks = ASSETS_DIR / "ranks"
    if src_ranks.is_dir():
        dst_ranks = bundle_dir / "assets" / "ranks"
        if dst_ranks.exists():
            shutil.rmtree(dst_ranks)
        shutil.copytree(src_ranks, dst_ranks)
    readme = PROJECT_ROOT / "README.md"
    if readme.exists():
        shutil.copy2(readme, bundle_dir / "README.md")
    write_version_metadata(bundle_dir, version_tag=version_tag)


def create_release_zips(
    bundle_dir: Path = BUNDLE_DIR,
    full_zip_path: Path = FULL_ZIP_PATH,
    src_zip_path: Path = SRC_ZIP_PATH,
) -> tuple[Path, Path]:
    """Generate both `RocketStats.zip` (full) and `RocketStats-src.zip` (~50 KB code-only).

    Strictly excludes user data (`data/`, `logs/`, `config.json`, `*.db*`, `*.log`).
    """
    for zp in (full_zip_path, src_zip_path):
        if zp.exists():
            zp.unlink()

    with zipfile.ZipFile(
        full_zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6
    ) as zfull:
        for file_path in sorted(bundle_dir.rglob("*")):
            if file_path.is_dir():
                continue
            rel = file_path.relative_to(bundle_dir)
            if rel.parts[0].lower() in EXCLUDED_USER_DATA:
                continue
            if "__pycache__" in rel.parts or file_path.suffix.lower() in (
                ".pyc",
                ".pyo",
                ".db",
                ".db-wal",
                ".db-shm",
                ".log",
            ):
                continue
            arcname = Path(bundle_dir.name) / rel
            zfull.write(file_path, arcname.as_posix())

    with zipfile.ZipFile(
        src_zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6
    ) as zsrc:
        for rel_root in (bundle_dir / "src", bundle_dir / "assets" / "ranks"):
            if not rel_root.exists():
                continue
            for file_path in sorted(rel_root.rglob("*")):
                if file_path.is_dir():
                    continue
                rel = file_path.relative_to(bundle_dir)
                if "__pycache__" in rel.parts or file_path.suffix.lower() in (".pyc", ".pyo"):
                    continue
                zsrc.write(file_path, rel.as_posix())
        for extra in ("README.md", "version.json"):
            extra_path = bundle_dir / extra
            if extra_path.is_file():
                zsrc.write(extra_path, extra)

    return full_zip_path, src_zip_path


def build_installer_exe() -> int:
    """Compile standalone `dist/RocketStatsInstaller.exe` (~11 MB, pure tkinter + stdlib)."""
    if not ICON_PATH.exists():
        generate_ico(ICON_PATH)

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onefile",
        "--windowed",
        "--name",
        "RocketStatsInstaller",
        "--icon",
        str(ICON_PATH),
    ]
    for mod in EXCLUDED_INSTALLER_MODULES:
        cmd.extend(["--exclude-module", mod])
    cmd.append(str(PROJECT_ROOT / "installer" / "installer_gui.py"))

    print("[Build] Compilando instalador/actualizador dist/RocketStatsInstaller.exe...", flush=True)
    result = subprocess.run(cmd, cwd=str(PROJECT_ROOT), check=False)
    if result.returncode == 0 and INSTALLER_EXE_PATH.exists():
        size_mb = INSTALLER_EXE_PATH.stat().st_size / (1024 * 1024)
        print(
            f"[Build] ¡Instalador listo! {INSTALLER_EXE_PATH} ({size_mb:.1f} MB)",
            flush=True,
        )
    return result.returncode


def build_bundle(
    *,
    update_only: bool = False,
    installer_only: bool = False,
    version_tag: str | None = None,
) -> int:
    if installer_only:
        return build_installer_exe()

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
        sync_editable_src(BUNDLE_DIR, version_tag=version_tag)
        full_zip, src_zip = create_release_zips(BUNDLE_DIR, FULL_ZIP_PATH, SRC_ZIP_PATH)
        print(
            f"[Build] ¡Actualizado!\n"
            f"  - Full ZIP: {full_zip} ({full_zip.stat().st_size / (1024 * 1024):.1f} MB)\n"
            f"  - Src ZIP:  {src_zip} ({src_zip.stat().st_size / 1024:.1f} KB)",
            flush=True,
        )
        return 0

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
    for mod in EXCLUDED_APP_MODULES:
        cmd.extend(["--exclude-module", mod])
    cmd.append(str(PROJECT_ROOT / "launcher.py"))

    print("[Build] Compilando lanzador RocketStats.exe (--onedir)...", flush=True)
    result = subprocess.run(cmd, cwd=str(PROJECT_ROOT), check=False)
    if result.returncode != 0:
        return result.returncode

    print("[Build] Copiando carpeta editable src/ y generando ZIPs de Release...", flush=True)
    sync_editable_src(BUNDLE_DIR, version_tag=version_tag)
    full_zip, src_zip = create_release_zips(BUNDLE_DIR, FULL_ZIP_PATH, SRC_ZIP_PATH)

    rc = build_installer_exe()
    if rc != 0:
        return rc

    print(
        f"[Build] ¡Build completo!\n"
        f"  - App portátil:       {BUNDLE_DIR}\n"
        f"  - Full ZIP:           {full_zip} ({full_zip.stat().st_size / (1024 * 1024):.1f} MB)\n"
        f"  - Src-only ZIP:       {src_zip} ({src_zip.stat().st_size / 1024:.1f} KB)\n"
        f"  - Instalador/Updater: {INSTALLER_EXE_PATH} ({INSTALLER_EXE_PATH.stat().st_size / (1024 * 1024):.1f} MB)",
        flush=True,
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Empaqueta RocketStats portátil, los ZIPs de Release y RocketStatsInstaller.exe."
    )
    parser.add_argument(
        "--update-only",
        action="store_true",
        help="Solo copia cambios de src/ y regenera RocketStats.zip + RocketStats-src.zip (<1s).",
    )
    parser.add_argument(
        "--installer-only",
        action="store_true",
        help="Compila únicamente dist/RocketStatsInstaller.exe.",
    )
    parser.add_argument(
        "--version",
        type=str,
        default=None,
        help="Etiqueta de versión para escribir en version.json (p. ej. v1.0.0).",
    )
    args = parser.parse_args(argv)
    return build_bundle(
        update_only=args.update_only,
        installer_only=args.installer_only,
        version_tag=args.version,
    )


if __name__ == "__main__":
    raise SystemExit(main())
