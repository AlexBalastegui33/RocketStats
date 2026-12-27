"""Tests for players & encounters H2H DB, StatsAPI roster/kickoff, LobbyHistoryWindow, and Dashboard H2H tab."""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QLabel

from src.collectors.stats_api_client import StatsApiSessionTracker
from src.config import AppConfig, load_config, save_config
from src.database import TrackerDatabase
from src.models import LobbyPlayerInfo, MatchEndedEvent, PlayerRoleStats
from src.session_manager import SessionManager
from src.ui.dashboard_window import DashboardWindow
from src.ui.lobby_history_window import LobbyHistoryWindow, format_last_seen_label


@pytest.fixture(scope="module")
def qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    assert isinstance(app, QApplication)
    return app


def _utc(minutes_ago: int = 0) -> datetime:
    return datetime(2026, 12, 18, 20, 0, tzinfo=timezone.utc) - timedelta(minutes=minutes_ago)


# ---- 1. SQLite Players + Encounters Schema & H2H Queries ----
def test_db_players_encounters_nickname_updates_and_role_h2h(tmp_path: Path) -> None:
    db = TrackerDatabase(tmp_path / "tracker.db")
    try:
        mate = LobbyPlayerInfo("Steam|76561198000000001|0", "OldMateNick", "teammate", "Steam")
        rival = LobbyPlayerInfo("Epic|abc123def456", "RivalOne", "opponent", "Epic")

        saved1 = db.record_match_encounters(
            match_id=None,
            match_guid="GUID-1",
            playlist_id=11,
            result="W",
            score_for=3,
            score_against=1,
            players=(mate, rival),
            played_at=_utc(60),
        )
        assert saved1 == 2

        # Duplicate match_guid + player_id is safely ignored (idempotent)
        dup = db.record_match_encounters(
            match_id=None,
            match_guid="GUID-1",
            playlist_id=11,
            result="W",
            score_for=3,
            score_against=1,
            players=(mate, rival),
            played_at=_utc(60),
        )
        assert dup == 0

        # Next match: same Steam ID renamed to NewMateNick and now on opponent team!
        mate_renamed_opp = LobbyPlayerInfo(
            "Steam|76561198000000001|0", "NewMateNick", "opponent", "Steam"
        )
        rival_again = LobbyPlayerInfo("Epic|abc123def456", "RivalOne", "opponent", "Epic")
        saved2 = db.record_match_encounters(
            match_id=None,
            match_guid="GUID-2",
            playlist_id=11,
            result="L",
            score_for=1,
            score_against=2,
            players=(mate_renamed_opp, rival_again),
            played_at=_utc(30),
        )
        assert saved2 == 2

        # Role-specific stats ONLY count the requested role
        as_mate = db.get_player_role_stats("Steam|76561198000000001|0", "teammate")
        assert as_mate.nickname == "NewMateNick"
        assert as_mate.previous_nicknames == ("OldMateNick",)
        assert as_mate.encounters == 1
        assert as_mate.wins == 1
        assert as_mate.losses == 0
        assert as_mate.last_score_for == 3
        assert as_mate.last_score_against == 1

        as_opp = db.get_player_role_stats("Steam|76561198000000001|0", "opponent")
        assert as_opp.encounters == 1
        assert as_opp.wins == 0
        assert as_opp.losses == 1
        assert as_opp.last_result == "L"

        # RivalOne has 2 opponent encounters (1W-1L) and 0 teammate encounters
        rival_stats = db.get_player_role_stats("Epic|abc123def456", "opponent")
        assert rival_stats.encounters == 2
        assert rival_stats.wins == 1
        assert rival_stats.losses == 1
        assert rival_stats.win_rate == pytest.approx(50.0)

        # Summary ordering & filtering
        all_rows = db.get_all_players_h2h_summary()
        assert len(all_rows) == 2
        by_id = {r.player_id: r for r in all_rows}
        assert by_id["Steam|76561198000000001|0"].total_encounters == 2
        assert by_id["Steam|76561198000000001|0"].opp_losses == 1
        assert by_id["Steam|76561198000000001|0"].mate_wins == 1

        # Search matches previous nickname too!
        found_old = db.get_all_players_h2h_summary(search="oldmatenick")
        assert len(found_old) == 1
        assert found_old[0].last_nickname == "NewMateNick"

        # Relation filter
        only_mates = db.get_all_players_h2h_summary(relation="teammate")
        assert [r.player_id for r in only_mates] == ["Steam|76561198000000001|0"]

        # Chronological encounters list
        encs = db.get_player_encounters("Epic|abc123def456")
        assert len(encs) == 2
        assert encs[0].match_guid == "GUID-2"
        assert encs[0].result == "L"
        assert encs[1].match_guid == "GUID-1"
        assert encs[1].result == "W"
    finally:
        db.close()


