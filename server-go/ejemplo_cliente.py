"""Ejemplo minimo de cliente Python para consultar RocketStats Bridge (/v1/mmr).

No modifica ningun archivo del overlay: sirve como plantilla de integracion
con timeout seguro y activacion automatica de plan B (por ejemplo Tracker Network)
cuando el bridge devuelve 429, 503 o timeout.
"""

from __future__ import annotations

import os
from typing import Any

import requests

BRIDGE_BASE_URL = os.getenv("ROCKETSTATS_BRIDGE_URL", "https://tu-dominio-o-ip")
BRIDGE_API_KEY = os.getenv("ROCKETSTATS_BRIDGE_API_KEY", "TU_BRIDGE_API_KEY")
REQUEST_TIMEOUT_SECONDS = 15


class BridgeUnavailableError(RuntimeError):
    """Indica que el servidor Go esta en pausa/saturado y conviene usar plan B."""

    def __init__(self, message: str, retry_after: int | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


def consultar_mmr_bridge(platform: str, player_id: str) -> dict[str, Any]:
    """Consulta el endpoint GET /v1/mmr del servidor privado en Go.

    Args:
        platform: Plataforma del jugador ("epic", "steam", "ps4", "ps5", "xbox", "switch").
        player_id: Identificador de cuenta en esa plataforma (por ejemplo SteamID64 o Epic Account ID).

    Returns:
        Diccionario JSON devuelto por el servidor Go.

    Raises:
        BridgeUnavailableError: Si hay 429, 503, timeout o fallo de red (activar plan B).
        requests.HTTPError: Si ocurre un error de cliente/autenticacion (400, 401, 404).
    """
    url = f"{BRIDGE_BASE_URL.rstrip('/')}/v1/mmr"
    headers = {
        "Authorization": f"Bearer {BRIDGE_API_KEY}",
        "Accept": "application/json",
    }
    params = {
        "platform": platform,
        "id": player_id,
    }

    try:
        resp = requests.get(
            url,
            headers=headers,
            params=params,
            timeout=REQUEST_TIMEOUT_SECONDS,
        )
    except requests.Timeout as exc:
        raise BridgeUnavailableError(
            f"Timeout ({REQUEST_TIMEOUT_SECONDS}s) esperando respuesta del bridge"
        ) from exc
    except requests.RequestException as exc:
        raise BridgeUnavailableError(f"Error de red al conectar con el bridge: {exc}") from exc

    if resp.status_code in (429, 503):
        retry_raw = resp.headers.get("Retry-After")
        retry_after = int(retry_raw) if retry_raw and retry_raw.isdigit() else None
        raise BridgeUnavailableError(
            f"Bridge temporalmente no disponible (HTTP {resp.status_code})",
            retry_after=retry_after,
        )

    resp.raise_for_status()
    return resp.json()


def consultar_plan_b_tracker_network(platform: str, player_id: str) -> dict[str, Any]:
    """Stub de ejemplo para el plan B (Tracker Network u otra fuente)."""
    return {
        "source": "fallback_tracker_network",
        "platform": platform,
        "player_id": player_id,
        "playlists": [],
    }


def obtener_mmr_con_fallback(platform: str, player_id: str) -> dict[str, Any]:
    """Intenta obtener el MMR desde el bridge en Go y cae al plan B si procede."""
    try:
        data = consultar_mmr_bridge(platform, player_id)
        data["source"] = "psynet_bridge"
        return data
    except BridgeUnavailableError as exc:
        print(f"[AVISO] {exc}. Retry-After={exc.retry_after}s. Activando plan B...")
        return consultar_plan_b_tracker_network(platform, player_id)


if __name__ == "__main__":
    # Ejemplo: para Steam usa SteamID64; para Epic usa el Epic Account ID hexadecimal.
    resultado = obtener_mmr_con_fallback(platform="epic", player_id="REEMPLAZA_CON_EPIC_ACCOUNT_ID")
    print("Fuente:", resultado.get("source"))
    print("Cacheado:", resultado.get("cached"))
    for playlist in resultado.get("playlists", []):
        print(
            f" - {playlist['playlist_name']} (ID {playlist['playlist_id']}): "
            f"{playlist['skill_rating']} MMR | {playlist['tier_name']} Div {playlist['division_display']}"
        )
