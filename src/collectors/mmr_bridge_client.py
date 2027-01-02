"""Lightweight stdlib HTTPS client and Qt worker for the private Go MMR bridge."""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

from PySide6.QtCore import QObject, Signal

from src.diagnostics import get_logger

DEFAULT_BRIDGE_URL = "https://rocketstats-balas.duckdns.org"
DEFAULT_BRIDGE_TIMEOUT_SEC = 15.0


@dataclass(frozen=True)
class BridgePlaylistMMR:
    """Normalized playlist MMR entry returned by `/v1/mmr`."""

    playlist_id: int
    playlist_name: str
    skill_rating: int
    raw_mmr: float
    mu: float | None = None
    sigma: float | None = None
    tier: int = 0
    tier_name: str = "Unranked"
    division: int = 0
    division_display: int = 0
    matches_played: int = 0


@dataclass(frozen=True)
class BridgeLookupResult:
    """Full player skill snapshot returned by the private Go MMR bridge."""

    platform: str
    player_id: str
    cached: bool
    fetched_at_utc: str
    playlists: dict[int, BridgePlaylistMMR]
    reason: str = ""


MISSING_KEY_MESSAGE = "Falta tu clave del servidor MMR."
REJECTED_KEY_MESSAGE = "El servidor MMR no acepta tu clave. Pide una nueva a quien lo administra."