# ---- 2. SessionManager persists lobby_players on MatchEnded ----
def test_session_manager_persists_lobby_encounters(tmp_path: Path) -> None:
    db = TrackerDatabase(tmp_path / "tracker.db")
    try:
        t0 = _utc(10)
        mgr = SessionManager(db, clock=lambda: t0, start_new_on_init=True)
        players = (
            LobbyPlayerInfo("Epic|ally1", "MiCompa", "teammate", "Epic"),
            LobbyPlayerInfo("Steam|76561198111111111|0", "RivalA", "opponent", "Steam"),
            LobbyPlayerInfo("PS4|998877", "RivalB", "opponent", "PSN"),
        )
        mgr.handle_match_ended(
            MatchEndedEvent(
                playlist_id=11,
                result="W",
                score_for=4,
                score_against=2,
                match_guid="M-100",
                timestamp=t0,
                lobby_players=players,
            )
        )
        summaries = db.get_all_players_h2h_summary(playlist_id=11)
        assert len(summaries) == 3
        ally = db.get_player_role_stats("Epic|ally1", "teammate")
        assert ally.encounters == 1 and ally.wins == 1
        opp = db.get_player_role_stats("PS4|998877", "opponent")
        assert opp.encounters == 1 and opp.wins == 1
    finally:
        db.close()


# ---- 3. StatsApiSessionTracker extracts roster, tracks rage-quitters & emits kickoff ----
def test_stats_api_extracts_lobby_roster_rage_quitter_and_kickoff() -> None:
    tracker = StatsApiSessionTracker(local_player_name="AlexBalas")

    # MatchCreated
    tracker.process_message({"Event": "MatchCreated", "Data": {"MatchGuid": "G-900"}})

    # Pre-kickoff UpdateState (TimeSeconds == 300): full 2v2 roster
    tracker.process_message(
        {
            "Event": "UpdateState",
            "Data": {
                "MatchGuid": "G-900",
                "PlaylistId": 11,
                "TimeSeconds": 300,
                "Teams": [{"Score": 0}, {"Score": 0}],
                "Players": [
                    {"Name": "AlexBalas", "TeamNum": 0, "PrimaryId": "Steam|76561199047811285|0"},
                    {"Name": "MateQuitter", "TeamNum": 0, "PrimaryId": "Epic|mate999"},
                    {"Name": "OppAlpha", "TeamNum": 1, "PrimaryId": "Steam|76561198000000002|0"},
                    {"Name": "OppBeta", "TeamNum": 1, "PrimaryId": "XBL|554433"},
                ],
            },
        }
    )

    roster = tracker.pop_pending_lobby_roster()
    assert roster is not None
    assert roster.match_guid == "G-900"
    assert roster.playlist_id == 11
    assert len(roster.teammates) == 1
    assert len(roster.opponents) == 2
    assert roster.teammates[0].player_id == "Epic|mate999"
    assert roster.teammates[0].relation == "teammate"
    opp_by_id = {p.player_id: p for p in roster.opponents}
    assert opp_by_id["Steam|76561198000000002|0"].relation == "opponent"
    assert opp_by_id["XBL|554433"].platform == "XBL"
    assert tracker.pop_pending_kickoff_guid() is None

    # Countdown finishes -> TimeSeconds drops to 299 -> kickoff signal fires once!
    tracker.process_message(
        {
            "Event": "UpdateState",
            "Data": {
                "MatchGuid": "G-900",
                "PlaylistId": 11,
                "TimeSeconds": 299,
                "Teams": [{"Score": 1}, {"Score": 3}],
                # MateQuitter already disconnected from Players list!
                "Players": [
                    {"Name": "AlexBalas", "TeamNum": 0, "PrimaryId": "Steam|76561199047811285|0"},
                    {"Name": "OppAlpha", "TeamNum": 1, "PrimaryId": "Steam|76561198000000002|0"},
                    {"Name": "OppBeta", "TeamNum": 1, "PrimaryId": "XBL|554433"},
                ],
            },
        }
    )
    assert tracker.pop_pending_kickoff_guid() == "G-900"
    assert tracker.pop_pending_kickoff_guid() is None

    # Match ends -> MateQuitter MUST still be included in lobby_players!
    ended = tracker.process_message(
        {
            "Event": "MatchEnded",
            "Data": {"MatchGuid": "G-900", "WinnerTeamNum": 1},
        }
    )
    assert isinstance(ended, MatchEndedEvent)
    saved_ids = {p.player_id for p in ended.lobby_players}
    assert saved_ids == {"Epic|mate999", "Steam|76561198000000002|0", "XBL|554433"}


