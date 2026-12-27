"""Tests for overlay UI scaling, clamping, persistence, and F9 unlock controls."""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from src.config import MAX_UI_SCALE, MIN_UI_SCALE, AppConfig, clamp_ui_scale, load_config, save_config
from src.models import PlaylistSessionStats, SessionSnapshot
from src.ui.overlay_window import OverlayWindow


@pytest.fixture(scope="module")
def qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    assert isinstance(app, QApplication)
    return app


def _sample_snapshot() -> SessionSnapshot:
    pl = PlaylistSessionStats(
        playlist_id=11,
        short_name="2v2",
        display_name="Ranked 2v2",
        start_mmr=1600,
        current_mmr=1618,
        wins=3,
        losses=1,
        streak_type="W",
        streak_count=2,
        mmr_history=[1600, 1609, 1600, 1609, 1618],
    )
    return SessionSnapshot(
        session_id=1,
        started_at="2026-12-17T00:00:00Z",
        last_activity_at="2026-12-17T00:10:00Z",
        active_playlist_id=11,
        in_match=False,
        total_matches=4,
        playlists={11: pl},
        matches=[],
    )


def test_clamp_ui_scale_bounds_and_invalid() -> None:
    assert clamp_ui_scale(1.0) == 1.0
    assert clamp_ui_scale(0.1) == MIN_UI_SCALE
    assert clamp_ui_scale(5.0) == MAX_UI_SCALE
    assert clamp_ui_scale(1.236) == 1.24
    assert clamp_ui_scale("bad") == 1.0
    assert clamp_ui_scale(float("nan")) == 1.0


def test_config_persists_ui_scale_safely(tmp_path: Path) -> None:
    cfg_path = tmp_path / "config.json"
    cfg = AppConfig(ui_scale=1.35)
    save_config(cfg, cfg_path)

    loaded = load_config(cfg_path)
    assert loaded.ui_scale == 1.35

    # Out-of-range value manually edited in config.json is safely clamped on load
    cfg_path.write_text('{"ui_scale": 9.9}\n', encoding="utf-8")
    clamped = load_config(cfg_path)
    assert clamped.ui_scale == MAX_UI_SCALE


def test_overlay_scale_grows_shrinks_and_toggles_unlock_controls(qapp: QApplication) -> None:
    del qapp
    overlay = OverlayWindow(ui_scale=1.0, locked=True, expanded=True)
    overlay.update_snapshot(_sample_snapshot())

    # Locked: unlock bar & resize grip must be hidden
    assert overlay.is_locked is True
    assert overlay._unlock_bar.isHidden() is True
    assert overlay._resize_grip.isHidden() is True

    base_size = overlay.sizeHint()
    base_spark_h = overlay._sparkline.minimumHeight()

    # Unlock (F9): controls & corner resize grip become visible
    overlay.set_locked(False)
    assert overlay._unlock_bar.isHidden() is False
    assert overlay._resize_grip.isHidden() is False
    assert overlay._scale_reset_btn.text() == "100%"

    emitted: list[float] = []
    overlay.scale_changed.connect(emitted.append)

    # Scale up via + button
    overlay._scale_up_btn.click()
    assert overlay.ui_scale == 1.05
    assert emitted == [1.05]
    assert overlay._scale_reset_btn.text() == "105%"

    # Scale up significantly and verify sizeHint & sparkline grow
    overlay.set_scale(1.5, emit=True)
    big_size = overlay.sizeHint()
    assert big_size.width() > base_size.width()
    assert big_size.height() > base_size.height()
    assert overlay._sparkline.minimumHeight() > base_spark_h
    assert overlay._scale_reset_btn.text() == "150%"

    # Scale down below 1.0 and verify sizeHint shrinks cleanly
    overlay.set_scale(0.75, emit=True)
    small_size = overlay.sizeHint()
    assert small_size.width() < big_size.width()
    assert small_size.height() < big_size.height()
    assert overlay._sparkline.minimumHeight() < base_spark_h
    assert overlay._scale_reset_btn.text() == "75%"

    # Reset button restores 100%
    overlay._scale_reset_btn.click()
    assert overlay.ui_scale == 1.0
    assert emitted[-1] == 1.0

    # Clamping at bounds disables -/+ buttons appropriately
    overlay.set_scale(0.2)
    assert overlay.ui_scale == MIN_UI_SCALE
    assert overlay._scale_down_btn.isEnabled() is False
    assert overlay._scale_up_btn.isEnabled() is True

    overlay.set_scale(4.0)
    assert overlay.ui_scale == MAX_UI_SCALE
    assert overlay._scale_up_btn.isEnabled() is False
    assert overlay._scale_down_btn.isEnabled() is True

    # Lock again -> unlock bar & resize grip hide while keeping chosen scale
    overlay.set_locked(True)
    assert overlay._unlock_bar.isHidden() is True
    assert overlay._resize_grip.isHidden() is True
    assert overlay.ui_scale == MAX_UI_SCALE
    overlay.close()


