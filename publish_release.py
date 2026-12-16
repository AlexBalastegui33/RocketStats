"""One-command helper to build and publish a GitHub Release for RocketStatsInstaller.exe.

Usage:
    python publish_release.py v1.0.0 --notes "Primera versión portátil"
    python publish_release.py v1.0.1 --update-only --notes "Fix lectura MMR"
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

from build_exe import (
    FULL_ZIP_PATH,
    INSTALLER_EXE_PATH,
    SRC_ZIP_PATH,
    build_bundle,
)
from src import RUNTIME_VERSION

PROJECT_ROOT = Path(__file__).resolve().parent


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Compila y publica una Release en GitHub para que RocketStatsInstaller.exe la descargue."
    )
    parser.add_argument("tag", help="Etiqueta de la release, por ejemplo v1.0.0")
    parser.add_argument(
        "--notes",
        type=str,
        default="Actualización de RocketStats Overlay.",
        help="Notas de la versión visibles en GitHub Releases.",
    )
    parser.add_argument(
        "--update-only",
        action="store_true",
        help="No recompila los .exe; solo actualiza src/ y regenera los ZIPs antes de subir.",
    )
    args = parser.parse_args(argv)

    rc = build_bundle(update_only=args.update_only, version_tag=args.tag)
    if rc != 0:
        return rc

    assets = [p for p in (INSTALLER_EXE_PATH, FULL_ZIP_PATH, SRC_ZIP_PATH) if p.exists()]
    if not FULL_ZIP_PATH.exists() or not INSTALLER_EXE_PATH.exists():
        print(
            "[Release] Faltan artefactos en dist/. Ejecuta sin --update-only la primera vez.",
            flush=True,
        )
        return 1

    body = (
        f"{args.notes.strip()}\n\n"
        f"<!-- runtime_version:{RUNTIME_VERSION} -->\n\n"
        "### Cómo instalar o actualizar\n"
        "1. Descarga **`RocketStatsInstaller.exe`**.\n"
        "2. Ábrelo y elige tu carpeta portátil (ej. `Documentos\\RocketStats`).\n"
        "3. Pulsa **Instalar / Actualizar**. Tus datos (`data/`, `logs/`, `config.json`) nunca se tocan.\n"
    )

    cmd = [
        "gh",
        "release",
        "create",
        args.tag,
        *[str(a) for a in assets],
        "--title",
        f"RocketStats {args.tag}",
        "--notes",
        body,
    ]
    print(f"[Release] Publicando {args.tag} en GitHub...", flush=True)
    proc = subprocess.run(cmd, cwd=str(PROJECT_ROOT), check=False)
    return proc.returncode


if __name__ == "__main__":
    raise SystemExit(main())