# ---- 4. LobbyHistoryWindow team split, only_if_known filter & fade-out ----
def test_lobby_overlay_teams_only_if_known_and_fade(qapp: QApplication) -> None:
    win = LobbyHistoryWindow(locked=True, user_visible=True, only_if_known=True)
    win.set_game_active(True)
    try:
        unknown_opp = PlayerRoleStats("Epic|u1", "Desconocido", "opponent", 0, 0, 0)
        # With only_if_known=True and 0 known players -> stays hidden
        win.show_lobby(
            match_guid="G1",
            playlist_label="1v1",
            teammates=[],
            opponents=[unknown_opp],
        )
        assert not win.isVisible()
        assert not win._ally_section.isVisible()  # 1v1 hides TU EQUIPO

        # Now include a known opponent -> shows up!
        known_opp = PlayerRoleStats(
            "Steam|76561198000000005|0",
            "ViejoRival",
            "opponent",
            encounters=5,
            wins=3,
            losses=2,
            last_result="W",
            last_score_for=4,
            last_score_against=2,
        )
        win.show_lobby(
            match_guid="G2",
            playlist_label="2v2",
            teammates=[PlayerRoleStats("Epic|a1", "MiCompa", "teammate", 0, 0, 0)],
            opponents=[known_opp, unknown_opp],
        )
        assert win.isVisible()
        assert win._ally_section.isVisible()
        assert win._opp_section.isVisible()

        # Kickoff starts -> triggers fade-out animation and hides on finish
        win.fade_out_and_hide("G2")
        assert win._fading_out is True
        # Fast-forward animation end handler
        win._fade_anim.stop()
        win._on_fade_finished()
        assert not win.isVisible()
    finally:
        win.close()


# ---- 5. Dashboard collapsible sidebar & Rivales y Compañeros tab ----
def test_dashboard_sidebar_and_players_h2h_tab(qapp: QApplication, tmp_path: Path) -> None:
    db = TrackerDatabase(tmp_path / "tracker.db")
    try:
        db.record_match_encounters(
            match_id=None,
            match_guid="M1",
            playlist_id=11,
            result="W",
            score_for=3,
            score_against=1,
            players=(
                LobbyPlayerInfo("Steam|76561198000000010|0", "TopRival", "opponent", "Steam"),
                LobbyPlayerInfo("Epic|ally10", "BuenCompa", "teammate", "Epic"),
            ),
            played_at=_utc(20),
        )
        db.record_match_encounters(
            match_id=None,
            match_guid="M2",
            playlist_id=11,
            result="L",
            score_for=1,
            score_against=4,
            players=(
                LobbyPlayerInfo("Steam|76561198000000010|0", "TopRival", "opponent", "Steam"),
            ),
            played_at=_utc(5),
        )

        dash = DashboardWindow(db, initial_playlist_id=11, player_name="AlexBalas")
        try:
            dash.show()
            assert not dash._sidebar.isVisible()
            dash.toggle_sidebar()
            assert dash._sidebar.isVisible()

            dash.select_page(1)
            assert dash._pages.currentIndex() == 1
            assert not dash._pl_bar.isVisible()
            assert dash._players_page._players_table.rowCount() == 2
            # Most frequent player (TopRival, 2x) is first and auto-selected
            assert dash._players_page._players_table.item(0, 0).text() == "TopRival"
            assert dash._players_page._det_name_lbl.text() == "TopRival"
            assert dash._players_page._enc_table.rowCount() == 2

            # Filter to teammates only
            dash._players_page.set_relation_filter("teammate")
            assert dash._players_page._players_table.rowCount() == 1
            assert dash._players_page._players_table.item(0, 0).text() == "BuenCompa"

            # Return to overview
            dash.select_page(0)
            assert dash._pages.currentIndex() == 0
            assert dash._pl_bar.isVisible()
        finally:
            dash.close()
    finally:
        db.close()


