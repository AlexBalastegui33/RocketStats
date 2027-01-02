"""Application entry point for Rocket League Session Tracker Overlay (EAC-Safe)."""

from __future__ import annotations

import argparse
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from datetime import datetime

from PySide6.QtCore import QObject, QThread, QTimer, Signal
from PySide6.QtWidgets import QApplication, QMessageBox

from src.club_analytics import ClubConfig, is_club_match_teammates
from src.collectors.log_watcher import LogWatcherWorker
from src.collectors.mmr_bridge_client import (
    MISSING_KEY_MESSAGE,
    REJECTED_KEY_MESSAGE,
    BridgeLookupResult,
    MmrBridgeWorker,
)
from src.collectors.scoreboard_ocr import (
    ScoreboardOcrResult,
    ScoreboardOcrWorker,
    format_ocr_debug_report,
    test_ocr_on_image,
)
from src.collectors.simulator import SimulatorCollector
from src.collectors.stats_api_client import StatsApiClientWorker
from src.config import (
    AppConfig,
    clamp_rank_height_scale,
    clamp_ui_scale,
    default_app_data_dir,
    ensure_stats_api_ini,
    is_frozen_app,
    is_stats_api_enabled,
    load_config,
    save_config,
)
from src.database import TrackerDatabase
from src.diagnostics import get_active_log_path, get_logger, setup_diagnostics
from src.models import (
    PLAYLISTS,
    LiveScoreEvent,
    LobbyRosterEvent,
    MatchEndedEvent,
    MatchStartedEvent,
    MatchTelemetryEvent,
    PlayerRoleStats,
    SessionSnapshot,
    SkillUpdateEvent,
    playlist_short_name,
)
from src.session_manager import SessionManager
from src.telemetry_database import MatchTelemetryDatabase
from src.system.autostart import is_autostart_enabled, set_autostart
from src.system.game_watcher import GamePresenceWatcher
from src.system.input_binding import HoldButtonWatcher
from src.system.single_instance import SingleInstanceLock
from src.system.start_menu import ensure_start_menu_shortcut
from src.system.update_checker import (
    UpdateCheckResult,
    check_for_updates,
    find_local_installer,
)
from src.system.window_zorder import OverlayZOrderController
from src.ui.bridge_dialog import BridgeSettingsDialog
from src.ui.dashboard_window import DashboardWindow
from src.ui.hotkeys import GlobalHotkeyManager
from src.ui.lobby_history_window import LobbyHistoryWindow
from src.ui.overlay_window import OverlayWindow
from src.ui.rank_viewer_window import RankViewerWindow
from src.ui.setup_dialog import FirstRunSetupDialog
from src.ui.tray import TrackerTray


class SessionQtBridge(QObject):
    """Thread-safe Qt signal bridge between SessionManager and UI widgets."""

    snapshot_updated = Signal(object)  # SessionSnapshot

    def on_snapshot(self, snapshot: SessionSnapshot) -> None:
        self.snapshot_updated.emit(snapshot)


