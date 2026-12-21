"""Pure-stdlib portable installer & updater engine for RocketStats.

Guarantees:
- 100% portable: installs/updates ONLY inside the user-selected folder.
- NEVER creates, downloads, overwrites, or deletes user data (`data/`, `logs/`,
  `config.json`, `*.db*`, `*.log`). Those are created by RocketStats.exe on first boot.
- Supports both full installs (`RocketStats.zip`) and instant ~50 KB code-only
  updates (`RocketStats-src.zip`) when the embedded runtime version matches.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

DEFAULT_GITHUB_OWNER = "AlexBalastegui33"
DEFAULT_GITHUB_REPO = "RocketStats"

FULL_ZIP_ASSET_NAME = "RocketStats.zip"
SRC_ZIP_ASSET_NAME = "RocketStats-src.zip"
VERSION_FILE_NAME = "version.json"

PROTECTED_TOP_LEVEL_NAMES: frozenset[str] = frozenset(
    {
        "data",
        "logs",
        "config.json",
        "rocketstatsinstaller.exe",
    }
)
PROTECTED_FILE_SUFFIXES: frozenset[str] = frozenset(
    {
        ".db",
        ".db-wal",
        ".db-shm",
        ".log",
    }
)

_RUNTIME_MARKER_RE = re.compile(r"runtime_version\s*:\s*([A-Za-z0-9._-]+)", re.I)

UpdateMode = Literal["full", "src_only"]


class UpdaterError(RuntimeError):
    """User-facing error raised during release lookup, download, or extraction."""


@dataclass(frozen=True)
class ReleaseAsset:
    name: str
    download_url: str
    api_url: str
    size: int


@dataclass(frozen=True)
class ReleaseInfo:
    tag_name: str
    name: str
    body: str
    runtime_version: str
    full_zip: ReleaseAsset | None
    src_zip: ReleaseAsset | None
    html_url: str = ""


@dataclass(frozen=True)
class InstalledInfo:
    version: str
    runtime_version: str
    has_runtime: bool


@dataclass(frozen=True)
class UpdatePlan:
    mode: UpdateMode
    asset: ReleaseAsset
    is_fresh_install: bool


def default_portable_install_dir() -> Path:
    """Default portable folder: next to installer if RocketStats.exe is there, else Documents\\RocketStats."""
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        if (exe_dir / "RocketStats.exe").exists():
            return exe_dir
    user_profile = os.environ.get("USERPROFILE")
    base = Path(user_profile) if user_profile else Path.home()
    return base / "Documents" / "RocketStats"


def resolve_install_dir(selected: Path | str) -> Path:
    """Ensure RocketStats installs inside a dedicated `RocketStats` subfolder.

    - If `selected` is already named `RocketStats` (case-insensitive), use it directly
      (never create a redundant `RocketStats/RocketStats`).
    - If `selected` already contains an existing `RocketStats.exe` or `version.json`,
      keep it as-is so custom-named existing installations update in place.
    - Otherwise append `RocketStats` so files are never dumped into a parent folder's root.
    """
    raw = str(selected).strip().rstrip("\\/")
    if not raw:
        return default_portable_install_dir()
    # Handle drive roots like "C:" -> "C:\\"
    if len(raw) == 2 and raw[1] == ":":
        path = Path(raw + os.sep)
    else:
        path = Path(raw)

    if path.name.lower() == "rocketstats":
        return path
    if (path / "RocketStats.exe").is_file() or (path / VERSION_FILE_NAME).is_file():
        return path
    return path / "RocketStats"


def is_protected_user_path(rel_path: Path) -> bool:
    """Return True if `rel_path` belongs to user data or is unsafe (path traversal)."""
    if rel_path.is_absolute() or ".." in rel_path.parts or not rel_path.parts:
        return True
    top = rel_path.parts[0].lower()
    if top in PROTECTED_TOP_LEVEL_NAMES:
        return True
    name_lower = rel_path.name.lower()
    if name_lower in PROTECTED_TOP_LEVEL_NAMES:
        return True
    for suffix in PROTECTED_FILE_SUFFIXES:
        if name_lower.endswith(suffix):
            return True
    return False


def read_installed_info(install_dir: Path) -> InstalledInfo | None:
    """Inspect `install_dir` to detect whether RocketStats is already installed."""
    exe_exists = (install_dir / "RocketStats.exe").exists()
    internal_exists = (install_dir / "_internal").is_dir()
    src_exists = (install_dir / "src" / "main.py").exists()
    has_runtime = exe_exists and internal_exists

    if not exe_exists and not src_exists:
        return None

    version_path = install_dir / VERSION_FILE_NAME
    if version_path.exists():
        try:
            raw = json.loads(version_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return InstalledInfo(
                    version=str(raw.get("version") or "desconocida"),
                    runtime_version=str(raw.get("runtime_version") or "0"),
                    has_runtime=has_runtime,
                )
        except (OSError, json.JSONDecodeError):
            pass

    return InstalledInfo(
        version="instalada (sin versión)",
        runtime_version="0",
        has_runtime=has_runtime,
    )


def parse_runtime_version(release_body: str) -> str:
    """Extract runtime_version marker from release notes (defaults to '1')."""
    match = _RUNTIME_MARKER_RE.search(release_body or "")
    if match:
        return match.group(1).strip()
    return "1"


def fetch_latest_release(
    owner: str = DEFAULT_GITHUB_OWNER,
    repo: str = DEFAULT_GITHUB_REPO,
    *,
    token: str | None = None,
    timeout: float = 15.0,
) -> ReleaseInfo:
    """Fetch the latest GitHub Release metadata for `owner/repo`."""
    url = f"https://api.github.com/repos/{owner}/{repo}/releases/latest"
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "RocketStats-Installer/1.0",
    }
    if token and token.strip():
        headers["Authorization"] = f"Bearer {token.strip()}"

    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise UpdaterError(
                f"No se encontró ninguna Release accesible en {owner}/{repo}.\n"
                "Comprueba que el repositorio sea público (o introduce un token de GitHub) "
                "y que exista al menos una Release publicada con RocketStats.zip."
            ) from exc
        if exc.code == 401:
            raise UpdaterError("Token de GitHub inválido o expirado (HTTP 401).") from exc
        if exc.code == 403:
            raise UpdaterError(
                "Límite de peticiones de GitHub alcanzado o sin permisos (HTTP 403)."
            ) from exc
        raise UpdaterError(f"Error consultando GitHub Releases (HTTP {exc.code}).") from exc
    except urllib.error.URLError as exc:
        raise UpdaterError(
            f"Sin conexión con GitHub. Revisa tu conexión a internet.\n({exc.reason})"
        ) from exc
    except (OSError, json.JSONDecodeError) as exc:
        raise UpdaterError(f"Error leyendo la respuesta de GitHub: {exc}") from exc

    full_asset: ReleaseAsset | None = None
    src_asset: ReleaseAsset | None = None

    for item in data.get("assets", []):
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "")
        asset = ReleaseAsset(
            name=name,
            download_url=str(item.get("browser_download_url") or ""),
            api_url=str(item.get("url") or ""),
            size=int(item.get("size") or 0),
        )
        if name.lower() == FULL_ZIP_ASSET_NAME.lower():
            full_asset = asset
        elif name.lower() == SRC_ZIP_ASSET_NAME.lower():
            src_asset = asset

    body = str(data.get("body") or "")
    return ReleaseInfo(
        tag_name=str(data.get("tag_name") or "v1.0.0"),
        name=str(data.get("name") or data.get("tag_name") or "RocketStats"),
        body=body,
        runtime_version=parse_runtime_version(body),
        full_zip=full_asset,
        src_zip=src_asset,
        html_url=str(data.get("html_url") or ""),
    )


def choose_update_plan(
    installed: InstalledInfo | None,
    release: ReleaseInfo,
    *,
    force_full: bool = False,
) -> UpdatePlan:
    """Decide whether to perform a fast src-only update (~50 KB) or full install."""
    if (
        not force_full
        and installed is not None
        and installed.has_runtime
        and installed.runtime_version == release.runtime_version
        and release.src_zip is not None
    ):
        return UpdatePlan(mode="src_only", asset=release.src_zip, is_fresh_install=False)

    if release.full_zip is None:
        raise UpdaterError(
            f"La release {release.tag_name} no contiene {FULL_ZIP_ASSET_NAME}."
        )
    return UpdatePlan(
        mode="full",
        asset=release.full_zip,
        is_fresh_install=(installed is None),
    )


def stop_running_rocketstats() -> None:
    """Stop any running RocketStats.exe so files can be cleanly updated."""
    if sys.platform != "win32":
        return
    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    try:
        subprocess.run(
            ["taskkill", "/IM", "RocketStats.exe", "/F"],
            capture_output=True,
            timeout=5.0,
            creationflags=creation_flags,
            check=False,
        )
        time.sleep(0.4)
    except (OSError, subprocess.TimeoutExpired):
        pass


def download_release_asset(
    asset: ReleaseAsset,
    dest_path: Path,
    *,
    token: str | None = None,
    progress_cb: Callable[[int, int], None] | None = None,
    cancel_event: threading.Event | None = None,
    timeout: float = 30.0,
) -> Path:
    """Download a GitHub release asset to `dest_path` with progress & cancellation."""
    headers = {"User-Agent": "RocketStats-Installer/1.0"}
    if token and token.strip() and asset.api_url:
        url = asset.api_url
        headers["Authorization"] = f"Bearer {token.strip()}"
        headers["Accept"] = "application/octet-stream"
    else:
        url = asset.download_url

    dest_path.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp, dest_path.open("wb") as out:
            total = int(resp.headers.get("Content-Length") or asset.size or 0)
            downloaded = 0
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    raise UpdaterError("Operación cancelada por el usuario.")
                chunk = resp.read(64 * 1024)
                if not chunk:
                    break
                out.write(chunk)
                downloaded += len(chunk)
                if progress_cb is not None:
                    progress_cb(downloaded, total)
    except UpdaterError:
        dest_path.unlink(missing_ok=True)
        raise
    except (urllib.error.URLError, OSError) as exc:
        dest_path.unlink(missing_ok=True)
        raise UpdaterError(f"Error descargando {asset.name}: {exc}") from exc

    return dest_path


def _find_extracted_root(staging_dir: Path, mode: UpdateMode) -> Path:
    """Handle both `RocketStats/RocketStats.exe` and flat ZIP layouts cleanly."""
    if mode == "full":
        if (staging_dir / "RocketStats.exe").exists():
            return staging_dir
        nested = staging_dir / "RocketStats"
        if (nested / "RocketStats.exe").exists():
            return nested
        for candidate in staging_dir.iterdir():
            if candidate.is_dir() and (candidate / "RocketStats.exe").exists():
                return candidate
        raise UpdaterError("El archivo ZIP descargado no contiene RocketStats.exe.")

    # src_only mode
    if (staging_dir / "src" / "main.py").exists():
        return staging_dir
    nested = staging_dir / "RocketStats"
    if (nested / "src" / "main.py").exists():
        return nested
    for candidate in staging_dir.iterdir():
        if candidate.is_dir() and (candidate / "src" / "main.py").exists():
            return candidate
    raise UpdaterError("El archivo de actualización no contiene una carpeta src/ válida.")


def _replace_directory_safely(src_dir: Path, dst_dir: Path) -> None:
    if dst_dir.exists():
        shutil.rmtree(dst_dir)
    shutil.copytree(src_dir, dst_dir)


def apply_zip_update(
    zip_path: Path,
    install_dir: Path,
    *,
    mode: UpdateMode,
    release_tag: str,
    runtime_version: str,
) -> Path:
    """Install or update RocketStats inside `install_dir` without ever touching user data.

    Protected paths (`data/`, `logs/`, `config.json`, `*.db*`, `*.log`,
    `RocketStatsInstaller.exe`) are NEVER created, overwritten, or removed.
    """
    install_dir.mkdir(parents=True, exist_ok=True)
    staging_dir = install_dir / ".rocketstats_update_tmp"
    if staging_dir.exists():
        shutil.rmtree(staging_dir, ignore_errors=True)
    staging_dir.mkdir(parents=True, exist_ok=True)

    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            for member in zf.infolist():
                rel = Path(member.filename)
                if rel.is_absolute() or ".." in rel.parts:
                    continue
                # Strip optional top-level `RocketStats/` folder when checking protection.
                check_rel = (
                    Path(*rel.parts[1:])
                    if len(rel.parts) > 1 and rel.parts[0].lower() == "rocketstats"
                    else rel
                )
                if is_protected_user_path(check_rel):
                    continue
                zf.extract(member, staging_dir)

        extracted_root = _find_extracted_root(staging_dir, mode)

        # Always update `src/` cleanly (code files only).
        src_folder = extracted_root / "src"
        if src_folder.is_dir():
            _replace_directory_safely(src_folder, install_dir / "src")

        # Always update `assets/` (rank icons + thresholds.json) when included.
        assets_folder = extracted_root / "assets"
        if assets_folder.is_dir():
            _replace_directory_safely(assets_folder, install_dir / "assets")

        # Update README.md if included.
        readme_src = extracted_root / "README.md"
        if readme_src.is_file():
            shutil.copy2(readme_src, install_dir / "README.md")

        if mode == "full":
            exe_src = extracted_root / "RocketStats.exe"
            if exe_src.is_file():
                shutil.copy2(exe_src, install_dir / "RocketStats.exe")

            internal_src = extracted_root / "_internal"
            if internal_src.is_dir():
                _replace_directory_safely(internal_src, install_dir / "_internal")

        # Record installed version metadata for future instant updates.
        version_payload = {
            "version": release_tag,
            "runtime_version": runtime_version,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        (install_dir / VERSION_FILE_NAME).write_text(
            json.dumps(version_payload, indent=2) + "\n",
            encoding="utf-8",
        )
    finally:
        shutil.rmtree(staging_dir, ignore_errors=True)

    return install_dir


def ensure_start_menu_shortcut(target_exe: Path) -> bool:
    """Create/update Start Menu Programs shortcut so Windows Search finds RocketStats."""
    if sys.platform != "win32":
        return False
    exe = target_exe.resolve()
    if not exe.is_file():
        return False
    appdata = os.environ.get("APPDATA")
    base = Path(appdata) if appdata else (Path.home() / "AppData" / "Roaming")
    lnk_path = base / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "RocketStats.lnk"
    ico = exe.parent / "assets" / "rocketstats.ico"
    icon_loc = str(ico) if ico.is_file() else f"{exe},0"

    def _q(val: str) -> str:
        return "'" + val.replace("'", "''") + "'"

    script = (
        "$ws = New-Object -ComObject WScript.Shell; "
        f"$sc = $ws.CreateShortcut({_q(str(lnk_path))}); "
        f"$sc.TargetPath = {_q(str(exe))}; "
        f"$sc.WorkingDirectory = {_q(str(exe.parent))}; "
        f"$sc.IconLocation = {_q(icon_loc)}; "
        "$sc.Description = 'RocketStats — Rocket League Overlays & Desktop Analytics'; "
        "$sc.Save();"
    )
    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    try:
        lnk_path.parent.mkdir(parents=True, exist_ok=True)
        proc = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
                script,
            ],
            capture_output=True,
            text=True,
            timeout=8.0,
            creationflags=creation_flags,
            check=False,
        )
        return proc.returncode == 0 and lnk_path.is_file()
    except (OSError, subprocess.SubprocessError):
        return False