def test_overlay_renders_estimated_mmr_for_pending_match(qapp: QApplication) -> None:
    from datetime import datetime, timezone
    from src.models import MatchRecord

    del qapp
    overlay = OverlayWindow(ui_scale=1.0, locked=True, expanded=True)
    pl = PlaylistSessionStats(
        playlist_id=11,
        short_name="2v2",
        display_name="Ranked 2v2",
        start_mmr=1400,
        current_mmr=1400,
        wins=1,
        losses=0,
        streak_type="W",
        streak_count=1,
        mmr_history=[1400],
        pending_matches=1,
        estimated_mmr=1409,
        estimated_net_delta=9,
    )
    m = MatchRecord(
        id=1,
        session_id=1,
        sequence_number=1,
        playlist_id=11,
        result="W",
        score_for=3,
        score_against=1,
        mmr_before=1400,
        mmr_after=None,
        mmr_delta=None,
        status="pending",
        played_at=datetime.now(timezone.utc),
        estimated_mmr_delta=9,
    )
    snap = SessionSnapshot(
        session_id=1,
        started_at=datetime.now(timezone.utc),
        last_activity_at=datetime.now(timezone.utc),
        active_playlist_id=11,
        in_match=False,
        total_matches=1,
        playlists={11: pl},
        matches=[m],
    )
    overlay.update_snapshot(snap)

    assert "≈1409" in overlay._pill_label.text()
    assert "≈+9" in overlay._pill_label.text()
    assert "≈1409" in overlay._summary_label.text()
    assert "≈+9" in overlay._matches_list_label.text()
    overlay.close()


