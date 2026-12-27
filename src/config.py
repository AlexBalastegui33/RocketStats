"""Configuration persistence and Rocket League path helpers."""

from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

from src.models import DEFAULT_PLAYLIST_ID

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def is_frozen_app() -> bool:
    """Return True when running as a packaged PyInstaller .exe."""
    return bool(getattr(sys, "frozen", False))


def default_app_data_dir() -> Path:
    """Return the persistent directory for config.json, data/, and logs/.

    RocketStats is 100% portable:
    - Packaged `.exe`: stores everything inside the folder next to `RocketStats.exe`.
    - Source / PyCharm: project root directory.
    """
    if is_frozen_app():
        return Path(sys.executable).resolve().parent
    return PROJECT_ROOT


DEFAULT_CONFIG_PATH = default_app_data_dir() / "config.json"

MIN_UI_SCALE = 0.65
MAX_UI_SCALE = 2.00
MIN_RANK_HEIGHT_SCALE = 0.55
MAX_RANK_HEIGHT_SCALE = 2.50


def clamp_ui_scale(value: object, default: float = 1.0) -> float:
    """Clamp and round overlay UI scale factor to a safe readable range."""
    try:
        numeric = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    if numeric != numeric:  # NaN guard
        return default
    clamped = max(MIN_UI_SCALE, min(MAX_UI_SCALE, numeric))
    return round(clamped, 2)


def clamp_rank_height_scale(value: object, default: float = 1.0) -> float:
    """Clamp independent vertical length scale for the RankViewer progress bar."""
    try:
        numeric = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    if numeric != numeric:
        return default
    clamped = max(MIN_RANK_HEIGHT_SCALE, min(MAX_RANK_HEIGHT_SCALE, numeric))
    return round(clamped, 2)


def _sanitize_hex_color(value: object) -> str:
    """Return normalized `#RRGGBB` string or empty string for default."""
    if not isinstance(value, str):
        return ""
    raw = value.strip()
    if not raw:
        return ""
    if not raw.startswith("#"):
        raw = f"#{raw}"
    if len(raw) == 7 and all(ch in "0123456789abcdefABCDEF" for ch in raw[1:]):
        return raw.upper()
    return ""


def _sanitize_club_members(value: object) -> list[dict[str, str]]:
    """Normalize persisted club member entries (`player_id`, `nickname`, `platform`)."""
    if not isinstance(value, list):
        return []
    out: list[dict[str, str]] = []
    seen_keys: set[str] = set()
    for item in value:
        if isinstance(item, str):
            nick = item.strip()
            if not nick:
                continue
            key = f"nick:{nick.lower()}"
            if key in seen_keys:
                continue
            seen_keys.add(key)
            out.append({"player_id": "", "nickname": nick, "platform": ""})
            continue
        if not isinstance(item, dict):
            continue
        pid = str(item.get("player_id") or "").strip()
        nick = str(item.get("nickname") or "").strip()
        plat = str(item.get("platform") or "").strip()
        if not pid and not nick:
            continue
        key = f"id:{pid.lower()}" if pid else f"nick:{nick.lower()}"
        if key in seen_keys:
            continue
        seen_keys.add(key)
        out.append({"player_id": pid, "nickname": nick or pid, "platform": plat})
    return out


def default_rocket_league_dir() -> Path:
    """Return the standard Rocket League user documents directory on Windows."""
    user_profile = os.environ.get("USERPROFILE")
    base = Path(user_profile) if user_profile else Path.home()
    return base / "Documents" / "My Games" / "Rocket League"


def default_launch_log_path() -> Path:
    """Return default path to Rocket League's Launch.log."""
    return default_rocket_league_dir() / "TAGame" / "Logs" / "Launch.log"


def default_stats_api_ini_path() -> Path:
    """Return default path to Rocket League's TAStatsAPI.ini."""
    return default_rocket_league_dir() / "TAGame" / "Config" / "TAStatsAPI.ini"


