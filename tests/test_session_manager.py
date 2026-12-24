"""Unit tests for SessionManager: streaks, multi-playlist isolation, instant leave, and SQLite."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from src.database import TrackerDatabase
from src.models import MatchEndedEvent, MatchStartedEvent, SkillUpdateEvent
from src.session_manager import SessionManager


class FakeClock:
    """Deterministic UTC clock for testing session timeouts and ordering."""

    def __init__(self, start: datetime | None = None) -> None:
        self.current = start or datetime(2026, 5, 1, 18, 0, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.current

    def advance(self, **kwargs: float) -> datetime:
        self.current = self.current + timedelta(**kwargs)
        return self.current


def test_streaks_winrate_and_net_mmr() -> None:
    clock = FakeClock()
    db = TrackerDatabase(":memory:")
    mgr = SessionManager(db, clock=clock)

    mgr.handle_skill_update(SkillUpdateEvent(playlist_id=11, mmr=1600, timestamp=clock()))

    # Match 1: Loss (-9 -> 1591)
    mgr.handle_match_started(MatchStartedEvent(playlist_id=11, timestamp=clock.advance(minutes=1)))
    mgr.handle_match_ended(
        MatchEndedEvent(playlist_id=11, result="L", score_for=1, score_against=3, timestamp=clock.advance(minutes=5))
    )
    mgr.handle_skill_update(SkillUpdateEvent(playlist_id=11, mmr=1591, timestamp=clock.advance(seconds=3)))

    snap = mgr.get_snapshot()
    pl = snap.playlists[11]
    assert pl.streak_text == "1L"
    assert pl.net_mmr_delta == -9

    # Matches 2, 3, 4: 3 consecutive wins (+9, +9, +9 -> 1618)
    for score_for, next_mmr in ((3, 1600), (4, 1609), (2, 1618)):
        mgr.handle_match_started(MatchStartedEvent(playlist_id=11, timestamp=clock.advance(minutes=1)))
        mgr.handle_match_ended(
            MatchEndedEvent(
                playlist_id=11,
                result="W",
                score_for=score_for,
                score_against=1,
                timestamp=clock.advance(minutes=5),
            )
        )
        mgr.handle_skill_update(SkillUpdateEvent(playlist_id=11, mmr=next_mmr, timestamp=clock.advance(seconds=2)))

    snap = mgr.get_snapshot()
    pl = snap.playlists[11]
    assert pl.start_mmr == 1600
    assert pl.current_mmr == 1618
    assert pl.net_mmr_delta == 18
    assert pl.wins == 3
    assert pl.losses == 1
    assert pl.win_rate == 75.0
    assert pl.streak_type == "W"
    assert pl.streak_count == 3
    assert pl.streak_text == "3W"
    assert pl.mmr_history == [1600, 1591, 1600, 1609, 1618]
    assert snap.total_matches == 4
    db.close()


def test_instant_leave_defers_mmr_and_avoids_false_zero() -> None:
    clock = FakeClock()
    db = TrackerDatabase(":memory:")
    mgr = SessionManager(db, clock=clock)

    mgr.handle_skill_update(SkillUpdateEvent(playlist_id=11, mmr=1615, timestamp=clock()))

    # Player wins 4-2 and instant-leaves before MMR updates.
    mgr.handle_match_started(MatchStartedEvent(playlist_id=11, timestamp=clock.advance(minutes=1)))
    mgr.handle_match_ended(
        MatchEndedEvent(
            playlist_id=11,
            result="W",
            score_for=4,
            score_against=2,
            match_guid="g-instant-1",
            timestamp=clock.advance(minutes=5),
        )
    )

    snap = mgr.get_snapshot()
    assert snap.matches[0].status == "pending"
    assert snap.matches[0].mmr_delta is None
    assert snap.playlists[11].pending_matches == 1

    # Rocket League log repeats stale MMR 1615 in menu: MUST NOT register a false +0!
    mgr.handle_skill_update(SkillUpdateEvent(playlist_id=11, mmr=1615, timestamp=clock.advance(seconds=4)))
    snap = mgr.get_snapshot()
    assert snap.matches[0].status == "pending"
    assert snap.matches[0].mmr_delta is None
    assert snap.playlists[11].pending_matches == 1

    # Next queue search fetches real updated MMR (1625 -> +10).
    mgr.handle_skill_update(SkillUpdateEvent(playlist_id=11, mmr=1625, timestamp=clock.advance(seconds=35)))
    snap = mgr.get_snapshot()
    assert snap.matches[0].status == "reconciled"
    assert snap.matches[0].mmr_before == 1615
    assert snap.matches[0].mmr_after == 1625
    assert snap.matches[0].mmr_delta == 10
    assert snap.playlists[11].pending_matches == 0
    assert snap.playlists[11].current_mmr == 1625
    assert snap.playlists[11].net_mmr_delta == 10
    db.close()


def test_multiple_instant_leaves_same_result_reconcile_cleanly() -> None:
    clock = FakeClock()
    db = TrackerDatabase(":memory:")
    mgr = SessionManager(db, clock=clock)

    mgr.handle_skill_update(SkillUpdateEvent(playlist_id=11, mmr=1600, timestamp=clock()))

    # Two wins with instant leave before MMR arrives (+19 total -> +10 and +9).
    mgr.handle_match_ended(
        MatchEndedEvent(playlist_id=11, result="W", score_for=3, score_against=1, timestamp=clock.advance(minutes=5))
    )
    mgr.handle_match_ended(
        MatchEndedEvent(playlist_id=11, result="W", score_for=2, score_against=0, timestamp=clock.advance(minutes=6))
    )
    assert mgr.get_snapshot().playlists[11].pending_matches == 2

    mgr.handle_skill_update(SkillUpdateEvent(playlist_id=11, mmr=1619, timestamp=clock.advance(seconds=20)))
    snap = mgr.get_snapshot()
    assert snap.playlists[11].pending_matches == 0
    assert snap.matches[0].status == "reconciled"
    assert snap.matches[1].status == "reconciled"
    assert (snap.matches[0].mmr_delta or 0) + (snap.matches[1].mmr_delta or 0) == 19
    assert snap.matches[1].mmr_after == 1619
    db.close()


def test_playlist_isolation_between_2v2_3v3_and_1v1() -> None:
    clock = FakeClock()
    db = TrackerDatabase(":memory:")
    mgr = SessionManager(db, clock=clock)

    # Seed different starting MMRs per playlist.
    mgr.handle_skill_update(SkillUpdateEvent(playlist_id=11, mmr=1620, timestamp=clock()))
    mgr.handle_skill_update(SkillUpdateEvent(playlist_id=13, mmr=1540, timestamp=clock()))
    mgr.handle_skill_update(SkillUpdateEvent(playlist_id=10, mmr=1380, timestamp=clock()))

    # 2v2 Win (+9 -> 1629)
    mgr.handle_match_ended(
        MatchEndedEvent(playlist_id=11, result="W", score_for=3, score_against=2, timestamp=clock.advance(minutes=5))
    )
    mgr.handle_skill_update(SkillUpdateEvent(playlist_id=11, mmr=1629, timestamp=clock.advance(seconds=2)))

    # Switch to 3v3 Loss (-10 -> 1530)
    mgr.handle_match_ended(
        MatchEndedEvent(playlist_id=13, result="L", score_for=0, score_against=2, timestamp=clock.advance(minutes=6))
    )
    mgr.handle_skill_update(SkillUpdateEvent(playlist_id=13, mmr=1530, timestamp=clock.advance(seconds=2)))

    # Switch to 1v1 Win (+11 -> 1391)
    mgr.handle_match_ended(
        MatchEndedEvent(playlist_id=10, result="W", score_for=6, score_against=4, timestamp=clock.advance(minutes=6))
    )
    mgr.handle_skill_update(SkillUpdateEvent(playlist_id=10, mmr=1391, timestamp=clock.advance(seconds=2)))

    snap = mgr.get_snapshot()
    assert snap.total_matches == 3
    assert snap.active_playlist_id == 10  # auto-detected last played

    assert snap.playlists[11].start_mmr == 1620
    assert snap.playlists[11].current_mmr == 1629
    assert snap.playlists[11].net_mmr_delta == 9
    assert snap.playlists[11].streak_text == "1W"

    assert snap.playlists[13].start_mmr == 1540
    assert snap.playlists[13].current_mmr == 1530
    assert snap.playlists[13].net_mmr_delta == -10
    assert snap.playlists[13].streak_text == "1L"

    assert snap.playlists[10].start_mmr == 1380
    assert snap.playlists[10].current_mmr == 1391
    assert snap.playlists[10].net_mmr_delta == 11
    assert snap.playlists[10].streak_text == "1W"
    db.close()


def test_pre_match_end_skill_ordering_is_reconciled() -> None:
    """When Launch.log emits the new MMR just before Stats API sends match_ended."""
    clock = FakeClock()
    db = TrackerDatabase(":memory:")
    mgr = SessionManager(db, clock=clock)

    mgr.handle_skill_update(SkillUpdateEvent(playlist_id=11, mmr=1600, timestamp=clock()))
    mgr.handle_match_started(MatchStartedEvent(playlist_id=11, timestamp=clock.advance(minutes=1)))
    # Skill arrives 2 seconds before MatchEndedEvent.
    mgr.handle_skill_update(SkillUpdateEvent(playlist_id=11, mmr=1609, timestamp=clock.advance(minutes=5)))
    mgr.handle_match_ended(
        MatchEndedEvent(playlist_id=11, result="W", score_for=3, score_against=1, timestamp=clock.advance(seconds=2))
    )

    snap = mgr.get_snapshot()
    assert snap.matches[0].status == "reconciled"
    assert snap.matches[0].mmr_before == 1600
    assert snap.matches[0].mmr_after == 1609
    assert snap.matches[0].mmr_delta == 9
    db.close()


def test_auto_new_session_after_three_hours_and_persistence(tmp_path: Path) -> None:
    db_file = tmp_path / "tracker.db"
    clock = FakeClock()
    db = TrackerDatabase(db_file)
    mgr = SessionManager(db, session_timeout_hours=3.0, clock=clock)

    first_session_id = mgr.get_snapshot().session_id
    mgr.handle_skill_update(SkillUpdateEvent(playlist_id=11, mmr=1610, timestamp=clock()))
    mgr.handle_match_ended(
        MatchEndedEvent(playlist_id=11, result="W", score_for=3, score_against=0, timestamp=clock.advance(minutes=5))
    )
    mgr.handle_skill_update(SkillUpdateEvent(playlist_id=11, mmr=1619, timestamp=clock.advance(seconds=2)))
    db.close()

    # Reopen within 1 hour -> restores existing session from SQLite.
    clock.advance(hours=1)
    db2 = TrackerDatabase(db_file)
    mgr2 = SessionManager(db2, session_timeout_hours=3.0, clock=clock)
    restored = mgr2.get_snapshot()
    assert restored.session_id == first_session_id
    assert restored.total_matches == 1
    assert restored.playlists[11].start_mmr == 1610
    assert restored.playlists[11].current_mmr == 1619

    # Manual new session carries over current MMR as new start_mmr.
    manual = mgr2.start_new_session(clock.advance(minutes=10))
    assert manual.session_id != first_session_id
    assert manual.total_matches == 0
    assert manual.playlists[11].start_mmr == 1619
    assert manual.playlists[11].current_mmr == 1619
    assert manual.playlists[11].net_mmr_delta == 0

    # Jump >3 hours -> automatic new session on next activity.
    session_before_gap = manual.session_id
    clock.advance(hours=3, minutes=5)
    mgr2.handle_skill_update(SkillUpdateEvent(playlist_id=11, mmr=1630, timestamp=clock()))
    after_gap = mgr2.get_snapshot()
    assert after_gap.session_id != session_before_gap
    assert after_gap.playlists[11].start_mmr == 1630
    assert after_gap.playlists[11].net_mmr_delta == 0
    db2.close()


def test_game_launch_new_session_and_f10_restore_before_first_match(tmp_path: Path) -> None:
    db_file = tmp_path / "restore.db"
    clock = FakeClock()
    db = TrackerDatabase(db_file)
    mgr = SessionManager(db, clock=clock)

    # First RL launch: play 2 matches (1 MVP) and close RL.
    mgr.on_game_launched(clock())
    session1_id = mgr.get_snapshot().session_id
    assert mgr.can_restore_previous is False

    mgr.handle_skill_update(SkillUpdateEvent(playlist_id=11, mmr=1600, timestamp=clock.advance(seconds=2)))
    mgr.handle_match_started(MatchStartedEvent(playlist_id=11, timestamp=clock.advance(minutes=1)))
    mgr.handle_match_ended(
        MatchEndedEvent(
            playlist_id=11,
            result="W",
            score_for=3,
            score_against=1,
            is_mvp=True,
            timestamp=clock.advance(minutes=5),
        )
    )
    mgr.handle_skill_update(SkillUpdateEvent(playlist_id=11, mmr=1609, timestamp=clock.advance(seconds=3)))
    mgr.on_game_closed(clock.advance(minutes=1))

    # Accidental close -> reopen RL: starts a fresh session, F10 restore IS available.
    mgr.on_game_launched(clock.advance(seconds=20))
    session2_id = mgr.get_snapshot().session_id
    assert session2_id != session1_id
    assert mgr.get_snapshot().total_matches == 0
    assert mgr.can_restore_previous is True
    assert mgr.get_snapshot().can_restore_previous is True

    # Press F10 before starting 1st match -> restores session 1 with its MVP and history!
    assert mgr.restore_previous_session(clock.advance(seconds=5)) is True
    restored = mgr.get_snapshot()
    assert restored.session_id == session1_id
    assert restored.total_matches == 1
    assert restored.total_mvps == 1
    assert restored.playlists[11].mvps == 1
    assert restored.matches[0].is_mvp is True
    assert restored.can_restore_previous is False

    # Close and reopen RL again: now start 1st match -> F10 must be locked out permanently!
    mgr.on_game_closed(clock.advance(minutes=2))
    mgr.on_game_launched(clock.advance(minutes=1))
    assert mgr.can_restore_previous is True
    mgr.handle_match_started(MatchStartedEvent(playlist_id=11, timestamp=clock.advance(minutes=1)))
    assert mgr.can_restore_previous is False
    assert mgr.restore_previous_session(clock.advance(seconds=2)) is False

    # Verify long-term mmr_history table recorded MMR progression in SQLite.
    history = db.get_mmr_history(playlist_id=11)
    assert [row["mmr"] for row in history] == [1600, 1609]
    db.close()


def test_closing_empty_session_preserves_previous_restorable_session() -> None:
    clock = FakeClock()
    db = TrackerDatabase(":memory:")
    mgr = SessionManager(db, clock=clock)

    # Play 1 match in session 1 and close RL.
    mgr.on_game_launched(clock())
    session1_id = mgr.get_snapshot().session_id
    mgr.handle_match_ended(
        MatchEndedEvent(playlist_id=11, result="W", score_for=2, score_against=0, timestamp=clock.advance(minutes=5))
    )
    mgr.on_game_closed(clock.advance(minutes=1))

    # Open RL without playing anything and close it immediately.
    mgr.on_game_launched(clock.advance(minutes=1))
    mgr.on_game_closed(clock.advance(seconds=30))

    # Open RL again -> session 1 must STILL be restorable via F10!
    mgr.on_game_launched(clock.advance(seconds=30))
    assert mgr.can_restore_previous is True
    assert mgr.restore_previous_session(clock.advance(seconds=5)) is True
    assert mgr.get_snapshot().session_id == session1_id
    db.close()


def test_play_again_mmr_before_match_end_and_rich_presence_fallback() -> None:
    """Reproduces the exact real Rocket League timeline observed across 3 matches."""
    from src.models import LiveScoreEvent

    clock = FakeClock()
    db = TrackerDatabase(":memory:")
    mgr = SessionManager(db, clock=clock)
    mgr.on_game_launched(clock())

    # Queue Match 1: PartyLeaderMMR = 71.7221 -> 1534
    mgr.handle_skill_update(SkillUpdateEvent(playlist_id=11, mmr=1534, mu=71.7221, timestamp=clock.advance(seconds=30)))

    # During Match 1: Rich Presence reports 0-3
    mgr.handle_live_score_update(LiveScoreEvent(playlist_id=11, score_for=0, score_against=3, timestamp=clock.advance(minutes=5)))

    # Player hits Play Again -> StartMatchmaking logs 1518 2s BEFORE StatsAPI sends MatchEnded(0-0)!
    mgr.handle_skill_update(SkillUpdateEvent(playlist_id=11, mmr=1518, mu=70.9005, timestamp=clock.advance(seconds=15)))
    mgr.handle_match_ended(MatchEndedEvent(playlist_id=11, result="L", score_for=0, score_against=0, timestamp=clock.advance(seconds=2)))

    # Match 2: Rich Presence 0-3, Play Again logs 1502 5s before MatchEnded(0-0)
    mgr.handle_live_score_update(LiveScoreEvent(playlist_id=11, score_for=0, score_against=3, timestamp=clock.advance(minutes=3)))
    mgr.handle_skill_update(SkillUpdateEvent(playlist_id=11, mmr=1502, mu=70.1094, timestamp=clock.advance(seconds=10)))
    mgr.handle_match_ended(MatchEndedEvent(playlist_id=11, result="L", score_for=0, score_against=0, timestamp=clock.advance(seconds=5)))

    # Match 3: Rich Presence 4-5, player exits without queuing Match 4 -> pending
    mgr.handle_live_score_update(LiveScoreEvent(playlist_id=11, score_for=4, score_against=5, timestamp=clock.advance(minutes=5)))
    mgr.handle_match_ended(MatchEndedEvent(playlist_id=11, result="L", score_for=0, score_against=0, timestamp=clock.advance(seconds=8)))

    snap = mgr.get_snapshot()
    pl = snap.playlists[11]
    assert pl.start_mmr == 1534
    assert pl.current_mmr == 1502
    assert pl.net_mmr_delta == -32
    assert pl.losses == 3
    assert pl.streak_text == "3L"

    assert snap.matches[0].score_text == "0-3"
    assert snap.matches[0].mmr_delta == -16
    assert snap.matches[0].status == "reconciled"

    assert snap.matches[1].score_text == "0-3"
    assert snap.matches[1].mmr_delta == -16
    assert snap.matches[1].status == "reconciled"

    assert snap.matches[2].score_text == "4-5"
    assert snap.matches[2].mmr_delta is None
    assert snap.matches[2].status == "pending"
    db.close()


def test_dedup_merge_final_score_upgrade_and_forfeit_mmr_split() -> None:
    """Verify StatsAPI+Launch.log dedup, late 4-0 score upgrade, MVP update, and 2-loss -31 split."""
    from src.models import LiveScoreEvent

    clock = FakeClock()
    db = TrackerDatabase(":memory:")
    mgr = SessionManager(db, clock=clock)
    mgr.on_game_launched(clock())
    mgr.handle_skill_update(SkillUpdateEvent(playlist_id=11, mmr=1487, timestamp=clock.advance(seconds=10)))

    # 1) Early forfeit match (Champions Field 2-4 L) caught by Launch.log -> pending, stale 1487 ignored
    mgr.handle_match_ended(MatchEndedEvent(playlist_id=11, result="L", score_for=2, score_against=4, timestamp=clock.advance(minutes=5)))
    mgr.handle_skill_update(SkillUpdateEvent(playlist_id=11, mmr=1487, timestamp=clock.advance(seconds=6)))
    assert mgr.get_snapshot().playlists[11].pending_matches == 1

    # 2) Next match (Farmstead 1-3 L): BOTH Launch.log and StatsAPI report end within 5s -> merged into 1 match!
    mgr.handle_match_ended(MatchEndedEvent(playlist_id=11, result="L", score_for=1, score_against=3, timestamp=clock.advance(minutes=5)))
    mgr.handle_match_ended(MatchEndedEvent(playlist_id=11, result="L", score_for=0, score_against=0, timestamp=clock.advance(seconds=5)))
    assert mgr.get_snapshot().total_matches == 2
    assert mgr.get_snapshot().playlists[11].pending_matches == 2

    # Next queue emits 1456 (-31 total) -> splits cleanly into -16 and -15 across the 2 losses!
    mgr.handle_skill_update(SkillUpdateEvent(playlist_id=11, mmr=1456, timestamp=clock.advance(seconds=15)))
    snap = mgr.get_snapshot()
    assert snap.matches[0].mmr_delta == -16
    assert snap.matches[1].mmr_delta == -15
    assert snap.matches[1].mmr_after == 1456

    # 3) Won match arrives with stale 2-0 score, then post-match Rich Presence upgrades to 4-0
    #    and skill update reconciles MMR (+15 -> 1471) + MVP!
    mgr.handle_match_ended(MatchEndedEvent(playlist_id=11, result="W", score_for=2, score_against=0, timestamp=clock.advance(minutes=6)))
    mgr.handle_live_score_update(LiveScoreEvent(playlist_id=11, score_for=4, score_against=0, is_final=True, timestamp=clock.advance(seconds=8)))
    mgr.mark_latest_match_mvp(11, True)
    mgr.handle_skill_update(SkillUpdateEvent(playlist_id=11, mmr=1471, source="api", timestamp=clock.advance(seconds=1)))

    final_snap = mgr.get_snapshot()
    assert final_snap.total_matches == 3
    m3 = final_snap.matches[2]
    assert m3.score_text == "4-0"
    assert m3.is_mvp is True
    assert m3.mmr_delta == 15
    assert m3.mmr_after == 1471
    assert m3.status == "reconciled"
    db.close()


def test_free_play_phantom_ignored_and_observed_delta_reconstructs_start_mmr() -> None:
    """Leaving Free Play must NOT record a 0-0 match; observed delta on 1st match reconstructs start_mmr."""
    clock = FakeClock()
    db = TrackerDatabase(":memory:")
    mgr = SessionManager(db, clock=clock)
    mgr.on_game_launched(clock())

    # Player sits in Free Play, then leaves Free Play to join 3v3 -> phantom 0-0 must be ignored!
    mgr.set_in_training(True)
    mgr.handle_match_ended(
        MatchEndedEvent(playlist_id=13, result="L", score_for=0, score_against=0, match_guid=None, timestamp=clock.advance(minutes=2))
    )
    assert mgr.get_snapshot().total_matches == 0

    # Real 3v3 Match #1 ends (0-1 L) with no prior start_mmr.
    mgr.set_in_training(False)
    mgr.handle_match_started(MatchStartedEvent(playlist_id=13, match_guid="3v3-g1", timestamp=clock.advance(seconds=10)))
    mgr.handle_match_ended(
        MatchEndedEvent(playlist_id=13, result="L", score_for=0, score_against=1, match_guid="3v3-g1", timestamp=clock.advance(minutes=5))
    )
    # Skill update with observed delta `-16 -> 1139` infers start_mmr = 1155 automatically!
    mgr.handle_skill_update(
        SkillUpdateEvent(playlist_id=13, mmr=1139, observed_delta=-16, source="api", timestamp=clock.advance(seconds=8))
    )

    # Switch to 2v2 Match #1 (3-2 W) -> observed delta `+15 -> 1471` infers start_mmr = 1456!
    mgr.handle_match_started(MatchStartedEvent(playlist_id=11, match_guid="2v2-g1", timestamp=clock.advance(minutes=1)))
    mgr.handle_match_ended(
        MatchEndedEvent(playlist_id=11, result="W", score_for=3, score_against=2, match_guid="2v2-g1", timestamp=clock.advance(minutes=5))
    )
    mgr.handle_skill_update(
        SkillUpdateEvent(playlist_id=11, mmr=1471, observed_delta=15, source="api", timestamp=clock.advance(seconds=8))
    )

    snap = mgr.get_snapshot()
    assert snap.total_matches == 2
    assert snap.playlists[13].start_mmr == 1155
    assert snap.playlists[13].current_mmr == 1139
    assert snap.playlists[13].net_mmr_delta == -16
    assert snap.playlists[11].start_mmr == 1456
    assert snap.playlists[11].current_mmr == 1471
    assert snap.playlists[11].net_mmr_delta == 15
    assert snap.matches[0].mmr_delta == -16
    assert snap.matches[1].mmr_delta == 15
    db.close()


def test_pending_match_shows_estimated_mmr_until_confirmed_and_keeps_db_exact() -> None:
    """Pending matches expose an in-memory ≈ estimate that snaps to exact MMR on confirmation."""
    clock = FakeClock()
    db = TrackerDatabase(":memory:")
    mgr = SessionManager(db, clock=clock)
    mgr.on_game_launched(clock())
    mgr.handle_skill_update(SkillUpdateEvent(playlist_id=11, mmr=1400, timestamp=clock.advance(seconds=5)))

    # Match #1 ends (Win) -> pending with default ≈+10 estimate (1410)
    mgr.handle_match_ended(
        MatchEndedEvent(playlist_id=11, result="W", score_for=3, score_against=1, timestamp=clock.advance(minutes=5))
    )
    snap1 = mgr.get_snapshot()
    pl1 = snap1.playlists[11]
    assert pl1.pending_matches == 1
    assert pl1.current_mmr == 1400  # Confirmed MMR untouched
    assert pl1.estimated_mmr == 1410
    assert pl1.estimated_net_delta == 10
    assert snap1.matches[0].estimated_mmr_delta == 10
    assert snap1.matches[0].mmr_delta is None

    # DB must stay strictly exact (no estimated delta written to SQLite)
    db_matches = db.get_session_matches(snap1.session_id)
    assert db_matches[0].mmr_delta is None
    assert db_matches[0].status == "pending"

    # Real MMR arrives (+12 -> 1412) -> estimate clears, exact delta persists
    mgr.handle_skill_update(
        SkillUpdateEvent(playlist_id=11, mmr=1412, source="scoreboard_ocr", timestamp=clock.advance(seconds=7))
    )
    snap2 = mgr.get_snapshot()
    pl2 = snap2.playlists[11]
    assert pl2.pending_matches == 0
    assert pl2.current_mmr == 1412
    assert pl2.estimated_mmr is None
    assert pl2.estimated_net_delta is None
    assert snap2.matches[0].mmr_delta == 12
    assert snap2.matches[0].estimated_mmr_delta is None

    # Match #2 ends (Loss) -> dynamically estimates using recent session average (-12 -> ≈1400)
    mgr.handle_match_ended(
        MatchEndedEvent(playlist_id=11, result="L", score_for=1, score_against=2, timestamp=clock.advance(minutes=5))
    )
    snap3 = mgr.get_snapshot()
    pl3 = snap3.playlists[11]
    assert pl3.pending_matches == 1
    assert pl3.current_mmr == 1412
    assert pl3.estimated_mmr == 1400
    assert pl3.estimated_net_delta == 0
    assert snap3.matches[1].estimated_mmr_delta == -12
    db.close()


def test_mixed_loss_and_win_refined_retroactively_by_scoreboard_delta() -> None:
    """Reproduces 02:07 real session: #2 L (instant-leave) + #3 W (4-3) -> exact -12 and +11."""
    clock = FakeClock()
    db = TrackerDatabase(":memory:")
    mgr = SessionManager(db, clock=clock)
    mgr.on_game_launched(clock())
    mgr.handle_skill_update(SkillUpdateEvent(playlist_id=11, mmr=1450, timestamp=clock.advance(seconds=5)))

    # Match #1 (L 2-6 instant leave): Launch.log emits stale 1450 -> stays pending
    mgr.handle_match_ended(MatchEndedEvent(playlist_id=11, result="L", score_for=2, score_against=6, timestamp=clock.advance(minutes=5)))
    mgr.handle_skill_update(SkillUpdateEvent(playlist_id=11, mmr=1450, timestamp=clock.advance(seconds=10)))
    assert mgr.get_snapshot().playlists[11].pending_matches == 1

    # Match #2 (W 4-3): Launch.log Play Again arrives first with net 1449 (-1 across both matches)
    mgr.handle_match_ended(MatchEndedEvent(playlist_id=11, result="W", score_for=4, score_against=3, timestamp=clock.advance(minutes=6)))
    mgr.handle_skill_update(SkillUpdateEvent(playlist_id=11, mmr=1449, source="launch_log", timestamp=clock.advance(seconds=8)))

    # 5 seconds later, Scoreboard OCR confirms exact '+11 1449' -> refines BOTH matches cleanly!
    mgr.handle_skill_update(
        SkillUpdateEvent(playlist_id=11, mmr=1449, observed_delta=11, source="scoreboard_ocr", timestamp=clock.advance(seconds=5))
    )

    snap = mgr.get_snapshot()
    assert snap.matches[0].mmr_before == 1450
    assert snap.matches[0].mmr_after == 1438
    assert snap.matches[0].mmr_delta == -12
    assert snap.matches[1].mmr_before == 1438
    assert snap.matches[1].mmr_after == 1449
    assert snap.matches[1].mmr_delta == 11

    # Also persisted cleanly in SQLite
    db_matches = db.get_session_matches(snap.session_id)
    assert [m.mmr_delta for m in db_matches] == [-12, 11]
    db.close()


