"""Tests for EAC-safe hold-to-show binding, LobbyHistoryWindow hold mode, and Desktop Configuración page."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QApplication

from src.config import AppConfig, load_config, save_config
from src.database import TrackerDatabase
from src.models import PlayerRoleStats
from src.system.input_binding import (
    HoldButtonWatcher,
    format_binding_label,
    parse_binding,
    qt_key_to_vk,
)
from src.ui.dashboard_window import DashboardWindow
from src.ui.lobby_history_window import LobbyHistoryWindow


@pytest.fixture(scope="module")
def qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    assert isinstance(app, QApplication)
    return app


def test_binding_parse_format_and_qt_key_mapping() -> None:
    assert parse_binding("") is None
    assert parse_binding("invalid") is None
    assert parse_binding("key:9") == ("key", 9)
    assert parse_binding("xinput:32") == ("xinput", 32)
    assert parse_binding("joy:4") == ("joy", 4)

    assert format_binding_label("") == "Sin asignar"
    assert format_binding_label("key:9") == "Teclado · Tab"
    assert format_binding_label("xinput:32") == "Mando · Back / View"
    assert format_binding_label("xinput:256") == "Mando · LB"
    assert format_binding_label("joy:4") == "Mando · Botón 5"

    assert qt_key_to_vk(int(Qt.Key.Key_Tab)) == 0x09
    assert qt_key_to_vk(int(Qt.Key.Key_Q)) == ord("Q")


def test_hold_button_watcher_polls_only_when_active_and_foreground(qapp: QApplication) -> None:
    del qapp
    pressed_state = {"down": False, "fg": True}
    events: list[bool] = []

    watcher = HoldButtonWatcher(
        binding="key:9",
        poll_interval_ms=20,
        is_pressed_fn=lambda _b: pressed_state["down"],
        is_foreground_fn=lambda: pressed_state["fg"],
        require_foreground=True,
    )
    watcher.pressed_changed.connect(events.append)

    # Inactive -> timer not running
    assert not watcher._timer.isActive()
    watcher.set_active(True)
    assert watcher._timer.isActive()

    # Hold while RL is foreground -> emits True
    pressed_state["down"] = True
    watcher._poll()
    assert events == [True]

    # Alt-tab away from RL while holding -> emits False
    pressed_state["fg"] = False
    watcher._poll()
    assert events == [True, False]

    # Back to RL + holding -> emits True, then stop() releases cleanly
    pressed_state["fg"] = True
    watcher._poll()
    assert events == [True, False, True]
    watcher.stop()
    assert events == [True, False, True, False]
    assert not watcher._timer.isActive()


def test_lobby_overlay_hold_showing_works_after_kickoff_and_with_only_if_known(
    qapp: QApplication,
) -> None:
    del qapp
    win = LobbyHistoryWindow(locked=True, user_visible=True, only_if_known=True)
    win.set_game_active(True)
    try:
        unknown_opp = PlayerRoleStats("Epic|u1", "RivalNuevo", "opponent", 0, 0, 0)
        win.show_lobby(
            match_guid="G-HOLD",
            playlist_label="1v1",
            teammates=[],
            opponents=[unknown_opp],
        )
        # Auto pre-kickoff stays hidden because only_if_known=True and rival is unknown
        assert not win.isVisible()

        # Kickoff finishes
        win.fade_out_and_hide("G-HOLD")
        assert not win.isVisible()

        # User holds their configured button mid-match -> fade-in starts immediately!
        win.set_hold_showing(True)
        assert win.isVisible() is True
        assert win._fading_out is False
        assert win.FADE_IN_DURATION_MS <= 200
        assert win.FADE_OUT_DURATION_MS <= 220
        assert win.HOLD_MIN_VISIBLE_MS == 300

        # Quick tap (e.g. 0.05s) -> waits remaining ~0.25s to guarantee 0.3s min visible time
        win._hold_shown_at -= 0.05
        win.set_hold_showing(False)
        assert win.isVisible() is True
        assert win._fading_out is False
        assert win._hold_release_timer.isActive() is True
        assert 200 <= win._hold_release_timer.interval() <= 270

        # Re-pressing during the remaining window cancels the scheduled fade-out
        win.set_hold_showing(True)
        assert win._hold_release_timer.isActive() is False
        assert win.isVisible() is True

        # Long hold (e.g. 2.0s) -> starts fade-out IMMEDIATELY on release (no 0.3s wait!)
        win._hold_shown_at -= 2.0
        win.set_hold_showing(False)
        assert win._hold_release_timer.isActive() is False
        assert win._fading_out is True
        win._fade_anim.stop()
        win._on_fade_finished()
        assert not win.isVisible()

        # Quick tap letting the min-visible timer finish -> starts fade-out and hides
        win.set_hold_showing(True)
        win.set_hold_showing(False)
        assert win._hold_release_timer.isActive() is True
        win._hold_release_timer.stop()
        win._on_hold_release_timeout()
        assert win._fading_out is True
        win._fade_anim.stop()
        win._on_fade_finished()
        assert not win.isVisible()

        # After leaving match (clear_lobby), holding does NOT show an empty overlay
        win.clear_lobby()
        win.set_hold_showing(True)
        assert not win.isVisible()
    finally:
        win.close()


def test_dashboard_settings_page_captures_tab_cancels_on_esc_and_clears(
    qapp: QApplication,
    tmp_path: Path,
) -> None:
    db = TrackerDatabase(tmp_path / "tracker.db")
    try:
        dash = DashboardWindow(
            db,
            initial_playlist_id=11,
            player_name="AlexBalas",
            lobby_hold_binding="",
        )
        emitted: list[str] = []
        dash.lobby_hold_binding_changed.connect(emitted.append)
        try:
            dash.show()
            dash.set_sidebar_open(True)
            dash.select_page(2)
            assert dash._pages.currentIndex() == 2
            assert not dash._pl_bar.isVisible()
            assert dash._settings_page._binding_pill.text() == "Sin asignar"

            # Start capture and cancel with Escape
            dash._settings_page._assign_btn.click()
            assert dash._settings_page.is_capturing is True
            esc_evt = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier)
            dash._settings_page.eventFilter(dash, esc_evt)
            assert dash._settings_page.is_capturing is False
            assert emitted == []

            # Start capture and press Tab -> binds key:9
            dash._settings_page._assign_btn.click()
            tab_evt = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Tab, Qt.KeyboardModifier.NoModifier)
            handled = dash._settings_page.eventFilter(dash, tab_evt)
            assert handled is True
            assert dash._settings_page.is_capturing is False
            assert dash._settings_page.binding == "key:9"
            assert dash._settings_page._binding_pill.text() == "Teclado · Tab"
            assert emitted == ["key:9"]

            # Clear via Quitar button
            dash._settings_page._clear_btn.click()
            assert dash._settings_page.binding == ""
            assert dash._settings_page._binding_pill.text() == "Sin asignar"
            assert emitted == ["key:9", ""]
        finally:
            dash.close()
    finally:
        db.close()


def test_config_persists_lobby_hold_binding(tmp_path: Path) -> None:
    cfg_path = tmp_path / "config.json"
    cfg = AppConfig(lobby_hold_binding="xinput:32")
    save_config(cfg, cfg_path)
    loaded = load_config(cfg_path)
    assert loaded.lobby_hold_binding == "xinput:32"
