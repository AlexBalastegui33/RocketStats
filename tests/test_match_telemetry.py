"""Tests for dedicated personal match telemetry DB (`data/match_telemetry.db`) and StatsAPI collector."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import pytest

from src.collectors.stats_api_client import StatsApiSessionTracker
from src.config import AppConfig, load_config, save_config
from src.models import MatchEventTelemetry, MatchGoalTelemetry, MatchTelemetryEvent
from src.telemetry_database import MatchTelemetryDatabase


def test_telemetry_db_persists_only_personal_stats_goals_and_events(tmp_path: Path) -> None:
    db_path = tmp_path / "match_telemetry.db"
    db = MatchTelemetryDatabase(db_path)
    try:
        ev = MatchTelemetryEvent(
            match_guid="GUID-TEL-1",
            playlist_id=11,
            arena="Stadium_P",
            result="W",
            score_for=3,
            score_against=2,
            went_overtime=True,
            overtime_seconds=42,
            duration_seconds=342,
            ended_early=False,
            is_mvp=True,
            local_player_id="Steam|76561199047811285|0",
            local_nickname="AlexBalastegui",
            local_team_num=0,
            score=640,
            goals=2,
            assists=1,
            saves=3,
            shots=5,
            demos=2,
            touches=48,
            car_touches=44,
            loadout_json=json.dumps({"Body": 23}),
            goals_timeline=(
                MatchGoalTelemetry(1, 210.0, False, True, True, False, 98.4, 1, 0),
                MatchGoalTelemetry(2, 125.0, False, False, False, False, None, 1, 1),
                MatchGoalTelemetry(3, 42.0, True, True, True, False, 112.1, 3, 2),
            ),
            events=(
                MatchEventTelemetry("EpicSave", 85.0, False, '{"Points": 75}'),
            ),
            played_at=datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc),
        )
        assert db.save_match_telemetry(ev) is True
        # Idempotent re-save does not duplicate child rows
        assert db.save_match_telemetry(ev) is True

        loaded = db.get_match_detail("GUID-TEL-1")
        assert loaded is not None
        assert loaded.arena == "Stadium_P"
        assert loaded.went_overtime is True
        assert loaded.overtime_seconds == 42
        assert loaded.duration_seconds == 342
        assert loaded.score == 640
        assert loaded.goals == 2
        assert loaded.assists == 1
        assert loaded.saves == 3
        assert loaded.shots == 5
        assert loaded.demos == 2
        assert loaded.touches == 48
        assert loaded.car_touches == 44
        assert json.loads(loaded.loadout_json) == {"Body": 23}
        assert len(loaded.goals_timeline) == 3
        assert loaded.goals_timeline[0].scored_by_local is True
        assert loaded.goals_timeline[1].is_for_us is False
        assert loaded.goals_timeline[2].is_overtime is True
        assert len(loaded.events) == 1
        assert loaded.events[0].event_type == "EpicSave"

        avgs = db.get_career_averages(playlist_id=11)
        assert avgs["matches"] == 1
        assert avgs["avg_score"] == pytest.approx(640.0)
        assert avgs["shooting_pct"] == pytest.approx(40.0)

        # Verify schema has NO opponent/rival stats table
        conn = sqlite3.connect(db_path)
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        conn.close()
        assert "match_details" in tables
        assert "match_goals" in tables
        assert "match_events" in tables
        assert "match_player_stats" not in tables
    finally:
        db.close()


def test_stats_api_collects_local_only_stats_overtime_goals_and_filters_rival_events() -> None:
    tracker = StatsApiSessionTracker(local_player_name="AlexBalas")
    tracker.process_message({"Event": "MatchCreated", "Data": {"MatchGuid": "G-OT-1"}})

    # Initial frame (300s)
    tracker.process_message(
        {
            "Event": "UpdateState",
            "Data": {
                "MatchGuid": "G-OT-1",
                "PlaylistId": 11,
                "Arena": "Park_P",
                "TimeSeconds": 300,
                "bOvertime": False,
                "Teams": [{"Score": 0}, {"Score": 0}],
                "Players": [
                    {
                        "Name": "AlexBalas",
                        "PrimaryId": "Steam|76561199047811285|0",
                        "TeamNum": 0,
                        "Score": 0,
                        "Goals": 0,
                        "Assists": 0,
                        "Saves": 0,
                        "Shots": 0,
                        "Demos": 0,
                        "Touches": 0,
                        "CarTouches": 0,
                        "Loadout": {"Body": 23, "Decal": 0},
                    },
                    {
                        "Name": "RivalBeast",
                        "PrimaryId": "Epic|rival999",
                        "TeamNum": 1,
                        "Score": 999,
                        "Goals": 9,
                        "Assists": 4,
                        "Saves": 8,
                        "Shots": 15,
                        "Demos": 6,
                        "Touches": 90,
                        "CarTouches": 88,
                    },
                ],
            },
        }
    )

    # Personal stat event (kept) vs Rival stat event (MUST be ignored!)
    tracker.process_message(
        {
            "Event": "StatEvent",
            "Data": {
                "EventName": "EpicSave",
                "MainTarget": {"Name": "AlexBalas", "PrimaryId": "Steam|76561199047811285|0"},
                "Points": 75,
            },
        }
    )
    tracker.process_message(
        {
            "Event": "StatEvent",
            "Data": {
                "EventName": "HatTrick",
                "MainTarget": {"Name": "RivalBeast", "PrimaryId": "Epic|rival999"},
                "Points": 100,
            },
        }
    )

    # Regulation goal scored by local player (detected via UpdateState score + local_goals delta)
    tracker.process_message(
        {
            "Event": "UpdateState",
            "Data": {
                "MatchGuid": "G-OT-1",
                "PlaylistId": 11,
                "Arena": "Park_P",
                "TimeSeconds": 180,
                "bOvertime": False,
                "Teams": [{"Score": 1}, {"Score": 0}],
                "Players": [
                    {
                        "Name": "AlexBalas",
                        "PrimaryId": "Steam|76561199047811285|0",
                        "TeamNum": 0,
                        "Score": 280,
                        "Goals": 1,
                        "Assists": 0,
                        "Saves": 1,
                        "Shots": 2,
                        "Demos": 1,
                        "Touches": 19,
                        "CarTouches": 17,
                    },
                    {"Name": "RivalBeast", "PrimaryId": "Epic|rival999", "TeamNum": 1, "Score": 999, "Goals": 9},
                ],
            },
        }
    )

    # Rival equalizes via explicit GoalScored (no rival info stored, only is_for_us=False)
    tracker.process_message(
        {
            "Event": "GoalScored",
            "Data": {
                "MatchGuid": "G-OT-1",
                "Scorer": {"Name": "RivalBeast", "PrimaryId": "Epic|rival999", "TeamNum": 1},
                "GoalSpeed": 104.5,
            },
        }
    )
    tracker.process_message(
        {
            "Event": "UpdateState",
            "Data": {
                "MatchGuid": "G-OT-1",
                "PlaylistId": 11,
                "TimeSeconds": 35,
                "bOvertime": True,
                "Teams": [{"Score": 2}, {"Score": 1}],
                "Players": [
                    {
                        "Name": "AlexBalas",
                        "PrimaryId": "Steam|76561199047811285|0",
                        "TeamNum": 0,
                        "Score": 510,
                        "Goals": 1,
                        "Assists": 1,
                        "Saves": 2,
                        "Shots": 4,
                        "Demos": 2,
                        "Touches": 37,
                        "CarTouches": 35,
                    },
                    {"Name": "RivalBeast", "PrimaryId": "Epic|rival999", "TeamNum": 1, "Score": 999, "Goals": 9},
                ],
            },
        }
    )

    ended = tracker.process_message(
        {"Event": "MatchEnded", "Data": {"MatchGuid": "G-OT-1", "WinnerTeamNum": 0}}
    )
    assert ended is not None
    tel = tracker.pop_pending_match_telemetry()
    assert tel is not None
    assert tel.match_guid == "G-OT-1"
    assert tel.arena == "Park_P"
    assert tel.result == "W"
    assert tel.score_for == 2 and tel.score_against == 1
    assert tel.went_overtime is True
    assert tel.overtime_seconds == 35
    assert tel.duration_seconds == 335
    assert tel.ended_early is False
    # Strictly local player's numbers (NOT RivalBeast's 999/9!)
    assert tel.score == 510
    assert tel.goals == 1
    assert tel.assists == 1
    assert tel.saves == 2
    assert tel.shots == 4
    assert tel.demos == 2
    assert tel.touches == 37
    assert tel.car_touches == 35
    assert json.loads(tel.loadout_json) == {"Body": 23, "Decal": 0}
    # 3 goals in timeline: 1st local goal, 2nd conceded (with speed), 3rd OT local assist
    assert len(tel.goals_timeline) == 3
    assert tel.goals_timeline[0].is_for_us is True and tel.goals_timeline[0].scored_by_local is True
    assert tel.goals_timeline[1].is_for_us is False and tel.goals_timeline[1].goal_speed == pytest.approx(104.5)
    assert tel.goals_timeline[2].is_overtime is True and tel.goals_timeline[2].assisted_by_local is True
    # Only AlexBalas's EpicSave event kept; RivalBeast's HatTrick dropped!
    assert [e.event_type for e in tel.events] == ["EpicSave"]


def test_stats_api_emits_personal_telemetry_on_abandoned_match_destroyed() -> None:
    tracker = StatsApiSessionTracker(local_player_name="AlexBalas")
    tracker.process_message({"Event": "MatchCreated", "Data": {"MatchGuid": "G-ABANDON"}})
    tracker.process_message(
        {
            "Event": "UpdateState",
            "Data": {
                "MatchGuid": "G-ABANDON",
                "PlaylistId": 11,
                "Arena": "UtopiaStadium_P",
                "TimeSeconds": 210,
                "bOvertime": False,
                "Teams": [{"Score": 0}, {"Score": 3}],
                "Players": [
                    {
                        "Name": "AlexBalas",
                        "PrimaryId": "Steam|76561199047811285|0",
                        "TeamNum": 0,
                        "Score": 140,
                        "Goals": 0,
                        "Assists": 0,
                        "Saves": 1,
                        "Shots": 1,
                        "Demos": 0,
                        "Touches": 12,
                        "CarTouches": 11,
                    },
                ],
            },
        }
    )
    ended = tracker.process_message(
        {"Event": "MatchDestroyed", "Data": {"MatchGuid": "G-ABANDON"}}
    )
    assert ended is not None
    tel = tracker.pop_pending_match_telemetry()
    assert tel is not None
    assert tel.ended_early is True
    assert tel.duration_seconds == 90
    assert tel.arena == "UtopiaStadium_P"
    assert tel.saves == 1 and tel.touches == 12


def test_config_persists_telemetry_db_path(tmp_path: Path) -> None:
    cfg_path = tmp_path / "config.json"
    cfg = AppConfig(telemetry_db_path="data/custom_telemetry.db")
    save_config(cfg, cfg_path)
    loaded = load_config(cfg_path)
    assert loaded.telemetry_db_path == "data/custom_telemetry.db"
    assert loaded.resolve_telemetry_db_path(tmp_path) == tmp_path / "data" / "custom_telemetry.db"


def test_stats_api_deduplicates_zero_speed_ghost_goal_scored() -> None:
    """Rocket League emits a second dummy GoalScored (GoalSpeed=0.0) at the same clock_seconds;
    goals_timeline must record only the real goal, not 2x goals."""
    tracker = StatsApiSessionTracker(local_player_name="AlexBalas")
    tracker.process_message({"Event": "MatchCreated", "Data": {"MatchGuid": "G-GHOST"}})
    tracker.process_message(
        {
            "Event": "UpdateState",
            "Data": {
                "MatchGuid": "G-GHOST",
                "PlaylistId": 13,
                "TimeSeconds": 222,
                "bOvertime": False,
                "Teams": [{"Score": 0}, {"Score": 0}],
                "Players": [
                    {"Name": "AlexBalas", "PrimaryId": "Steam|1|0", "TeamNum": 1, "Score": 100, "Goals": 1}
                ],
            },
        }
    )
    # Real GoalScored
    tracker.process_message(
        {
            "Event": "GoalScored",
            "Data": {
                "MatchGuid": "G-GHOST",
                "Scorer": {"Name": "AlexBalas", "PrimaryId": "Steam|1|0", "TeamNum": 1},
                "GoalSpeed": 92.3,
            },
        }
    )
    # Duplicate ghost GoalScored at the same clock=222 with GoalSpeed=0.0
    tracker.process_message(
        {
            "Event": "GoalScored",
            "Data": {
                "MatchGuid": "G-GHOST",
                "ScorerTeamNum": 0,
                "GoalSpeed": 0.0,
            },
        }
    )
    tracker.process_message(
        {
            "Event": "UpdateState",
            "Data": {
                "MatchGuid": "G-GHOST",
                "PlaylistId": 13,
                "TimeSeconds": 0,
                "bOvertime": False,
                "Teams": [{"Score": 0}, {"Score": 1}],
                "Players": [
                    {"Name": "AlexBalas", "PrimaryId": "Steam|1|0", "TeamNum": 1, "Score": 372, "Goals": 1}
                ],
            },
        }
    )
    ended = tracker.process_message(
        {"Event": "MatchEnded", "Data": {"MatchGuid": "G-GHOST", "WinnerTeamNum": 1}}
    )
    assert ended is not None
    tel = tracker.pop_pending_match_telemetry()
    assert tel is not None
    assert len(tel.goals_timeline) == 1
    assert tel.goals_timeline[0].is_for_us is True
    assert tel.goals_timeline[0].goal_speed == pytest.approx(92.3)


def test_stats_api_deduplicates_update_state_and_goal_scored_race() -> None:
    """When UpdateState increments score milliseconds before GoalScored (or 1s after),
    the same goal must be upgraded in-place rather than counted twice."""
    tracker = StatsApiSessionTracker(local_player_name="AlexBalas")
    tracker.process_message({"Event": "MatchCreated", "Data": {"MatchGuid": "G-RACE"}})
    # 1) UpdateState increments 0-0 -> 1-0 BEFORE GoalScored arrives at clock=265
    tracker.process_message(
        {
            "Event": "UpdateState",
            "Data": {
                "MatchGuid": "G-RACE",
                "PlaylistId": 11,
                "TimeSeconds": 265,
                "bOvertime": False,
                "Teams": [{"Score": 1}, {"Score": 0}],
                "Players": [
                    {"Name": "AlexBalas", "PrimaryId": "Steam|1|0", "TeamNum": 0, "Score": 100, "Goals": 1}
                ],
            },
        }
    )
    # GoalScored arrives right after at clock=265 with speed 89.46
    tracker.process_message(
        {
            "Event": "GoalScored",
            "Data": {
                "MatchGuid": "G-RACE",
                "Scorer": {"Name": "AlexBalas", "PrimaryId": "Steam|1|0", "TeamNum": 0},
                "GoalSpeed": 89.46,
            },
        }
    )
    # Goal replay ends -> back to kickoff before Goal #2
    tracker.process_message({"Event": "GoalReplayEnd", "Data": {"MatchGuid": "G-RACE"}})

    # 2) Goal #2: GoalScored arrives FIRST at clock=1 (0:01), then UpdateState at clock=1
    tracker.process_message(
        {
            "Event": "UpdateState",
            "Data": {
                "MatchGuid": "G-RACE",
                "PlaylistId": 11,
                "TimeSeconds": 1,
                "bOvertime": False,
                "Teams": [{"Score": 1}, {"Score": 0}],
                "Players": [
                    {"Name": "AlexBalas", "PrimaryId": "Steam|1|0", "TeamNum": 0, "Score": 200, "Goals": 2}
                ],
            },
        }
    )
    tracker.process_message(
        {
            "Event": "GoalScored",
            "Data": {
                "MatchGuid": "G-RACE",
                "Scorer": {"Name": "AlexBalas", "PrimaryId": "Steam|1|0", "TeamNum": 0},
                "GoalSpeed": 83.95,
            },
        }
    )
    tracker.process_message(
        {
            "Event": "UpdateState",
            "Data": {
                "MatchGuid": "G-RACE",
                "PlaylistId": 11,
                "TimeSeconds": 1,
                "bOvertime": False,
                "Teams": [{"Score": 2}, {"Score": 0}],
                "Players": [
                    {"Name": "AlexBalas", "PrimaryId": "Steam|1|0", "TeamNum": 0, "Score": 200, "Goals": 2}
                ],
            },
        }
    )
    # Goal replay ends -> kickoff with 0:01 left -> zero-second keep-up goal at 0:00!
    tracker.process_message({"Event": "GoalReplayEnd", "Data": {"MatchGuid": "G-RACE"}})
    tracker.process_message(
        {
            "Event": "UpdateState",
            "Data": {
                "MatchGuid": "G-RACE",
                "PlaylistId": 11,
                "TimeSeconds": 0,
                "bOvertime": False,
                "Teams": [{"Score": 3}, {"Score": 0}],
                "Players": [
                    {"Name": "AlexBalas", "PrimaryId": "Steam|1|0", "TeamNum": 0, "Score": 300, "Goals": 3}
                ],
            },
        }
    )
    tracker.process_message(
        {
            "Event": "GoalScored",
            "Data": {
                "MatchGuid": "G-RACE",
                "Scorer": {"Name": "AlexBalas", "PrimaryId": "Steam|1|0", "TeamNum": 0},
                "GoalSpeed": 101.2,
            },
        }
    )
    ended = tracker.process_message(
        {"Event": "MatchEnded", "Data": {"MatchGuid": "G-RACE", "WinnerTeamNum": 0}}
    )
    assert ended is not None
    tel = tracker.pop_pending_match_telemetry()
    assert tel is not None
    assert len(tel.goals_timeline) == 3
    assert tel.goals_timeline[0].goal_speed == pytest.approx(89.46)
    assert tel.goals_timeline[0].score_for_after == 1
    assert tel.goals_timeline[1].goal_speed == pytest.approx(83.95)
    assert tel.goals_timeline[1].clock_seconds == 1.0
    assert tel.goals_timeline[1].score_for_after == 2
    assert tel.goals_timeline[2].goal_speed == pytest.approx(101.2)
    assert tel.goals_timeline[2].clock_seconds == 0.0
    assert tel.goals_timeline[2].score_for_after == 3