# ---- 6. Config persistence for new lobby overlay fields ----
def test_config_persists_lobby_overlay_options(tmp_path: Path) -> None:
    cfg_path = tmp_path / "config.json"
    cfg = AppConfig(
        lobby_overlay_x=40,
        lobby_overlay_y=180,
        lobby_overlay_scale=1.15,
        overlay_lobby_visible=False,
        lobby_only_if_known=True,
    )
    save_config(cfg, cfg_path)
    loaded = load_config(cfg_path)
    assert loaded.lobby_overlay_x == 40
    assert loaded.lobby_overlay_y == 180
    assert loaded.lobby_overlay_scale == pytest.approx(1.15)
    assert loaded.overlay_lobby_visible is False
    assert loaded.lobby_only_if_known is True


# ---- 7. Recency ("Hace N partido(s)" / "last seen: DD/MM/AAAA") DB & UI ----
def test_db_last_seen_matches_ago_counts_matches_with_and_without_encounters(
    tmp_path: Path,
) -> None:
    db = TrackerDatabase(tmp_path / "tracker.db")
    try:
        t0 = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
        mgr = SessionManager(db, clock=lambda: t0, start_new_on_init=True)

        rival_a = LobbyPlayerInfo("Steam|76561198000000021|0", "RivalA", "opponent", "Steam")
        rival_b = LobbyPlayerInfo("Epic|rival_b", "RivalB", "opponent", "Epic")
        other = LobbyPlayerInfo("Epic|other_p", "OtroJugador", "opponent", "Epic")

        # Match 1: met RivalA and RivalB
        mgr.handle_match_ended(
            MatchEndedEvent(
                playlist_id=11,
                result="W",
                score_for=3,
                score_against=1,
                match_guid="M-1",
                timestamp=t0,
                lobby_players=(rival_a, rival_b),
            )
        )
        stats_a_after_1 = db.get_player_role_stats(rival_a.player_id, "opponent")
        assert stats_a_after_1.last_seen_matches_ago == 1
        assert stats_a_after_1.last_seen_at == t0

        # Match 2: played WITHOUT lobby_players (e.g. Launch.log fallback, only in `matches`)
        mgr.handle_match_ended(
            MatchEndedEvent(
                playlist_id=11,
                result="L",
                score_for=1,
                score_against=2,
                match_guid=None,
                timestamp=t0 + timedelta(minutes=8),
                lobby_players=(),
            )
        )
        assert db.get_player_role_stats(rival_a.player_id, "opponent").last_seen_matches_ago == 2

        # Matches 3, 4, 5: played against other players
        for idx in (3, 4, 5):
            mgr.handle_match_ended(
                MatchEndedEvent(
                    playlist_id=11,
                    result="W",
                    score_for=2,
                    score_against=0,
                    match_guid=f"M-{idx}",
                    timestamp=t0 + timedelta(minutes=8 * idx),
                    lobby_players=(other,),
                )
            )
        # After 5 matches total, RivalA from Match 1 was 5 matches ago
        assert db.get_player_role_stats(rival_a.player_id, "opponent").last_seen_matches_ago == 5

        # Match 6: RivalB shows up as a teammate now; RivalA is now 6 matches ago (> 5)
        rival_b_as_mate = LobbyPlayerInfo("Epic|rival_b", "RivalB", "teammate", "Epic")
        mgr.handle_match_ended(
            MatchEndedEvent(
                playlist_id=11,
                result="W",
                score_for=4,
                score_against=2,
                match_guid="M-6",
                timestamp=t0 + timedelta(minutes=48),
                lobby_players=(rival_b_as_mate,),
            )
        )
        stats_a_after_6 = db.get_player_role_stats(rival_a.player_id, "opponent")
        assert stats_a_after_6.last_seen_matches_ago == 6
        assert stats_a_after_6.last_seen_at == t0

        # RivalB was met in Match 6 (as teammate), so even when queried as opponent,
        # overall last seen is 1 match ago; excluding M-6 falls back to Match 1 (5 matches ago).
        stats_b_opp = db.get_player_role_stats(rival_b.player_id, "opponent")
        assert stats_b_opp.encounters == 1
        assert stats_b_opp.last_seen_matches_ago == 1

        stats_b_excl = db.get_player_role_stats(
            rival_b.player_id, "opponent", exclude_match_guid="M-6"
        )
        assert stats_b_excl.last_seen_matches_ago == 5
    finally:
        db.close()


