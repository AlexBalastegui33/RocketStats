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


def test_party_creator_lifecycle_suppresses_launch_log_mmr_only_while_in_party() -> None:
    from src.models import SkillUpdateEvent

    parser = LaunchLogParser()

    # Boot solo -> not in party; PartyLeaderMMR works normally.
    parser.parse_events(
        "[0009.29] Party: HandleLocalPlayerLoginStatusChanged PlayerName=AlexBalastegui "
        "PlayerID=Steam|76561199047811285|0 LoginStatus=LS_LoggedIn IsPrimary=True IsInParty=False"
    )
    assert parser.in_party is False
    assert parser.party_size == 1
    assert parser.is_party_leader is True

    # Creating a 1-person lobby (before any friend joins) is still solo (Members=1).
    for ln in (
        "[0017.12] Party: OnPartyCreated bWasSuccessful=(True) InPartyId:'PsyNet-eVaDSmGf'",
        "[0017.12] Party: HandleJoinLobby bWasSuccessful=(True) LobbyUID:'PsyNet-eVaDSmGf'",
        "[0017.12] Party: HandleLobbyMemberStatusUpdate LobbyUID=PsyNet-eVaDSmGf Members=1 MemberIndex=0 MemberID=Steam|76561199047811285|0",
    ):
        parser.parse_events(ln)
    assert parser.in_party is False
    assert parser.party_size == 1
    assert parser.is_party_leader is True

    # Friend joins -> Members=2, still leader -> in_party becomes True!
    for ln in (
        "[0101.14] Party: HandleLobbyMemberStatusUpdate LobbyUID=PsyNet-eVaDSmGf Members=2 MemberIndex=1 MemberID=Steam|76561198355509135|0",
        "[0101.14] Party: ServerSetPartyLeader PlayerID=Steam|76561199047811285|0 OldPartyLeader=Steam|76561199047811285|0 NewPartyLeader=Steam|76561199047811285|0",
    ):
        parser.parse_events(ln)
    assert parser.in_party is True
    assert parser.party_size == 2
    assert parser.is_party_leader is True

    # Searching in a party must NOT emit SkillUpdateEvent from Launch.log,
    # while still keeping last_playlist_id updated.
    party_mm_events = [
        ev
        for ln in (
            "[0117.06] Matchmaking: Pre-divide PartyLeaderMMR: 65.3422",
            "[0117.06] Matchmaking: StartMatchmaking at 2026-12-17 23:03:17 in EU5 for playlists 11 on game server ",
            "[0117.06] Matchmaking: PreferredRegions.Length=(5) PreferredPlaylists.Length=(1) Party.GetOrderedPartyMemberIDs().Length=(2)",
        )
        for ev in parser.parse_events(ln)
        if isinstance(ev, SkillUpdateEvent)
    ]
    assert party_mm_events == []
    assert parser.last_playlist_id == 11

    # Friend leaves -> back to solo -> Launch.log MMR works again!
    for ln in (
        "[3571.46] Party: HandleLobbyMemberStatusUpdate LobbyUID=PsyNet-eVaDSmGf Members=1 MemberIndex=-1 MemberID= Status=Left",
        "[3571.46] Party: Back down to one player, start party timeout",
    ):
        parser.parse_events(ln)
    assert parser.in_party is False
    assert parser.party_size == 1
    assert parser.is_party_leader is True

    solo_mm_events = [
        ev
        for ln in (
            "[3600.00] Matchmaking: Pre-divide PartyLeaderMMR: 66.0000",
            "[3600.00] Matchmaking: StartMatchmaking at 2026-12-17 23:55:00 in EU5 for playlists 11 on game server ",
        )
        for ev in parser.parse_events(ln)
        if isinstance(ev, SkillUpdateEvent)
    ]
    assert len(solo_mm_events) == 1
    assert solo_mm_events[0].mmr == 1420


