"""Unit tests for private Go PsyNet MMR bridge integration and Launch.log ID detection."""

from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from src.collectors.log_watcher import LaunchLogParser
from src.collectors.mmr_bridge_client import (
    BridgeAuthError,
    BridgeUnavailableError,
    fetch_player_mmr,
)
from src.database import TrackerDatabase
from src.models import MatchEndedEvent, SkillUpdateEvent
from src.session_manager import SessionManager


def test_launch_log_parser_detects_steam_primary_id_over_linked_epic() -> None:
    parser = LaunchLogParser()
    lines = [
        "[0009.29] AuthPsyNetCritical: Requesting auth ticket from platform for 'Steam|76561199047811285|0'",
        "[0009.29] Party: HandleLocalPlayerLoginStatusChanged PlayerName=AlexBalastegui PlayerID=Steam|76561199047811285|0 IsPrimary=True",
        "[0013.50] Log: [HandleVoiceModerationAgreementCallback] EpicAccountId=82bb4d471e9a4c5d850da0dad8fb7006 bIsMinor=False",
    ]
    for line in lines:
        parser.parse_events(line)

    assert parser.detected_player_name == "AlexBalastegui"
    assert parser.detected_player_identity == ("steam", "76561199047811285")


def test_launch_log_parser_detects_epic_only_player_id() -> None:
    parser = LaunchLogParser()
    parser.parse_events(
        "[0011.10] AuthPsyNetCritical: Requesting auth ticket from platform for 'Epic|c8633c058e73427caa92c61a304b2b4b|0'"
    )
    assert parser.detected_player_identity == ("epic", "c8633c058e73427caa92c61a304b2b4b")