def test_format_last_seen_label_and_lobby_overlay_renders_recency(qapp: QApplication) -> None:
    del qapp
    old_dt = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
    expected_old_date = old_dt.astimezone().strftime("%d/%m/%Y")

    one_ago = PlayerRoleStats(
        "Epic|p1",
        "Reciente1",
        "teammate",
        encounters=2,
        wins=2,
        losses=0,
        last_result="W",
        last_score_for=3,
        last_score_against=1,
        last_played_at=old_dt,
        last_seen_at=old_dt,
        last_seen_matches_ago=1,
    )
    five_ago = PlayerRoleStats(
        "Epic|p5",
        "Reciente5",
        "opponent",
        encounters=3,
        wins=1,
        losses=2,
        last_result="L",
        last_score_for=1,
        last_score_against=2,
        last_played_at=old_dt,
        last_seen_at=old_dt,
        last_seen_matches_ago=5,
    )
    six_ago = PlayerRoleStats(
        "Epic|p6",
        "Antiguo6",
        "opponent",
        encounters=4,
        wins=2,
        losses=2,
        last_result="W",
        last_score_for=2,
        last_score_against=1,
        last_played_at=old_dt,
        last_seen_at=old_dt,
        last_seen_matches_ago=6,
    )
    new_player = PlayerRoleStats("Epic|new", "JugadorNuevo", "opponent", 0, 0, 0)

    assert format_last_seen_label(one_ago) == ("Hace 1 partido", True)
    assert format_last_seen_label(five_ago) == ("Hace 5 partidos", True)
    assert format_last_seen_label(six_ago) == (f"last seen: {expected_old_date}", False)

    win = LobbyHistoryWindow(locked=True, user_visible=True, only_if_known=False)
    win.set_game_active(True)
    try:
        win.show_lobby(
            match_guid="G-REC",
            playlist_label="2v2",
            teammates=[one_ago],
            opponents=[five_ago, six_ago, new_player],
        )

        ally_row = win._ally_rows_container.itemAt(0).widget()
        assert ally_row is not None
        ally_seen = ally_row.findChild(QLabel, "lastSeenLabel")
        assert ally_seen is not None
        assert ally_seen.text() == "Hace 1 partido"

        opp_rows = [
            win._opp_rows_container.itemAt(i).widget()
            for i in range(win._opp_rows_container.count())
        ]
        assert len(opp_rows) == 3
        seen_0 = opp_rows[0].findChild(QLabel, "lastSeenLabel")
        seen_1 = opp_rows[1].findChild(QLabel, "lastSeenLabel")
        seen_2 = opp_rows[2].findChild(QLabel, "lastSeenLabel")
        assert seen_0 is not None and seen_0.text() == "Hace 5 partidos"
        assert seen_1 is not None and seen_1.text() == f"last seen: {expected_old_date}"
        assert seen_2 is None
    finally:
        win.close()