def test_f9_and_f10_footer_appears_below_without_widening_overlay(qapp: QApplication) -> None:
    """Unlocking (F9) or showing F10 restore badge renders BELOW the pill, preserving width."""
    from datetime import datetime, timezone
    from PySide6.QtGui import QColor, QPixmap
    from src.ui.overlay_window import COLOR_NEGATIVE, COLOR_POSITIVE, COLOR_TEXT_SECONDARY, MmrSparklineWidget

    del qapp
    overlay = OverlayWindow(ui_scale=1.0, locked=True, expanded=False)
    pl = PlaylistSessionStats(
        playlist_id=11,
        short_name="2v2",
        display_name="Ranked 2v2",
        start_mmr=1400,
        current_mmr=1400,
        wins=0,
        losses=0,
        mmr_history=[1400, 1412, 1401, 1401, 1415],
    )
    snap_no_restore = SessionSnapshot(
        session_id=2,
        started_at=datetime.now(timezone.utc),
        last_activity_at=datetime.now(timezone.utc),
        active_playlist_id=11,
        in_match=False,
        total_matches=0,
        playlists={11: pl},
        matches=[],
        can_restore_previous=False,
    )
    overlay.update_snapshot(snap_no_restore)
    locked_size = overlay.sizeHint()
    assert overlay._footer_bar.isHidden() is True
    assert overlay._pill_label.alignment() == Qt.AlignmentFlag.AlignCenter

    # +4/5 extra characters (3-digit delta, 2-digit W-L and streak) stay on 1 line with same fixed width
    pl_wide = PlaylistSessionStats(
        playlist_id=11,
        short_name="2v2",
        display_name="Ranked 2v2",
        start_mmr=1512,
        current_mmr=1407,
        wins=12,
        losses=10,
        streak_type="W",
        streak_count=10,
        mmr_history=[1512, 1407],
    )
    snap_wide = SessionSnapshot(
        session_id=2,
        started_at=datetime.now(timezone.utc),
        last_activity_at=datetime.now(timezone.utc),
        active_playlist_id=11,
        in_match=False,
        total_matches=22,
        playlists={11: pl_wide},
        matches=[],
        can_restore_previous=False,
    )
    overlay.update_snapshot(snap_wide)
    wide_size = overlay.sizeHint()
    assert wide_size.width() == locked_size.width()
    assert wide_size.height() == locked_size.height()

    # Show F10 restore badge -> appears BELOW (taller, NOT wider!)
    snap_restore = SessionSnapshot(
        session_id=2,
        started_at=datetime.now(timezone.utc),
        last_activity_at=datetime.now(timezone.utc),
        active_playlist_id=11,
        in_match=False,
        total_matches=0,
        playlists={11: pl},
        matches=[],
        can_restore_previous=True,
    )
    overlay.update_snapshot(snap_restore)
    restore_size = overlay.sizeHint()
    assert overlay._footer_bar.isHidden() is False
    assert overlay._restore_badge.isHidden() is False
    assert restore_size.width() == locked_size.width()
    assert restore_size.height() > locked_size.height()

    # Unlock (F9) -> appears BELOW (still same width, taller!)
    overlay.set_locked(False)
    unlocked_size = overlay.sizeHint()
    assert overlay._footer_bar.isHidden() is False
    assert overlay._unlock_bar.isHidden() is False
    assert unlocked_size.width() == locked_size.width()
    assert unlocked_size.height() > locked_size.height()

    # Expand (F8) with long pending/MVP summary -> STILL exact same fixed width (grows ONLY downward!)
    pl_rich = PlaylistSessionStats(
        playlist_id=11,
        short_name="2v2",
        display_name="Ranked 2v2",
        start_mmr=1438,
        current_mmr=1396,
        wins=1,
        losses=3,
        mvps=1,
        streak_type="W",
        streak_count=1,
        mmr_history=[1438, 1396],
        pending_matches=1,
        estimated_mmr=1406,
        estimated_net_delta=-32,
    )
    snap_rich = SessionSnapshot(
        session_id=2,
        started_at=datetime.now(timezone.utc),
        last_activity_at=datetime.now(timezone.utc),
        active_playlist_id=11,
        in_match=False,
        total_matches=4,
        playlists={11: pl_rich},
        matches=[],
        can_restore_previous=False,
        total_mvps=1,
    )
    overlay.set_locked(True)
    overlay.set_expanded(True)
    overlay.update_snapshot(snap_rich)
    expanded_size = overlay.sizeHint()
    assert expanded_size.width() == locked_size.width()
    assert expanded_size.height() > locked_size.height()
    overlay.close()

    # Verify sparkline per-segment colors: ascending=green, descending=red, flat=slate
    assert MmrSparklineWidget.segment_color(1400, 1412) == QColor(COLOR_POSITIVE)
    assert MmrSparklineWidget.segment_color(1412, 1401) == QColor(COLOR_NEGATIVE)
    assert MmrSparklineWidget.segment_color(1401, 1401) == QColor(COLOR_TEXT_SECONDARY)

    # Smoke-test painting mixed ascending/descending sparkline onto a pixmap
    spark = MmrSparklineWidget()
    spark.resize(320, 90)
    spark.set_data([1400, 1412, 1401, 1390, 1402], 1400, estimated_mmr=1393)
    pm = QPixmap(spark.size())
    spark.render(pm)
    assert not pm.isNull()


