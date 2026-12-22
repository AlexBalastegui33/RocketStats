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