def test_stale_startup_seed_replaced_before_first_match_and_3_loss_ocr_split() -> None:
    """Reproduces 11:13-11:33 session: stale 1438 seed -> true 1427 start -> 3L to 1396 (-31, not -42)."""
    clock = FakeClock()
    db = TrackerDatabase(":memory:")
    mgr = SessionManager(db, clock=clock)
    mgr.on_game_launched(clock())

    # 1) Un-rotated Launch.log from previous night seeds stale 1438
    mgr.handle_skill_update(
        SkillUpdateEvent(playlist_id=11, mmr=1438, source="launch_log_seed", timestamp=clock.advance(seconds=1))
    )
    # 2) Player queues Match #1 (0 matches played, not in match): true starting MMR is 1427!
    mgr.handle_skill_update(
        SkillUpdateEvent(playlist_id=11, mmr=1427, source="launch_log", timestamp=clock.advance(seconds=20))
    )

    # 3) Three consecutive losses (first two leave early -> pending), then Match #3 OCR reads -10 -> 1396
    for score in ((3, 4), (0, 4), (3, 5)):
        mgr.handle_match_started(MatchStartedEvent(playlist_id=11, timestamp=clock.advance(seconds=15)))
        mgr.handle_match_ended(
            MatchEndedEvent(playlist_id=11, result="L", score_for=score[0], score_against=score[1], timestamp=clock.advance(minutes=5))
        )

    mgr.handle_skill_update(
        SkillUpdateEvent(playlist_id=11, mmr=1396, observed_delta=-10, source="scoreboard_ocr", timestamp=clock.advance(seconds=16))
    )

    snap = mgr.get_snapshot()
    pl = snap.playlists[11]
    assert pl.start_mmr == 1427
    assert pl.current_mmr == 1396
    assert pl.net_mmr_delta == -31  # NOT -42!
    assert [m.mmr_delta for m in snap.matches] == [-11, -10, -10]
    assert snap.matches[2].mmr_before == 1406
    assert snap.matches[2].mmr_after == 1396
    db.close()


