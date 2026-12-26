"""Tests for Personal Statistics analytics engine, StatsPageWidget UI, and Match Detail Inspector."""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QApplication

from src.database import TrackerDatabase
from src.models import (
    LobbyPlayerInfo,
    MatchEventTelemetry,
    MatchGoalTelemetry,
    MatchRecord,
    MatchTelemetryEvent,
)
from src.stats_analytics import (
    build_match_inspector_data,
    build_stats_dataset,
    clean_goals_timeline,
    compute_rolling_average,
    format_arena_name,
)
from src.telemetry_database import MatchTelemetryDatabase
from src.ui.dashboard_window import DashboardWindow
from src.ui.stats_page import MatchDetailDialog


@pytest.fixture(scope="module")
def qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    assert isinstance(app, QApplication)
    return app


def _seed_dbs(tmp_path: Path, now: datetime) -> tuple[TrackerDatabase, MatchTelemetryDatabase]:
    tdb = TrackerDatabase(tmp_path / "tracker.db")
    tel = MatchTelemetryDatabase(tmp_path / "match_telemetry.db")
    sid = tdb.create_session(now - timedelta(days=5), active_playlist_id=11)

    # Match 1 (2v2, W 4-1, MVP, scored first, fastest goal 118.4 km/h + ghost 0.0 duplicate!)
    t1 = now - timedelta(days=3)
    m1 = tdb.insert_match(
        MatchRecord(
            id=None,
            session_id=sid,
            sequence_number=1,
            playlist_id=11,
            result="W",
            score_for=4,
            score_against=1,
            mmr_before=1450,
            mmr_after=1460,
            mmr_delta=10,
            status="reconciled",
            match_guid="G-STATS-1",
            is_mvp=True,
            played_at=t1,
        )
    )
    tdb.record_match_encounters(
        match_id=m1.id,
        match_guid="G-STATS-1",
        playlist_id=11,
        result="W",
        score_for=4,
        score_against=1,
        players=(
            LobbyPlayerInfo("Steam|ally1|0", "MiCompa", "teammate", "Steam"),
            LobbyPlayerInfo("Epic|opp1", "RivalUno", "opponent", "Epic"),
            LobbyPlayerInfo("Epic|opp2", "RivalDos", "opponent", "Epic"),
        ),
        played_at=t1,
    )
    tel.save_match_telemetry(
        MatchTelemetryEvent(
            match_guid="G-STATS-1",
            playlist_id=11,
            arena="Stadium_P",
            result="W",
            score_for=4,
            score_against=1,
            went_overtime=False,
            overtime_seconds=0,
            duration_seconds=300,
            ended_early=False,
            is_mvp=True,
            local_player_id="Steam|local|0",
            local_nickname="AlexBalas",
            local_team_num=0,
            score=680,
            goals=3,
            assists=1,
            saves=2,
            shots=5,
            demos=2,
            touches=42,
            car_touches=18,
            goals_timeline=(
                MatchGoalTelemetry(1, 250.0, False, True, True, False, 118.4, 1, 0),
                # Historical ghost duplicate at exact same clock with GoalSpeed=0.0
                MatchGoalTelemetry(2, 250.0, False, False, False, False, 0.0, 1, 1),
                MatchGoalTelemetry(3, 180.0, False, False, False, False, 72.0, 1, 1),
                MatchGoalTelemetry(4, 120.0, False, True, True, False, 91.0, 2, 1),
                MatchGoalTelemetry(5, 60.0, False, True, False, True, 85.0, 3, 1),
                MatchGoalTelemetry(6, 15.0, False, True, True, False, 102.0, 4, 1),
            ),
            events=(
                MatchEventTelemetry("Shot", 251.0, False, "{}"),
                MatchEventTelemetry("Goal", 250.0, False, "{}"),
                MatchEventTelemetry("HatTrick", 15.0, False, "{}"),
                MatchEventTelemetry("EpicSave", 140.0, False, "{}"),
                MatchEventTelemetry("FlipReset", 121.0, False, "{}"),
                MatchEventTelemetry("Demolish", 90.0, False, "{}"),
                MatchEventTelemetry("Demolish", 45.0, False, "{}"),
                MatchEventTelemetry("MVP", 0.0, False, "{}"),
            ),
            played_at=t1,
        )
    )

    # Match 2 (2v2, W 2-1 OT +45s, comeback after conceding first!)
    t2 = now - timedelta(days=1)
    tdb.insert_match(
        MatchRecord(
            id=None,
            session_id=sid,
            sequence_number=2,
            playlist_id=11,
            result="W",
            score_for=2,
            score_against=1,
            mmr_before=1460,
            mmr_after=1469,
            mmr_delta=9,
            status="reconciled",
            match_guid="G-STATS-2",
            is_mvp=False,
            played_at=t2,
        )
    )
    tel.save_match_telemetry(
        MatchTelemetryEvent(
            match_guid="G-STATS-2",
            playlist_id=11,
            arena="NeoTokyo_Standard_P",
            result="W",
            score_for=2,
            score_against=1,
            went_overtime=True,
            overtime_seconds=45,
            duration_seconds=345,
            ended_early=False,
            is_mvp=False,
            local_player_id="Steam|local|0",
            local_nickname="AlexBalas",
            local_team_num=0,
            score=410,
            goals=1,
            assists=0,
            saves=4,
            shots=3,
            demos=1,
            touches=38,
            car_touches=14,
            goals_timeline=(
                MatchGoalTelemetry(1, 210.0, False, False, False, False, 80.0, 0, 1),
                MatchGoalTelemetry(2, 40.0, False, True, False, False, 74.0, 1, 1),
                MatchGoalTelemetry(3, 45.0, True, True, True, False, 96.2, 2, 1),
            ),
            events=(
                MatchEventTelemetry("Savior", 55.0, False, "{}"),
                MatchEventTelemetry("OvertimeGoal", 45.0, True, "{}"),
            ),
            played_at=t2,
        )
    )

    # Match 3 (3v3, L 1-2, scored first then lost in 1-goal game)
    t3 = now - timedelta(hours=2)
    tdb.insert_match(
        MatchRecord(
            id=None,
            session_id=sid,
            sequence_number=3,
            playlist_id=13,
            result="L",
            score_for=1,
            score_against=2,
            mmr_before=1150,
            mmr_after=1136,
            mmr_delta=-14,
            status="reconciled",
            match_guid="G-STATS-3",
            is_mvp=False,
            played_at=t3,
        )
    )
    tel.save_match_telemetry(
        MatchTelemetryEvent(
            match_guid="G-STATS-3",
            playlist_id=13,
            arena="TrainStation_Night_P",
            result="L",
            score_for=1,
            score_against=2,
            went_overtime=False,
            overtime_seconds=0,
            duration_seconds=300,
            ended_early=False,
            is_mvp=False,
            local_player_id="Steam|local|0",
            local_nickname="AlexBalas",
            local_team_num=0,
            score=290,
            goals=0,
            assists=1,
            saves=1,
            shots=2,
            demos=0,
            touches=25,
            car_touches=10,
            goals_timeline=(
                MatchGoalTelemetry(1, 260.0, False, True, False, True, 88.0, 1, 0),
                MatchGoalTelemetry(2, 150.0, False, False, False, False, 79.0, 1, 1),
                MatchGoalTelemetry(3, 20.0, False, False, False, False, 91.0, 1, 2),
            ),
            events=(MatchEventTelemetry("EpicSave", 80.0, False, "{}"),),
            played_at=t3,
        )
    )
    return tdb, tel