class TrackerController(QObject):
    """Coordinates ultra-low-resource sleep mode, RL detection, hotkeys, workers, and UI."""

    _update_check_finished = Signal(object, str, bool)  # (UpdateCheckResult | None, error_msg, silent)
    PENDING_RETRY_INTERVAL_MS = 120_000  # 2 minutes between retries while a match stays pending

    def __init__(
        self,
        app: QApplication,
        config: AppConfig,
        config_path: Path | None,
        db: TrackerDatabase,
        *,
        telemetry_db: MatchTelemetryDatabase | None = None,
        simulate: bool = False,
        debug_log: bool = False,
        force_expanded: bool = False,
        always_show: bool = False,
        open_dashboard_on_start: bool = False,
    ) -> None:
        super().__init__()
        self._app = app
        self._config = config
        self._config_path = config_path
        self._db = db
        self._telemetry_db = telemetry_db
        self._simulate = simulate
        self._debug_log = debug_log
        self._always_show = always_show
        self._game_active = False
        self._hotkeys_registered = False
        self._checking_updates = False

        # Compact mode is the default every time RL launches unless --expanded is passed.
        initial_expanded = True if force_expanded else False

        self._session = SessionManager(
            db,
            default_playlist_id=config.default_playlist_id,
            session_timeout_hours=config.session_timeout_hours,
            auto_detect_playlist=config.auto_detect_playlist,
            start_new_on_init=False,
        )

        self._bridge = SessionQtBridge(self)
        self._session.add_listener(self._bridge.on_snapshot)

        self._overlay = OverlayWindow(
            x=config.window_x,
            y=config.window_y,
            ui_scale=config.ui_scale,
            locked=config.locked,
            expanded=initial_expanded,
            user_visible=config.overlay_mmr_visible,
            auto_hide_in_match=config.auto_hide_in_match,
            max_recent_matches=config.max_recent_matches,
            debug_mode=config.debug_mode or debug_log,
        )

        self._rank_overlay = RankViewerWindow(
            x=config.rank_overlay_x,
            y=config.rank_overlay_y,
            ui_scale=config.rank_overlay_scale,
            height_scale=config.rank_overlay_height_scale,
            locked=config.locked,
            user_visible=config.overlay_rank_visible,
            show_on_searching=config.rank_show_on_searching,
            show_on_post_match=config.rank_show_on_post_match,
            show_always=config.rank_show_always,
            auto_hide_in_match=config.auto_hide_in_match,
            simulate_mode=simulate,
        )

        self._lobby_overlay = LobbyHistoryWindow(
            x=config.lobby_overlay_x,
            y=config.lobby_overlay_y,
            ui_scale=config.lobby_overlay_scale,
            locked=config.locked,
            user_visible=config.overlay_lobby_visible,
            only_if_known=config.lobby_only_if_known,
            simulate_mode=simulate,
        )

        autostart_now = is_autostart_enabled()
        self._config.start_with_windows = autostart_now

        self._tray = TrackerTray(
            expanded=initial_expanded,
            locked=config.locked,
            auto_hide=config.auto_hide_in_match,
            autostart_enabled=autostart_now,
            scoreboard_ocr_enabled=config.scoreboard_ocr_enabled,
            debug_mode=config.debug_mode or debug_log,
            auto_detect_playlist=config.auto_detect_playlist,
            active_playlist_id=self._session.get_snapshot().active_playlist_id,
            can_restore_previous=self._session.can_restore_previous,
            game_active=False,
            simulate_mode=simulate,
            expand_hotkey=config.hotkey_toggle_expand,
            lock_hotkey=config.hotkey_toggle_lock,
            restore_hotkey=config.hotkey_restore_session,
            parent=self,
        )

        self._hotkeys = GlobalHotkeyManager(self)
        self._lobby_hold_watcher = HoldButtonWatcher(
            binding=config.lobby_hold_binding,
            require_foreground=not simulate,
            parent=self,
        )
        self._lobby_hold_watcher.pressed_changed.connect(self._lobby_overlay.set_hold_showing)
        self._scoreboard_ocr = ScoreboardOcrWorker(self)
        self._scoreboard_ocr.ocr_completed.connect(self._on_scoreboard_ocr_completed)
        self._scoreboard_ocr.menu_detected.connect(self._on_ocr_menu_detected)
        self._ocr_timers: list[QTimer] = []
        self._ocr_scheduled_match_id: int | None = None
        self._last_ocr_trigger_monotonic: float = 0.0
        self._last_match_destroyed_monotonic: float = 0.0

        self._mmr_bridge = MmrBridgeWorker(self)
        self._mmr_bridge.mmr_fetched.connect(self._on_bridge_mmr_fetched)
        self._mmr_bridge.fetch_failed.connect(self._on_bridge_fetch_failed)
        self._bridge_startup_timer: QTimer | None = None
        self._bridge_post_match_timer: QTimer | None = None
        self._bridge_pending_retry_timer: QTimer | None = None
        self._bridge_post_match_id: int | None = None
        self._bridge_post_match_playlist_id: int | None = None
        self._last_bridge_request_monotonic: float = 0.0
        self._startup_bridge_fetched: bool = False
        self._bridge_key_notified: bool = False
        self._in_party: bool = False
        self._party_size: int = 1
        self._is_party_leader: bool = True
        self._debug_issues: dict[str, str] = {}

        self._threads: list[QThread] = []
        self._workers: list[object] = []
        self._api_worker: StatsApiClientWorker | None = None
        self._simulator: SimulatorCollector | None = None
        self._game_watcher: GamePresenceWatcher | None = None
        self._dashboard: DashboardWindow | None = None
        self._zorder_controller = OverlayZOrderController(
            get_overlay_windows=lambda: [self._overlay, self._rank_overlay, self._lobby_overlay],
            is_force_topmost=lambda: not self._overlay.is_locked,
            on_game_minimized_changed=self._on_game_minimized_changed,
            parent=self,
        )
        self._overlay.set_on_shown_callback(self._zorder_controller.sync_now)
        self._rank_overlay.set_on_shown_callback(self._zorder_controller.sync_now)
        self._lobby_overlay.set_on_shown_callback(self._zorder_controller.sync_now)

        self._connect_signals()
        self._tray.show()

        if open_dashboard_on_start:
            self.open_dashboard()

        if not self._simulate:
            QTimer.singleShot(4000, self._check_updates_silently)

        if self._simulate:
            self._enter_active_mode(start_fresh_session=True, reset_to_compact=not force_expanded)
        elif self._always_show:
            self._enter_active_mode(start_fresh_session=True, reset_to_compact=not force_expanded)
        else:
            # Option A: Resident sleep mode until Rocket League launches (0 workers, ~0% CPU).
            self._overlay.set_game_active(False)
            self._rank_overlay.set_game_active(False)
            self._lobby_overlay.set_game_active(False)
            self._tray.set_game_active(False)
            self._game_watcher = GamePresenceWatcher(
                poll_interval_ms=self._config.game_poll_interval_ms,
                parent=self,
            )
            self._game_watcher.game_started.connect(self._on_game_started)
            self._game_watcher.game_stopped.connect(self._on_game_stopped)
            running_now = self._game_watcher.start()
            if not running_now:
                print(
                    "[RocketStats] Modo reposo en bandeja: esperando a que se abra Rocket League "
                    "(0 hilos activos, ~0% CPU).",
                    flush=True,
                )

    def _connect_signals(self) -> None:
        self._bridge.snapshot_updated.connect(self._on_snapshot_updated)
        self._update_check_finished.connect(self._on_update_check_finished)
        self._overlay.position_changed.connect(self._on_position_changed)
        self._overlay.scale_changed.connect(self._on_scale_changed)
        self._overlay.visibility_toggled.connect(self._on_mmr_overlay_visibility_toggled)
        self._overlay.sync_mmr_requested.connect(self._on_manual_sync_mmr_requested)

        self._rank_overlay.position_changed.connect(self._on_rank_overlay_position_changed)
        self._rank_overlay.scale_changed.connect(self._on_rank_overlay_scale_changed)
        self._rank_overlay.height_scale_changed.connect(
            self._on_rank_overlay_height_scale_changed
        )
        self._rank_overlay.visibility_toggled.connect(self._on_rank_overlay_visibility_toggled)
        self._rank_overlay.visibility_rules_changed.connect(
            self._on_rank_overlay_visibility_rules_changed
        )

        self._lobby_overlay.position_changed.connect(self._on_lobby_overlay_position_changed)
        self._lobby_overlay.scale_changed.connect(self._on_lobby_overlay_scale_changed)
        self._lobby_overlay.visibility_toggled.connect(self._on_lobby_overlay_visibility_toggled)
        self._lobby_overlay.only_if_known_changed.connect(self._on_lobby_only_if_known_changed)

        self._tray.open_dashboard_requested.connect(self.open_dashboard)
        self._tray.toggle_expand_requested.connect(self.toggle_expanded)
        self._tray.toggle_lock_requested.connect(self.toggle_locked)
        self._tray.toggle_auto_hide_requested.connect(self.set_auto_hide)
        self._tray.toggle_autostart_requested.connect(self.set_start_with_windows)
        self._tray.toggle_scoreboard_ocr_requested.connect(self.set_scoreboard_ocr_enabled)
        self._tray.toggle_debug_mode_requested.connect(self.set_debug_mode)
        self._tray.playlist_auto_requested.connect(self._on_auto_playlist_selected)
        self._tray.playlist_selected.connect(self._on_manual_playlist_selected)
        self._tray.restore_session_requested.connect(self.restore_previous_session)
        self._tray.new_session_requested.connect(self.start_new_session)
        self._tray.configure_bridge_requested.connect(self._on_configure_bridge_gui)
        self._tray.setup_stats_api_requested.connect(self._on_setup_stats_api_gui)
        self._tray.check_updates_requested.connect(self._on_check_updates_gui)
        self._tray.open_data_folder_requested.connect(self._on_open_data_folder)
        self._tray.open_logs_requested.connect(self._on_open_logs)
        self._tray.simulate_match_requested.connect(self._on_simulate_single_match)
        self._tray.simulate_restart_requested.connect(self._on_simulate_restart)
        self._tray.quit_requested.connect(self._app.quit)

    # ---- Sleep <-> Active lifecycle (Option A) ----
    def _on_game_minimized_changed(self, minimized: bool) -> None:
        self._overlay.set_game_minimized(minimized)
        self._rank_overlay.set_game_minimized(minimized)
        self._lobby_overlay.set_game_minimized(minimized)

    def _on_game_started(self) -> None:
        get_logger().info("[Controller] Rocket League detectado -> activando overlay y nueva sesión.")
        print("[RocketStats] Rocket League detectado -> iniciando nueva sesión y activando overlay.", flush=True)
        self._enter_active_mode(start_fresh_session=True, reset_to_compact=True)

    def _on_game_stopped(self) -> None:
        get_logger().info("[Controller] Rocket League cerrado -> entrando en modo reposo.")
        print("[RocketStats] Rocket League cerrado -> entrando en modo reposo (0 workers).", flush=True)
        self._enter_sleep_mode()

    def _enter_active_mode(
        self,
        *,
        start_fresh_session: bool,
        reset_to_compact: bool,
    ) -> None:
        if self._game_active:
            return
        self._game_active = True

        if start_fresh_session:
            self._session.on_game_launched()

        if reset_to_compact:
            self._overlay.set_expanded(False)

        self._register_hotkeys()
        self._start_collectors()

        snapshot = self._session.get_snapshot()
        self._overlay.update_snapshot(snapshot)
        self._overlay.set_game_minimized(False)
        self._overlay.set_game_active(True)
        self._rank_overlay.update_snapshot(snapshot)
        self._rank_overlay.set_searching(False)
        self._rank_overlay.set_post_match(False)
        self._rank_overlay.set_game_minimized(False)
        self._rank_overlay.set_game_active(True)
        self._lobby_overlay.set_game_minimized(False)
        self._lobby_overlay.set_game_active(True)
        if not self._simulate and not self._always_show:
            self._zorder_controller.start()
        self._tray.set_game_active(True, simulate_mode=self._simulate)
        self._sync_tray(snapshot)

        # Fetch live MMR once when Rocket League opens so the overlay displays the
        # exact MMR of the user's last played playlist right away.
        if not self._simulate:
            self._startup_bridge_fetched = False
            self._schedule_bridge_startup_fetch(delay_ms=1500)

    def _enter_sleep_mode(self) -> None:
        if not self._game_active:
            return
        self._game_active = False

        # Release global hotkeys while Rocket League is closed so F8/F9/F10 stay free
        # for PyCharm and other desktop apps.
        self._zorder_controller.stop()
        self._lobby_hold_watcher.stop()
        self._unregister_hotkeys()
        self._stop_collectors()
        self._session.on_game_closed()

        self._overlay.set_game_minimized(False)
        self._overlay.set_game_active(False)
        self._rank_overlay.set_searching(False)
        self._rank_overlay.set_post_match(False)
        self._rank_overlay.set_game_minimized(False)
        self._rank_overlay.set_game_active(False)
        self._lobby_hold_watcher.set_active(False)
        self._lobby_overlay.clear_lobby()
        self._lobby_overlay.set_game_minimized(False)
        self._lobby_overlay.set_game_active(False)
        self._tray.set_game_active(False, simulate_mode=self._simulate)
        self._sync_tray(self._session.get_snapshot())

    # ---- Hotkeys (active only while RL / simulator is active) ----
    def _register_hotkeys(self) -> None:
        if self._hotkeys_registered:
            return
        self._hotkeys.install(self._app)
        bindings = (
            ("toggle_expand", self._config.hotkey_toggle_expand, self.toggle_expanded),
            ("toggle_lock", self._config.hotkey_toggle_lock, self.toggle_locked),
            ("restore_session", self._config.hotkey_restore_session, self.restore_previous_session),
        )
        for name, spec, cb in bindings:
            ok = self._hotkeys.register(name, spec, cb)
            if not ok:
                print(
                    f"[WARN] No se pudo registrar el atajo global {spec} "
                    "(puede estar en uso por otra aplicación). Usa el menú de la bandeja.",
                    flush=True,
                )
        self._hotkeys_registered = True

    def _unregister_hotkeys(self) -> None:
        if not self._hotkeys_registered:
            return
        self._hotkeys.unregister_all()
        self._hotkeys_registered = False

    # ---- Collectors (spawned on RL launch, stopped on RL close) ----
    def _start_collectors(self) -> None:
        if self._simulate:
            print(
                "[RocketStats] Modo SIMULADOR activo (GC2 ~1600 MMR, 2v2 + 3v3 + instant leave + MVP).",
                flush=True,
            )
            sim = SimulatorCollector(self)
            sim.skill_updated.connect(self._handle_skill_update)
            sim.match_started.connect(self._handle_match_started)
            sim.match_ended.connect(self._handle_match_ended)
            sim.log_message.connect(lambda msg: print(msg, flush=True))
            self._simulator = sim
            sim.start()
            return

        # 1) Launch.log watcher worker in dedicated QThread
        log_path = self._config.resolve_launch_log_path()
        if not log_path.exists():
            self._set_debug_issue("launch_log", f"Launch.log no encontrado: {log_path.name}")
        else:
            self._clear_debug_issue("launch_log")
        print(f"[RocketStats] Monitorizando Launch.log: {log_path}", flush=True)
        log_thread = QThread(self)
        log_worker = LogWatcherWorker(log_path, debug_log=self._debug_log)
        log_worker.moveToThread(log_thread)
        log_thread.started.connect(log_worker.run)
        log_worker.skill_updated.connect(self._handle_skill_update)
        log_worker.live_score_updated.connect(self._handle_live_score_update)
        log_worker.match_started.connect(self._handle_match_started)
        log_worker.match_ended.connect(self._handle_match_ended)
        log_worker.match_cancelled.connect(self._handle_match_cancelled)
        log_worker.training_state_changed.connect(self._handle_training_state)
        log_worker.searching_state_changed.connect(self._handle_searching_state)
        log_worker.party_state_changed.connect(self._handle_party_state)
        log_worker.menu_entered.connect(self._handle_menu_entered)
        log_worker.player_name_detected.connect(self._on_player_name_detected)
        log_worker.player_id_detected.connect(self._on_player_id_detected)
        log_thread.start()
        self._threads.append(log_thread)
        self._workers.append(log_worker)

        # 2) Local TAStatsAPI TCP client in dedicated QThread
        print(
            f"[RocketStats] Cliente Stats API local: "
            f"{self._config.stats_api_host}:{self._config.stats_api_port}",
            flush=True,
        )
        api_thread = QThread(self)
        api_worker = StatsApiClientWorker(
            host=self._config.stats_api_host,
            port=self._config.stats_api_port,
            local_player_name=self._config.local_player_name,
            debug_log=self._debug_log,
        )
        api_worker.moveToThread(api_thread)
        api_thread.started.connect(api_worker.run)
        api_worker.match_started.connect(self._handle_match_started)
        api_worker.match_ended.connect(self._handle_match_ended)
        api_worker.match_cancelled.connect(self._handle_match_cancelled)
        api_worker.match_destroyed.connect(self._handle_match_destroyed)
        api_worker.lobby_roster_updated.connect(self._handle_lobby_roster_updated)
        api_worker.kickoff_started.connect(self._handle_kickoff_started)
        api_worker.match_telemetry_ready.connect(self._handle_match_telemetry)
        api_worker.connection_changed.connect(self._on_stats_api_connection)
        api_thread.start()
        self._threads.append(api_thread)
        self._workers.append(api_worker)
        self._api_worker = api_worker

    def _stop_collectors(self) -> None:
        self._cancel_ocr_timers()
        self._cancel_bridge_timers()
        self._startup_bridge_fetched = False
        self._in_party = False
        self._party_size = 1
        self._is_party_leader = True
        self._last_match_destroyed_monotonic = 0.0
        self._api_worker = None

        if self._simulator is not None:
            self._simulator.stop()
            self._simulator.deleteLater()
            self._simulator = None

        for worker in self._workers:
            stop_fn = getattr(worker, "stop", None)
            if callable(stop_fn):
                stop_fn()

        for thread in self._threads:
            thread.quit()
            thread.wait(2500)

        self._workers.clear()
        self._threads.clear()

    def _on_stats_api_connection(self, connected: bool) -> None:
        state = "conectado" if connected else "esperando partido"
        print(f"[StatsAPI] Estado: {state}", flush=True)

    @staticmethod
    def _match_needs_ocr_confirmation(snapshot: SessionSnapshot, playlist_id: int) -> bool:
        """Return True if the latest match is pending, needs MVP, or was a mixed-batch combine."""
        if not snapshot.matches:
            return False
        latest = snapshot.matches[-1]
        if latest.playlist_id != playlist_id:
            return False
        if latest.is_pending:
            return True
        if latest.result == "W" and not latest.is_mvp:
            return True
        # Mixed-batch combine (e.g. instant-leave L + current W combined into -1 on the W):
        # keep OCR active so scoreboard '+11 1449' can split both matches cleanly into -12 and +11!
        pl_matches = [m for m in snapshot.matches if m.playlist_id == playlist_id]
        if len(pl_matches) >= 2 and pl_matches[-2].mmr_delta is None:
            return True
        return False

    def _handle_skill_update(self, event: SkillUpdateEvent) -> None:
        if self._in_party and event.source in (
            "launch_log",
            "launch_log_seed",
            "scoreboard_ocr",
        ):
            get_logger().info(
                "[Controller] En party (miembros=%d, líder=%s) -> ignorado MMR local de %s "
                "(pl=%d, mmr=%d); actualización exclusiva vía PsyNet Bridge.",
                self._party_size,
                self._is_party_leader,
                event.source,
                event.playlist_id,
                event.mmr,
            )
            return
        snapshot = self._session.handle_skill_update(event)
        if not self._match_needs_ocr_confirmation(snapshot, event.playlist_id):
            self._cancel_ocr_timers()
        if not self._match_needs_mmr_fallback(snapshot, event.playlist_id):
            self._cancel_bridge_post_match_timer()

    def _handle_party_state(
        self, in_party: bool, party_size: int, is_party_leader: bool
    ) -> None:
        prev_in_party = self._in_party
        self._in_party = in_party
        self._party_size = party_size
        self._is_party_leader = is_party_leader
        if in_party:
            self._cancel_ocr_timers()
            get_logger().info(
                "[Controller] En party (miembros=%d, líder=%s) -> MMR se actualizará únicamente vía PsyNet Bridge.",
                party_size,
                is_party_leader,
            )
            if self._bridge_credentials() is None:
                self._set_debug_issue(
                    "bridge",
                    "En party: el MMR solo se actualiza vía PsyNet Bridge, pero falta configurarlo.",
                )
        elif prev_in_party:
            get_logger().info(
                "[Controller] Fuera de party (solo) -> reactivada actualización normal de MMR."
            )

    def _handle_live_score_update(self, event: LiveScoreEvent) -> None:
        self._session.handle_live_score_update(event)
        # Clockless post-match Rich Presence (~+8s) arrives right as the scoreboard MMR appears.
        if event.is_final and not self._simulate and self._game_active:
            self._trigger_ocr_if_needed(event.playlist_id, reason="final_rich_presence")

    def _handle_training_state(self, in_training: bool) -> None:
        self._session.set_in_training(in_training)

    def _handle_searching_state(self, searching: bool) -> None:
        self._rank_overlay.set_searching(searching)

    def _handle_menu_entered(self) -> None:
        self._rank_overlay.set_post_match(False)
        self._lobby_hold_watcher.set_active(False)
        self._lobby_overlay.clear_lobby()

    def _handle_lobby_roster_updated(self, event: LobbyRosterEvent) -> None:
        """Query H2H stats for each teammate/opponent and show the pre-kickoff overlay."""
        teammates: list[PlayerRoleStats] = [
            self._db.get_player_role_stats(
                p.player_id,
                "teammate",
                fallback_nickname=p.nickname,
                exclude_match_guid=event.match_guid,
            )
            for p in event.teammates
        ]
        opponents: list[PlayerRoleStats] = [
            self._db.get_player_role_stats(
                p.player_id,
                "opponent",
                fallback_nickname=p.nickname,
                exclude_match_guid=event.match_guid,
            )
            for p in event.opponents
        ]
        if not teammates and not opponents:
            return
        pl_id = event.playlist_id
        if pl_id is None:
            pl_id = self._session.get_snapshot().active_playlist_id
        pl_label = playlist_short_name(pl_id)
        club_cfg = ClubConfig.from_app_config(self._config)
        is_club_match = is_club_match_teammates(club_cfg, teammates)
        ally_team_name = club_cfg.name if (is_club_match and club_cfg.name) else None
        ally_team_color = club_cfg.primary_color if (is_club_match and club_cfg.primary_color) else None
        self._lobby_overlay.show_lobby(
            match_guid=event.match_guid,
            playlist_label=pl_label,
            teammates=teammates,
            opponents=opponents,
            ally_team_name=ally_team_name,
            ally_team_color=ally_team_color,
        )
        self._lobby_hold_watcher.set_active(True)

    def _handle_kickoff_started(self, match_guid: str) -> None:
        """Fade out the pre-kickoff lobby overlay once the countdown finishes."""
        self._lobby_overlay.fade_out_and_hide(match_guid)

    def _handle_match_telemetry(self, event: MatchTelemetryEvent) -> None:
        """Persist personal live-match stats into data/match_telemetry.db (1 write per match)."""
        if self._telemetry_db is None:
            return
        if self._telemetry_db.save_match_telemetry(event):
            get_logger().info(
                "[Telemetry] Guardado partido en match_telemetry.db: guid=%s pl=%s arena=%s "
                "%s %d-%d score=%d G=%d A=%d S=%d Sh=%d D=%d T=%d CT=%d goals_tl=%d events=%d",
                event.match_guid,
                event.playlist_id,
                event.arena or "-",
                event.result,
                event.score_for,
                event.score_against,
                event.score,
                event.goals,
                event.assists,
                event.saves,
                event.shots,
                event.demos,
                event.touches,
                event.car_touches,
                len(event.goals_timeline),
                len(event.events),
            )

    def _handle_match_destroyed(self, match_guid: str) -> None:
        """Triggered instantaneously by TAStatsAPI when leaving a match/post-game lobby."""
        self._rank_overlay.set_post_match(False)
        self._lobby_hold_watcher.set_active(False)
        self._lobby_overlay.clear_lobby()
        clean_guid = match_guid.strip()
        if not clean_guid:
            return
        self._last_match_destroyed_monotonic = time.monotonic()
        get_logger().info(
            "[Controller] MatchDestroyed (guid=%s) -> saliendo de pantalla post-partido.",
            clean_guid,
        )
        # No scoreboard remains on screen once the match world is destroyed.
        self._cancel_ocr_timers()
        if (
            self._bridge_post_match_timer is not None
            and self._bridge_post_match_playlist_id is not None
        ):
            snap = self._session.get_snapshot()
            if self._match_needs_mmr_fallback(snap, self._bridge_post_match_playlist_id):
                if self._bridge_post_match_timer.remainingTime() > 4000:
                    get_logger().info(
                        "[MMRBridge] Salida de partido detectada (MatchDestroyed) -> adelantando consulta fallback a 4s."
                    )
                    self._start_bridge_post_match_timer(4000)

    def _handle_match_started(self, event: MatchStartedEvent) -> None:
        # While still sitting on the previous match's post-match screen (e.g. after pressing
        # "Play Again"), Launch.log reserves the next server 4-40s BEFORE MatchDestroyed actually
        # leaves the scoreboard. Keep the post-match Rank overlay & OCR active until we leave!
        if event.is_reservation and self._rank_overlay.is_post_match:
            self._rank_overlay.set_searching(False)
            return
        self._cancel_ocr_timers()
        self._last_match_destroyed_monotonic = 0.0
        self._rank_overlay.set_searching(False)
        self._rank_overlay.set_post_match(False)
        self._session.handle_match_started(event)

    def _handle_match_cancelled(self, playlist_id: object, match_guid: str) -> None:
        """Cleanly discard a cancelled match (e.g. not enough players) as if it never occurred."""
        self._cancel_ocr_timers()
        # Never cancel a pending post-match MMR lookup belonging to a previous finished match.
        snap = self._session.get_snapshot()
        if self._pending_playlist_id(snap) is None:
            self._cancel_bridge_post_match_timer()
        self._rank_overlay.set_post_match(False)
        self._lobby_hold_watcher.set_active(False)
        self._lobby_overlay.clear_lobby()
        pid = playlist_id if isinstance(playlist_id, int) else None
        self._session.handle_match_cancelled(
            playlist_id=pid,
            match_guid=match_guid or None,
        )

    def _handle_match_ended(self, event: MatchEndedEvent) -> None:
        snapshot = self._session.handle_match_ended(event)
        just_left_match = (
            self._last_match_destroyed_monotonic > 0.0
            and (time.monotonic() - self._last_match_destroyed_monotonic) < 5.0
        )
        if not just_left_match:
            self._rank_overlay.set_post_match(True)
        if not self._simulate and self._game_active:
            if not just_left_match:
                self._schedule_scoreboard_ocr(snapshot)
            self._schedule_bridge_post_match_fallback(
                snapshot,
                override_delay_sec=6.0 if just_left_match else None,
            )

    def _on_player_id_detected(self, platform: str, player_id: str) -> None:
        clean_plat = platform.strip().lower()
        clean_id = player_id.strip()
        if not clean_plat or not clean_id:
            return
        self._clear_debug_issue("player_id")
        self._clear_debug_issue("launch_log")
        changed = (
            clean_plat != self._config.local_player_platform
            or clean_id != self._config.local_player_id
        )
        if changed:
            self._config.local_player_platform = clean_plat
            self._config.local_player_id = clean_id
            self._persist_config()
            get_logger().info(
                "[Controller] ID de jugador detectado automáticamente: %s|%s",
                clean_plat,
                clean_id,
            )
        if self._game_active and not self._simulate and not self._startup_bridge_fetched:
            self._trigger_bridge_startup_fetch()

    # ---- Private Go PsyNet MMR Bridge (startup + delayed post-match fallback) ----
    @staticmethod
    def _match_needs_mmr_fallback(snapshot: SessionSnapshot, playlist_id: int) -> bool:
        """Return True if the latest match in `playlist_id` still has no confirmed MMR."""
        if not snapshot.matches:
            return False
        latest = snapshot.matches[-1]
        if latest.playlist_id != playlist_id:
            return False
        return latest.is_pending or latest.mmr_delta is None

    @staticmethod
    def _pending_playlist_id(snapshot: SessionSnapshot) -> int | None:
        """Return the playlist_id of the most recent pending competitive match, if any."""
        for match in reversed(snapshot.matches):
            if match.is_pending and match.playlist_id in PLAYLISTS:
                return match.playlist_id
        return None

    def _bridge_credentials(self) -> tuple[str, str, str, str] | None:
        if not self._config.mmr_bridge_enabled:
            return None
        base_url = self._config.resolve_mmr_bridge_url()
        api_key = self._config.resolve_mmr_bridge_api_key()
        platform = self._config.local_player_platform.strip().lower()
        player_id = self._config.local_player_id.strip()
        if not (base_url and api_key and platform and player_id):
            return None
        return (base_url, api_key, platform, player_id)

    def _cancel_bridge_startup_timer(self) -> None:
        if self._bridge_startup_timer is not None:
            self._bridge_startup_timer.stop()
            self._bridge_startup_timer.deleteLater()
            self._bridge_startup_timer = None

    def _cancel_bridge_post_match_timer(self) -> None:
        if self._bridge_post_match_timer is not None:
            self._bridge_post_match_timer.stop()
            self._bridge_post_match_timer.deleteLater()
            self._bridge_post_match_timer = None
        self._bridge_post_match_id = None
        self._bridge_post_match_playlist_id = None

    def _cancel_bridge_pending_retry_timer(self) -> None:
        if self._bridge_pending_retry_timer is not None:
            self._bridge_pending_retry_timer.stop()
            self._bridge_pending_retry_timer.deleteLater()
            self._bridge_pending_retry_timer = None

    def _cancel_bridge_timers(self) -> None:
        self._cancel_bridge_startup_timer()
        self._cancel_bridge_post_match_timer()
        self._cancel_bridge_pending_retry_timer()

    def _reset_bridge_pending_retry_timer(
        self,
        snapshot: SessionSnapshot | None = None,
        *,
        delay_ms: int | None = None,
    ) -> None:
        """Arm (or reset) the 2-minute pending-match retry timer.

        Resets whenever any intermediate bridge request is sent so we never overlap
        with normal post-match lookups, and stops immediately once reconciled.
        """
        self._cancel_bridge_pending_retry_timer()
        if not self._game_active or self._simulate or self._bridge_credentials() is None:
            return
        snap = snapshot if snapshot is not None else self._session.get_snapshot()
        if self._pending_playlist_id(snap) is None:
            return
        wait_ms = self.PENDING_RETRY_INTERVAL_MS if delay_ms is None else max(1000, int(delay_ms))
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.timeout.connect(self._on_bridge_pending_retry_timeout)
        self._bridge_pending_retry_timer = timer
        timer.start(wait_ms)

    def _on_bridge_pending_retry_timeout(self) -> None:
        self._cancel_bridge_pending_retry_timer()
        if not self._game_active or self._simulate:
            return
        snap = self._session.get_snapshot()
        pending_pid = self._pending_playlist_id(snap)
        if pending_pid is None:
            return
        creds = self._bridge_credentials()
        if creds is None:
            return

        interval_sec = self.PENDING_RETRY_INTERVAL_MS / 1000.0
        elapsed = time.monotonic() - self._last_bridge_request_monotonic
        if self._last_bridge_request_monotonic > 0.0 and elapsed < interval_sec - 1.0:
            remaining_ms = max(1000, int((interval_sec - elapsed) * 1000))
            self._reset_bridge_pending_retry_timer(snap, delay_ms=remaining_ms)
            return

        base_url, api_key, platform, player_id = creds
        get_logger().info(
            "[MMRBridge] Partido pendiente >2 min (pl=%d) -> reintentando consulta de MMR.",
            pending_pid,
        )
        self._last_bridge_request_monotonic = time.monotonic()
        self._mmr_bridge.fetch_async(
            base_url=base_url,
            api_key=api_key,
            platform=platform,
            player_id=player_id,
            username=self._config.local_player_name,
            reason=f"pending_retry:{pending_pid}",
        )
        # Re-arm for another 2 minutes; if the response reconciles the match,
        # `_on_snapshot_updated` will cancel this timer automatically.
        self._reset_bridge_pending_retry_timer(snap)

    def _notify_bridge_key_problem(self, message: str) -> None:
        """Tell the user once per run that the bridge needs a (new) key."""
        if self._bridge_key_notified or self._simulate:
            return
        self._bridge_key_notified = True
        self._tray.show_message(
            "RocketStats", f"{message} Se pone en Configuración, en «Servidor MMR privado»."
        )

    def _schedule_bridge_startup_fetch(self, *, delay_ms: int = 1500) -> None:
        if self._config.mmr_bridge_enabled and not self._config.resolve_mmr_bridge_api_key():
            self._set_debug_issue("bridge", MISSING_KEY_MESSAGE)
            self._notify_bridge_key_problem(MISSING_KEY_MESSAGE)
        if self._startup_bridge_fetched or self._bridge_credentials() is None:
            return
        self._cancel_bridge_startup_timer()
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.timeout.connect(self._trigger_bridge_startup_fetch)
        self._bridge_startup_timer = timer
        timer.start(delay_ms)

    def _set_debug_issue(self, key: str, message: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        self._debug_issues[key] = f"[{ts}] {message.strip()}"
        self._overlay.set_debug_issues(list(self._debug_issues.values()))

    def _clear_debug_issue(self, key: str) -> None:
        if key in self._debug_issues:
            self._debug_issues.pop(key, None)
            self._overlay.set_debug_issues(list(self._debug_issues.values()))

    def _trigger_bridge_startup_fetch(self) -> None:
        self._cancel_bridge_startup_timer()
        if self._startup_bridge_fetched or not self._game_active or self._simulate:
            return
        if self._config.mmr_bridge_enabled:
            if not self._config.resolve_mmr_bridge_api_key():
                self._set_debug_issue("bridge", MISSING_KEY_MESSAGE)
                return
            if not (
                self._config.local_player_platform.strip()
                and self._config.local_player_id.strip()
            ):
                self._set_debug_issue(
                    "player_id",
                    "Esperando detección de Steam/Epic ID en Launch.log...",
                )
                return
        creds = self._bridge_credentials()
        if creds is None:
            return
        base_url, api_key, platform, player_id = creds
        if self._mmr_bridge.fetch_async(
            base_url=base_url,
            api_key=api_key,
            platform=platform,
            player_id=player_id,
            username=self._config.local_player_name,
            reason="startup",
        ):
            self._startup_bridge_fetched = True
            self._last_bridge_request_monotonic = time.monotonic()
            self._reset_bridge_pending_retry_timer()

    def _schedule_bridge_post_match_fallback(
        self,
        snapshot: SessionSnapshot,
        *,
        override_delay_sec: float | None = None,
    ) -> None:
        """Schedule ONE delayed bridge lookup after match end if logs/API/OCR don't confirm MMR."""
        if not snapshot.matches or self._bridge_credentials() is None:
            return
        last = snapshot.matches[-1]
        if not self._match_needs_mmr_fallback(snapshot, last.playlist_id):
            return
        if (
            last.id is not None
            and self._bridge_post_match_id == last.id
            and self._bridge_post_match_timer is not None
        ):
            return

        self._cancel_bridge_post_match_timer()
        self._bridge_post_match_id = last.id
        self._bridge_post_match_playlist_id = last.playlist_id

        if override_delay_sec is not None:
            delay_sec = max(3.0, float(override_delay_sec))
        else:
            configured_delay = max(5.0, float(self._config.mmr_bridge_post_match_delay_sec))
            delay_sec = (
                configured_delay
                if (self._config.scoreboard_ocr_enabled and not self._in_party)
                else min(10.0, configured_delay)
            )
        self._start_bridge_post_match_timer(int(delay_sec * 1000))

    def _start_bridge_post_match_timer(self, delay_ms: int) -> None:
        if self._bridge_post_match_timer is not None:
            self._bridge_post_match_timer.stop()
            self._bridge_post_match_timer.deleteLater()
            self._bridge_post_match_timer = None

        target_pid = self._bridge_post_match_playlist_id
        if target_pid is None:
            return

        timer = QTimer(self)
        timer.setSingleShot(True)

        def _fire(pid: int = target_pid) -> None:
            self._cancel_bridge_post_match_timer()
            if not self._game_active or self._simulate:
                return
            snap = self._session.get_snapshot()
            if not self._match_needs_mmr_fallback(snap, pid):
                get_logger().info(
                    "[MMRBridge] Consulta post-partido omitida (pl=%d ya confirmado por logs/API/OCR).",
                    pid,
                )
                return
            creds = self._bridge_credentials()
            if creds is None:
                return
            base_url, api_key, platform, player_id = creds
            self._last_bridge_request_monotonic = time.monotonic()
            self._mmr_bridge.fetch_async(
                base_url=base_url,
                api_key=api_key,
                platform=platform,
                player_id=player_id,
                username=self._config.local_player_name,
                reason=f"post_match:{pid}",
            )
            self._reset_bridge_pending_retry_timer(snap)

        timer.timeout.connect(_fire)
        self._bridge_post_match_timer = timer
        timer.start(delay_ms)

    def _on_ocr_menu_detected(self) -> None:
        """Stop OCR when user already left scoreboard; shorten bridge wait if match is still pending."""
        self._cancel_ocr_timers()
        if (
            self._bridge_post_match_timer is not None
            and self._bridge_post_match_playlist_id is not None
        ):
            snap = self._session.get_snapshot()
            if self._match_needs_mmr_fallback(snap, self._bridge_post_match_playlist_id):
                if self._bridge_post_match_timer.remainingTime() > 4000:
                    get_logger().info(
                        "[MMRBridge] Menú principal detectado con partido pendiente -> adelantando consulta fallback a 4s."
                    )
                    self._start_bridge_post_match_timer(4000)

    def _on_manual_sync_mmr_requested(self) -> None:
        """Handle manual 'Sincronizar MMR' button click in the F8 expanded panel."""
        if self._simulate:
            self._overlay.set_sync_state("ok")
            return
        if not self._config.mmr_bridge_enabled:
            self._set_debug_issue("bridge", "Bridge MMR desactivado en configuración.")
            self._overlay.set_sync_state("error")
            return
        creds = self._bridge_credentials()
        if creds is None:
            self._set_debug_issue(
                "bridge",
                "Falta API Key o Steam/Epic ID para sincronizar MMR manualmente.",
            )
            self._overlay.set_sync_state("error")
            return
        base_url, api_key, platform, player_id = creds
        self._overlay.set_sync_state("syncing")
        get_logger().info("[MMRBridge] Sincronización manual solicitada desde F8.")
        started = self._mmr_bridge.fetch_async(
            base_url=base_url,
            api_key=api_key,
            platform=platform,
            player_id=player_id,
            username=self._config.local_player_name,
            reason="manual",
        )
        if started:
            self._last_bridge_request_monotonic = time.monotonic()
            self._reset_bridge_pending_retry_timer()
        else:
            self._overlay.set_sync_state("error")

    def _on_bridge_mmr_fetched(self, result: BridgeLookupResult) -> None:
        self._clear_debug_issue("bridge")
        if result.reason == "manual":
            applied: list[str] = []
            for pid in PLAYLISTS:
                entry = result.playlists.get(pid)
                if entry is None:
                    continue
                self._handle_skill_update(
                    SkillUpdateEvent(
                        playlist_id=pid,
                        mmr=entry.skill_rating,
                        mu=entry.mu,
                        sigma=entry.sigma,
                        tier=entry.tier,
                        division=entry.division,
                        source="psynet_bridge_manual",
                    )
                )
                applied.append(f"PL{pid}={entry.skill_rating}")
            if applied:
                get_logger().info(
                    "[MMRBridge] Sincronización manual completada (%s, cached=%s)",
                    ", ".join(applied),
                    result.cached,
                )
                print(
                    f"[MMRBridge] Sincronización manual OK ({', '.join(applied)}, cached={result.cached})",
                    flush=True,
                )
            self._overlay.set_sync_state("ok")
            return

        if not self._game_active or self._simulate:
            return
        if result.reason == "startup":
            snap = self._session.get_snapshot()
            applied: list[str] = []
            for pid in PLAYLISTS:
                entry = result.playlists.get(pid)
                if entry is None:
                    continue
                if any(m.playlist_id == pid for m in snap.matches):
                    continue
                self._session.handle_skill_update(
                    SkillUpdateEvent(
                        playlist_id=pid,
                        mmr=entry.skill_rating,
                        mu=entry.mu,
                        sigma=entry.sigma,
                        tier=entry.tier,
                        division=entry.division,
                        source="psynet_bridge_init",
                    )
                )
                applied.append(f"PL{pid}={entry.skill_rating}")
            if applied:
                print(
                    f"[MMRBridge] MMR inicial cargado ({', '.join(applied)}, cached={result.cached})",
                    flush=True,
                )
            return

        if result.reason.startswith(("post_match:", "pending_retry:")):
            try:
                target_pid = int(result.reason.split(":", 1)[1])
            except ValueError:
                return
            entry = result.playlists.get(target_pid)
            if entry is None:
                return
            snap = self._session.get_snapshot()
            has_pending_for_pid = any(
                m.playlist_id == target_pid and m.is_pending for m in snap.matches
            )
            if not has_pending_for_pid and not self._match_needs_mmr_fallback(snap, target_pid):
                return
            print(
                f"[MMRBridge] MMR post-partido confirmado (PL {target_pid}): "
                f"{entry.skill_rating} (cached={result.cached})",
                flush=True,
            )
            self._handle_skill_update(
                SkillUpdateEvent(
                    playlist_id=target_pid,
                    mmr=entry.skill_rating,
                    mu=entry.mu,
                    sigma=entry.sigma,
                    tier=entry.tier,
                    division=entry.division,
                    source="psynet_bridge",
                )
            )

    def _on_bridge_fetch_failed(self, reason: str, message: str) -> None:
        get_logger().info("[MMRBridge] Fallback sin datos (%s): %s", reason, message)
        self._set_debug_issue("bridge", f"Bridge ({reason}): {message}")
        if message in (MISSING_KEY_MESSAGE, REJECTED_KEY_MESSAGE):
            self._notify_bridge_key_problem(message)
        if reason == "manual":
            self._overlay.set_sync_state("error")

    def _on_player_name_detected(self, name: str) -> None:
        cleaned = name.strip()
        if not cleaned or cleaned == self._config.local_player_name:
            return
        self._config.local_player_name = cleaned
        self._persist_config()
        if self._api_worker is not None:
            self._api_worker.set_local_player_name(cleaned)
        if self._dashboard is not None:
            self._dashboard.set_player_name(cleaned)
        get_logger().info("[Controller] Nombre de usuario detectado automáticamente: %s", cleaned)

    def _cancel_ocr_timers(self) -> None:
        for timer in self._ocr_timers:
            timer.stop()
            timer.deleteLater()
        self._ocr_timers.clear()
        self._ocr_scheduled_match_id = None

    def _trigger_ocr_if_needed(self, playlist_id: int, *, reason: str) -> None:
        if (
            self._in_party
            or not self._config.scoreboard_ocr_enabled
            or not self._game_active
            or self._simulate
        ):
            return
        now = time.monotonic()
        if now - self._last_ocr_trigger_monotonic < 3.0:
            return
        snap = self._session.get_snapshot()
        if not self._match_needs_ocr_confirmation(snap, playlist_id):
            return
        latest = snap.matches[-1]
        player_name = self._config.local_player_name.strip()
        if not player_name:
            return
        pl_stats = snap.playlists.get(playlist_id)
        expected_mmr = (
            latest.mmr_before
            if latest.mmr_before is not None
            else (pl_stats.current_mmr if pl_stats is not None else None)
        )
        if self._scoreboard_ocr.trigger_capture(
            playlist_id=playlist_id,
            player_name=player_name,
            expected_mmr=expected_mmr,
            expected_result=latest.result,
            reason=reason,
        ):
            self._last_ocr_trigger_monotonic = now

    def _schedule_scoreboard_ocr(self, snapshot: SessionSnapshot) -> None:
        """Schedule at most 2 lean post-match scoreboard confirmation checks (+11.5s, +16.0s)."""
        if self._in_party or not self._config.scoreboard_ocr_enabled or not snapshot.matches:
            return
        last = snapshot.matches[-1]
        if not self._match_needs_ocr_confirmation(snapshot, last.playlist_id):
            return
        if last.id is not None and self._ocr_scheduled_match_id == last.id and self._ocr_timers:
            return

        self._cancel_ocr_timers()
        self._ocr_scheduled_match_id = last.id
        target_pid = last.playlist_id

        # Post-XP/Blueprint scoreboard window (+12.0s, +16.0s, +20.5s).
        # Stops immediately on first confirmation OR if player already left to Main Menu/Queue.
        for delay_ms in (12000, 16000, 20500):
            timer = QTimer(self)
            timer.setSingleShot(True)

            def _attempt(
                pid: int = target_pid,
                d_ms: int = delay_ms,
                t: QTimer = timer,
            ) -> None:
                if t in self._ocr_timers:
                    self._ocr_timers.remove(t)
                t.deleteLater()
                self._trigger_ocr_if_needed(pid, reason=f"post_match_{d_ms}ms")

            timer.timeout.connect(_attempt)
            self._ocr_timers.append(timer)
            timer.start(delay_ms)

    def _on_scoreboard_ocr_completed(
        self, playlist_id: int, result: ScoreboardOcrResult
    ) -> None:
        if result.is_mvp is True:
            self._session.mark_latest_match_mvp(playlist_id, True)
        if result.mmr is not None:
            if self._in_party:
                get_logger().info(
                    "[Controller] En party -> ignorado MMR de ScoreboardOCR (pl=%d, mmr=%d); "
                    "usando solo PsyNet Bridge.",
                    playlist_id,
                    result.mmr,
                )
                return
            print(
                f"[ScoreboardOCR] MMR confirmado en marcador (PL {playlist_id}): "
                f"{result.mmr} (delta={result.delta}, mvp={result.is_mvp})",
                flush=True,
            )
            updated_snap = self._session.handle_skill_update(
                SkillUpdateEvent(
                    playlist_id=playlist_id,
                    mmr=result.mmr,
                    observed_delta=result.delta,
                    source="scoreboard_ocr",
                )
            )
            self._cancel_ocr_timers()
            if not self._match_needs_mmr_fallback(updated_snap, playlist_id):
                self._cancel_bridge_post_match_timer()

    def _on_snapshot_updated(self, snapshot: SessionSnapshot) -> None:
        self._overlay.update_snapshot(snapshot)
        self._rank_overlay.update_snapshot(snapshot)
        if self._dashboard is not None and self._dashboard.isVisible():
            self._dashboard.refresh_data()
        self._sync_tray(snapshot)
        if self._pending_playlist_id(snapshot) is None:
            self._cancel_bridge_pending_retry_timer()
        elif self._bridge_pending_retry_timer is None:
            self._reset_bridge_pending_retry_timer(snapshot)

    def open_dashboard(self) -> None:
        """Open (or focus) the minimalist dark desktop analytics window."""
        if self._dashboard is None:
            initial_pid = (
                self._db.get_last_played_playlist_id()
                or self._session.get_snapshot().active_playlist_id
                or self._config.default_playlist_id
            )
            self._dashboard = DashboardWindow(
                self._db,
                telemetry_db=self._telemetry_db,
                initial_playlist_id=initial_pid,
                player_name=self._config.local_player_name,
                lobby_hold_binding=self._config.lobby_hold_binding,
                scoreboard_ocr_enabled=self._config.scoreboard_ocr_enabled,
                club_config=ClubConfig.from_app_config(self._config),
            )
            self._dashboard.lobby_hold_binding_changed.connect(
                self._on_lobby_hold_binding_changed
            )
            self._dashboard.scoreboard_ocr_changed.connect(
                self.set_scoreboard_ocr_enabled
            )
            self._dashboard.club_config_changed.connect(
                self._on_club_config_changed
            )
            self._dashboard.toggle_expand_requested.connect(self.toggle_expanded)
            self._dashboard.toggle_lock_requested.connect(self.toggle_locked)
            self._dashboard.auto_hide_changed.connect(self.set_auto_hide)
            self._dashboard.autostart_changed.connect(self.set_start_with_windows)
            self._dashboard.debug_mode_changed.connect(self.set_debug_mode)
            self._dashboard.playlist_auto_requested.connect(self._on_auto_playlist_selected)
            self._dashboard.playlist_selected_requested.connect(
                self._on_manual_playlist_selected
            )
            self._dashboard.restore_session_requested.connect(self.restore_previous_session)
            self._dashboard.new_session_requested.connect(self.start_new_session)
            self._dashboard.configure_bridge_requested.connect(self._on_configure_bridge_gui)
            self._dashboard.setup_stats_api_requested.connect(self._on_setup_stats_api_gui)
            self._dashboard.check_updates_requested.connect(self._on_check_updates_gui)
            self._dashboard.open_data_folder_requested.connect(self._on_open_data_folder)
            self._dashboard.open_logs_requested.connect(self._on_open_logs)
        else:
            self._dashboard.set_player_name(self._config.local_player_name)
            self._dashboard.set_lobby_hold_binding(self._config.lobby_hold_binding)
            self._dashboard.set_scoreboard_ocr_enabled(self._config.scoreboard_ocr_enabled)
            self._dashboard.set_club_config(ClubConfig.from_app_config(self._config))
            self._dashboard.refresh_data()
        self._sync_tray(self._session.get_snapshot())
        self._dashboard.showNormal()
        self._dashboard.raise_()
        self._dashboard.activateWindow()

    def _sync_tray(self, snapshot: SessionSnapshot) -> None:
        self._tray.sync_state(
            expanded=self._overlay.is_expanded,
            locked=self._overlay.is_locked,
            auto_hide=self._config.auto_hide_in_match,
            autostart_enabled=self._config.start_with_windows,
            scoreboard_ocr_enabled=self._config.scoreboard_ocr_enabled,
            debug_mode=self._config.debug_mode,
            auto_detect_playlist=self._config.auto_detect_playlist,
            active_playlist_id=snapshot.active_playlist_id,
            can_restore_previous=snapshot.can_restore_previous,
        )
        if self._dashboard is not None:
            self._dashboard.sync_settings_state(
                expanded=self._overlay.is_expanded,
                locked=self._overlay.is_locked,
                auto_hide=self._config.auto_hide_in_match,
                autostart_enabled=self._config.start_with_windows,
                scoreboard_ocr_enabled=self._config.scoreboard_ocr_enabled,
                debug_mode=self._config.debug_mode,
                auto_detect_playlist=self._config.auto_detect_playlist,
                active_playlist_id=snapshot.active_playlist_id,
                can_restore_previous=snapshot.can_restore_previous,
            )

    def _persist_config(self) -> None:
        save_config(self._config, self._config_path)

    def toggle_expanded(self) -> None:
        new_state = not self._overlay.is_expanded
        self._overlay.set_expanded(new_state)
        self._config.expanded = new_state
        self._persist_config()
        self._sync_tray(self._session.get_snapshot())
        self._zorder_controller.sync_now()

    def toggle_locked(self) -> None:
        new_state = not self._overlay.is_locked
        self._overlay.set_locked(new_state)
        self._rank_overlay.set_locked(new_state)
        self._lobby_overlay.set_locked(new_state)
        self._config.locked = new_state
        pos = self._overlay.pos()
        self._config.window_x = pos.x()
        self._config.window_y = pos.y()
        self._config.ui_scale = clamp_ui_scale(self._overlay.ui_scale)
        rpos = self._rank_overlay.pos()
        self._config.rank_overlay_x = rpos.x()
        self._config.rank_overlay_y = rpos.y()
        self._config.rank_overlay_scale = clamp_ui_scale(self._rank_overlay.ui_scale)
        self._config.rank_overlay_height_scale = clamp_rank_height_scale(
            self._rank_overlay.height_scale
        )
        lpos = self._lobby_overlay.pos()
        self._config.lobby_overlay_x = lpos.x()
        self._config.lobby_overlay_y = lpos.y()
        self._config.lobby_overlay_scale = clamp_ui_scale(self._lobby_overlay.ui_scale)
        self._persist_config()
        self._sync_tray(self._session.get_snapshot())
        self._zorder_controller.sync_now()

    def set_auto_hide(self, enabled: bool) -> None:
        self._config.auto_hide_in_match = enabled
        self._overlay.set_auto_hide(enabled)
        self._rank_overlay.set_auto_hide(enabled)
        self._persist_config()
        self._sync_tray(self._session.get_snapshot())
        self._zorder_controller.sync_now()

    def set_scoreboard_ocr_enabled(self, enabled: bool) -> None:
        self._config.scoreboard_ocr_enabled = bool(enabled)
        self._config.ocr_default_off_migrated = True
        if not self._config.scoreboard_ocr_enabled:
            self._cancel_ocr_timers()
        if self._dashboard is not None:
            self._dashboard.set_scoreboard_ocr_enabled(self._config.scoreboard_ocr_enabled)
        self._persist_config()
        self._sync_tray(self._session.get_snapshot())
        self._zorder_controller.sync_now()

    def set_debug_mode(self, enabled: bool) -> None:
        self._config.debug_mode = enabled
        self._overlay.set_debug_mode(enabled)
        self._persist_config()
        self._sync_tray(self._session.get_snapshot())
        self._zorder_controller.sync_now()

    def set_start_with_windows(self, enabled: bool) -> None:
        ok = set_autostart(enabled)
        if ok:
            self._config.start_with_windows = enabled
            self._persist_config()
            msg = (
                "RocketStats se iniciará automáticamente en reposo con Windows."
                if enabled
                else "Inicio automático con Windows desactivado."
            )
            self._tray.show_message("RocketStats", msg)
        else:
            self._tray.show_message(
                "RocketStats",
                "No se pudo modificar el inicio automático con Windows.",
            )
        self._sync_tray(self._session.get_snapshot())

    def restore_previous_session(self) -> None:
        """Restore the previous session (F10) if no match has started yet."""
        if self._session.restore_previous_session():
            print("[RocketStats] Última sesión restaurada correctamente (F10).", flush=True)
            self._tray.show_message("RocketStats", "Última sesión restaurada.")
        else:
            print(
                "[RocketStats] No se puede restaurar la sesión anterior "
                "(ya comenzó un partido o no existe sesión previa con partidos).",
                flush=True,
            )

    def _on_position_changed(self, x: int, y: int) -> None:
        self._config.window_x = x
        self._config.window_y = y
        self._persist_config()

    def _on_scale_changed(self, scale: float) -> None:
        self._config.ui_scale = clamp_ui_scale(scale)
        self._persist_config()

    def _on_mmr_overlay_visibility_toggled(self, visible: bool) -> None:
        self._config.overlay_mmr_visible = visible
        self._persist_config()

    def _on_rank_overlay_position_changed(self, x: int, y: int) -> None:
        self._config.rank_overlay_x = x
        self._config.rank_overlay_y = y
        self._persist_config()

    def _on_rank_overlay_scale_changed(self, scale: float) -> None:
        self._config.rank_overlay_scale = clamp_ui_scale(scale)
        self._persist_config()

    def _on_rank_overlay_height_scale_changed(self, height_scale: float) -> None:
        self._config.rank_overlay_height_scale = clamp_rank_height_scale(height_scale)
        self._persist_config()

    def _on_rank_overlay_visibility_toggled(self, visible: bool) -> None:
        self._config.overlay_rank_visible = visible
        self._persist_config()

    def _on_rank_overlay_visibility_rules_changed(
        self,
        show_on_searching: bool,
        show_on_post_match: bool,
        show_always: bool,
    ) -> None:
        self._config.rank_show_on_searching = show_on_searching
        self._config.rank_show_on_post_match = show_on_post_match
        self._config.rank_show_always = show_always
        self._persist_config()

    def _on_lobby_overlay_position_changed(self, x: int, y: int) -> None:
        self._config.lobby_overlay_x = x
        self._config.lobby_overlay_y = y
        self._persist_config()

    def _on_lobby_overlay_scale_changed(self, scale: float) -> None:
        self._config.lobby_overlay_scale = clamp_ui_scale(scale)
        self._persist_config()

    def _on_lobby_overlay_visibility_toggled(self, visible: bool) -> None:
        self._config.overlay_lobby_visible = visible
        self._persist_config()

    def _on_lobby_only_if_known_changed(self, only_if_known: bool) -> None:
        self._config.lobby_only_if_known = only_if_known
        self._persist_config()

    def _on_lobby_hold_binding_changed(self, binding: str) -> None:
        cleaned = binding.strip()
        self._config.lobby_hold_binding = cleaned
        self._lobby_hold_watcher.set_binding(cleaned)
        self._persist_config()
        get_logger().info("[Controller] Botón hold de overlay lobby actualizado: %s", cleaned or "(sin asignar)")

    def _on_club_config_changed(self, club_cfg: object) -> None:
        if not isinstance(club_cfg, ClubConfig):
            return
        club_cfg.apply_to_app_config(self._config)
        self._persist_config()
        # Live-refresh active lobby overlay if user edits club during a match
        if self._lobby_overlay._teammates:
            is_club = is_club_match_teammates(club_cfg, self._lobby_overlay._teammates)
            self._lobby_overlay.set_ally_club_style(
                ally_team_name=(club_cfg.name if (is_club and club_cfg.name) else None),
                ally_team_color=(
                    club_cfg.primary_color if (is_club and club_cfg.primary_color) else None
                ),
            )
        get_logger().info(
            "[Controller] Configuración de club guardada: name=%r primary=%s secondary=%s members=%d",
            club_cfg.name,
            club_cfg.primary_color or "default",
            club_cfg.secondary_color or "default",
            len(club_cfg.members),
        )

    def _on_auto_playlist_selected(self) -> None:
        self._config.auto_detect_playlist = True
        self._session.set_auto_detect_playlist(True)
        self._persist_config()
        self._sync_tray(self._session.get_snapshot())
        self._zorder_controller.sync_now()

    def _on_manual_playlist_selected(self, playlist_id: int) -> None:
        self._config.auto_detect_playlist = False
        self._config.default_playlist_id = playlist_id
        self._session.set_auto_detect_playlist(False)
        self._session.set_active_playlist(playlist_id)
        self._persist_config()

    def start_new_session(self) -> None:
        self._session.start_new_session()
        self._tray.show_message("RocketStats", "Nueva sesión iniciada.")

    def _on_configure_bridge_gui(self) -> None:
        dialog = BridgeSettingsDialog(
            enabled=self._config.mmr_bridge_enabled,
            bridge_url=self._config.mmr_bridge_url,
            api_key=self._config.mmr_bridge_api_key,
            platform=self._config.local_player_platform,
            player_id=self._config.local_player_id,
        )
        if dialog.exec() != BridgeSettingsDialog.DialogCode.Accepted:
            return
        self._config.mmr_bridge_enabled = dialog.bridge_enabled
        self._config.mmr_bridge_url = dialog.bridge_url
        self._config.mmr_bridge_api_key = dialog.bridge_api_key
        self._config.local_player_platform = dialog.player_platform
        self._config.local_player_id = dialog.player_id
        self._clear_debug_issue("bridge")
        self._clear_debug_issue("player_id")
        self._persist_config()
        if self._game_active and not self._simulate and not self._startup_bridge_fetched:
            self._trigger_bridge_startup_fetch()

    def _on_setup_stats_api_gui(self) -> None:
        _path, changed, msg = ensure_stats_api_ini(
            host=self._config.stats_api_host,
            port=self._config.stats_api_port,
            overwrite=True,
        )
        title = "Stats API activada" if changed else "Stats API de Rocket League"
        QMessageBox.information(None, title, msg)

    def _check_updates_silently(self) -> None:
        """Automatically check GitHub Releases once shortly after startup without noise."""
        self._start_update_check(silent=True)

    def _on_check_updates_gui(self) -> None:
        self._start_update_check(silent=False)

    def _start_update_check(self, *, silent: bool) -> None:
        if self._checking_updates:
            return
        self._checking_updates = True
        if not silent:
            self._tray.show_message("RocketStats", "Comprobando actualizaciones en GitHub...")

        def _worker() -> None:
            try:
                result = check_for_updates()
                self._update_check_finished.emit(result, "", silent)
            except Exception as exc:
                self._update_check_finished.emit(None, str(exc), silent)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_update_check_finished(
        self, result: UpdateCheckResult | None, error_msg: str, silent: bool
    ) -> None:
        self._checking_updates = False
        if error_msg or result is None:
            if not silent:
                QMessageBox.warning(
                    None,
                    "Comprobar actualizaciones",
                    f"No se pudo comprobar actualizaciones:\n{error_msg or 'Error desconocido'}",
                )
            else:
                get_logger().info("[Updates] Comprobación automática omitida: %s", error_msg)
            return

        if not result.update_available:
            if not silent:
                QMessageBox.information(
                    None,
                    "RocketStats actualizado",
                    f"Ya tienes la última versión instalada ({result.current_version}).",
                )
            return

        app_dir = (
            self._config_path.parent
            if self._config_path is not None
            else default_app_data_dir()
        )
        local_installer = find_local_installer(app_dir, include_downloads=True)
        action_hint = (
            "¿Quieres ejecutar RocketStatsInstaller.exe ahora para actualizar automáticamente?"
            if local_installer is not None
            else "¿Quieres abrir la descarga de RocketStatsInstaller.exe en el navegador?"
        )
        notes_block = f"\n\nNovedades:\n{result.notes}" if result.notes else ""
        reply = QMessageBox.question(
            None,
            f"Nueva versión disponible ({result.latest_version})",
            (
                f"Versión actual: {result.current_version}\n"
                f"Última versión: {result.latest_version}"
                f"{notes_block}\n\n"
                f"{action_hint}"
            ),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        if local_installer is not None:
            try:
                subprocess.Popen(
                    [
                        str(local_installer),
                        "--auto-update",
                        "--install-dir",
                        str(app_dir),
                    ],
                    cwd=str(local_installer.parent),
                )
                return
            except OSError:
                pass
        if sys.platform == "win32":
            os.startfile(result.release_url)  # type: ignore[attr-defined]

    def _on_open_data_folder(self) -> None:
        folder = (
            self._config_path.parent
            if self._config_path is not None
            else default_app_data_dir()
        )
        folder.mkdir(parents=True, exist_ok=True)
        if sys.platform == "win32":
            os.startfile(str(folder))  # type: ignore[attr-defined]

    def _on_open_logs(self) -> None:
        log_file = get_active_log_path()
        log_file.parent.mkdir(parents=True, exist_ok=True)
        if not log_file.exists():
            log_file.write_text("", encoding="utf-8")
        if sys.platform == "win32":
            os.startfile(str(log_file))  # type: ignore[attr-defined]

    def _on_simulate_single_match(self) -> None:
        if self._simulator is not None:
            active_pid = self._session.get_snapshot().active_playlist_id
            self._simulator.trigger_single_match(playlist_id=active_pid)

    def _on_simulate_restart(self) -> None:
        """Simulate closing and reopening Rocket League to test F10 restore live."""
        if self._simulator is not None:
            self._simulator.stop()
        self._session.on_game_closed()
        self._session.on_game_launched()
        self._overlay.set_expanded(False)
        self._tray.show_message(
            "RocketStats (Simulador)",
            "Reinicio de RL simulado: sesión nueva abierta. Pulsa F10 para restaurar la anterior.",
        )

    def shutdown(self) -> None:
        """Cleanly unregister hotkeys, stop timers/workers, and close SQLite."""
        if self._game_watcher is not None:
            self._game_watcher.stop()

        self._lobby_hold_watcher.stop()
        self._unregister_hotkeys()
        self._stop_collectors()
        if self._game_active:
            self._session.on_game_closed()

        self._tray.hide()
        if self._dashboard is not None:
            self._dashboard.hide()
            self._dashboard.deleteLater()
            self._dashboard = None
        self._overlay.close()
        self._rank_overlay.close()
        self._lobby_overlay.close()
        self._persist_config()
        self._db.close()
        if self._telemetry_db is not None:
            self._telemetry_db.close()


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="RocketStats",
        description="Rocket League Session Tracker Overlay (EAC-Safe, PySide6 + SQLite)",
    )
    parser.add_argument(
        "--simulate",
        action="store_true",
        help="Ejecuta el simulador GC2 (~1600 MMR) sin necesidad de abrir Rocket League.",
    )
    parser.add_argument(
        "--debug-log",
        action="store_true",
        help="Imprime en consola las líneas de skill/matchmaking leídas de Launch.log.",
    )
    parser.add_argument(
        "--expanded",
        action="store_true",
        help="Inicia el overlay directamente en modo expandido.",
    )
    parser.add_argument(
        "--always-show",
        action="store_true",
        help="Mantiene el overlay activo aunque Rocket League no esté abierto.",
    )
    parser.add_argument(
        "--dashboard",
        action="store_true",
        help="Abre la ventana de escritorio con el historial y gráficas de MMR al iniciar.",
    )
    parser.add_argument(
        "--setup-stats-api",
        action="store_true",
        help="Verifica o habilita TAStatsAPI.ini para la Stats API local oficial.",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Usado con --setup-stats-api para activar PacketSendRate conservando el resto del archivo.",
    )
    parser.add_argument(
        "--autostart",
        choices=("on", "off"),
        default=None,
        help="Activa o desactiva el inicio automático con Windows (HKCU Run, sin admin).",
    )
    parser.add_argument(
        "--player-name",
        type=str,
        default=None,
        help="Tu nombre visible en Rocket League (respaldo para detectar MVP si la API no marca IsLocal).",
    )
    parser.add_argument(
        "--no-wizard",
        action="store_true",
        help="Omite el asistente gráfico de configuración inicial.",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Ruta personalizada a config.json.",
    )
    parser.add_argument(
        "--db",
        type=Path,
        default=None,
        help="Ruta personalizada a la base de datos SQLite.",
    )
    parser.add_argument(
        "--test-ocr",
        type=Path,
        default=None,
        help="Ejecuta el OCR post-partido sobre una captura PNG/JPG e imprime todas las líneas detectadas.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    config = load_config(args.config)

    if args.player_name is not None:
        config.local_player_name = args.player_name.strip()
        save_config(config, args.config)

    if args.test_ocr is not None:
        player = config.local_player_name.strip() or "AlexBalastegui"
        lines, result, elapsed_ms = test_ocr_on_image(
            args.test_ocr,
            player_name=player,
        )
        print(
            format_ocr_debug_report(
                lines,
                result,
                reason="cli_test_ocr",
                playlist_id=config.default_playlist_id,
                player_name=player,
                expected_mmr=None,
                expected_result=None,
                elapsed_ms=elapsed_ms,
            ),
            flush=True,
        )
        return 0

    if args.setup_stats_api:
        _path, _created, message = ensure_stats_api_ini(
            host=config.stats_api_host,
            port=config.stats_api_port,
            overwrite=args.force,
        )
        print(message, flush=True)
        return 0

    if args.autostart is not None:
        enabled = args.autostart == "on"
        ok = set_autostart(enabled)
        if ok:
            config.start_with_windows = enabled
            save_config(config, args.config)
            print(
                "Inicio automático con Windows ACTIVADO (modo reposo silencioso)."
                if enabled
                else "Inicio automático con Windows DESACTIVADO.",
                flush=True,
            )
            return 0
        print("Error: no se pudo actualizar el inicio automático de Windows.", flush=True)
        return 1

    instance_lock: SingleInstanceLock | None = None
    if not args.simulate:
        instance_lock = SingleInstanceLock()
        if not instance_lock.acquire():
            print("[RocketStats] Ya hay una instancia ejecutándose en la bandeja del sistema.", flush=True)
            return 0

    app = QApplication(sys.argv)
    app.setApplicationName("RocketStats Overlay")
    app.setQuitOnLastWindowClosed(False)

    # First-run friendly setup dialog (zero username input — auto-detected on RL boot).
    if not args.simulate and not args.no_wizard and not config.first_run_completed:
        wizard = FirstRunSetupDialog(
            stats_api_already_enabled=is_stats_api_enabled(port=config.stats_api_port),
            autostart_default=True,
        )
        if wizard.exec() == FirstRunSetupDialog.DialogCode.Accepted:
            if wizard.enable_stats_api:
                ensure_stats_api_ini(
                    host=config.stats_api_host,
                    port=config.stats_api_port,
                    overwrite=True,
                )
            if set_autostart(wizard.enable_autostart):
                config.start_with_windows = wizard.enable_autostart
        config.first_run_completed = True
        save_config(config, args.config)

    db_path = args.db if args.db is not None else config.resolve_db_path()
    telemetry_db_path = (
        args.db.parent / "match_telemetry.db"
        if args.db is not None
        else config.resolve_telemetry_db_path()
    )
    log_base = args.config.parent if args.config is not None else None
    setup_diagnostics(
        log_path=(log_base / "logs" / "rocketstats.log") if log_base is not None else None,
        console_echo=args.debug_log,
    )
    get_logger().info(
        "[Startup] db=%s telemetry_db=%s player=%s simulate=%s always_show=%s",
        db_path,
        telemetry_db_path,
        config.local_player_name,
        args.simulate,
        args.always_show,
    )
    print(f"[RocketStats] Base de datos SQLite: {db_path}", flush=True)
    if is_frozen_app() and not args.simulate:
        threading.Thread(target=ensure_start_menu_shortcut, daemon=True).start()

    db = TrackerDatabase(db_path)
    telemetry_db = MatchTelemetryDatabase(telemetry_db_path)

    controller = TrackerController(
        app=app,
        config=config,
        config_path=args.config,
        db=db,
        telemetry_db=telemetry_db,
        simulate=args.simulate,
        debug_log=args.debug_log,
        force_expanded=args.expanded,
        always_show=args.always_show,
        open_dashboard_on_start=args.dashboard,
    )

    def _on_quit() -> None:
        controller.shutdown()
        if instance_lock is not None:
            instance_lock.release()

    app.aboutToQuit.connect(_on_quit)

    # Graceful Ctrl+C shutdown only when attached to a console (0 extra wakeups under pythonw.exe).
    sigint_pulse: QTimer | None = None
    if sys.stdout is not None and hasattr(sys.stdout, "isatty") and sys.stdout.isatty():
        signal.signal(signal.SIGINT, lambda *_args: app.quit())
        sigint_pulse = QTimer()
        sigint_pulse.setInterval(1000)
        sigint_pulse.timeout.connect(lambda: None)
        sigint_pulse.start()

    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