def test_searching_first_match_immediately_updates_playlist_and_mmr_on_overlay() -> None:
    """Queuing Match #1 in any playlist (e.g. 3v3 or 2v2) updates active playlist & MMR immediately."""
    clock = FakeClock()
    db = TrackerDatabase(":memory:")
    mgr = SessionManager(db, default_playlist_id=11, auto_detect_playlist=True, clock=clock)
    mgr.on_game_launched(clock())

    # Before searching: default 2v2 has no MMR yet
    initial = mgr.get_snapshot()
    assert initial.active_playlist_id == 11
    assert initial.active_playlist.current_mmr is None

    # Player searches 1st match in 3v3 (1120 MMR) -> overlay switches to 3v3 & shows 1120 immediately!
    snap_3v3 = mgr.handle_skill_update(
        SkillUpdateEvent(playlist_id=13, mmr=1120, source="launch_log", timestamp=clock.advance(seconds=15))
    )
    assert snap_3v3.active_playlist_id == 13
    assert snap_3v3.active_playlist.start_mmr == 1120
    assert snap_3v3.active_playlist.current_mmr == 1120
    assert snap_3v3.active_playlist.net_mmr_delta == 0

    # Player cancels and searches 2v2 (1396 MMR) -> overlay switches to 2v2 & shows 1396 immediately!
    snap_2v2 = mgr.handle_skill_update(
        SkillUpdateEvent(playlist_id=11, mmr=1396, source="launch_log", timestamp=clock.advance(seconds=10))
    )
    assert snap_2v2.active_playlist_id == 11
    assert snap_2v2.active_playlist.start_mmr == 1396
    assert snap_2v2.active_playlist.current_mmr == 1396
    db.close()


