"""Tests for Club config persistence, club match rules, lineup analytics, UI & overlay theming."""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QApplication

from src.club_analytics import (
    ClubConfig,
    ClubMember,
    build_club_dataset,
    is_club_match_teammates,
)
from src.config import AppConfig, load_config, save_config
from src.database import TrackerDatabase
from src.models import (
    LobbyPlayerInfo,
    MatchGoalTelemetry,
    MatchRecord,
    MatchTelemetryEvent,
    PlayerRoleStats,
)
from src.telemetry_database import MatchTelemetryDatabase
from src.ui.club_page import (
    RL_CLUB_COLOR_PALETTE,
    ClubPageWidget,
    RLColorPickerButton,
    _RLColorPalettePopup,
)
from src.ui.dashboard_window import DashboardWindow
from src.ui.lobby_history_window import COLOR_TEAM_ALLY, LobbyHistoryWindow


@pytest.fixture(scope="module")
def qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    assert isinstance(app, QApplication)
    return app


def _utc(minutes_ago: int = 0) -> datetime:
    return datetime(2026, 12, 26, 20, 0, tzinfo=timezone.utc) - timedelta(minutes=minutes_ago)


def _make_telemetry(
    *,
    match_guid: str,
    playlist_id: int,
    arena: str,
    played_at: datetime,
    result: str,
    score_for: int,
    score_against: int,
    went_overtime: bool = False,
    overtime_seconds: int = 0,
    duration_seconds: int = 300,
    goals_timeline: tuple[MatchGoalTelemetry, ...] = (),
) -> MatchTelemetryEvent:
    return MatchTelemetryEvent(
        match_guid=match_guid,
        playlist_id=playlist_id,
        arena=arena,
        played_at=played_at,
        result="W" if result == "W" else "L",
        score_for=score_for,
        score_against=score_against,
        went_overtime=went_overtime,
        overtime_seconds=overtime_seconds,
        duration_seconds=duration_seconds,
        ended_early=False,
        is_mvp=False,
        local_player_id="Steam|LOCAL|0",
        local_nickname="Alex",
        local_team_num=0,
        score=420,
        goals=1,
        assists=1,
        saves=2,
        shots=3,
        demos=0,
        touches=35,
        car_touches=10,
        goals_timeline=goals_timeline,
    )


