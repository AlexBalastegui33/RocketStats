"""Tests for RocketStats desktop dashboard analytics, chart, calendar & UI."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QApplication

from src.dashboard_analytics import build_dashboard_dataset
from src.database import TrackerDatabase
from src.models import MatchRecord
from src.ui.dashboard_window import DashboardWindow


@pytest.fixture(scope="module")
def qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    assert isinstance(app, QApplication)
    return app


def _seed_sample_db(now: datetime) -> TrackerDatabase:
    db = TrackerDatabase(":memory:")
    sid = db.create_session(now - timedelta(days=20), active_playlist_id=11)

    # 20 days ago (inside 30d window, outside 7d & 1d): +12
    t_month = now - timedelta(days=20)
    db.insert_mmr_snapshot(session_id=sid, playlist_id=11, mmr=1370, recorded_at=t_month - timedelta(minutes=5))
    db.insert_match(
        MatchRecord(
            id=None,
            session_id=sid,
            sequence_number=1,
            playlist_id=11,
            result="W",
            score_for=3,
            score_against=1,
            mmr_before=1370,
            mmr_after=1382,
            mmr_delta=12,
            status="reconciled",
            is_mvp=True,
            played_at=t_month,
        )
    )

    # 4 days ago (inside 7d & 30d, outside 1d): -10
    t_week = now - timedelta(days=4)
    db.insert_match(
        MatchRecord(
            id=None,
            session_id=sid,
            sequence_number=2,
            playlist_id=11,
            result="L",
            score_for=2,
            score_against=4,
            mmr_before=1382,
            mmr_after=1372,
            mmr_delta=-10,
            status="reconciled",
            is_mvp=False,
            played_at=t_week,
        )
    )

    # 2 hours ago (inside 1d, 7d & 30d): +9 and +10 -> +19 today
    t_day1 = now - timedelta(hours=3)
    t_day2 = now - timedelta(hours=2)
    db.insert_match(
        MatchRecord(
            id=None,
            session_id=sid,
            sequence_number=3,
            playlist_id=11,
            result="W",
            score_for=4,
            score_against=2,
            mmr_before=1372,
            mmr_after=1381,
            mmr_delta=9,
            status="reconciled",
            is_mvp=False,
            played_at=t_day1,
        )
    )
    db.insert_match(
        MatchRecord(
            id=None,
            session_id=sid,
            sequence_number=4,
            playlist_id=11,
            result="W",
            score_for=5,
            score_against=1,
            mmr_before=1381,
            mmr_after=1391,
            mmr_delta=10,
            status="reconciled",
            is_mvp=True,
            played_at=t_day2,
        )
    )
    db.insert_mmr_snapshot(session_id=sid, playlist_id=11, mmr=1391, recorded_at=t_day2)
    # Also record a 3v3 snapshot (no matches yet) to verify multi-playlist tabs
    db.insert_mmr_snapshot(session_id=sid, playlist_id=13, mmr=1120, recorded_at=t_day2)
    return db


def test_dashboard_analytics_rolling_periods_latest_mmr_and_calendar() -> None:
    now = datetime(2026, 12, 18, 12, 0, 0, tzinfo=timezone.utc)
    db = _seed_sample_db(now)
    try:
        ds = build_dashboard_dataset(db, 11, now=now)
        assert ds.latest_mmr == 1391
        assert ds.peak_mmr == 1391
        assert ds.rank_progress is not None
        assert ds.rank_progress.current_tier == 18  # Champion III

        # Rolling periods: 1d (+19, 2W-0L), 7d (+9, 2W-1L), 30d (+21, 3W-1L)
        assert ds.period_day.net_delta == 19
        assert ds.period_day.wins == 2 and ds.period_day.losses == 0
        assert ds.period_day.mvps == 1

        assert ds.period_week.net_delta == 9
        assert ds.period_week.wins == 2 and ds.period_week.losses == 1

        assert ds.period_month.net_delta == 21
        assert ds.period_month.wins == 3 and ds.period_month.losses == 1
        assert ds.period_month.mvps == 2

        # Calendar has 3 distinct played days
        assert len(ds.day_activities) == 3
        assert len(ds.history_points) >= 4
        assert len(ds.rank_bands) == 22
        c3_band = next(b for b in ds.rank_bands if b.tier == 18)
        assert [div for div, _mmr in c3_band.division_thresholds] == [1, 2, 3]

        # 3v3 badge carries its latest snapshot MMR even with 0 matches
        b3 = next(b for b in ds.playlist_badges if b.playlist_id == 13)
        assert b3.latest_mmr == 1120
        assert b3.total_matches == 0
    finally:
        db.close()


def test_dashboard_window_renders_filters_by_calendar_day_and_switches_playlist(
    qapp: QApplication,
) -> None:
    del qapp
    now = datetime.now(timezone.utc)
    db = _seed_sample_db(now)
    try:
        win = DashboardWindow(db, initial_playlist_id=11, player_name="AlexBalastegui")
        assert win._version_lbl.text().startswith("v")
        assert win._hero_mmr_lbl.text() == "1391"
        assert win._table.rowCount() == 4
        assert win._calendar.minimumWidth() == win._calendar.maximumWidth() == 400
        assert all(btn.size().width() == 48 and btn.size().height() == 34 for btn in win._calendar._day_buttons)

        # Render full dashboard + chart smoke test
        pm = QPixmap(win.size())
        win.render(pm)
        assert not pm.isNull()

        # Select one played day on calendar -> table filters to that day only
        latest_day = max(win._dataset.day_activities.keys())  # type: ignore[union-attr]
        expected_day_matches = win._dataset.day_activities[latest_day].matches  # type: ignore[union-attr]
        win._calendar._on_day_clicked(latest_day)
        assert win._table.rowCount() == expected_day_matches
        assert win._clear_day_btn.isHidden() is False

        # Clear day filter -> all 4 matches return
        win._clear_day_filter()
        assert win._table.rowCount() == 4
        assert win._clear_day_btn.isHidden() is True

        # Range selector: 7D shows only points from the last 7 days (< 30D which includes day -12)
        win.select_range_days(7)
        pts_7d = len(win._chart._points)
        win.select_range_days(30)
        pts_30d = len(win._chart._points)
        win.select_range_days(None)
        pts_all = len(win._chart._points)
        assert 0 < pts_7d < pts_30d == pts_all

        # Switch to 3v3 -> shows 1120 MMR and 0 matches cleanly
        win.select_playlist(13)
        assert win._hero_mmr_lbl.text() == "1120"
        assert win._table.rowCount() == 0
        assert win._extra_pl_btn.isChecked() is False

        # Extra competitive playlists (Hoops, Snow Day, Dropshot, Torneos, Heatseeker, Rumble, 4v4)
        db.insert_mmr_snapshot(session_id=1, playlist_id=27, mmr=812, recorded_at=now)
        db.insert_mmr_snapshot(session_id=1, playlist_id=63, mmr=752, recorded_at=now)
        db.insert_mmr_snapshot(session_id=1, playlist_id=34, mmr=1420, recorded_at=now)

        win.select_playlist(27)
        assert win._hero_mmr_lbl.text() == "812"
        assert win._extra_pl_btn.isChecked() is True
        assert "Hoops" in win._extra_pl_btn.text()
        assert "812" in win._extra_pl_btn.text()

        win.select_playlist(63)
        assert win._hero_mmr_lbl.text() == "752"
        assert "Heatseeker" in win._extra_pl_btn.text()

        win.select_playlist(34)
        assert win._hero_mmr_lbl.text() == "1420"
        assert "Torneos" in win._extra_pl_btn.text()

        # Players H2H filter also supports extra modes cleanly
        win._players_page.set_playlist_filter(29)
        assert win._players_page._extra_pl_filter_btn.isChecked() is True
        assert "Dropshot" in win._players_page._extra_pl_filter_btn.text()
        win._players_page.set_playlist_filter(None)
        assert win._players_page._extra_pl_filter_btn.isChecked() is False

        win.hide()
        win.deleteLater()
    finally:
        db.close()


def test_smooth_scroll_controller_animates_slowly_per_pixel_on_all_match_tables(
    qapp: QApplication,
) -> None:
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtGui import QWheelEvent
    from PySide6.QtWidgets import QAbstractItemView, QTableWidget, QTableWidgetItem
    from src.ui.smooth_scroll import SmoothScrollController, install_smooth_scroll

    # 1. Standalone table wheel animation & step size check
    table = QTableWidget(40, 2)
    table.verticalHeader().setDefaultSectionSize(34)
    for r in range(40):
        table.setItem(r, 0, QTableWidgetItem(f"Match {r}"))
        table.setItem(r, 1, QTableWidgetItem("W 3-1"))
    table.resize(400, 200)
    ctrl = install_smooth_scroll(table, rows_per_notch=1.25, duration_ms=180)
    table.show()
    qapp.processEvents()

    assert table.verticalScrollMode() == QAbstractItemView.ScrollMode.ScrollPerPixel
    assert table.alternatingRowColors() is True
    assert table.verticalScrollBar().maximum() > 200

    # Single downward wheel notch (-120) smoothly targets ~1.25 * 34 = 42.5 px (much slower than 3 rows!)
    evt = QWheelEvent(
        QPointF(50.0, 50.0),
        QPointF(50.0, 50.0),
        QPoint(0, 0),
        QPoint(0, -120),
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.NoScrollPhase,
        False,
    )
    handled = ctrl._handle_wheel(evt)
    assert handled is True
    assert ctrl.is_animating is True
    assert ctrl.target_value == pytest.approx(34.0 * 1.25)

    # Second notch accumulates smoothly to ~2.5 * 34 = 85.0 px
    handled2 = ctrl._handle_wheel(evt)
    assert handled2 is True
    assert ctrl.target_value == pytest.approx(34.0 * 2.5)

    # At very top scrolling UP -> passes through (returns False) so parent QScrollArea can scroll
    ctrl._anim.stop()
    table.verticalScrollBar().setValue(0)
    up_evt = QWheelEvent(
        QPointF(50.0, 50.0),
        QPointF(50.0, 50.0),
        QPoint(0, 0),
        QPoint(0, 120),
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.NoScrollPhase,
        False,
    )
    assert ctrl._handle_wheel(up_evt) is False
    table.close()

    # 2. Verify ALL desktop match tables have SmoothScrollController installed
    now = datetime.now(timezone.utc)
    db = _seed_sample_db(now)
    try:
        win = DashboardWindow(db, initial_playlist_id=11)
        for tbl in (
            win._table,
            win._players_page._players_table,
            win._players_page._enc_table,
            win._stats_page._matches_table,
            win._club_page._matches_table,
        ):
            assert tbl.verticalScrollMode() == QAbstractItemView.ScrollMode.ScrollPerPixel
            assert tbl.alternatingRowColors() is True
            assert isinstance(getattr(tbl, "_smooth_scroll_controller", None), SmoothScrollController)
        win.close()
    finally:
        db.close()


def test_dashboard_performance_lazy_dirty_cache_fast_headers_and_debounce(
    qapp: QApplication,
) -> None:
    from PySide6.QtWidgets import QHeaderView

    del qapp
    now = datetime.now(timezone.utc)
    db = _seed_sample_db(now)
    try:
        win = DashboardWindow(db, initial_playlist_id=11)

        # 1. Lazy load: only page 0 rendered on init; hidden tabs stay dirty until visited
        assert win._dirty_pages[0] is False
        assert win._dirty_pages[1] is True
        assert win._dirty_pages[3] is True
        assert win._dirty_pages[4] is True

        # 2. No table uses continuous O(N^2) ResizeToContents on any column
        for tbl in (
            win._table,
            win._players_page._players_table,
            win._players_page._enc_table,
            win._stats_page._matches_table,
            win._club_page._matches_table,
        ):
            hdr = tbl.horizontalHeader()
            for col in range(tbl.columnCount()):
                assert hdr.sectionResizeMode(col) != QHeaderView.ResizeMode.ResizeToContents

        # 3. Visiting page 1 clears its dirty flag; re-visiting skips redundant refresh
        refresh_calls = 0
        orig_refresh = win._players_page.refresh_data

        def _counting_refresh() -> None:
            nonlocal refresh_calls
            refresh_calls += 1
            orig_refresh()

        win._players_page.refresh_data = _counting_refresh  # type: ignore[method-assign]
        win.select_page(1)
        assert refresh_calls == 1
        assert win._dirty_pages[1] is False

        win.select_page(0)
        win.select_page(1)
        assert refresh_calls == 1  # cached!

        # 4. Calling refresh_data() while on page 0 marks page 1 dirty so next visit refreshes once
        win.select_page(0)
        win.refresh_data()
        assert win._dirty_pages[1] is True
        win.select_page(1)
        assert refresh_calls == 2

        # 5. Players search input uses 130ms debounce timer
        assert win._players_page._search_debounce.interval() == 130
        win.close()
    finally:
        db.close()


def test_dense_settings_page_exposes_all_tray_controls_and_syncs_state(
    qapp: QApplication,
) -> None:
    del qapp
    now = datetime.now(timezone.utc)
    db = _seed_sample_db(now)
    try:
        win = DashboardWindow(db, initial_playlist_id=11)
        win.select_page(2)
        sp = win._settings_page

        # Sync state mirrors all system tray toggles, playlist combo, and restore button
        win.sync_settings_state(
            expanded=True,
            locked=False,
            auto_hide=True,
            autostart_enabled=True,
            scoreboard_ocr_enabled=False,
            debug_mode=True,
            auto_detect_playlist=False,
            active_playlist_id=13,
            can_restore_previous=True,
        )
        assert sp._expand_btn.text() == "Expandido"
        assert sp._lock_btn.text() == "Editando"
        assert sp._auto_hide_btn.text() == "Activado"
        assert sp._autostart_btn.text() == "Activado"
        assert sp._ocr_toggle_btn.text() == "Desactivado"
        assert sp._debug_btn.text() == "Activado"
        assert sp._restore_session_btn.isEnabled() is True
        assert sp._playlist_combo.currentData() == 13

        # Verify action & toggle signals fire cleanly
        fired: list[str] = []
        win.toggle_expand_requested.connect(lambda: fired.append("expand"))
        win.toggle_lock_requested.connect(lambda: fired.append("lock"))
        win.auto_hide_changed.connect(lambda v: fired.append(f"auto_hide:{v}"))
        win.autostart_changed.connect(lambda v: fired.append(f"autostart:{v}"))
        win.debug_mode_changed.connect(lambda v: fired.append(f"debug:{v}"))
        win.playlist_auto_requested.connect(lambda: fired.append("pl:auto"))
        win.playlist_selected_requested.connect(lambda p: fired.append(f"pl:{p}"))
        win.restore_session_requested.connect(lambda: fired.append("restore"))
        win.new_session_requested.connect(lambda: fired.append("new_session"))
        win.configure_bridge_requested.connect(lambda: fired.append("bridge"))
        win.setup_stats_api_requested.connect(lambda: fired.append("stats_api"))
        win.check_updates_requested.connect(lambda: fired.append("updates"))
        win.open_data_folder_requested.connect(lambda: fired.append("data_folder"))
        win.open_logs_requested.connect(lambda: fired.append("logs"))

        sp._expand_btn.click()
        sp._lock_btn.click()
        sp._auto_hide_btn.click()
        sp._autostart_btn.click()
        sp._debug_btn.click()
        sp._playlist_combo.setCurrentIndex(0)  # Auto
        sp._playlist_combo.setCurrentIndex(sp._playlist_combo.findData(11))  # 2v2
        sp._restore_session_btn.click()
        sp._new_session_btn.click()
        sp._bridge_btn.click()
        sp._stats_api_btn.click()
        sp._updates_btn.click()
        sp._data_folder_btn.click()
        sp._logs_btn.click()

        assert fired == [
            "expand",
            "lock",
            "auto_hide:False",
            "autostart:False",
            "debug:False",
            "pl:auto",
            "pl:11",
            "restore",
            "new_session",
            "bridge",
            "stats_api",
            "updates",
            "data_folder",
            "logs",
        ]

        # Smoke render dense 2x2 Settings page
        pm = QPixmap(win.size())
        win.render(pm)
        assert not pm.isNull()
        win.close()
    finally:
        db.close()