def test_estimated_mmr_uses_last_5_matches_across_sessions_per_playlist() -> None:
    """Estimate averages the last 5 reconciled matches of the same playlist (even from prior sessions), default ±10."""
    clock = FakeClock()
    db = TrackerDatabase(":memory:")
    mgr = SessionManager(db, default_playlist_id=11, clock=clock)
    mgr.on_game_launched(clock())

    # Session 1: play 6 matches in 2v2 with deltas [+20, +11, -12, +11, -12, +14]
    # Last 5 magnitudes are [11, 12, 11, 12, 14] -> avg = 60 / 5 = 12 (the older +20 must be ignored).
    mmr = 1400
    mgr.handle_skill_update(SkillUpdateEvent(playlist_id=11, mmr=mmr, timestamp=clock.advance(seconds=5)))
    for delta in (20, 11, -12, 11, -12, 14):
        result = "W" if delta > 0 else "L"
        mmr += delta
        mgr.handle_match_started(MatchStartedEvent(playlist_id=11, timestamp=clock.advance(seconds=10)))
        mgr.handle_match_ended(
            MatchEndedEvent(
                playlist_id=11,
                result=result,
                score_for=3 if result == "W" else 1,
                score_against=1 if result == "W" else 3,
                timestamp=clock.advance(minutes=5),
            )
        )
        mgr.handle_skill_update(SkillUpdateEvent(playlist_id=11, mmr=mmr, timestamp=clock.advance(seconds=5)))

    # Session 2 (next day): RL relaunches -> new session
    mgr.on_game_closed(clock.advance(minutes=5))
    mgr.on_game_launched(clock.advance(hours=10))
    mgr.handle_skill_update(SkillUpdateEvent(playlist_id=11, mmr=mmr, timestamp=clock.advance(seconds=5)))

    # Pending Loss in 2v2 must use last-5 average from Session 1 (-12), NOT default -10
    mgr.handle_match_started(MatchStartedEvent(playlist_id=11, timestamp=clock.advance(seconds=10)))
    mgr.handle_match_ended(
        MatchEndedEvent(playlist_id=11, result="L", score_for=1, score_against=3, timestamp=clock.advance(minutes=5))
    )
    snap_2v2 = mgr.get_snapshot()
    assert snap_2v2.playlists[11].estimated_mmr == mmr - 12
    assert snap_2v2.matches[-1].estimated_mmr_delta == -12

    # Pending Win in 3v3 (no prior 3v3 history) must use default +10, NOT 2v2's 12
    mgr.handle_skill_update(SkillUpdateEvent(playlist_id=13, mmr=1150, timestamp=clock.advance(seconds=10)))
    mgr.handle_match_started(MatchStartedEvent(playlist_id=13, timestamp=clock.advance(seconds=10)))
    mgr.handle_match_ended(
        MatchEndedEvent(playlist_id=13, result="W", score_for=2, score_against=0, timestamp=clock.advance(minutes=5))
    )
    snap_3v3 = mgr.get_snapshot()
    assert snap_3v3.playlists[13].estimated_mmr == 1160
    assert snap_3v3.matches[-1].estimated_mmr_delta == 10

    # Reconcile 2v2 Match #1 with -17 -> new last 5 for 2v2 = [12, 11, 12, 14, 17] -> avg = 13.2 -> 13
    mmr -= 17
    mgr.handle_skill_update(SkillUpdateEvent(playlist_id=11, mmr=mmr, timestamp=clock.advance(seconds=10)))
    mgr.handle_match_started(MatchStartedEvent(playlist_id=11, timestamp=clock.advance(seconds=10)))
    mgr.handle_match_ended(
        MatchEndedEvent(playlist_id=11, result="W", score_for=4, score_against=2, timestamp=clock.advance(minutes=5))
    )
    snap_2v2_next = mgr.get_snapshot()
    assert snap_2v2_next.playlists[11].estimated_mmr == mmr + 13
    assert snap_2v2_next.matches[-1].estimated_mmr_delta == 13
    db.close()