def test_stats_analytics_kpis_radar_medals_records_clutch_and_trends(tmp_path: Path) -> None:
    now = datetime(2026, 12, 26, 2, 0, tzinfo=timezone.utc)
    tdb, tel = _seed_dbs(tmp_path, now)
    try:
        assert format_arena_name("TrainStation_Night_P") == "Urban Central (Noche)"
        assert compute_rolling_average([10.0, 20.0, 30.0], window=2) == [10.0, 15.0, 25.0]

        ds = build_stats_dataset(tel, playlist_id=None, range_mode="all", now=now)
        assert ds.kpis.matches == 3
        assert ds.kpis.wins == 2 and ds.kpis.losses == 1
        assert ds.kpis.mvps == 1
        # % MVP = MVPs / Wins = 1 / 2 = 50% (cannot be MVP in a loss)
        assert ds.kpis.mvp_rate == pytest.approx(50.0)
        # Total goals = 4, total shots = 10 -> 40.0%
        assert ds.kpis.shooting_pct == pytest.approx(40.0)
        # Total (G+A) = 6, total team score_for = 7 -> 85.7%
        assert ds.kpis.goal_participation_pct == pytest.approx(85.7)

        # Personal records: exact 3x2 top + 2x2 bottom order and colors (no category labels)
        top_recs = [r for r in ds.records if r.group == "top"]
        bot_recs = [r for r in ds.records if r.group == "bottom"]
        assert [(r.key, r.accent) for r in top_recs] == [
            ("max_goals", "#34D399"),
            ("biggest_win", "#34D399"),
            ("fastest_goal", "#34D399"),
            ("max_assists", "#A78BFA"),
            ("max_saves", "#38BDF8"),
            ("max_demos", "#FB7185"),
        ]
        assert [(r.key, r.accent) for r in bot_recs] == [
            ("max_score", "#FBBF24"),
            ("longest_ot", "#FBBF24"),
            ("biggest_comeback", "#34D399"),
            ("biggest_choke", "#FB7185"),
        ]
        rec_map = {r.key: r for r in ds.records}
        assert rec_map["max_score"].value_text == "680 pts"
        assert rec_map["max_score"].match_guid == "G-STATS-1"
        assert rec_map["fastest_goal"].value_text == "118.4 km/h"
        assert rec_map["max_saves"].value_text == "4"
        assert rec_map["max_saves"].match_guid == "G-STATS-2"
        assert rec_map["longest_ot"].value_text == "+0:45"
        assert rec_map["biggest_win"].value_text == "+3 (4-1)"
        assert rec_map["biggest_comeback"].value_text == "-1 (0-1)"
        assert rec_map["biggest_comeback"].match_guid == "G-STATS-2"
        assert rec_map["biggest_choke"].value_text == "+1 (1-0)"
        assert rec_map["biggest_choke"].match_guid == "G-STATS-3"

        # Medals exclude ALL stats already shown in the main 2x4 KPIs (including Demolish & MVP)
        medal_map = {m.event_type: m.count for m in ds.medals}
        for excluded in ("Shot", "Goal", "Save", "Assist", "Win", "MVP", "Demolish"):
            assert excluded not in medal_map
        assert medal_map["EpicSave"] == 2
        assert medal_map["FlipReset"] == 1
        assert medal_map["HatTrick"] == 1
        assert medal_map["OvertimeGoal"] == 1
        assert [ex.label for ex in ds.extra_stats] == [
            "Score medio",
            "Toques al balón",
            "Choques con coches",
            "Duración media",
        ]

        # Clutch metrics (OT, 1-goal, scored first, comebacks)
        clutch_map = {c.key: c for c in ds.clutch}
        assert clutch_map["overtime"].wins == 1 and clutch_map["overtime"].losses == 0
        assert clutch_map["one_goal"].wins == 1 and clutch_map["one_goal"].losses == 1
        assert clutch_map["scored_first"].wins == 1 and clutch_map["scored_first"].losses == 1
        assert clutch_map["conceded_first"].wins == 1 and clutch_map["conceded_first"].losses == 0

        # Playlist filter (only 2v2 -> 2 matches)
        ds_2v2 = build_stats_dataset(tel, playlist_id=11, range_mode="all", now=now)
        assert ds_2v2.kpis.matches == 2
        assert ds_2v2.kpis.wins == 2

        # Match inspector joins telemetry + MMR + lobby faces and strips ghost duplicate goals
        insp = build_match_inspector_data(tdb, tel, "G-STATS-1")
        assert insp is not None
        assert insp.has_telemetry is True
        assert insp.mmr_before == 1450 and insp.mmr_after == 1460 and insp.mmr_delta == 10
        assert insp.arena_name == "DFH Stadium"
        assert len(insp.goals_timeline) == 5  # 6 raw rows minus 1 ghost 0.0 duplicate = 5 real goals (4-1)
        assert insp.goals_timeline[-1].score_for_after == 4
        assert insp.goals_timeline[-1].score_against_after == 1
        assert [p.nickname for p in insp.teammates] == ["MiCompa"]
        assert len(insp.opponents) == 2

        # Graceful fallback when inspecting an older match without telemetry
        old_rec = MatchRecord(
            id=99,
            session_id=1,
            sequence_number=99,
            playlist_id=11,
            result="L",
            score_for=0,
            score_against=2,
            mmr_before=1400,
            mmr_after=1390,
            mmr_delta=-10,
            status="reconciled",
            match_guid="NO-TELEMETRY",
            played_at=now,
        )
        fallback_insp = build_match_inspector_data(tdb, tel, "NO-TELEMETRY", fallback_match=old_rec)
        assert fallback_insp is not None
        assert fallback_insp.has_telemetry is False
        assert fallback_insp.mmr_delta == -10
    finally:
        tdb.close()
        tel.close()