def test_joining_other_party_non_leader_and_leader_transfer() -> None:
    from src.models import SkillUpdateEvent

    parser = LaunchLogParser()
    parser.parse_events(
        "[0009.29] Party: HandleLocalPlayerLoginStatusChanged PlayerName=AlexBalastegui "
        "PlayerID=Steam|76561199047811285|0 LoginStatus=LS_LoggedIn IsPrimary=True IsInParty=False"
    )

    # Join another player's party (HandleJoinLobby without OnPartyCreated)
    parser.parse_events(
        "[0050.00] Party: HandleJoinLobby bWasSuccessful=(True) LobbyUID:'PsyNet-OtherParty1'"
    )
    assert parser.in_party is True
    assert parser.is_party_leader is False

    parser.parse_events(
        "[0050.10] Party: HandleLobbyMemberStatusUpdate LobbyUID=PsyNet-OtherParty1 Members=2 MemberIndex=1 MemberID=Steam|76561199047811285|0"
    )
    parser.parse_events(
        "[0050.15] Party: ServerSetPartyLeader PlayerID=Steam|76561198355509135|0 "
        "OldPartyLeader=Steam|76561198355509135|0 NewPartyLeader=Steam|76561198355509135|0"
    )
    assert parser.in_party is True
    assert parser.party_size == 2
    assert parser.is_party_leader is False

    # Any Launch.log MMR line while non-leader MUST be ignored.
    blocked = [
        ev
        for ln in (
            "[0060.00] Matchmaking: Pre-divide PartyLeaderMMR: 45.0000",
            "[0060.00] Matchmaking: StartMatchmaking at 2026-12-18 01:00:00 in EU5 for playlists 11 on game server ",
        )
        for ev in parser.parse_events(ln)
        if isinstance(ev, SkillUpdateEvent)
    ]
    assert blocked == []

    # Friend promotes local player to leader -> still in party, now is_party_leader=True.
    parser.parse_events(
        "[0120.00] Party: ServerSetPartyLeader PlayerID=Steam|76561199047811285|0 "
        "OldPartyLeader=Steam|76561198355509135|0 NewPartyLeader=Steam|76561199047811285|0"
    )
    assert parser.in_party is True
    assert parser.is_party_leader is True

    # Self-heal back to solo if leaving party via HandleLeaveLobby or solo matchmaking length=1.
    parser.parse_events(
        "[0200.00] Matchmaking: PreferredRegions.Length=(5) PreferredPlaylists.Length=(1) Party.GetOrderedPartyMemberIDs().Length=(1)"
    )
    assert parser.in_party is False
    assert parser.party_size == 1
    assert parser.is_party_leader is True


def test_tracker_controller_party_mode_allows_only_psynet_bridge_mmr() -> None:
    """Verify TrackerController blocks Launch.log/OCR MMR in party and allows PsyNet Bridge."""
    from types import SimpleNamespace

    from src.main import TrackerController
    from src.models import SkillUpdateEvent

    class _FakeSession:
        def __init__(self) -> None:
            self.received: list[SkillUpdateEvent] = []

        def handle_skill_update(self, ev: SkillUpdateEvent) -> object:
            self.received.append(ev)
            return SimpleNamespace(matches=[])

    ctrl = SimpleNamespace(
        _in_party=True,
        _party_size=2,
        _is_party_leader=False,
        _session=_FakeSession(),
        _match_needs_ocr_confirmation=TrackerController._match_needs_ocr_confirmation,
        _match_needs_mmr_fallback=TrackerController._match_needs_mmr_fallback,
        _cancel_ocr_timers=lambda: None,
        _cancel_bridge_post_match_timer=lambda: None,
    )

    # Local sources MUST be ignored while in party.
    TrackerController._handle_skill_update(
        ctrl, SkillUpdateEvent(playlist_id=11, mmr=900, source="launch_log")
    )
    TrackerController._handle_skill_update(
        ctrl, SkillUpdateEvent(playlist_id=11, mmr=905, source="launch_log_seed")
    )
    TrackerController._handle_skill_update(
        ctrl, SkillUpdateEvent(playlist_id=11, mmr=910, source="scoreboard_ocr")
    )
    assert ctrl._session.received == []

    # PsyNet Bridge sources MUST pass through while in party.
    TrackerController._handle_skill_update(
        ctrl, SkillUpdateEvent(playlist_id=11, mmr=1412, source="psynet_bridge")
    )
    TrackerController._handle_skill_update(
        ctrl, SkillUpdateEvent(playlist_id=11, mmr=1420, source="psynet_bridge_manual")
    )
    assert [(e.source, e.mmr) for e in ctrl._session.received] == [
        ("psynet_bridge", 1412),
        ("psynet_bridge_manual", 1420),
    ]