def test_abandoned_loss_followed_by_win_reconciles_net_zero_mmr_without_ocr(tmp_path: Path) -> None:
    """Reproduce exact real-world flow: W (+14 -> 912), then abandoned L (delayed settle),
    stale launch_log 912 ignored, then W (5-1), then PsyNet/Log confirms 912 (net 0 across L+W)."""
    clock = FakeClock(datetime(2026, 12, 18, 16, 38, 0, tzinfo=timezone.utc))
    db = TrackerDatabase(tmp_path / "abandoned_net_zero.db")
    mgr = SessionManager(db, clock=clock)

    # Match 1: W 3-1 (898 -> 912, +14)
    mgr.handle_skill_update(SkillUpdateEvent(playlist_id=11, mmr=898, timestamp=clock.advance(seconds=5)))
    mgr.handle_match_started(MatchStartedEvent(playlist_id=11, match_guid="m1", timestamp=clock.advance(seconds=5)))
    mgr.handle_match_ended(
        MatchEndedEvent(playlist_id=11, result="W", score_for=3, score_against=1, is_mvp=True, match_guid="m1", timestamp=clock.advance(minutes=5))
    )
    mgr.handle_skill_update(SkillUpdateEvent(playlist_id=11, mmr=912, source="launch_log", timestamp=clock.advance(seconds=8)))

    # Match 2: Abandoned loss via MatchDestroyed (1-4, pending)
    mgr.handle_match_started(MatchStartedEvent(playlist_id=11, match_guid="m2", timestamp=clock.advance(seconds=10)))
    mgr.handle_match_ended(
        MatchEndedEvent(playlist_id=11, result="L", score_for=1, score_against=4, match_guid="m2", timestamp=clock.advance(minutes=6))
    )
    # Stale launch_log still reports 912 when queueing Match 3 -> MUST stay pending (single L != +0)
    snap_after_stale = mgr.handle_skill_update(
        SkillUpdateEvent(playlist_id=11, mmr=912, source="launch_log", timestamp=clock.advance(seconds=28))
    )
    assert snap_after_stale.playlists[11].pending_matches == 1
    assert snap_after_stale.playlists[11].wins == 1
    assert snap_after_stale.playlists[11].losses == 1

    # Match 3: W 5-1 (pending alongside Match 2 L -> mixed L + W)
    mgr.handle_match_started(MatchStartedEvent(playlist_id=11, match_guid="m3", timestamp=clock.advance(seconds=10)))
    mgr.handle_match_ended(
        MatchEndedEvent(playlist_id=11, result="W", score_for=5, score_against=1, match_guid="m3", timestamp=clock.advance(minutes=4))
    )
    # Post-match PsyNet bridge (or next Launch.log) confirms MMR is still 912 (net 0 across L + W)
    snap_final = mgr.handle_skill_update(
        SkillUpdateEvent(playlist_id=11, mmr=912, source="psynet_bridge", timestamp=clock.advance(seconds=15))
    )
    pl = snap_final.playlists[11]
    assert pl.wins == 2
    assert pl.losses == 1
    assert pl.pending_matches == 0
    assert pl.current_mmr == 912
    assert pl.net_mmr_delta == 14
    assert all(m.status == "reconciled" for m in snap_final.matches)
    # Match #2 (L) and Match #3 (W) must have realistic opposite deltas summing to 0 (not None / +0)
    assert snap_final.matches[1].mmr_delta is not None and snap_final.matches[1].mmr_delta < 0
    assert snap_final.matches[2].mmr_delta is not None and snap_final.matches[2].mmr_delta > 0
    assert (snap_final.matches[1].mmr_delta + snap_final.matches[2].mmr_delta) == 0
    db.close()