@dataclass
class AppConfig:
    """Persisted user configuration stored in config.json."""

    window_x: int = 24
    window_y: int = 24
    ui_scale: float = 1.0
    locked: bool = True
    expanded: bool = False
    overlay_mmr_visible: bool = True
    rank_overlay_x: int = -1
    rank_overlay_y: int = 160
    rank_overlay_scale: float = 1.0
    rank_overlay_height_scale: float = 1.0
    overlay_rank_visible: bool = True
    rank_show_on_searching: bool = True
    rank_show_on_post_match: bool = True
    rank_show_always: bool = False
    lobby_overlay_x: int = 24
    lobby_overlay_y: int = 120
    lobby_overlay_scale: float = 1.0
    overlay_lobby_visible: bool = True
    lobby_only_if_known: bool = False
    lobby_hold_binding: str = ""
    auto_hide_in_match: bool = False
    default_playlist_id: int = DEFAULT_PLAYLIST_ID
    auto_detect_playlist: bool = True
    session_timeout_hours: float = 3.0
    stats_api_host: str = "127.0.0.1"
    stats_api_port: int = 49123
    launch_log_path: str = ""
    db_path: str = "data/tracker.db"
    telemetry_db_path: str = "data/match_telemetry.db"
    hotkey_toggle_expand: str = "F8"
    hotkey_toggle_lock: str = "F9"
    hotkey_restore_session: str = "F10"
    local_player_name: str = ""
    local_player_platform: str = ""
    local_player_id: str = ""
    mmr_bridge_enabled: bool = True
    mmr_bridge_url: str = "https://rocketstats-balas.duckdns.org"
    mmr_bridge_api_key: str = "a1c908fe45a89ab46013948eebf0daf13cd7f52a38972e8252cafb5fa9ec68b3"
    mmr_bridge_post_match_delay_sec: float = 22.0
    debug_mode: bool = False
    game_poll_interval_ms: int = 3000
    start_with_windows: bool = False
    first_run_completed: bool = False
    scoreboard_ocr_enabled: bool = False
    ocr_default_off_migrated: bool = True
    max_recent_matches: int = 8
    club_name: str = ""
    club_primary_color: str = ""
    club_secondary_color: str = ""
    club_members: list[dict[str, str]] = field(default_factory=list)

    def resolve_mmr_bridge_url(self) -> str:
        """Return configured MMR bridge URL (env var overrides config if set)."""
        env_url = os.environ.get("ROCKETSTATS_BRIDGE_URL", "").strip()
        if env_url:
            return env_url.rstrip("/")
        return self.mmr_bridge_url.strip().rstrip("/")

    def resolve_mmr_bridge_api_key(self) -> str:
        """Return configured MMR bridge API key (env var overrides config if set)."""
        env_key = os.environ.get("ROCKETSTATS_BRIDGE_API_KEY", "").strip()
        if env_key:
            return env_key
        return self.mmr_bridge_api_key.strip()

    def resolve_launch_log_path(self) -> Path:
        """Resolve Launch.log path, falling back to Rocket League's default location."""
        if self.launch_log_path.strip():
            return Path(os.path.expandvars(self.launch_log_path)).expanduser()
        return default_launch_log_path()

    def resolve_db_path(self, base_dir: Path | None = None) -> Path:
        """Resolve SQLite database path relative to app data dir when not absolute."""
        raw = Path(self.db_path)
        if raw.is_absolute():
            return raw
        root = base_dir if base_dir is not None else default_app_data_dir()
        return root / raw

    def resolve_telemetry_db_path(self, base_dir: Path | None = None) -> Path:
        """Resolve personal match telemetry SQLite path relative to app data dir."""
        raw = Path(self.telemetry_db_path)
        if raw.is_absolute():
            return raw
        root = base_dir if base_dir is not None else default_app_data_dir()
        return root / raw