def test_f9_eye_button_toggles_hidden_state_without_widening(qapp: QApplication) -> None:
    del qapp
    overlay = OverlayWindow(ui_scale=1.0, locked=True, expanded=False, user_visible=True)
    overlay.set_game_active(True)
    overlay.update_snapshot(_sample_snapshot())
    locked_width = overlay.sizeHint().width()

    emitted: list[bool] = []
    overlay.visibility_toggled.connect(emitted.append)

    # Unlock (F9): eye button becomes visible, width stays identical
    overlay.set_locked(False)
    assert overlay._eye_btn.isHidden() is False
    assert overlay.sizeHint().width() == locked_width
    assert overlay.windowOpacity() == pytest.approx(1.0)

    # Click eye -> hides overlay on lock, stays visible as semi-transparent ghost during F9 edit
    overlay._eye_btn.click()
    assert overlay.is_user_visible is False
    assert emitted == [False]
    assert overlay.isVisible() is True
    assert overlay.windowOpacity() < 0.6

    # Lock (F9) -> hidden overlay disappears completely
    overlay.set_locked(True)
    assert overlay.isVisible() is False

    # Unlock (F9) again -> hidden overlay reappears as ghost so user can re-enable it
    overlay.set_locked(False)
    assert overlay.isVisible() is True
    assert overlay.windowOpacity() < 0.6

    # Click eye again -> re-enabled at full opacity and stays visible after locking
    overlay._eye_btn.click()
    assert overlay.is_user_visible is True
    assert emitted == [False, True]
    assert overlay.windowOpacity() == pytest.approx(1.0)

    overlay.set_locked(True)
    assert overlay.isVisible() is True
    overlay.close()


def test_session_overlay_external_f9_drawer_preserves_card_size_and_auto_flips(
    qapp: QApplication,
) -> None:
    from src.ui.overlay_controls import F9_DRAWER_BG

    del qapp
    overlay = OverlayWindow(x=10, y=99999, ui_scale=1.0, locked=True, expanded=False)
    overlay.update_snapshot(_sample_snapshot())
    try:
        # _unlock_bar is a darker external sibling of _card (never inflates _card's true size!)
        assert overlay._unlock_bar.parent() is overlay
        assert overlay._card_layout.indexOf(overlay._unlock_bar) == -1
        locked_card_size = overlay._card.sizeHint()

        overlay.set_locked(False)
        assert overlay._card.sizeHint() == locked_card_size
        assert F9_DRAWER_BG in overlay.styleSheet()

        # Near bottom edge -> F9 drawer flips to top while _card stays 0px flush at bottom!
        screen = overlay.screen()
        if screen is not None:
            geo = screen.geometry()
            assert overlay.unlock_dock == "top"
            assert overlay.y() + overlay._card.y() + overlay._card.height() == geo.top() + geo.height()
    finally:
        overlay.close()