def test_two_pending_losses_then_win_distributes_realistic_deltas_exact_sum(tmp_path: Path) -> None:
    """Reproduce exact 2026-12-20 session: 1388 -> #1 L (OT leave), #2 L (rage quit),
    #3 W (3-1), then Launch.log reports 1378 (-10 net). Win MUST get positive MMR,
    losses negative MMR, continuous chain, and exact sum == -10."""
    clock = FakeClock(datetime(2026, 12, 20, 0, 5, 0, tzinfo=timezone.utc))
    db = TrackerDatabase(tmp_path / "two_l_one_w.db")
    mgr = SessionManager(db, clock=clock)

    mgr.handle_skill_update(SkillUpdateEvent(playlist_id=11, mmr=1388, timestamp=clock.advance(seconds=5)))
    # #1 L 3-4 (pending)
    mgr.handle_match_started(MatchStartedEvent(playlist_id=11, match_guid="g1", timestamp=clock.advance(seconds=10)))
    mgr.handle_match_ended(
        MatchEndedEvent(playlist_id=11, result="L", score_for=3, score_against=4, match_guid="g1", timestamp=clock.advance(minutes=7))
    )
    # #2 L 1-3 (pending)
    mgr.handle_match_started(MatchStartedEvent(playlist_id=11, match_guid="g2", timestamp=clock.advance(seconds=20)))
    mgr.handle_match_ended(
        MatchEndedEvent(playlist_id=11, result="L", score_for=1, score_against=3, match_guid="g2", timestamp=clock.advance(minutes=2))
    )
    # #3 W 3-1 (pending)
    mgr.handle_match_started(MatchStartedEvent(playlist_id=11, match_guid="g3", timestamp=clock.advance(seconds=20)))
    mgr.handle_match_ended(
        MatchEndedEvent(playlist_id=11, result="W", score_for=3, score_against=1, match_guid="g3", timestamp=clock.advance(minutes=6))
    )

    # Launch.log confirms 1378 (net -10 across L, L, W)
    snap = mgr.handle_skill_update(
        SkillUpdateEvent(playlist_id=11, mmr=1378, source="launch_log", timestamp=clock.advance(seconds=8))
    )
    m1, m2, m3 = snap.matches
    assert m1.mmr_delta == -10 and m1.mmr_before == 1388 and m1.mmr_after == 1378
    assert m2.mmr_delta == -10 and m2.mmr_before == 1378 and m2.mmr_after == 1368
    assert m3.mmr_delta == 10 and m3.mmr_before == 1368 and m3.mmr_after == 1378
    assert (m1.mmr_delta + m2.mmr_delta + m3.mmr_delta) == -10
    assert snap.playlists[11].current_mmr == 1378
    assert snap.playlists[11].pending_matches == 0
    db.close()