def load_config(path: Path | None = None) -> AppConfig:
    """Load AppConfig from JSON, returning defaults if missing or invalid."""
    cfg_path = path if path is not None else DEFAULT_CONFIG_PATH
    if not cfg_path.exists():
        return AppConfig()
    try:
        raw_data = json.loads(cfg_path.read_text(encoding="utf-8"))
        if not isinstance(raw_data, dict):
            return AppConfig()
    except (OSError, json.JSONDecodeError):
        return AppConfig()

    defaults = asdict(AppConfig())
    filtered = {k: v for k, v in raw_data.items() if k in defaults}
    merged = {**defaults, **filtered}
    # One-time migration for configs created before OCR became opt-in (disabled by default):
    # ensures updating from an older version turns OCR off until explicitly enabled in Settings.
    if not bool(raw_data.get("ocr_default_off_migrated", False)):
        merged["scoreboard_ocr_enabled"] = False
        merged["ocr_default_off_migrated"] = True
    merged["ui_scale"] = clamp_ui_scale(merged.get("ui_scale", 1.0))
    merged["rank_overlay_scale"] = clamp_ui_scale(merged.get("rank_overlay_scale", 1.0))
    merged["rank_overlay_height_scale"] = clamp_rank_height_scale(
        merged.get("rank_overlay_height_scale", 1.0)
    )
    merged["lobby_overlay_scale"] = clamp_ui_scale(merged.get("lobby_overlay_scale", 1.0))
    merged["club_name"] = str(merged.get("club_name", "") or "").strip()
    merged["club_primary_color"] = _sanitize_hex_color(merged.get("club_primary_color", ""))
    merged["club_secondary_color"] = _sanitize_hex_color(merged.get("club_secondary_color", ""))
    merged["club_members"] = _sanitize_club_members(merged.get("club_members"))
    try:
        return AppConfig(**merged)
    except TypeError:
        return AppConfig()