class BridgeUnavailableError(RuntimeError):
    """Raised on 429/503/timeout/network failures so callers can back off cleanly."""

    def __init__(self, message: str, *, retry_after: int | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class BridgeAuthError(RuntimeError):
    """Raised when the bridge API key is missing or rejected (HTTP 401)."""


def _parse_retry_after(raw: str | None) -> int | None:
    if not raw:
        return None
    stripped = raw.strip()
    if stripped.isdigit():
        return max(1, int(stripped))
    return None


def _coerce_float(value: object) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def _coerce_int(value: object, default: int = 0) -> int:
    if isinstance(value, bool) or value is None:
        return default
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


def check_bridge_health(
    base_url: str,
    *,
    timeout: float = 8.0,
) -> dict[str, object]:
    """Query `GET /health` on the private bridge without sending credentials."""
    clean_base = base_url.strip().rstrip("/")
    if not clean_base:
        raise BridgeUnavailableError("URL del servidor MMR vacía.")
    url = f"{clean_base}/health"
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/json",
            "User-Agent": "RocketStats-Overlay/1.0",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise BridgeUnavailableError(f"El servidor respondió HTTP {exc.code} en /health.") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise BridgeUnavailableError(f"No se pudo conectar con {clean_base}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise BridgeUnavailableError("Respuesta JSON inválida en /health.") from exc

    if not isinstance(data, dict):
        raise BridgeUnavailableError("Respuesta inesperada en /health.")
    return data


def fetch_player_mmr(
    base_url: str,
    api_key: str,
    platform: str,
    player_id: str,
    *,
    username: str = "",
    timeout: float = DEFAULT_BRIDGE_TIMEOUT_SEC,
    reason: str = "",
) -> BridgeLookupResult:
    """Query `GET /v1/mmr` on the private Go bridge using Python's stdlib urllib."""
    clean_base = base_url.strip().rstrip("/")
    clean_key = api_key.strip()
    clean_platform = platform.strip().lower()
    clean_id = player_id.strip()
    clean_username = username.strip()

    if not clean_base:
        raise BridgeUnavailableError("URL del servidor MMR no configurada.")
    if not clean_key:
        raise BridgeAuthError(MISSING_KEY_MESSAGE)
    if not clean_platform or not clean_id:
        raise BridgeUnavailableError("Plataforma o ID de jugador no disponibles.")

    params = {"platform": clean_platform, "id": clean_id}
    if clean_username:
        params["username"] = clean_username
    query = urllib.parse.urlencode(params)
    url = f"{clean_base}/v1/mmr?{query}"
    req = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {clean_key}",
            "Accept": "application/json",
            "User-Agent": "RocketStats-Overlay/1.0",
        },
        method="GET",
    )

    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 401:
            raise BridgeAuthError(REJECTED_KEY_MESSAGE) from exc
        if exc.code == 403:
            raise BridgeAuthError(
                "Usuario no autorizado en la lista permitida del servidor MMR (HTTP 403)."
            ) from exc
        if exc.code in (429, 503):
            retry_after = _parse_retry_after(
                exc.headers.get("Retry-After") if exc.headers else None
            )
            raise BridgeUnavailableError(
                f"Servidor MMR temporalmente en pausa (HTTP {exc.code}).",
                retry_after=retry_after,
            ) from exc
        raise BridgeUnavailableError(f"Error HTTP {exc.code} consultando /v1/mmr.") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise BridgeUnavailableError(f"Error de red/timeout consultando /v1/mmr: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise BridgeUnavailableError("Respuesta JSON inválida desde /v1/mmr.") from exc

    if not isinstance(payload, dict):
        raise BridgeUnavailableError("Formato de respuesta inválido desde /v1/mmr.")

    playlists: dict[int, BridgePlaylistMMR] = {}
    raw_playlists = payload.get("playlists")
    if isinstance(raw_playlists, list):
        for entry in raw_playlists:
            if not isinstance(entry, dict):
                continue
            pid = _coerce_int(entry.get("playlist_id"), default=-1)
            skill_rating = _coerce_int(entry.get("skill_rating"), default=-1)
            if pid < 0 or skill_rating < 0:
                continue
            raw_mmr = _coerce_float(entry.get("raw_mmr"))
            playlists[pid] = BridgePlaylistMMR(
                playlist_id=pid,
                playlist_name=str(entry.get("playlist_name") or f"Playlist {pid}"),
                skill_rating=skill_rating,
                raw_mmr=raw_mmr if raw_mmr is not None else 0.0,
                mu=_coerce_float(entry.get("mu")),
                sigma=_coerce_float(entry.get("sigma")),
                tier=_coerce_int(entry.get("tier"), default=0),
                tier_name=str(entry.get("tier_name") or "Unranked"),
                division=_coerce_int(
                    entry.get("division"),
                    default=max(0, _coerce_int(entry.get("division_display"), default=1) - 1),
                ),
                division_display=_coerce_int(entry.get("division_display"), default=0),
                matches_played=_coerce_int(entry.get("matches_played"), default=0),
            )

    return BridgeLookupResult(
        platform=str(payload.get("platform") or clean_platform),
        player_id=str(payload.get("player_id") or clean_id),
        cached=bool(payload.get("cached", False)),
        fetched_at_utc=str(payload.get("fetched_at_utc") or ""),
        playlists=playlists,
        reason=reason,
    )


class MmrBridgeWorker(QObject):
    """Non-blocking Qt bridge client that runs at most one request at a time
    and honors server-reported Retry-After cooldowns.
    """

    mmr_fetched = Signal(object)  # BridgeLookupResult
    fetch_failed = Signal(str, str)  # (reason, message)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._lock = threading.Lock()
        self._in_flight = False
        self._cooldown_until_monotonic: float = 0.0

    def is_in_cooldown(self) -> bool:
        with self._lock:
            return time.monotonic() < self._cooldown_until_monotonic

    def fetch_async(
        self,
        *,
        base_url: str,
        api_key: str,
        platform: str,
        player_id: str,
        username: str = "",
        reason: str,
        timeout: float = DEFAULT_BRIDGE_TIMEOUT_SEC,
    ) -> bool:
        """Start a background `/v1/mmr` lookup. Returns False if busy or in cooldown."""
        now = time.monotonic()
        with self._lock:
            if self._in_flight:
                get_logger().info("[MMRBridge] Petición omitida (%s): ya hay una en curso.", reason)
                return False
            if now < self._cooldown_until_monotonic:
                remaining = int(self._cooldown_until_monotonic - now) + 1
                get_logger().info(
                    "[MMRBridge] Petición omitida (%s): cooldown activo (%ds restantes).",
                    reason,
                    remaining,
                )
                return False
            self._in_flight = True

        def _run() -> None:
            logger = get_logger()
            try:
                logger.info(
                    "[MMRBridge] Consultando %s/v1/mmr platform=%s id=%s reason=%s",
                    base_url.strip().rstrip("/"),
                    platform,
                    player_id,
                    reason,
                )
                result = fetch_player_mmr(
                    base_url=base_url,
                    api_key=api_key,
                    platform=platform,
                    player_id=player_id,
                    username=username,
                    timeout=timeout,
                    reason=reason,
                )
                logger.info(
                    "[MMRBridge] OK reason=%s cached=%s playlists=%d",
                    reason,
                    result.cached,
                    len(result.playlists),
                )
                self.mmr_fetched.emit(result)
            except BridgeAuthError as exc:
                # Avoid retrying on bad credentials until user fixes config.
                with self._lock:
                    self._cooldown_until_monotonic = time.monotonic() + 300.0
                logger.warning("[MMRBridge] Error de autenticación (%s): %s", reason, exc)
                self.fetch_failed.emit(reason, str(exc))
            except BridgeUnavailableError as exc:
                if exc.retry_after is not None and exc.retry_after > 0:
                    with self._lock:
                        self._cooldown_until_monotonic = time.monotonic() + float(exc.retry_after)
                logger.warning(
                    "[MMRBridge] No disponible (%s): %s (retry_after=%s)",
                    reason,
                    exc,
                    exc.retry_after,
                )
                self.fetch_failed.emit(reason, str(exc))
            except Exception as exc:  # pragma: no cover - defensive guard
                logger.warning("[MMRBridge] Error inesperado (%s): %s", reason, exc)
                self.fetch_failed.emit(reason, str(exc))
            finally:
                with self._lock:
                    self._in_flight = False

        threading.Thread(target=_run, daemon=True, name="RocketStats-MMRBridge").start()
        return True