def test_stale_launch_log_rollback_after_bridge_reconciliation_is_ignored(tmp_path: Path) -> None:
    """Reproduce 2026-12-20 11:07 bug: after early-leave L is reconciled by PsyNet Bridge (1378->1369),
    queuing Match #2 logs stale cached PartyLeaderMMR=1378 in Launch.log. That stale reading MUST be
    ignored so current MMR stays 1369, F8 sparkline has no fake green jump, Match #2 W estimates ~0
    net (not +9), and Bridge's real 1378 reconciles Match #2 as +9 (1369->1378)."""
    clock = FakeClock(datetime(2026, 12, 20, 9, 58, 0, tzinfo=timezone.utc))
    db = TrackerDatabase(tmp_path / "stale_launch_log.db")
    mgr = SessionManager(db, clock=clock)

    # Startup PsyNet Bridge seed: 1378
    mgr.handle_skill_update(
        SkillUpdateEvent(playlist_id=11, mmr=1378, mu=63.8869, source="psynet_bridge_init", timestamp=clock.advance(seconds=5))
    )

    # Match #1: L 3-6 (early leave) -> reconciled 6s later by PsyNet Bridge to 1369 (-9)
    mgr.handle_match_started(MatchStartedEvent(playlist_id=11, match_guid="m1", timestamp=clock.advance(minutes=1)))
    mgr.handle_match_ended(
        MatchEndedEvent(playlist_id=11, result="L", score_for=3, score_against=6, match_guid="m1", timestamp=clock.advance(minutes=7))
    )
    snap1 = mgr.handle_skill_update(
        SkillUpdateEvent(playlist_id=11, mmr=1369, mu=63.4381, source="psynet_bridge", timestamp=clock.advance(seconds=6))
    )
    assert snap1.playlists[11].current_mmr == 1369
    assert snap1.matches[0].mmr_delta == -9

    # 17s later: user queues Match #2 -> Launch.log logs stale cached 1378 (mu=63.8869)!
    snap_stale = mgr.handle_skill_update(
        SkillUpdateEvent(playlist_id=11, mmr=1378, mu=63.8869, source="launch_log", timestamp=clock.advance(seconds=17))
    )
    assert snap_stale.playlists[11].current_mmr == 1369
    assert snap_stale.playlists[11].mmr_history == [1378, 1369]  # NO fake green jump back to 1378!

    # Match #2: W 3-0 (pending) -> estimate must be ~1378 (net ~0), NOT 1387 (+9)!
    mgr.handle_match_started(MatchStartedEvent(playlist_id=11, match_guid="m2", timestamp=clock.advance(seconds=1)))
    snap_m2_pending = mgr.handle_match_ended(
        MatchEndedEvent(playlist_id=11, result="W", score_for=3, score_against=0, match_guid="m2", is_mvp=True, timestamp=clock.advance(minutes=5))
    )
    pl2 = snap_m2_pending.playlists[11]
    assert pl2.wins == 1 and pl2.losses == 1
    assert pl2.current_mmr == 1369
    assert pl2.estimated_mmr == 1378
    assert pl2.estimated_net_delta == 0

    # PsyNet Bridge returns real 1378 -> reconciles Match #2 cleanly as 1369 -> 1378 (+9)!
    snap_m2_done = mgr.handle_skill_update(
        SkillUpdateEvent(playlist_id=11, mmr=1378, mu=63.8857, source="psynet_bridge", timestamp=clock.advance(seconds=20))
    )
    assert snap_m2_done.playlists[11].pending_matches == 0
    assert snap_m2_done.playlists[11].current_mmr == 1378
    assert snap_m2_done.playlists[11].net_mmr_delta == 0
    assert snap_m2_done.matches[1].mmr_before == 1369
    assert snap_m2_done.matches[1].mmr_after == 1378
    assert snap_m2_done.matches[1].mmr_delta == 9
    db.close()