def save_config(config: AppConfig, path: Path | None = None) -> Path:
    """Persist AppConfig to JSON safely using atomic replace."""
    cfg_path = path if path is not None else DEFAULT_CONFIG_PATH
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = cfg_path.with_suffix(".json.tmp")
    tmp_path.write_text(
        json.dumps(asdict(config), indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    tmp_path.replace(cfg_path)
    return cfg_path


def render_stats_api_ini(
    port: int = 49123,
    web_port: int = 49124,
    packet_send_rate: int = 5,
) -> str:
    """Generate the official Rocket League TAStatsAPI.ini content.

    Rocket League reads `[TAGame.MatchStatsExporter_TA]` on startup.
    `PacketSendRate=0` disables the Stats API; any value > 0 enables it
    (discrete events such as MatchEnded/GoalScored fire immediately regardless
    of the periodic UpdateState rate).
    """
    return (
        "[TAGame.MatchStatsExporter_TA]\n"
        f"Port={port}\n"
        f"WebPort={web_port}\n"
        f"PacketSendRate={packet_send_rate}\n"
    )


def _parse_stats_api_section(content: str) -> dict[str, str]:
    """Extract key=value pairs from [TAGame.MatchStatsExporter_TA]."""
    in_section = False
    values: dict[str, str] = {}
    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line or line.startswith((";", "#")):
            continue
        if line.startswith("[") and line.endswith("]"):
            in_section = line[1:-1].strip().lower() == "tagame.matchstatsexporter_ta"
            continue
        if in_section and "=" in line:
            key, val = line.split("=", 1)
            values[key.strip().lower()] = val.strip()
    return values


def _update_stats_api_ini_content(
    existing: str,
    *,
    port: int,
    web_port: int,
    packet_send_rate: int,
) -> str:
    """Update [TAGame.MatchStatsExporter_TA] in-place while preserving other sections."""
    lines = existing.splitlines()
    out: list[str] = []
    in_target = False
    found_target = False
    seen_port = False
    seen_rate = False

    def flush_missing() -> None:
        nonlocal seen_port, seen_rate
        if not seen_port:
            out.append(f"Port={port}")
            seen_port = True
        if not seen_rate:
            out.append(f"PacketSendRate={packet_send_rate}")
            seen_rate = True

    for raw_line in lines:
        stripped = raw_line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            if in_target:
                flush_missing()
            section_name = stripped[1:-1].strip().lower()
            in_target = section_name == "tagame.matchstatsexporter_ta"
            if in_target:
                found_target = True
            out.append(raw_line)
            continue

        if in_target and "=" in stripped and not stripped.startswith((";", "#")):
            key, _val = stripped.split("=", 1)
            key_lower = key.strip().lower()
            if key_lower == "port":
                out.append(f"Port={port}")
                seen_port = True
                continue
            if key_lower == "packetsendrate":
                out.append(f"PacketSendRate={packet_send_rate}")
                seen_rate = True
                continue

        out.append(raw_line)

    if in_target:
        flush_missing()

    if not found_target:
        if out and out[-1].strip() != "":
            out.append("")
        out.extend(
            [
                "[TAGame.MatchStatsExporter_TA]",
                f"Port={port}",
                f"WebPort={web_port}",
                f"PacketSendRate={packet_send_rate}",
            ]
        )

    return "\n".join(out).rstrip("\n") + "\n"


def is_stats_api_enabled(port: int = 49123, path: Path | None = None) -> bool:
    """Return True if TAStatsAPI.ini exists and has Port=<port> with PacketSendRate > 0."""
    ini_path = path if path is not None else default_stats_api_ini_path()
    if not ini_path.exists():
        return False
    existing = ini_path.read_text(encoding="utf-8", errors="replace")
    section = _parse_stats_api_section(existing)
    try:
        current_port = int(section.get("port", "0"))
        current_rate = int(section.get("packetsendrate", "0"))
    except ValueError:
        return False
    return current_port == port and current_rate > 0


def ensure_stats_api_ini(
    host: str = "127.0.0.1",
    port: int = 49123,
    path: Path | None = None,
    overwrite: bool = False,
    *,
    web_port: int = 49124,
    packet_send_rate: int = 5,
) -> tuple[Path, bool, str]:
    """Verify or enable TAStatsAPI.ini for Rocket League's official local Stats API.

    Preserves existing sections such as `[IniVersion]` and `WebPort` when updating.
    Returns (ini_path, created_or_updated, human_message).
    """
    del host  # Rocket League's MatchStatsExporter_TA always binds locally.
    ini_path = path if path is not None else default_stats_api_ini_path()

    if ini_path.exists():
        existing = ini_path.read_text(encoding="utf-8", errors="replace")
        section = _parse_stats_api_section(existing)
        try:
            current_port = int(section.get("port", "0"))
        except ValueError:
            current_port = 0
        try:
            current_rate = int(section.get("packetsendrate", "0"))
        except ValueError:
            current_rate = 0

        if current_port == port and current_rate > 0 and not overwrite:
            return (
                ini_path,
                False,
                (
                    f"TAStatsAPI.ini ya está habilitado correctamente en: {ini_path} "
                    f"(Port={current_port}, PacketSendRate={current_rate})"
                ),
            )

        if not overwrite:
            reason = (
                "PacketSendRate=0 (la Stats API viene desactivada por defecto)"
                if current_rate <= 0
                else f"Port={current_port} (se esperaba {port})"
            )
            return (
                ini_path,
                False,
                (
                    f"TAStatsAPI.ini ya existe en {ini_path}, pero tiene {reason}. "
                    "Usa `--setup-stats-api --force` para habilitarla conservando "
                    "el resto del archivo (WebPort / IniVersion)."
                ),
            )

        updated = _update_stats_api_ini_content(
            existing,
            port=port,
            web_port=web_port,
            packet_send_rate=packet_send_rate,
        )
        ini_path.write_text(updated, encoding="utf-8")
        return (
            ini_path,
            True,
            (
                f"TAStatsAPI.ini actualizado correctamente en: {ini_path} "
                f"(Port={port}, PacketSendRate={packet_send_rate}). "
                "Reinicia Rocket League si estaba abierto."
            ),
        )

    ini_path.parent.mkdir(parents=True, exist_ok=True)
    ini_path.write_text(
        render_stats_api_ini(
            port=port,
            web_port=web_port,
            packet_send_rate=packet_send_rate,
        ),
        encoding="utf-8",
    )
    return (
        ini_path,
        True,
        (
            f"TAStatsAPI.ini generado correctamente en: {ini_path} "
            f"(Port={port}, PacketSendRate={packet_send_rate})."
        ),
    )