def test_fetch_player_mmr_http_success_auth_and_cooldown() -> None:
    expected_token = "test-bridge-secret-token-123456"
    state = {"mode": "ok"}

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:
            auth = self.headers.get("Authorization", "")
            if auth != f"Bearer {expected_token}":
                self.send_response(401)
                self.end_headers()
                self.wfile.write(b'{"error":"unauthorized"}')
                return

            if state["mode"] == "forbidden":
                self.send_response(403)
                self.end_headers()
                self.wfile.write(b'{"error":"forbidden"}')
                return

            if state["mode"] == "rate_limit":
                self.send_response(429)
                self.send_header("Retry-After", "180")
                self.end_headers()
                self.wfile.write(b'{"error":"rate_limit_cooldown"}')
                return

            body = json.dumps(
                {
                    "platform": "Steam",
                    "player_id": "76561199047811285",
                    "cached": False,
                    "fetched_at_utc": "2026-12-18T00:22:39Z",
                    "playlists": [
                        {
                            "playlist_id": 11,
                            "playlist_name": "Ranked Doubles (2v2)",
                            "skill_rating": 1388,
                            "raw_mmr": 64.3881,
                            "mu": 64.3881,
                            "sigma": 2.57,
                            "tier": 18,
                            "tier_name": "Champion III",
                            "division_display": 3,
                            "matches_played": 35,
                        },
                        {
                            "playlist_id": 13,
                            "playlist_name": "Ranked Standard (3v3)",
                            "skill_rating": 1120,
                            "raw_mmr": 51.0155,
                            "mu": 51.0155,
                            "sigma": 3.59,
                            "tier": 16,
                            "tier_name": "Champion I",
                            "division_display": 2,
                            "matches_played": 2,
                        },
                    ],
                }
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

    server = HTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{port}"

    try:
        # 1. Valid fetch (with username forwarded)
        res = fetch_player_mmr(
            base_url,
            expected_token,
            "steam",
            "76561199047811285",
            username="AlexBalastegui",
            timeout=5.0,
            reason="startup",
        )
        assert res.cached is False
        assert res.reason == "startup"
        assert res.playlists[11].skill_rating == 1388
        assert res.playlists[13].skill_rating == 1120

        # 2. Invalid token -> BridgeAuthError
        with pytest.raises(BridgeAuthError):
            fetch_player_mmr(base_url, "wrong-token", "steam", "76561199047811285", timeout=5.0)

        # 2b. Not in allowlist (HTTP 403) -> BridgeAuthError
        state["mode"] = "forbidden"
        with pytest.raises(BridgeAuthError):
            fetch_player_mmr(
                base_url,
                expected_token,
                "steam",
                "999999999",
                username="RandomUser",
                timeout=5.0,
            )

        # 3. 429 -> BridgeUnavailableError with Retry-After
        state["mode"] = "rate_limit"
        with pytest.raises(BridgeUnavailableError) as exc_info:
            fetch_player_mmr(
                base_url, expected_token, "steam", "76561199047811285", timeout=5.0
            )
        assert exc_info.value.retry_after == 180
    finally:
        server.shutdown()
        server.server_close()


def test_startup_bridge_seed_keeps_last_played_playlist_and_sets_initial_mmr() -> None:
    db = TrackerDatabase(":memory:")
    t0 = datetime(2026, 12, 18, 0, 0, 0, tzinfo=timezone.utc)
    mgr = SessionManager(db, default_playlist_id=11, auto_detect_playlist=True, clock=lambda: t0)

    # Previous session played a 3v3 (playlist 13) match.
    mgr.handle_match_ended(
        MatchEndedEvent(playlist_id=13, result="W", score_for=3, score_against=1, timestamp=t0)
    )
    mgr.on_game_closed(now=t0)

    # Rocket League reopens -> active playlist must restore to last played mode (3v3 = 13).
    snap_launch = mgr.on_game_launched(now=t0)
    assert snap_launch.active_playlist_id == 13

    # Startup bridge seeds all 3 playlists (10, 11, 13) without stealing active_playlist_id.
    for pid, mmr in ((10, 930), (11, 1388), (13, 1120)):
        mgr.handle_skill_update(
            SkillUpdateEvent(playlist_id=pid, mmr=mmr, source="psynet_bridge_init", timestamp=t0)
        )

    snap = mgr.get_snapshot()
    assert snap.active_playlist_id == 13
    assert snap.playlists[13].start_mmr == 1120
    assert snap.playlists[13].current_mmr == 1120
    assert snap.playlists[11].current_mmr == 1388
    assert snap.playlists[10].current_mmr == 930

    # Finish a 3v3 match without log/OCR MMR -> pending, then bridge fallback reconciles it.
    mgr.handle_match_ended(
        MatchEndedEvent(playlist_id=13, result="W", score_for=2, score_against=0, timestamp=t0)
    )
    pending_snap = mgr.get_snapshot()
    assert pending_snap.matches[-1].is_pending is True

    mgr.handle_skill_update(
        SkillUpdateEvent(playlist_id=13, mmr=1130, source="psynet_bridge", timestamp=t0)
    )
    final_snap = mgr.get_snapshot()
    assert final_snap.matches[-1].is_pending is False
    assert final_snap.matches[-1].mmr_delta == 10
    assert final_snap.playlists[13].current_mmr == 1130
    db.close()


def test_default_bridge_api_key_and_debug_footer_never_widens_overlay() -> None:
    from PySide6.QtWidgets import QApplication

    from src.config import AppConfig
    from src.ui.overlay_window import OverlayWindow

    cfg = AppConfig()
    assert cfg.mmr_bridge_url == "https://rocketstats-balas.duckdns.org"
    assert cfg.mmr_bridge_api_key == ""
    assert cfg.debug_mode is False

    app = QApplication.instance() or QApplication([])
    del app

    overlay = OverlayWindow(expanded=False, locked=True, debug_mode=False)
    compact_width = overlay.width()

    overlay.set_expanded(True)
    expanded_width = overlay.width()
    assert expanded_width == compact_width

    overlay.set_debug_mode(True)
    overlay.set_debug_issues(
        [
            "[01:50:12] Bridge (startup): Error de red/timeout consultando "
            "https://rocketstats-balas.duckdns.org/v1/mmr?platform=steam&id=76561199047811285 "
            "con_un_token_largo_sin_espacios_para_forzar_salto_de_linea_hacia_abajo"
        ]
    )
    assert overlay.width() == compact_width
    overlay.close()


def test_pending_match_retries_bridge_every_2_minutes_unless_intermediate_request(
    tmp_path: Path,
) -> None:
    """Pending matches trigger a bridge retry every 2 minutes, defer if an intermediate
    request happened recently, and stop automatically once reconciled."""
    import time as _time

    from PySide6.QtWidgets import QApplication

    from src.collectors.mmr_bridge_client import BridgeLookupResult, BridgePlaylistMMR
    from src.config import AppConfig
    from src.database import TrackerDatabase
    from src.main import TrackerController
    from src.models import MatchEndedEvent, SkillUpdateEvent

    app = QApplication.instance() or QApplication([])
    cfg = AppConfig(
        local_player_name="AlexBalastegui",
        local_player_platform="steam",
        local_player_id="76561199047811285",
        mmr_bridge_enabled=True,
        mmr_bridge_api_key="test-key",
    )
    db = TrackerDatabase(tmp_path / "pending_retry.db")
    ctrl = TrackerController(
        app,
        cfg,
        config_path=tmp_path / "config.json",
        db=db,
        simulate=False,
        always_show=False,
    )
    try:
        ctrl._game_active = True
        calls: list[str] = []

        def _fake_fetch_async(**kwargs: object) -> bool:
            calls.append(str(kwargs.get("reason", "")))
            return True

        ctrl._mmr_bridge.fetch_async = _fake_fetch_async  # type: ignore[method-assign]

        # Seed MMR & create a pending loss -> 2-minute retry timer must arm automatically
        ctrl._session.handle_skill_update(SkillUpdateEvent(playlist_id=11, mmr=1388))
        snap = ctrl._session.handle_match_ended(
            MatchEndedEvent(playlist_id=11, result="L", score_for=3, score_against=4)
        )
        ctrl._on_snapshot_updated(snap)
        assert ctrl._bridge_pending_retry_timer is not None
        assert ctrl._bridge_pending_retry_timer.interval() == 120_000

        # Simulate an intermediate bridge request 30s ago -> timeout must defer, NOT send early
        ctrl._last_bridge_request_monotonic = _time.monotonic() - 30.0
        ctrl._on_bridge_pending_retry_timeout()
        assert calls == []
        assert ctrl._bridge_pending_retry_timer is not None

        # Simulate >2 minutes elapsed with no intermediate requests -> fires pending_retry:11 & re-arms
        ctrl._last_bridge_request_monotonic = _time.monotonic() - 125.0
        ctrl._on_bridge_pending_retry_timeout()
        assert calls == ["pending_retry:11"]
        assert ctrl._bridge_pending_retry_timer is not None

        # Bridge returns updated MMR 1378 -> match reconciles and 2-minute timer stops
        ctrl._on_bridge_mmr_fetched(
            BridgeLookupResult(
                platform="steam",
                player_id="76561199047811285",
                cached=False,
                fetched_at_utc="2026-12-20T00:16:00Z",
                reason="pending_retry:11",
                playlists={
                    11: BridgePlaylistMMR(
                        playlist_id=11,
                        playlist_name="Ranked Doubles (2v2)",
                        skill_rating=1378,
                        raw_mmr=63.9,
                        mu=63.9,
                        sigma=2.5,
                        tier=18,
                        division=2,
                    )
                },
            )
        )
        ctrl._on_snapshot_updated(ctrl._session.get_snapshot())
        assert ctrl._session.get_snapshot().playlists[11].pending_matches == 0
        assert ctrl._session.get_snapshot().playlists[11].current_mmr == 1378
        assert ctrl._bridge_pending_retry_timer is None
    finally:
        ctrl.shutdown()
        db.close()


def test_no_secret_looking_literals_in_source() -> None:
    """A 64-hex literal in the repo is almost certainly a leaked key."""
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    files = [p for folder in ("src", "installer", "tools", "tests") for p in (root / folder).rglob("*.py")]
    leaked = [
        str(p.relative_to(root))
        for p in files
        if re.search(r"\b[0-9a-f]{64}\b", p.read_text(encoding="utf-8"))
    ]
    assert leaked == []


def test_missing_or_rejected_bridge_key_is_notified_only_once(tmp_path: Path) -> None:
    from PySide6.QtWidgets import QApplication

    from src.collectors.mmr_bridge_client import MISSING_KEY_MESSAGE, REJECTED_KEY_MESSAGE
    from src.config import AppConfig
    from src.database import TrackerDatabase
    from src.main import TrackerController

    app = QApplication.instance() or QApplication([])
    db = TrackerDatabase(tmp_path / "key_notice.db")
    controller = TrackerController(
        app,
        AppConfig(),
        config_path=tmp_path / "config.json",
        db=db,
        simulate=False,
        always_show=False,
    )
    shown: list[str] = []
    controller._tray.show_message = lambda _title, message: shown.append(message)
    try:
        controller._schedule_bridge_startup_fetch()
        assert len(shown) == 1 and shown[0].startswith(MISSING_KEY_MESSAGE)

        controller._on_bridge_fetch_failed("startup", REJECTED_KEY_MESSAGE)
        assert len(shown) == 1

        controller._bridge_key_notified = False
        controller._on_bridge_fetch_failed("startup", "Error de red")
        assert len(shown) == 1
        controller._on_bridge_fetch_failed("startup", REJECTED_KEY_MESSAGE)
        assert len(shown) == 2 and shown[1].startswith(REJECTED_KEY_MESSAGE)
    finally:
        controller.shutdown()
        db.close()