def test_dashboard_stats_page_and_inspector_dialog_render_cleanly(
    qapp: QApplication, tmp_path: Path
) -> None:
    del qapp
    now = datetime.now(timezone.utc)
    tdb, tel = _seed_dbs(tmp_path, now)
    try:
        dash = DashboardWindow(
            tdb,
            telemetry_db=tel,
            initial_playlist_id=11,
            player_name="AlexBalas",
        )
        try:
            dash.show()
            assert 3 in dash._nav_buttons
            dash.select_page(3)
            assert dash._pages.currentIndex() == 3
            assert dash._stats_page._matches_table.rowCount() == 3
            assert dash._stats_page._kpi_grid.count() == 8
            # Verify exact 2x4 KPI order
            from PySide6.QtWidgets import QLabel

            kpi_titles = [
                dash._stats_page._kpi_grid.itemAtPosition(r, c).widget().findChild(QLabel, "cardEyebrow").text()
                for r in range(2)
                for c in range(4)
            ]
            assert kpi_titles == [
                "% DE VICTORIAS",
                "GOLES / PARTIDO",
                "ASISTENCIAS / P",
                "SALVADAS / PARTIDO",
                "% MVP",
                "TIROS / PARTIDO",
                "PARTICIPACIÓN",
                "DEMOS / PARTIDO",
            ]

            # Filter playlist and switch trend metric
            dash._stats_page.set_playlist_filter(11)
            assert dash._stats_page._matches_table.rowCount() == 2
            dash._stats_page.set_trend_metric("shooting_pct")

            # Smoke render full stats page (radar, clutch, trend chart, medals, records, table)
            pm = QPixmap(dash.size())
            dash.render(pm)
            assert not pm.isNull()

            # Smoke render MatchDetailDialog
            insp = build_match_inspector_data(tdb, tel, "G-STATS-1")
            assert insp is not None
            dlg = MatchDetailDialog(insp, dash)
            dlg_pm = QPixmap(dlg.size())
            dlg.render(dlg_pm)
            assert not dlg_pm.isNull()
            dlg.close()
        finally:
            dash.close()
    finally:
        tdb.close()
        tel.close()