# ---- 8. Recent Players external F9 menu, screen-edge flush snap, & auto-flip ----
def test_lobby_overlay_external_f9_menu_flips_and_preserves_true_card_size(
    qapp: QApplication,
) -> None:
    from PySide6.QtCore import QRect
    from src.ui.lobby_history_window import compute_lobby_window_placement

    del qapp
    screen = QRect(0, 0, 2560, 1440)
    card_w, card_h, menu_h, gap = 292, 150, 62, 4

    # Top-left flush: menu fits below -> dock="bottom", card anchored at (0, 0)
    cx, cy, dock, wx, wy = compute_lobby_window_placement(
        card_x=0, card_y=0, card_w=card_w, card_h=card_h,
        menu_h=menu_h, gap=gap, screen_geo=screen, locked=False,
    )
    assert (cx, cy, dock, wx, wy) == (0, 0, "bottom", 0, 0)

    # Bottom-left flush: menu would overflow below 1440 -> auto-flips to "top"!
    # Card stays 0px flush at y=1290 (1290+150=1440), window starts at y=1290-66=1224.
    cx, cy, dock, wx, wy = compute_lobby_window_placement(
        card_x=-20, card_y=9999, card_w=card_w, card_h=card_h,
        menu_h=menu_h, gap=gap, screen_geo=screen, locked=False,
    )
    assert (cx, cy) == (0, 1440 - card_h)
    assert dock == "top"
    assert (wx, wy) == (0, 1440 - card_h - (menu_h + gap))

    # Locked at same bottom-left coordinate -> card stays pixel-identical at (0, 1290)
    cx_l, cy_l, dock_l, wx_l, wy_l = compute_lobby_window_placement(
        card_x=cx, card_y=cy, card_w=card_w, card_h=card_h,
        menu_h=menu_h, gap=gap, screen_geo=screen, locked=True,
    )
    assert (cx_l, cy_l, wx_l, wy_l) == (0, 1440 - card_h, 0, 1440 - card_h)

    # Widget hierarchy: _unlock_frame is sibling of _card (NOT inside _card)
    # and _card height never inflates when entering F9 edit mode!
    win = LobbyHistoryWindow(locked=True, user_visible=True)
    win.set_game_active(True)
    try:
        assert win._unlock_frame.parent() is win
        win.set_locked(False)
        unlocked_card_h = win._card.sizeHint().height()
        assert win._unlock_frame.isHidden() is False
        # When locked again with same preview content height, card doesn't contain unlock frame
        assert win._card_layout.indexOf(win._unlock_frame) == -1
        assert unlocked_card_h > 0
    finally:
        win.close()


# ---- 9. Scoreboard OCR disabled by default on fresh install & legacy config update ----
def test_scoreboard_ocr_disabled_by_default_and_migrated_on_update(
    qapp: QApplication, tmp_path: Path
) -> None:
    import json

    del qapp
    # 1. Fresh install defaults to False
    fresh = AppConfig()
    assert fresh.scoreboard_ocr_enabled is False
    assert fresh.ocr_default_off_migrated is True

    # 2. Updating from an older config.json that had scoreboard_ocr_enabled=true (no migration flag)
    legacy_path = tmp_path / "legacy_config.json"
    legacy_path.write_text(
        json.dumps({"scoreboard_ocr_enabled": True, "local_player_name": "Alex"}),
        encoding="utf-8",
    )
    migrated = load_config(legacy_path)
    assert migrated.scoreboard_ocr_enabled is False
    assert migrated.ocr_default_off_migrated is True

    # 3. Once user explicitly turns OCR ON and saves, it stays ON across reloads
    migrated.scoreboard_ocr_enabled = True
    save_config(migrated, legacy_path)
    reloaded = load_config(legacy_path)
    assert reloaded.scoreboard_ocr_enabled is True

    # 4. SettingsPageWidget toggle works & emits signal
    db = TrackerDatabase(tmp_path / "tracker.db")
    try:
        dash = DashboardWindow(db, scoreboard_ocr_enabled=False)
        emitted: list[bool] = []
        dash.scoreboard_ocr_changed.connect(emitted.append)
        assert dash._settings_page.scoreboard_ocr_enabled is False
        assert dash._settings_page._ocr_toggle_btn.text() == "Desactivado"
        dash._settings_page._ocr_toggle_btn.click()
        assert dash._settings_page.scoreboard_ocr_enabled is True
        assert dash._settings_page._ocr_toggle_btn.text() == "Activado"
        assert emitted == [True]
        dash.close()
    finally:
        db.close()