def test_launch_log_ignores_cancelled_match_at_500_0_0_and_keeps_real_forfeit() -> None:
    from src.models import MatchEndedEvent

    parser = LaunchLogParser()

    # 1) Match cancelled before kickoff (not enough players): stays 5:00 (0-0) then ends 0-0
    cancelled_lines = [
        '[0025.00] CheckReservation: Received game server Message.Reservation=((ServerName="EU7-abc",Playlist=11,Region="EU",ReservationID="RES-CANCEL-1"))',
        "[0033.10] DevOnline: Set rich presence to: Doubles in Urban Central (Night) 5:00 (0 - 0) data: Playlist-11",
        "[0055.00] DevOnline: Set rich presence to: Doubles in Urban Central (Night) (0 - 0) data: Playlist-11",
        "[0055.01] Party: Ranked Game Finished",
        "[0065.00] DevNet: Browse: MENU_Main_p?closed?Name=AlexBalastegui",
        "[0065.50] DevOnline: Set rich presence to: Main Menu data: Menu",
    ]
    events = [ev for ln in cancelled_lines for ev in parser.parse_events(ln)]
    assert [e for e in events if isinstance(e, MatchEndedEvent)] == []
    assert parser.pop_pending_cancelled_match() == (11, "RES-CANCEL-1")

    # 2) Real 0-0 forfeit after clock ticked down to 3:30 MUST still emit MatchEndedEvent
    forfeit_lines = [
        '[0120.00] CheckReservation: Received game server Message.Reservation=((ServerName="EU7-def",Playlist=11,Region="EU",ReservationID="RES-FF-00"))',
        "[0128.00] DevOnline: Set rich presence to: Doubles in DFH Stadium 5:00 (0 - 0) data: Playlist-11",
        "[0218.00] DevOnline: Set rich presence to: Doubles in DFH Stadium 3:30 (0 - 0) data: Playlist-11",
        "[0220.00] Party: Ranked Game Finished",
    ]
    ff_events = [ev for ln in forfeit_lines for ev in parser.parse_events(ln)]
    ff_ends = [e for e in ff_events if isinstance(e, MatchEndedEvent)]
    assert len(ff_ends) == 1
    assert ff_ends[0].playlist_id == 11
    assert ff_ends[0].result == "L"
    assert ff_ends[0].score_for == 0
    assert ff_ends[0].score_against == 0


def test_play_again_reservation_does_not_emit_false_match_cancelled_and_ignores_ltm_skill() -> None:
    from src.models import MatchStartedEvent, SkillUpdateEvent

    parser = LaunchLogParser()

    # Non-competitive playlist (e.g. LTM playlist 94) must NOT emit SkillUpdateEvent
    ltm_events = [
        ev
        for ln in (
            "[0010.00] Matchmaking: Pre-divide PartyLeaderMMR: 42.6264",
            "[0010.01] Matchmaking: StartMatchmaking at 2026-12-26 00:10:30 in EU5 for playlists 94 on game server ",
        )
        for ev in parser.parse_events(ln)
    ]
    assert [e for e in ltm_events if isinstance(e, SkillUpdateEvent)] == []

    # Post-match Play Again: CheckReservation for next match arrives BEFORE ClearRankedReconnect
    # of the previous match. Must emit is_reservation=True and MUST NOT emit a false MatchCancelled!
    lines = [
        '[0100.00] CheckReservation: Received game server Message.Reservation=((ServerName="EU7-next",Playlist=13,Region="EU",ReservationID="RES-NEXT-3V3"))',
        "[0102.00] DevOnline: Set rich presence to: Standard in Utopia Coliseum (1 - 3) data: Playlist-13",
        "[0102.01] RankedReconnect: RankedReconnectSave_TA_0.ClearRankedReconnect()",
    ]
    evts = [ev for ln in lines for ev in parser.parse_events(ln)]
    starts = [e for e in evts if isinstance(e, MatchStartedEvent)]
    assert len(starts) == 1
    assert starts[0].is_reservation is True
    assert parser.pop_pending_cancelled_match() is None