def test_clean_goals_timeline_strips_historical_zero_speed_and_update_state_duplicates() -> None:
    raw = (
        # UpdateState fallback arrived before GoalScored at clock=265
        MatchGoalTelemetry(1, 265.0, False, True, True, False, None, 1, 0),
        MatchGoalTelemetry(2, 265.0, False, True, True, False, 89.46, 2, 0),
        # GoalScored at clock=247 followed by UpdateState fallback at clock=246
        MatchGoalTelemetry(3, 247.0, False, True, True, False, 83.95, 3, 0),
        MatchGoalTelemetry(4, 246.0, False, True, False, False, None, 4, 0),
        # Dummy GoalSpeed=0.0 duplicate
        MatchGoalTelemetry(5, 247.0, False, False, False, False, 0.0, 4, 1),
    )
    cleaned = clean_goals_timeline(raw, expected_total=2)
    assert len(cleaned) == 2
    assert cleaned[0].goal_speed == pytest.approx(89.46)
    assert cleaned[0].score_for_after == 1 and cleaned[0].score_against_after == 0
    assert cleaned[1].goal_speed == pytest.approx(83.95)
    assert cleaned[1].score_for_after == 2 and cleaned[1].score_against_after == 0

    # Genuine 0:01 goal followed by 0:00 keep-up goal for same team MUST NOT be collapsed!
    zero_sec_pair = (
        MatchGoalTelemetry(1, 1.0, False, True, True, False, 88.0, 1, 0),
        MatchGoalTelemetry(2, 0.0, False, True, True, False, 95.0, 2, 0),
    )
    kept = clean_goals_timeline(zero_sec_pair, expected_total=2)
    assert len(kept) == 2
    assert kept[0].clock_seconds == 1.0 and kept[1].clock_seconds == 0.0
