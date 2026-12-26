"""Unit tests for TAStatsAPI parser, JSON stream decoder, config, and hotkeys."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.collectors.stats_api_client import (
    StatsApiSessionTracker,
    decode_json_stream,
    parse_stats_api_message,
)
from src.config import AppConfig, ensure_stats_api_ini, load_config, save_config
from src.models import MatchEndedEvent, MatchStartedEvent
from src.system.game_watcher import GamePresenceWatcher, is_rocket_league_title
from src.ui.hotkeys import MOD_CONTROL, MOD_NOREPEAT, MOD_SHIFT, parse_hotkey_spec


def test_stats_api_message_parsing_variants() -> None:
    start_evt = parse_stats_api_message(
        {"event": "MatchStart", "PlaylistId": 11, "MatchGUID": "abc-123"}
    )
    assert isinstance(start_evt, MatchStartedEvent)
    assert start_evt.playlist_id == 11
    assert start_evt.match_guid == "abc-123"

    # Direct score_for / score_against with nested data envelope
    end_evt = parse_stats_api_message(
        {
            "event": "match_end",
            "data": {
                "playlist": "RankedDoubles",
                "score_for": 3,
                "score_against": 1,
                "result": "Win",
                "match_guid": "abc-123",
            },
        }
    )
    assert isinstance(end_evt, MatchEndedEvent)
    assert end_evt.playlist_id == 11
    assert end_evt.result == "W"
    assert end_evt.score_for == 3
    assert end_evt.score_against == 1

    # Blue/Orange team format (local player on Orange team = 1)
    orange_loss = parse_stats_api_message(
        {
            "Event": "GameOver",
            "Playlist": 13,
            "BlueScore": 4,
            "OrangeScore": 2,
            "LocalTeam": 1,
        }
    )
    assert isinstance(orange_loss, MatchEndedEvent)
    assert orange_loss.playlist_id == 13
    assert orange_loss.score_for == 2
    assert orange_loss.score_against == 4
    assert orange_loss.result == "L"


    # Official MatchStatsExporter_TA uppercase Event/Data envelope
    official_end = parse_stats_api_message(
        {
            "Event": "MatchEnded",
            "Data": {
                "MatchGuid": "A1B2C3",
                "PlaylistId": 11,
                "WinnerTeamNum": 1,
                "LocalTeamNum": 1,
                "Teams": [
                    {"TeamNum": 0, "Name": "Blue", "Score": 1},
                    {"TeamNum": 1, "Name": "Orange", "Score": 3},
                ],
            },
        }
    )
    assert isinstance(official_end, MatchEndedEvent)
    assert official_end.match_guid == "A1B2C3"
    assert official_end.playlist_id == 11
    assert official_end.score_for == 3
    assert official_end.score_against == 1
    assert official_end.result == "W"


def test_decode_json_stream_handles_partial_and_concatenated_chunks() -> None:
    chunk1 = '{"event": "match_start", "playlist": 11}\n{"event": "match_end",'
    objs1, rem1 = decode_json_stream(chunk1)
    assert len(objs1) == 1
    assert objs1[0]["event"] == "match_start"
    assert rem1.startswith('{"event": "match_end"')

    chunk2 = rem1 + ' "score_for": 2, "score_against": 1}{"event": "match_start"}'
    objs2, rem2 = decode_json_stream(chunk2)
    assert len(objs2) == 2
    assert objs2[0]["score_for"] == 2
    assert objs2[1]["event"] == "match_start"
    assert rem2 == ""


def test_config_roundtrip_and_stats_api_ini_setup(tmp_path: Path) -> None:
    cfg_path = tmp_path / "config.json"
    cfg = AppConfig(window_x=120, window_y=80, locked=False, auto_hide_in_match=True)
    save_config(cfg, cfg_path)
    loaded = load_config(cfg_path)
    assert loaded.window_x == 120
    assert loaded.window_y == 80
    assert loaded.locked is False
    assert loaded.auto_hide_in_match is True

    ini_path = tmp_path / "TAGame" / "Config" / "TAStatsAPI.ini"
    path1, created1, _msg1 = ensure_stats_api_ini(path=ini_path)
    assert path1 == ini_path
    assert created1 is True
    ini_text = ini_path.read_text(encoding="utf-8")
    assert "[TAGame.MatchStatsExporter_TA]" in ini_text
    assert "Port=49123" in ini_text
    assert "PacketSendRate=5" in ini_text

    # Second call detects valid existing config without overwriting.
    _path2, created2, _msg2 = ensure_stats_api_ini(path=ini_path)
    assert created2 is False

    # Existing Rocket League default file (PacketSendRate=0 + [IniVersion]):
    # without overwrite -> warns; with overwrite -> enables while preserving IniVersion & WebPort.
    ini_path.write_text(
        "[TAGame.MatchStatsExporter_TA]\n"
        "Port=49123\n"
        "WebPort=49124\n"
        "PacketSendRate=0\n\n"
        "[IniVersion]\n"
        "0=1785919972.000000\n",
        encoding="utf-8",
    )
    _p3, updated3, msg3 = ensure_stats_api_ini(path=ini_path, overwrite=False)
    assert updated3 is False
    assert "PacketSendRate=0" in msg3

    _p4, updated4, _msg4 = ensure_stats_api_ini(path=ini_path, overwrite=True)
    assert updated4 is True
    preserved = ini_path.read_text(encoding="utf-8")
    assert "Port=49123" in preserved
    assert "WebPort=49124" in preserved
    assert "PacketSendRate=5" in preserved
    assert "[IniVersion]" in preserved
    assert "0=1785919972.000000" in preserved


def test_hotkey_spec_parser() -> None:
    mods_f8, vk_f8 = parse_hotkey_spec("F8")
    assert mods_f8 == MOD_NOREPEAT
    assert vk_f8 == 0x77

    mods_combo, vk_f9 = parse_hotkey_spec("Ctrl+Shift+F9")
    assert mods_combo == (MOD_NOREPEAT | MOD_CONTROL | MOD_SHIFT)
    assert vk_f9 == 0x78

    with pytest.raises(ValueError):
        parse_hotkey_spec("InvalidKeyName")


def test_stats_api_tracker_detects_mvp_from_update_state() -> None:
    tracker = StatsApiSessionTracker(local_player_name="Balas")

    start = tracker.process_message({"Event": "MatchCreated", "Data": {"MatchGuid": "m-mvp-1", "PlaylistId": 11}})
    assert isinstance(start, MatchStartedEvent)

    # Periodic UpdateState carries scoreboard players & scores.
    assert (
        tracker.process_message(
            {
                "Event": "UpdateState",
                "Data": {
                    "MatchGuid": "m-mvp-1",
                    "Teams": [
                        {"TeamNum": 0, "Name": "Blue", "Score": 3},
                        {"TeamNum": 1, "Name": "Orange", "Score": 1},
                    ],
                    "Players": [
                        {"Name": "Balas", "TeamNum": 0, "Score": 640},
                        {"Name": "Teammate", "TeamNum": 0, "Score": 420},
                        {"Name": "Opp1", "TeamNum": 1, "Score": 510},
                        {"Name": "Opp2", "TeamNum": 1, "Score": 300},
                    ],
                },
            }
        )
        is None
    )

    # MatchEnded omits Players, so tracker merges UpdateState scoreboard to infer MVP = True.
    end = tracker.process_message(
        {
            "Event": "MatchEnded",
            "Data": {
                "MatchGuid": "m-mvp-1",
                "WinnerTeamNum": 0,
                "Teams": [
                    {"TeamNum": 0, "Score": 3},
                    {"TeamNum": 1, "Score": 1},
                ],
            },
        }
    )
    assert isinstance(end, MatchEndedEvent)
    assert end.result == "W"
    assert end.score_for == 3
    assert end.score_against == 1
    assert end.is_mvp is True

    # Second match where teammate outscored local player -> Win but NOT MVP.
    tracker.process_message({"Event": "MatchCreated", "Data": {"MatchGuid": "m-mvp-2", "PlaylistId": 11}})
    tracker.process_message(
        {
            "Event": "UpdateState",
            "Data": {
                "MatchGuid": "m-mvp-2",
                "Players": [
                    {"Name": "Balas", "TeamNum": 1, "Score": 310},
                    {"Name": "CarryMate", "TeamNum": 1, "Score": 780},
                ],
            },
        }
    )
    end2 = tracker.process_message(
        {
            "Event": "MatchEnded",
            "Data": {
                "MatchGuid": "m-mvp-2",
                "WinnerTeamNum": 1,
                "Teams": [{"TeamNum": 0, "Score": 1}, {"TeamNum": 1, "Score": 2}],
            },
        }
    )
    assert isinstance(end2, MatchEndedEvent)
    assert end2.result == "W"
    assert end2.is_mvp is False


def test_game_presence_title_filter_and_transitions() -> None:
    assert is_rocket_league_title("Rocket League (64-bit, DX11, Cooked)") is True
    assert is_rocket_league_title("Rocket League") is True
    assert is_rocket_league_title("Rocket League Tracker - Google Chrome") is False
    assert is_rocket_league_title("RocketStats - PyCharm") is False

    state = {"running": False}
    events: list[str] = []
    watcher = GamePresenceWatcher(detector=lambda: state["running"])
    watcher.game_started.connect(lambda: events.append("started"))
    watcher.game_stopped.connect(lambda: events.append("stopped"))

    assert watcher.check_now() is False
    assert events == []

    state["running"] = True
    assert watcher.check_now() is True
    assert watcher.check_now() is True  # No duplicate emission
    assert events == ["started"]

    state["running"] = False
    assert watcher.check_now() is False
    assert events == ["started", "stopped"]


def test_single_instance_lock_prevents_duplicates() -> None:
    from src.system.single_instance import SingleInstanceLock

    mutex_name = "Local\\RocketStats_UnitTest_SingleInstance_Mutex"
    first = SingleInstanceLock(name=mutex_name)
    second = SingleInstanceLock(name=mutex_name)
    try:
        assert first.acquire() is True
        assert second.acquire() is False
    finally:
        first.release()
        second.release()

    # After release, another instance can acquire cleanly.
    third = SingleInstanceLock(name=mutex_name)
    try:
        assert third.acquire() is True
    finally:
        third.release()


def test_autostart_command_when_frozen(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import sys

    from src.system.autostart import build_autostart_command

    fake_exe = tmp_path / "RocketStats.exe"
    fake_exe.write_bytes(b"")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(fake_exe))

    cmd = build_autostart_command()
    assert cmd == f'"{fake_exe.resolve()}"'


def test_stats_api_tracker_handles_nested_game_and_dict_players() -> None:
    tracker = StatsApiSessionTracker(local_player_name="AlexBalastegui")
    tracker.process_message(
        {
            "event": "game:update_state",
            "data": {
                "game": {
                    "match_guid": "nested-guid-1",
                    "playlist_id": 11,
                    "teams": [
                        {"team": 0, "score": 4},
                        {"team": 1, "score": 2},
                    ],
                },
                "players": {
                    "p1": {"name": "AlexBalastegui", "team": 0, "score": 550},
                    "p2": {"name": "Mate", "team": 0, "score": 320},
                },
            },
        }
    )
    end = tracker.process_message(
        {
            "event": "game:match_ended",
            "data": {"winner_team_num": 0},
        }
    )
    assert isinstance(end, MatchEndedEvent)
    assert end.result == "W"
    assert end.score_for == 4
    assert end.score_against == 2
    assert end.is_mvp is True
    assert end.playlist_id == 11


def test_match_destroyed_does_not_emit_match_ended_and_diagnostics_writes_log(tmp_path: Path) -> None:
    from src.diagnostics import get_logger, setup_diagnostics

    tracker = StatsApiSessionTracker(local_player_name="AlexBalastegui")
    # Leaving Free Play emits MatchDestroyed -> must NOT be treated as a Ranked match end!
    assert tracker.process_message({"Event": "MatchDestroyed", "Data": {}}) is None

    log_file = tmp_path / "logs" / "rocketstats.log"
    created = setup_diagnostics(log_file)
    get_logger().info("diagnostic smoke line")
    for h in list(get_logger().handlers):
        h.flush()
    assert created == log_file
    assert "diagnostic smoke line" in log_file.read_text(encoding="utf-8")


def test_stats_api_decodes_double_encoded_json_string_data() -> None:
    """Rocket League sends Data as a JSON-encoded string: {'Event': 'MatchEnded', 'Data': '{...}'}."""
    tracker = StatsApiSessionTracker(local_player_name="AlexBalastegui")
    tracker.process_message(
        {
            "Event": "UpdateState",
            "Data": (
                '{"MatchGuid":"FF5D8D72","PlaylistId":11,'
                '"Teams":[{"TeamNum":0,"Score":5},{"TeamNum":1,"Score":2}],'
                '"Players":[{"Name":"AlexBalastegui","TeamNum":0,"Score":699},'
                '{"Name":"fraieio","TeamNum":0,"Score":461}]}'
            ),
        }
    )
    end = tracker.process_message(
        {
            "Event": "MatchEnded",
            "Data": '{"MatchGuid":"FF5D8D72","WinnerTeamNum":0}',
        }
    )
    assert isinstance(end, MatchEndedEvent)
    assert end.match_guid == "FF5D8D72"
    assert end.result == "W"
    assert end.score_for == 5
    assert end.score_against == 2
    assert end.is_mvp is True


def test_match_destroyed_early_leave_records_ranked_loss_and_guards_canceled_casual() -> None:
    """Leaving mid-match after a teammate rage-quit (MatchDestroyed without MatchEnded)
    must register as a ranked Loss while ignoring canceled 5:00 matches, Casual, and Free Play."""
    tracker = StatsApiSessionTracker(local_player_name="AdriBalastegui11")

    # 1) Real ranked 2v2 match where teammate rage-quits and player leaves mid-game
    tracker.process_message({"Event": "MatchCreated", "Data": '{"MatchGuid":"D39F1D28"}'})
    tracker.process_message(
        {
            "Event": "UpdateState",
            "Data": (
                '{"MatchGuid":"D39F1D28","PlaylistId":11,"TimeSeconds":142,'
                '"Teams":[{"TeamNum":0,"Score":1},{"TeamNum":1,"Score":4}],'
                '"Players":[{"Name":"AdriBalastegui11","TeamNum":0,"Score":210}]}'
            ),
        }
    )
    tracker.process_message({"Event": "GoalReplayEnd", "Data": '{"MatchGuid":"D39F1D28"}'})
    abandoned = tracker.process_message(
        {"Event": "MatchDestroyed", "Data": '{"MatchGuid":"D39F1D28"}'}
    )
    assert isinstance(abandoned, MatchEndedEvent)
    assert abandoned.playlist_id == 11
    assert abandoned.result == "L"
    assert abandoned.score_for == 1
    assert abandoned.score_against == 4
    assert abandoned.is_mvp is False
    assert abandoned.match_guid == "D39F1D28"

    # 2) Abandoning even while leading on goals still counts as a Loss in Ranked
    tracker.process_message({"Event": "MatchCreated", "Data": '{"MatchGuid":"LEAD-QUIT"}'})
    tracker.process_message(
        {
            "Event": "UpdateState",
            "Data": (
                '{"MatchGuid":"LEAD-QUIT","PlaylistId":11,"TimeSeconds":190,'
                '"Teams":[{"TeamNum":0,"Score":2},{"TeamNum":1,"Score":1}],'
                '"Players":[{"Name":"AdriBalastegui11","TeamNum":0,"Score":400}]}'
            ),
        }
    )
    abandoned_lead = tracker.process_message(
        {"Event": "MatchDestroyed", "Data": '{"MatchGuid":"LEAD-QUIT"}'}
    )
    assert isinstance(abandoned_lead, MatchEndedEvent)
    assert abandoned_lead.result == "L"
    assert abandoned_lead.score_for == 2
    assert abandoned_lead.score_against == 1

    # 3) Guard: Canceled match at 5:00 (0-0, clock never ticked past 4:45) -> MUST NOT record loss
    tracker.process_message({"Event": "MatchCreated", "Data": '{"MatchGuid":"CANCEL-500"}'})
    tracker.process_message(
        {
            "Event": "UpdateState",
            "Data": (
                '{"MatchGuid":"CANCEL-500","PlaylistId":11,"TimeSeconds":300,'
                '"Teams":[{"TeamNum":0,"Score":0},{"TeamNum":1,"Score":0}],'
                '"Players":[{"Name":"AdriBalastegui11","TeamNum":0,"Score":0}]}'
            ),
        }
    )
    assert (
        tracker.process_message({"Event": "MatchDestroyed", "Data": '{"MatchGuid":"CANCEL-500"}'})
        is None
    )

    # 4) Guard: Casual Doubles (PlaylistId=2) leave -> MUST NOT record ranked loss
    tracker.process_message({"Event": "MatchCreated", "Data": '{"MatchGuid":"CASUAL-1"}'})
    tracker.process_message(
        {
            "Event": "UpdateState",
            "Data": (
                '{"MatchGuid":"CASUAL-1","PlaylistId":2,"TimeSeconds":120,'
                '"Teams":[{"TeamNum":0,"Score":1},{"TeamNum":1,"Score":3}]}'
            ),
        }
    )
    assert (
        tracker.process_message({"Event": "MatchDestroyed", "Data": '{"MatchGuid":"CASUAL-1"}'})
        is None
    )

    # 5) Guard: Normal MatchEnded followed by MatchDestroyed -> MUST NOT double-emit a loss
    tracker.process_message({"Event": "MatchCreated", "Data": '{"MatchGuid":"NORMAL-1"}'})
    tracker.process_message(
        {
            "Event": "UpdateState",
            "Data": (
                '{"MatchGuid":"NORMAL-1","PlaylistId":11,"TimeSeconds":0,'
                '"Teams":[{"TeamNum":0,"Score":3},{"TeamNum":1,"Score":1}],'
                '"Players":[{"Name":"AdriBalastegui11","TeamNum":0,"Score":500}]}'
            ),
        }
    )
    win_evt = tracker.process_message(
        {"Event": "MatchEnded", "Data": '{"MatchGuid":"NORMAL-1","WinnerTeamNum":0}'}
    )
    assert isinstance(win_evt, MatchEndedEvent)
    assert win_evt.result == "W"
    assert (
        tracker.process_message({"Event": "MatchDestroyed", "Data": '{"MatchGuid":"NORMAL-1"}'})
        is None
    )


def test_cancelled_match_not_enough_players_is_completely_ignored() -> None:
    """When Rocket League cancels a match (e.g. not enough players -> WinnerTeamNum=-1),
    StatsAPI must emit NO MatchEndedEvent, NO telemetry, and emit a cancelled signal instead."""
    # Direct parse_stats_api_message check
    assert (
        parse_stats_api_message(
            {
                "Event": "MatchEnded",
                "Data": '{"MatchGuid":"401C98E211F1FFA35CEBEF8190E3C53A","WinnerTeamNum":-1}',
            },
            local_player_name="AlexBalastegui",
        )
        is None
    )

    tracker = StatsApiSessionTracker(local_player_name="AlexBalastegui")
    tracker.process_message({"Event": "MatchCreated", "Data": '{"MatchGuid":""}'})
    tracker.process_message(
        {
            "Event": "UpdateState",
            "Data": (
                '{"MatchGuid":"401C98E211F1FFA35CEBEF8190E3C53A","PlaylistId":11,'
                '"Arena":"UF_Night_P","TimeSeconds":300,'
                '"Teams":[{"TeamNum":0,"Score":0},{"TeamNum":1,"Score":0}],'
                '"Players":['
                '{"Name":"AlexBalastegui","PrimaryId":"Steam|76561199047811285|0","TeamNum":0,"Score":0},'
                '{"Name":"cocolescargo","PrimaryId":"Epic|opp1","TeamNum":1,"Score":0},'
                '{"Name":"toufir_","PrimaryId":"Epic|opp2","TeamNum":1,"Score":0}'
                "]}"
            ),
        }
    )

    # Match cancelled because 4th player never joined -> WinnerTeamNum == -1
    ended = tracker.process_message(
        {
            "Event": "MatchEnded",
            "Data": '{"MatchGuid":"401C98E211F1FFA35CEBEF8190E3C53A","WinnerTeamNum":-1}',
        }
    )
    assert ended is None
    assert tracker.pop_pending_match_telemetry() is None
    assert tracker.pop_pending_cancelled_match() == (11, "401C98E211F1FFA35CEBEF8190E3C53A")

    # Subsequent MatchDestroyed must also NOT emit a loss or telemetry
    assert (
        tracker.process_message(
            {"Event": "MatchDestroyed", "Data": '{"MatchGuid":"401C98E211F1FFA35CEBEF8190E3C53A"}'}
        )
        is None
    )
    assert tracker.pop_pending_match_telemetry() is None

    # UpdateState with IsMatchEnded=True and WinnerTeamNum=-1 is also ignored
    tracker.process_message({"Event": "MatchCreated", "Data": '{"MatchGuid":"CANCEL-US"}'})
    res_us = tracker.process_message(
        {
            "Event": "UpdateState",
            "Data": (
                '{"MatchGuid":"CANCEL-US","PlaylistId":11,"TimeSeconds":300,'
                '"IsMatchEnded":true,"WinnerTeamNum":-1,'
                '"Teams":[{"TeamNum":0,"Score":0},{"TeamNum":1,"Score":0}],'
                '"Players":[{"Name":"AlexBalastegui","TeamNum":0,"Score":0}]}'
            ),
        }
    )
    assert res_us is None
    assert tracker.pop_pending_match_telemetry() is None
    assert tracker.pop_pending_cancelled_match() == (11, "CANCEL-US")

    # Contrast: a REAL 0-0 forfeit HAS WinnerTeamNum in (0, 1) and MUST still be recorded!
    tracker.process_message({"Event": "MatchCreated", "Data": '{"MatchGuid":"FF-00"}'})
    tracker.process_message(
        {
            "Event": "UpdateState",
            "Data": (
                '{"MatchGuid":"FF-00","PlaylistId":11,"TimeSeconds":210,'
                '"Teams":[{"TeamNum":0,"Score":0},{"TeamNum":1,"Score":0}],'
                '"Players":[{"Name":"AlexBalastegui","TeamNum":0,"Score":80}]}'
            ),
        }
    )
    real_ff = tracker.process_message(
        {"Event": "MatchEnded", "Data": '{"MatchGuid":"FF-00","WinnerTeamNum":1}'}
    )
    assert isinstance(real_ff, MatchEndedEvent)
    assert real_ff.result == "L"
    assert real_ff.score_for == 0
    assert real_ff.score_against == 0


def test_stats_api_ignores_non_competitive_playlist_on_match_ended() -> None:
    """LTM / Casual playlists (e.g. 94, 2) must not be recorded as ranked matches or telemetry."""
    tracker = StatsApiSessionTracker(local_player_name="AlexBalastegui")
    tracker.process_message({"Event": "MatchCreated", "Data": '{"MatchGuid":"LTM-94"}'})
    tracker.process_message(
        {
            "Event": "UpdateState",
            "Data": (
                '{"MatchGuid":"LTM-94","PlaylistId":94,"TimeSeconds":0,'
                '"Teams":[{"TeamNum":0,"Score":2},{"TeamNum":1,"Score":4}],'
                '"Players":[{"Name":"AlexBalastegui","TeamNum":1,"Score":220}]}'
            ),
        }
    )
    assert (
        tracker.process_message(
            {"Event": "MatchEnded", "Data": '{"MatchGuid":"LTM-94","WinnerTeamNum":1}'}
        )
        is None
    )
    assert tracker.pop_pending_match_telemetry() is None