def test_session_overlay_restore_badge_not_clipped_on_startup_snapshot(
    qapp: QApplication,
) -> None:
    """Regression: showing F10 restore badge after startup must never overflow `_card` past window height."""
    from datetime import datetime, timezone

    pl0 = PlaylistSessionStats(playlist_id=11, short_name="2v2", display_name="Ranked 2v2")
    snap0 = SessionSnapshot(
        session_id=1,
        started_at=datetime.now(timezone.utc),
        last_activity_at=datetime.now(timezone.utc),
        active_playlist_id=11,
        in_match=False,
        total_matches=0,
        playlists={11: pl0},
        matches=[],
        can_restore_previous=False,
    )
    pl1 = PlaylistSessionStats(
        playlist_id=11,
        short_name="2v2",
        display_name="Ranked 2v2",
        start_mmr=1484,
        current_mmr=1484,
        mmr_history=[1484],
    )
    snap1 = SessionSnapshot(
        session_id=2,
        started_at=datetime.now(timezone.utc),
        last_activity_at=datetime.now(timezone.utc),
        active_playlist_id=11,
        in_match=False,
        total_matches=0,
        playlists={11: pl1},
        matches=[],
        can_restore_previous=True,
    )

    overlay = OverlayWindow(x=100, y=10, ui_scale=1.0, locked=True, expanded=False)
    try:
        overlay.update_snapshot(snap0)
        overlay.set_game_active(True)
        qapp.processEvents()

        overlay.update_snapshot(snap1)
        qapp.processEvents()

        # `_card` height must match window height exactly (never stretched to wrapped sizeHint!)
        assert overlay._card.height() == overlay.height()
        assert overlay._footer_bar.isVisible() is True
        assert overlay._footer_bar.geometry().bottom() < overlay.height()

        # F8 expanded menu includes compact desktop-style rank & division progress card
        from PySide6.QtGui import QPixmap
        from src.rank_thresholds import compute_rank_progress

        expected_prog = compute_rank_progress(11, 1484)
        overlay.set_expanded(True)
        qapp.processEvents()
        assert overlay._division_card.isVisible() is True
        assert overlay._division_card.up_text == f"+{expected_prog.delta_up}"
        assert overlay._division_card.down_text == f"-{expected_prog.delta_down}"
        assert overlay._division_card.progress_ratio == pytest.approx(expected_prog.progress_ratio, abs=0.01)
        assert expected_prog.current_div_label in overlay._division_card.rank_text
        pm = QPixmap(overlay.size())
        overlay.render(pm)
        assert not pm.isNull()
    finally:
        overlay.close()


def test_f8_sync_mmr_button_and_sparkline_division_headroom(qapp: QApplication) -> None:
    del qapp
    from src.rank_thresholds import compute_rank_progress
    from src.ui.overlay_window import MmrSparklineWidget

    overlay = OverlayWindow(ui_scale=1.0, locked=True, expanded=False, user_visible=True)
    overlay.set_game_active(True)
    overlay.update_snapshot(_sample_snapshot())
    try:
        # Playlist 2v2/3v3/1v1 buttons removed; replaced by manual Sync MMR button
        assert not hasattr(overlay, "_playlist_buttons")
        assert overlay._sync_mmr_btn is not None
        assert overlay._effective_click_through() is True

        # Expanding F8 disables click-through so the Sync MMR button is directly clickable
        overlay.set_expanded(True)
        assert overlay._effective_click_through() is False
        assert overlay._sparkline.minimumHeight() >= 115

        clicks: list[bool] = []
        overlay.sync_mmr_requested.connect(lambda: clicks.append(True))
        overlay._sync_mmr_btn.click()
        assert clicks == [True]

        # Visual sync state transitions
        overlay.set_sync_state("syncing")
        assert overlay._sync_mmr_btn.isEnabled() is False
        overlay.set_sync_state("ok")
        assert overlay._sync_mmr_btn.isEnabled() is True
        assert "✓" in overlay._sync_mmr_btn.text()

        # Collapsing F8 restores click-through in-game
        overlay.set_expanded(False)
        assert overlay._effective_click_through() is True

        # Sparkline vertical bounds include headroom to next division up & previous division down
        values = [1378, 1369, 1378, 1387]
        lo_plot, hi_plot = MmrSparklineWidget.compute_y_bounds(values, 1378, 11)
        hi_prog = compute_rank_progress(11, 1387)
        lo_prog = compute_rank_progress(11, 1369)
        assert hi_plot > 1387 + 15.0
        assert lo_plot < 1369 - 15.0
        assert hi_plot >= hi_prog.next_mmr
        assert lo_plot <= lo_prog.prev_mmr
    finally:
        overlay.close()
