"""Unit tests for Launch.log Regex parsing and incremental rotation-safe tailing."""

from __future__ import annotations

from pathlib import Path

from src.collectors.log_patterns import mu_to_mmr
from src.collectors.log_watcher import IncrementalLogTailer, LaunchLogParser


def test_mu_to_mmr_formula() -> None:
    assert mu_to_mmr(75.75) == 1615
    assert mu_to_mmr(76.65) == 1633
    assert mu_to_mmr(25.0) == 600
    assert mu_to_mmr(75.776) == 1616


def test_parser_supports_multiple_launch_log_formats() -> None:
    debug_lines: list[str] = []
    parser = LaunchLogParser(debug_log=True, debug_sink=debug_lines.append)

    # Format 1: Playlist + Mu + Sigma
    e1 = parser.parse_line(
        "[0124.51] OnlineGameSkill: GetPlayerSkill Playlist=11 Mu=75.7500 Sigma=2.5000"
    )
    assert e1 is not None
    assert e1.playlist_id == 11
    assert e1.mmr == 1615
    assert e1.mu == 75.75
    assert e1.sigma == 2.5

    # Format 2: Reversed order (Mu before PlaylistId)
    e2 = parser.parse_line(
        "[0200.10] PsyNet: SkillUpdate Mu=74.10 Sigma=2.50 PlaylistId=13"
    )
    assert e2 is not None
    assert e2.playlist_id == 13
    assert e2.mmr == 1582

    # Format 3: Direct MMR value
    e3 = parser.parse_line("[0315.00] Skill: Playlist=11 NewMMR=1633")
    assert e3 is not None
    assert e3.playlist_id == 11
    assert e3.mmr == 1633

    # Format 4: Context line followed by Mu-only line
    assert parser.parse_line("[0400.00] Matchmaking: StartSearch PlaylistId=10") is None
    e4 = parser.parse_line("[0405.12] OnlineGameSkill: Updated SkillMu=65.50 Sigma=2.50")
    assert e4 is not None
    assert e4.playlist_id == 10
    assert e4.mmr == 1410

    # Unrelated engine noise should return None and not trigger debug-log output.
    before_debug = len(debug_lines)
    assert parser.parse_line("[0410.00] DevAudio: Loaded sound bank Boost_Alpha") is None
    assert len(debug_lines) == before_debug


def test_incremental_tailer_handles_appends_and_rotation(tmp_path: Path) -> None:
    log_file = tmp_path / "Launch.log"
    log_file.write_text("line1\nline2\n", encoding="utf-8")

    tailer = IncrementalLogTailer(log_file, start_from_beginning=True)
    assert tailer.poll_lines() == ["line1", "line2"]
    assert tailer.poll_lines() == []

    # Simulate partial write followed by completion of the line.
    with log_file.open("a", encoding="utf-8") as fh:
        fh.write("OnlineGameSkill: Playlist=11 ")
    assert tailer.poll_lines() == []

    with log_file.open("a", encoding="utf-8") as fh:
        fh.write("Mu=76.20\n")
    assert tailer.poll_lines() == ["OnlineGameSkill: Playlist=11 Mu=76.20"]

    # Simulate Rocket League restart truncating/recreating Launch.log with smaller content.
    log_file.write_text("fresh_boot_line\n", encoding="utf-8")
    assert tailer.poll_lines() == ["fresh_boot_line"]


