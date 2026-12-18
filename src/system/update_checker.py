"""Lightweight GitHub Releases update checker for RocketStats."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from src import __version__
from src.config import default_app_data_dir

GITHUB_OWNER = "AlexBalastegui33"
GITHUB_REPO = "RocketStats"
LATEST_RELEASE_PAGE = f"https://github.com/{GITHUB_OWNER}/{GITHUB_REPO}/releases/latest"


@dataclass(frozen=True)
class UpdateCheckResult:
    """Outcome of checking GitHub Releases against the installed version."""

    current_version: str
    latest_version: str
    update_available: bool
    release_url: str
    installer_download_url: str
    notes: str = ""


def _normalize_tag(tag: str) -> str:
    cleaned = tag.strip()
    if cleaned.lower().startswith("v"):
        return cleaned[1:]
    return cleaned


def _version_tuple(tag: str) -> tuple[int, ...]:
    parts: list[int] = []
    for token in _normalize_tag(tag).split("."):
        digits = "".join(ch for ch in token if ch.isdigit())
        if digits:
            parts.append(int(digits))
    return tuple(parts)


def is_newer_version(current_tag: str, latest_tag: str) -> bool:
    """Return True if `latest_tag` is strictly newer than `current_tag`."""
    cur_t = _version_tuple(current_tag)
    lat_t = _version_tuple(latest_tag)
    if cur_t and lat_t:
        max_len = max(len(cur_t), len(lat_t))
        cur_pad = cur_t + (0,) * (max_len - len(cur_t))
        lat_pad = lat_t + (0,) * (max_len - len(lat_t))
        return lat_pad > cur_pad
    return _normalize_tag(latest_tag) != _normalize_tag(current_tag)


def get_installed_version(app_dir: Path | None = None) -> str:
    """Read installed version from `version.json`, falling back to `src.__version__`."""
    base = app_dir if app_dir is not None else default_app_data_dir()
    ver_file = base / "version.json"
    if ver_file.is_file():
        try:
            raw = json.loads(ver_file.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and raw.get("version"):
                return str(raw["version"]).strip()
        except (OSError, json.JSONDecodeError):
            pass
    return f"v{__version__}"


def find_local_installer(
    app_dir: Path | None = None,
    *,
    include_downloads: bool = False,
) -> Path | None:
    """Locate RocketStatsInstaller.exe next to the app (or optionally in Downloads)."""
    base = app_dir if app_dir is not None else default_app_data_dir()
    candidates: list[Path] = [
        base / "RocketStatsInstaller.exe",
        base.parent / "RocketStatsInstaller.exe",
    ]
    if include_downloads:
        candidates.append(Path.home() / "Downloads" / "RocketStatsInstaller.exe")
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def check_for_updates(
    *,
    owner: str = GITHUB_OWNER,
    repo: str = GITHUB_REPO,
    app_dir: Path | None = None,
    timeout: float = 10.0,
) -> UpdateCheckResult:
    """Query GitHub Releases API for the latest RocketStats version."""
    current = get_installed_version(app_dir)
    api_url = f"https://api.github.com/repos/{owner}/{repo}/releases/latest"
    req = urllib.request.Request(
        api_url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "RocketStats-App/1.0",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"Error consultando GitHub (HTTP {exc.code}).") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Sin conexión con GitHub ({exc.reason}).") from exc
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Respuesta inválida de GitHub: {exc}") from exc

    latest_tag = str(data.get("tag_name") or "").strip()
    if not latest_tag:
        raise RuntimeError("No se encontró ninguna release publicada en GitHub.")

    html_url = str(data.get("html_url") or LATEST_RELEASE_PAGE)
    installer_url = html_url
    for asset in data.get("assets", []):
        if (
            isinstance(asset, dict)
            and str(asset.get("name", "")).lower() == "rocketstatsinstaller.exe"
        ):
            dl = str(asset.get("browser_download_url") or "")
            if dl:
                installer_url = dl
            break

    raw_body = str(data.get("body") or "")
    # Strip internal HTML comments like <!-- runtime_version:1 --> for display.
    clean_lines = [
        ln for ln in raw_body.splitlines() if not ln.strip().startswith("<!--")
    ]
    notes = "\n".join(clean_lines).strip()
    if len(notes) > 300:
        notes = notes[:297].rstrip() + "..."

    return UpdateCheckResult(
        current_version=current,
        latest_version=latest_tag,
        update_available=is_newer_version(current, latest_tag),
        release_url=html_url,
        installer_download_url=installer_url,
        notes=notes,
    )