def test_cancelled_match_leaves_zero_trace_and_preserves_restore(tmp_path: Path) -> None:
    """A cancelled match (not enough players) must not record any match, encounter,
    or pending state, must suppress stray 0-0 fallbacks, and must keep F10 restore intact."""
    clock = FakeClock(datetime(2026, 12, 24, 15, 0, 0, tzinfo=timezone.utc))
    db = TrackerDatabase(tmp_path / "cancelled.db")
    try:
        # Prior session with 1 match so F10 restore is initially available on relaunch.
        mgr = SessionManager(db, clock=clock, start_new_on_init=True)
        mgr.handle_skill_update(SkillUpdateEvent(playlist_id=11, mmr=1440, timestamp=clock()))
        mgr.handle_match_started(MatchStartedEvent(playlist_id=11, match_guid="PREV-1", timestamp=clock.advance(minutes=1)))
        mgr.handle_match_ended(
            MatchEndedEvent(playlist_id=11, result="W", score_for=3, score_against=1, match_guid="PREV-1", timestamp=clock.advance(minutes=5))
        )
        mgr.on_game_closed(clock.advance(minutes=1))

        # Relaunch RL -> fresh session with can_restore_previous=True
        mgr.on_game_launched(clock.advance(minutes=2))
        mgr.handle_skill_update(SkillUpdateEvent(playlist_id=11, mmr=1440, timestamp=clock.advance(seconds=2)))
        assert mgr.can_restore_previous is True

        # Match starts, then gets cancelled (not enough players)
        mgr.handle_match_started(MatchStartedEvent(playlist_id=11, match_guid="CANCEL-1", timestamp=clock.advance(seconds=10)))
        assert mgr.get_snapshot().in_match is True

        snap = mgr.handle_match_cancelled(
            playlist_id=11,
            match_guid="CANCEL-1",
            timestamp=clock.advance(seconds=24),
        )
        assert snap.in_match is False
        assert snap.total_matches == 0
        assert snap.playlists[11].wins == 0
        assert snap.playlists[11].losses == 0
        assert snap.playlists[11].pending_matches == 0
        assert snap.can_restore_previous is True

        # Stray 0-0 fallback from Launch.log 4 seconds later MUST be ignored
        snap_after_stray = mgr.handle_match_ended(
            MatchEndedEvent(
                playlist_id=11,
                result="L",
                score_for=0,
                score_against=0,
                match_guid="RES-STRAY",
                timestamp=clock.advance(seconds=4),
            )
        )
        assert snap_after_stray.total_matches == 0
        assert db.get_all_players_h2h_summary() == []

        # Next real match still records completely normally!
        mgr.handle_match_started(MatchStartedEvent(playlist_id=11, match_guid="REAL-1", timestamp=clock.advance(seconds=20)))
        snap_real = mgr.handle_match_ended(
            MatchEndedEvent(
                playlist_id=11,
                result="W",
                score_for=2,
                score_against=1,
                match_guid="REAL-1",
                timestamp=clock.advance(minutes=5),
            )
        )
        assert snap_real.total_matches == 1
        assert snap_real.matches[0].result == "W"
        assert snap_real.matches[0].score_for == 2
        assert snap_real.matches[0].score_against == 1
    finally:
        db.close()