def _seed_club_dbs(tmp_path: Path) -> tuple[TrackerDatabase, MatchTelemetryDatabase, ClubConfig]:
    db = TrackerDatabase(tmp_path / "tracker.db")
    tdb = MatchTelemetryDatabase(tmp_path / "telemetry.db")

    sid1 = db.create_session(_utc(300), active_playlist_id=13)
    sid2 = db.create_session(_utc(60), active_playlist_id=11)

    sam = LobbyPlayerInfo("Steam|1001|0", "SaMuelete01", "teammate", "Steam")
    andre = LobbyPlayerInfo("Steam|1002|0", "Andrelix10", "teammate", "Steam")
    carlos = LobbyPlayerInfo("Epic|1003|0", "CarlosRL", "teammate", "Epic")
    random_tm = LobbyPlayerInfo("Epic|9999|0", "RandomGuy", "teammate", "Epic")
    opp1 = LobbyPlayerInfo("Epic|2001|0", "RivalA", "opponent", "Epic")
    opp2 = LobbyPlayerInfo("Epic|2002|0", "RivalB", "opponent", "Epic")

    # Match 1 (3v3 FULL CLUB: Sam + Andre): Win 5-0 (+16 MMR), clean sheet & blowout
    m1 = db.insert_match(
        MatchRecord(
            id=None, session_id=sid1, sequence_number=1, playlist_id=13,
            result="W", score_for=5, score_against=0, mmr_before=1100, mmr_after=1116,
            mmr_delta=16, status="reconciled", match_guid="CLUB-M1", is_mvp=True, played_at=_utc(240),
        )
    )
    db.record_match_encounters(
        match_id=m1.id, match_guid="CLUB-M1", playlist_id=13,
        result="W", score_for=5, score_against=0, players=(sam, andre, opp1, opp2), played_at=_utc(240),
    )
    tdb.save_match_telemetry(
        _make_telemetry(
            match_guid="CLUB-M1", playlist_id=13, arena="Stadium_P", played_at=_utc(240),
            result="W", score_for=5, score_against=0, duration_seconds=300,
        )
    )

    # Match 2 (3v3 FULL CLUB: Sam + Andre): Comeback Win 4-3 in OT (+15 MMR) after trailing 0-2
    m2 = db.insert_match(
        MatchRecord(
            id=None, session_id=sid1, sequence_number=2, playlist_id=13,
            result="W", score_for=4, score_against=3, mmr_before=1116, mmr_after=1131,
            mmr_delta=15, status="reconciled", match_guid="CLUB-M2", is_mvp=False, played_at=_utc(220),
        )
    )
    db.record_match_encounters(
        match_id=m2.id, match_guid="CLUB-M2", playlist_id=13,
        result="W", score_for=4, score_against=3, players=(sam, andre, opp1, opp2), played_at=_utc(220),
    )
    tdb.save_match_telemetry(
        _make_telemetry(
            match_guid="CLUB-M2", playlist_id=13, arena="EuroStadium_Night_P", played_at=_utc(220),
            result="W", score_for=4, score_against=3, went_overtime=True, overtime_seconds=95,
            duration_seconds=395,
            goals_timeline=(
                MatchGoalTelemetry(1, 240.0, False, False, False, False, 80.0, 0, 1),
                MatchGoalTelemetry(2, 200.0, False, False, False, False, 85.0, 0, 2),
                MatchGoalTelemetry(3, 150.0, False, True, True, False, 92.0, 1, 2),
                MatchGoalTelemetry(4, 110.0, False, True, False, True, 98.0, 2, 2),
                MatchGoalTelemetry(5, 60.0, False, False, False, False, 77.0, 2, 3),
                MatchGoalTelemetry(6, 20.0, False, True, True, False, 101.0, 3, 3),
                MatchGoalTelemetry(7, 95.0, True, True, True, False, 112.0, 4, 3),
            ),
        )
    )

    # Match 3 (3v3 MIXED: Sam + RandomGuy -> MUST NOT COUNT as a club match!)
    m3 = db.insert_match(
        MatchRecord(
            id=None, session_id=sid1, sequence_number=3, playlist_id=13,
            result="L", score_for=0, score_against=7, mmr_before=1131, mmr_after=1115,
            mmr_delta=-16, status="reconciled", match_guid="MIXED-M3", is_mvp=False, played_at=_utc(200),
        )
    )
    db.record_match_encounters(
        match_id=m3.id, match_guid="MIXED-M3", playlist_id=13,
        result="L", score_for=0, score_against=7, players=(sam, random_tm, opp1, opp2), played_at=_utc(200),
    )

    # Match 4 (2v2 FULL CLUB: only Sam, even though club has 3 members -> MUST COUNT!)
    # Loss 2-4 after leading 2-0 (choke!)
    m4 = db.insert_match(
        MatchRecord(
            id=None, session_id=sid2, sequence_number=1, playlist_id=11,
            result="L", score_for=2, score_against=4, mmr_before=1400, mmr_after=1391,
            mmr_delta=-9, status="reconciled", match_guid="CLUB-M4", is_mvp=False, played_at=_utc(40),
        )
    )
    db.record_match_encounters(
        match_id=m4.id, match_guid="CLUB-M4", playlist_id=11,
        result="L", score_for=2, score_against=4, players=(sam, opp1, opp2), played_at=_utc(40),
    )
    tdb.save_match_telemetry(
        _make_telemetry(
            match_guid="CLUB-M4", playlist_id=11, arena="Park_P", played_at=_utc(40),
            result="L", score_for=2, score_against=4, duration_seconds=300,
            goals_timeline=(
                MatchGoalTelemetry(1, 250.0, False, True, True, False, 90.0, 1, 0),
                MatchGoalTelemetry(2, 210.0, False, True, False, True, 88.0, 2, 0),
                MatchGoalTelemetry(3, 160.0, False, False, False, False, 82.0, 2, 1),
                MatchGoalTelemetry(4, 120.0, False, False, False, False, 84.0, 2, 2),
                MatchGoalTelemetry(5, 70.0, False, False, False, False, 89.0, 2, 3),
                MatchGoalTelemetry(6, 15.0, False, False, False, False, 91.0, 2, 4),
            ),
        )
    )

    # Match 5 (1v1 solo, no teammates -> MUST NOT COUNT!)
    m5 = db.insert_match(
        MatchRecord(
            id=None, session_id=sid2, sequence_number=2, playlist_id=10,
            result="W", score_for=6, score_against=1, mmr_before=1000, mmr_after=1010,
            mmr_delta=10, status="reconciled", match_guid="SOLO-M5", is_mvp=False, played_at=_utc(20),
        )
    )
    db.record_match_encounters(
        match_id=m5.id, match_guid="SOLO-M5", playlist_id=10,
        result="W", score_for=6, score_against=1, players=(opp1,), played_at=_utc(20),
    )

    club = ClubConfig(
        name="Turbo Squad",
        primary_color="#086108",
        secondary_color="#FBBF24",
        members=(
            ClubMember("Steam|1001|0", "SaMuelete01", "Steam"),
            ClubMember("", "andrelix10", ""),  # manual nickname entry works case-insensitively!
            ClubMember(carlos.player_id, carlos.nickname, carlos.platform),
        ),
    )
    return db, tdb, club