def test_real_rocket_league_party_leader_mmr_and_rich_presence() -> None:
    parser = LaunchLogParser()

    real_lines = [
        "[0031.83] Online: TryToPlayOnlineWithAntiCheat ControllerID=(-1) PlaylistId=(11)",
        "[0031.84] Matchmaking: Pre-divide PartyLeaderMMR: 71.7221",
        "[0031.84] Matchmaking: Post-divide PartyLeaderMMR: 71.7221",
        "[0031.84] Matchmaking: PartyLeaderTier=(19)",
        "[0031.84] Matchmaking: StartMatchmaking at 2026-12-15 10:55:25 in EU5,EU7 for playlists 11 on game server ",
        "[0380.81] DevOnline: Set rich presence to: Doubles in AquaDome 0:09 (0 - 3) data: Playlist-11",
        "[0399.06] Matchmaking: Pre-divide PartyLeaderMMR: 70.9005",
        "[0399.06] Matchmaking: Post-divide PartyLeaderMMR: 70.9005",
        "[0399.06] Matchmaking: StartMatchmaking at 2026-12-15 11:01:32 in EU5 for playlists 11 on game server 245006837",
        "[0631.47] Matchmaking: Pre-divide PartyLeaderMMR: 70.1094",
        "[0631.47] Matchmaking: StartMatchmaking at 2026-12-15 11:05:25 in EU5 for playlists 11 on game server 245024861",
        # Multi-playlist queue must not emit an ambiguous MMR update
        "[0700.00] Matchmaking: Pre-divide PartyLeaderMMR: 69.5000",
        "[0700.00] Matchmaking: StartMatchmaking at 2026-12-15 11:10:00 in EU5 for playlists 11,13 on game server ",
    ]

    skills = [evt for ln in real_lines if (evt := parser.parse_line(ln)) is not None]
    assert [(s.playlist_id, s.mmr) for s in skills] == [
        (11, 1534),
        (11, 1518),
        (11, 1502),
    ]

    scores = [sc for ln in real_lines if (sc := parser.parse_live_score(ln)) is not None]
    assert len(scores) == 1
    assert scores[0].playlist_id == 11
    assert scores[0].score_for == 0
    assert scores[0].score_against == 3
    assert scores[0].is_final is False


def test_early_forfeit_champions_field_and_final_score_detection() -> None:
    from src.models import LiveScoreEvent, MatchEndedEvent, MatchStartedEvent

    parser = LaunchLogParser()
    lines = [
        '[0025.00] CheckReservation: Received game server Message.Reservation=((ServerName="EU7-abc",Playlist=11,Region="EU",ReservationID="RES-CHAMP-1"))',
        "[0033.10] DevOnline: Set rich presence to: Doubles in Champions Field 5:00 (0 - 0) data: Playlist-11",
        "[0346.13] DevOnline: Set rich presence to: Doubles in Champions Field 1:09 (2 - 4) data: Playlist-11",
        "[0363.32] RankedReconnect: RankedReconnectSave_TA_0.ClearRankedReconnect()",
        "[0363.32] DevNet: URL: Adding default option Name=AlexBalastegui",
        "[0363.32] DevNet: Browse: MENU_Main_p?closed?Name=AlexBalastegui",
        "[0363.97] DevOnline: Set rich presence to: Main Menu data: Menu",
        # Post-match clockless final score on another match
        "[1416.07] DevOnline: Set rich presence to: Doubles in DFH Stadium (Day) (4 - 0) data: Playlist-11",
    ]

    all_events = [ev for ln in lines for ev in parser.parse_events(ln)]
    starts = [e for e in all_events if isinstance(e, MatchStartedEvent)]
    ends = [e for e in all_events if isinstance(e, MatchEndedEvent)]
    final_scores = [e for e in all_events if isinstance(e, LiveScoreEvent) and e.is_final]

    assert len(starts) == 1
    assert len(ends) == 1
    assert ends[0].playlist_id == 11
    assert ends[0].result == "L"
    assert ends[0].score_for == 2
    assert ends[0].score_against == 4
    assert parser.detected_player_name == "AlexBalastegui"

    assert len(final_scores) == 1
    assert final_scores[0].score_for == 4
    assert final_scores[0].score_against == 0


def test_auto_detect_player_name_on_first_rocket_league_boot() -> None:
    # 1) Steam / Epic login line with spaces at ~8.5s on boot
    p1 = LaunchLogParser()
    p1.parse_events("[0008.51] DevOnline: Logged in as 'Mi Amigo RL'")
    assert p1.detected_player_name == "Mi Amigo RL"

    # 2) Party HandleLocalPlayerLoginStatusChanged (ignores IsPrimary=False, accepts IsPrimary=True)
    p2 = LaunchLogParser()
    p2.parse_events(
        "[0009.80] Party: HandleLocalPlayerLoginStatusChanged PlayerName=Guest2 PlayerID=Steam|1|1 LoginStatus=LS_LoggedIn IsPrimary=False IsInParty=False"
    )
    assert p2.detected_player_name is None

    p2.parse_events(
        "[0009.80] Party: HandleLocalPlayerLoginStatusChanged PlayerName=AlexBalastegui PlayerID=Steam|76561199047811285|0 LoginStatus=LS_LoggedIn IsPrimary=True IsInParty=False"
    )
    assert p2.detected_player_name == "AlexBalastegui"