def test_club_config_roundtrip_and_sanitization(tmp_path: Path) -> None:
    cfg_path = tmp_path / "config.json"
    cfg = AppConfig()
    club = ClubConfig(
        name="Los Panas",
        primary_color="#086108",
        secondary_color="#ffad33",
        members=(
            ClubMember("Steam|1|0", "Samu", "Steam"),
            ClubMember("", "Andre", ""),
        ),
    )
    club.apply_to_app_config(cfg)
    save_config(cfg, cfg_path)

    loaded = load_config(cfg_path)
    restored = ClubConfig.from_app_config(loaded)
    assert restored.name == "Los Panas"
    assert restored.primary_color == "#086108"
    assert restored.secondary_color == "#FFAD33"
    assert len(restored.members) == 2
    assert restored.members[0].player_id == "Steam|1|0"
    assert restored.members[1].nickname == "Andre"


def test_club_match_rule_and_lineup_analytics(tmp_path: Path) -> None:
    db, tdb, club = _seed_club_dbs(tmp_path)
    try:
        # Unit check on is_club_match_teammates rule
        sam_info = LobbyPlayerInfo("Steam|1001|0", "SaMuelete01", "teammate", "Steam")
        andre_info = LobbyPlayerInfo("Steam|1002|0", "Andrelix10", "teammate", "Steam")
        rand_info = LobbyPlayerInfo("Epic|9999|0", "RandomGuy", "teammate", "Epic")

        assert is_club_match_teammates(club, ()) is False
        assert is_club_match_teammates(club, (sam_info,)) is True
        assert is_club_match_teammates(club, (sam_info, andre_info)) is True
        assert is_club_match_teammates(club, (sam_info, rand_info)) is False

        # All club matches: M1 (3v3), M2 (3v3), M4 (2v2); M3 (mixed) & M5 (1v1) excluded!
        ds_all = build_club_dataset(db, tdb, club)
        assert ds_all.all_club_matches_count == 3
        assert [m.match_guid for m in ds_all.matches] == ["CLUB-M4", "CLUB-M2", "CLUB-M1"]

        k = ds_all.kpis
        assert k.matches == 3
        assert k.wins == 2 and k.losses == 1
        assert k.net_mmr_delta == 16 + 15 - 9
        assert k.clean_sheets == 1
        assert k.best_win_streak == 2
        assert k.current_streak_result == "L" and k.current_streak_count == 1

        recs = {r.key: r for r in ds_all.records}
        assert recs["biggest_win"].value_text == "+5 (5-0)"
        assert recs["biggest_win"].match_guid == "CLUB-M1"
        assert recs["most_club_goals"].value_text == "5 goles"
        assert recs["biggest_comeback"].value_text == "-2 (0-2)"
        assert recs["biggest_comeback"].match_guid == "CLUB-M2"
        assert recs["longest_overtime"].value_text == "+1:35"
        assert recs["best_session"].value_text == "+31 MMR"
        assert recs["biggest_loss"].value_text == "-2 (2-4)"
        assert recs["biggest_choke"].value_text == "+2 (2-0)"
        assert recs["biggest_choke"].match_guid == "CLUB-M4"

        # Lineup multi-select: Sam only (includes 2v2 M4 + 3v3 M1/M2)
        sam_key = club.members[0].key
        andre_key = club.members[1].key
        ds_sam = build_club_dataset(db, tdb, club, selected_member_keys={sam_key})
        assert ds_sam.kpis.matches == 3

        # Exact lineup: ONLY Sam -> only 2v2 M4!
        ds_sam_exact = build_club_dataset(
            db, tdb, club, selected_member_keys={sam_key}, exact_lineup=True
        )
        assert [m.match_guid for m in ds_sam_exact.matches] == ["CLUB-M4"]

        # Multi-select Sam + Andre -> 3v3 trio M1 & M2 (2W-0L)
        ds_trio = build_club_dataset(db, tdb, club, selected_member_keys={sam_key, andre_key})
        assert [m.match_guid for m in ds_trio.matches] == ["CLUB-M2", "CLUB-M1"]
        assert ds_trio.kpis.wins == 2 and ds_trio.kpis.losses == 0
    finally:
        tdb.close()
        db.close()


def test_rl_color_picker_club_page_dashboard_and_lobby_overlay(
    qapp: QApplication, tmp_path: Path
) -> None:
    del qapp
    # 1. RL 15x6 color picker palette
    assert len(RL_CLUB_COLOR_PALETTE) == 6
    assert all(len(row) == 15 for row in RL_CLUB_COLOR_PALETTE)
    picker = RLColorPickerButton("COLOR PRINCIPAL", initial_color="")
    assert picker.color_hex == ""
    emitted: list[str] = []
    picker.color_changed.connect(emitted.append)
    popup = _RLColorPalettePopup("")
    assert len(popup._tiles) == 90
    picker.set_color("#086108", emit=True)
    assert picker.color_hex == "#086108"
    assert emitted == ["#086108"]
    picker.set_color("", emit=True)
    assert picker.color_hex == ""

    # 2. ClubPageWidget onboarding -> save -> Dashboard page 4
    db, tdb, club = _seed_club_dbs(tmp_path)
    try:
        page = ClubPageWidget(db, tdb, ClubConfig())
        assert page._setup_card.isHidden() is False
        assert page._club_wrap.isHidden() is True

        saved_events: list[ClubConfig] = []
        page.club_config_changed.connect(saved_events.append)
        page.set_club_config(club, emit=True)
        assert len(saved_events) == 1
        assert page._setup_card.isHidden() is True
        assert page._club_wrap.isHidden() is False
        assert page._club_name_lbl.text() == "Turbo Squad"
        assert page._matches_table.rowCount() == 3

        # Toggle Sam + Andre lineup -> 2 matches
        page.toggle_member_selection(club.members[0].key)
        page.toggle_member_selection(club.members[1].key)
        assert page._matches_table.rowCount() == 2

        # Dashboard integration (page index 4)
        win = DashboardWindow(
            db,
            telemetry_db=tdb,
            initial_playlist_id=13,
            club_config=club,
        )
        win.select_page(4)
        assert win._pages.currentIndex() == 4
        pm = QPixmap(win.size())
        win.render(pm)
        assert not pm.isNull()
        win.hide()
        win.deleteLater()
        page.deleteLater()
    finally:
        tdb.close()
        db.close()

    # 3. LobbyHistoryWindow club styling (team name & primary color)
    overlay = LobbyHistoryWindow(locked=True, user_visible=True)
    overlay.set_game_active(True)
    ally = PlayerRoleStats("Steam|1001|0", "SaMuelete01", "teammate", encounters=5, wins=3, losses=2)
    opp = PlayerRoleStats("Epic|2001|0", "RivalA", "opponent", encounters=1, wins=1, losses=0)

    overlay.show_lobby(
        match_guid="CLUB-LIVE",
        playlist_label="3v3",
        teammates=[ally],
        opponents=[opp],
        ally_team_name="Turbo Squad",
        ally_team_color="#086108",
    )
    assert overlay._ally_title.text() == "TURBO SQUAD"
    assert "#086108" in overlay._card.styleSheet()

    # Non-club match restores default TU EQUIPO + default ally blue
    overlay.show_lobby(
        match_guid="SOLO-LIVE",
        playlist_label="2v2",
        teammates=[ally],
        opponents=[opp],
    )
    assert overlay._ally_title.text() == "TU EQUIPO"
    assert COLOR_TEAM_ALLY in overlay._card.styleSheet()
    overlay.close()
    overlay.deleteLater()
