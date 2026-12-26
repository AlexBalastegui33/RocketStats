"""Resilient local TCP client for Rocket League's official TAStatsAPI.ini socket."""

from __future__ import annotations

import json
import socket
import threading
import time
from typing import Any

from PySide6.QtCore import QObject, Signal

from src.diagnostics import get_logger
from src.models import (
    PLAYLISTS,
    TEAM_PLAYLIST_IDS,
    LobbyPlayerInfo,
    LobbyRosterEvent,
    MatchEndedEvent,
    MatchEventTelemetry,
    MatchGoalTelemetry,
    MatchResult,
    MatchStartedEvent,
    MatchTelemetryEvent,
    PlayerRelation,
    utc_now,
)

_PLAYLIST_NAME_MAP: dict[str, int] = {
    "1v1": 10,
    "duel": 10,
    "rankedduel": 10,
    "ranked_duel": 10,
    "2v2": 11,
    "doubles": 11,
    "rankeddoubles": 11,
    "ranked_doubles": 11,
    "3v3": 13,
    "standard": 13,
    "rankedstandard": 13,
    "ranked_standard": 13,
}

_MATCH_START_EVENTS = {
    "match_start",
    "matchstart",
    "match_started",
    "matchstarted",
    "match_created",
    "matchcreated",
    "match_initialized",
    "matchinitialized",
    "game_start",
    "gamestart",
    "game_started",
    "gamestarted",
    "gameinitialized",
}

_MATCH_END_EVENTS = {
    "match_end",
    "matchend",
    "match_ended",
    "matchended",
    "game_end",
    "gameend",
    "game_ended",
    "gameended",
    "gameover",
    "game_over",
}

_MATCH_DESTROYED_EVENTS = {
    "match_destroyed",
    "matchdestroyed",
}

_GOAL_ACTIVITY_EVENTS = {
    "goalscored",
    "goal_scored",
    "goalreplaywillend",
    "goal_replay_will_end",
    "goalreplayend",
    "goal_replay_end",
}

_GOAL_SCORED_EVENTS = {
    "goalscored",
    "goal_scored",
}

_STAT_FEED_EVENTS = {
    "statfeed_event",
    "statfeedevent",
    "stat_event",
    "statevent",
    "player_stat",
    "playerstat",
}


def _coerce_float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _coerce_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _decode_if_json_dict(value: Any) -> dict[str, Any]:
    """Return dict directly or json.loads it when Rocket League double-encodes Data as a string."""
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        stripped = value.strip()
        if stripped.startswith("{") and stripped.endswith("}"):
            try:
                parsed = json.loads(stripped)
                if isinstance(parsed, dict):
                    return parsed
            except json.JSONDecodeError:
                return {}
    return {}


def _flatten_envelope(raw_message: dict[str, Any]) -> dict[str, Any]:
    """Flatten Event/Data (including JSON-string Data) and nested Game/game objects."""
    nested = (
        _decode_if_json_dict(raw_message.get("Data"))
        if "Data" in raw_message
        else _decode_if_json_dict(raw_message.get("data"))
    )
    game_nested = (
        _decode_if_json_dict(nested.get("Game"))
        if "Game" in nested
        else _decode_if_json_dict(nested.get("game"))
        if "game" in nested
        else _decode_if_json_dict(raw_message.get("Game"))
        if "Game" in raw_message
        else _decode_if_json_dict(raw_message.get("game"))
    )
    # Priority: top-level > Data > Game
    return {**game_nested, **nested, **raw_message}


def _extract_players_list(payload: dict[str, Any]) -> list[dict[str, Any]] | None:
    """Extract players whether serialized as a JSON list or a dict keyed by player ID."""
    for key in ("Players", "players"):
        raw = payload.get(key)
        if isinstance(raw, list):
            return [p for p in raw if isinstance(p, dict)]
        if isinstance(raw, dict):
            return [p for p in raw.values() if isinstance(p, dict)]
    return None


def _extract_teams_list(payload: dict[str, Any]) -> list[dict[str, Any]] | None:
    """Extract teams whether serialized as a JSON list or a dict."""
    for key in ("Teams", "teams"):
        raw = payload.get(key)
        if isinstance(raw, list):
            return [t for t in raw if isinstance(t, dict)]
        if isinstance(raw, dict):
            return [t for t in raw.values() if isinstance(t, dict)]
    return None


def _extract_playlist_id(payload: dict[str, Any]) -> int | None:
    for key in ("playlist_id", "playlistId", "PlaylistId", "playlist", "Playlist"):
        if key not in payload:
            continue
        raw = payload[key]
        as_int = _coerce_int(raw)
        if as_int is not None:
            return as_int
        if isinstance(raw, str):
            normalized = raw.strip().lower().replace(" ", "")
            if normalized in _PLAYLIST_NAME_MAP:
                return _PLAYLIST_NAME_MAP[normalized]
    return None


def _extract_winner_team(payload: dict[str, Any]) -> int | None:
    return _coerce_int(
        payload.get("WinnerTeamNum")
        if payload.get("WinnerTeamNum") is not None
        else payload.get("winner_team_num")
    )


def _is_cancelled_match_payload(payload: dict[str, Any]) -> bool:
    """Return True if a MatchEnded payload indicates a cancelled match (no winner)."""
    winner_team = _extract_winner_team(payload)
    if winner_team is not None and winner_team not in (0, 1):
        return True
    raw_result = payload.get("result") or payload.get("Result")
    if isinstance(raw_result, str) and raw_result.strip().lower() in (
        "cancel",
        "canceled",
        "cancelled",
        "abort",
        "aborted",
        "draw",
        "none",
    ):
        return True
    for bool_key in (
        "bCancelled",
        "bCanceled",
        "IsCancelled",
        "IsCanceled",
        "is_cancelled",
        "is_canceled",
        "cancelled",
        "canceled",
    ):
        if payload.get(bool_key) is True:
            return True
    return False


def _has_explicit_match_outcome(payload: dict[str, Any]) -> bool:
    """Return True if payload explicitly specifies a valid winning team or W/L result."""
    if _extract_winner_team(payload) in (0, 1):
        return True
    raw_result = payload.get("result") or payload.get("Result")
    if isinstance(raw_result, str) and raw_result.strip().upper() in (
        "W",
        "WIN",
        "VICTORY",
        "L",
        "LOSS",
        "LOSE",
        "DEFEAT",
    ):
        return True
    for bool_key in ("won", "is_win", "bWon", "victory"):
        if isinstance(payload.get(bool_key), bool):
            return True
    return False


def _extract_scores_and_result(
    payload: dict[str, Any],
) -> tuple[int, int, MatchResult]:
    """Extract (score_for, score_against, result) from flexible Stats API payloads."""
    score_for = _coerce_int(
        payload.get("score_for")
        if payload.get("score_for") is not None
        else payload.get("player_score")
        if payload.get("player_score") is not None
        else payload.get("my_team_score")
        if payload.get("my_team_score") is not None
        else payload.get("TeamScore")
    )
    score_against = _coerce_int(
        payload.get("score_against")
        if payload.get("score_against") is not None
        else payload.get("opponent_score")
        if payload.get("opponent_score") is not None
        else payload.get("other_team_score")
        if payload.get("other_team_score") is not None
        else payload.get("OpponentScore")
    )

    # Support team-index format: blue_score/orange_score + local_team (0=blue, 1=orange)
    if score_for is None or score_against is None:
        blue = _coerce_int(
            payload.get("blue_score")
            if payload.get("blue_score") is not None
            else payload.get("BlueScore")
        )
        orange = _coerce_int(
            payload.get("orange_score")
            if payload.get("orange_score") is not None
            else payload.get("OrangeScore")
        )
        local_team = _coerce_int(
            payload.get("local_team")
            if payload.get("local_team") is not None
            else payload.get("player_team")
            if payload.get("player_team") is not None
            else payload.get("LocalTeam")
        )
        if blue is not None and orange is not None:
            if local_team == 1:
                score_for, score_against = orange, blue
            else:
                score_for, score_against = blue, orange

    # Support teams / Teams array or dict (top-level or flattened from Game/game):
    # - [{"score": 3, "is_local": true}, {"score": 1, "is_local": false}]
    # - Official MatchStatsExporter_TA: [{"TeamNum": 0, "Score": 3}, {"TeamNum": 1, "Score": 1}]
    teams_raw = _extract_teams_list(payload)
    if (score_for is None or score_against is None) and teams_raw:
        local_entry = next(
            (
                t
                for t in teams_raw
                if isinstance(t, dict)
                and (t.get("is_local") or t.get("local") or t.get("IsLocal"))
            ),
            None,
        )
        if local_entry is not None:
            other_entry = next(
                (t for t in teams_raw if isinstance(t, dict) and t is not local_entry),
                None,
            )
            if other_entry is not None:
                score_for = _coerce_int(
                    local_entry.get("score")
                    if local_entry.get("score") is not None
                    else local_entry.get("Score")
                    if local_entry.get("Score") is not None
                    else local_entry.get("Goals")
                    if local_entry.get("Goals") is not None
                    else local_entry.get("goals")
                )
                score_against = _coerce_int(
                    other_entry.get("score")
                    if other_entry.get("score") is not None
                    else other_entry.get("Score")
                    if other_entry.get("Score") is not None
                    else other_entry.get("Goals")
                    if other_entry.get("Goals") is not None
                    else other_entry.get("goals")
                )
        else:
            local_team_num = _coerce_int(
                payload.get("local_team")
                if payload.get("local_team") is not None
                else payload.get("LocalTeam")
                if payload.get("LocalTeam") is not None
                else payload.get("LocalTeamNum")
            )
            by_num: dict[int, int] = {}
            for idx, entry in enumerate(teams_raw):
                tnum = _coerce_int(
                    entry.get("TeamNum")
                    if entry.get("TeamNum") is not None
                    else entry.get("team_num")
                    if entry.get("team_num") is not None
                    else entry.get("Team")
                    if entry.get("Team") is not None
                    else entry.get("team")
                )
                tscore = _coerce_int(
                    entry.get("Score")
                    if entry.get("Score") is not None
                    else entry.get("score")
                    if entry.get("score") is not None
                    else entry.get("Goals")
                    if entry.get("Goals") is not None
                    else entry.get("goals")
                )
                if tscore is not None:
                    by_num[tnum if tnum is not None else idx] = tscore
            if 0 in by_num and 1 in by_num:
                if local_team_num == 1:
                    score_for, score_against = by_num[1], by_num[0]
                else:
                    score_for, score_against = by_num[0], by_num[1]

    final_for = score_for if score_for is not None else 0
    final_against = score_against if score_against is not None else 0

    raw_result = payload.get("result") or payload.get("Result")
    if isinstance(raw_result, str):
        upper = raw_result.strip().upper()
        if upper in ("W", "WIN", "VICTORY"):
            return final_for, final_against, "W"
        if upper in ("L", "LOSS", "LOSE", "DEFEAT"):
            return final_for, final_against, "L"

    for bool_key in ("won", "is_win", "bWon", "victory"):
        if isinstance(payload.get(bool_key), bool):
            return final_for, final_against, ("W" if payload[bool_key] else "L")

    winner_team = _extract_winner_team(payload)
    local_team_num = _coerce_int(
        payload.get("local_team")
        if payload.get("local_team") is not None
        else payload.get("LocalTeam")
        if payload.get("LocalTeam") is not None
        else payload.get("LocalTeamNum")
    )
    if winner_team in (0, 1) and local_team_num is not None:
        return final_for, final_against, ("W" if winner_team == local_team_num else "L")

    inferred: MatchResult = "W" if final_for > final_against else "L"
    return final_for, final_against, inferred


def _find_local_player(
    players: list[Any],
    local_player_name: str = "",
) -> dict[str, Any] | None:
    """Identify the local player's scoreboard entry from a Players list."""
    target_name = local_player_name.strip().lower()
    for entry in players:
        if not isinstance(entry, dict):
            continue
        if entry.get("IsLocal") or entry.get("is_local") or entry.get("bIsLocal"):
            return entry
    if target_name:
        for entry in players:
            if not isinstance(entry, dict):
                continue
            name = str(entry.get("Name") or entry.get("name") or "").strip().lower()
            if name and name == target_name:
                return entry
    return None


def _extract_player_team(player: dict[str, Any]) -> int | None:
    return _coerce_int(
        player.get("TeamNum")
        if player.get("TeamNum") is not None
        else player.get("team_num")
        if player.get("team_num") is not None
        else player.get("Team")
        if player.get("Team") is not None
        else player.get("team")
    )


def _extract_player_score(player: dict[str, Any]) -> int:
    val = _coerce_int(
        player.get("Score")
        if player.get("Score") is not None
        else player.get("score")
    )
    return val if val is not None else 0


def _extract_player_name(player: dict[str, Any]) -> str:
    for key in ("Name", "name", "PlayerName", "player_name"):
        raw = player.get(key)
        if isinstance(raw, str) and raw.strip():
            return raw.strip()
    return ""


def _extract_player_id(player: dict[str, Any], fallback_name: str) -> str:
    for key in (
        "PrimaryId",
        "primary_id",
        "UniqueId",
        "unique_id",
        "OnlineId",
        "online_id",
        "PlayerId",
        "player_id",
        "Id",
        "id",
    ):
        raw = player.get(key)
        if raw is None or isinstance(raw, bool):
            continue
        cleaned = str(raw).strip()
        if cleaned and cleaned not in ("0", "None", "null"):
            return cleaned
    return f"name:{fallback_name.strip().lower()}" if fallback_name.strip() else ""


def _extract_platform_from_id(player_id: str) -> str:
    if "|" in player_id:
        return player_id.split("|", 1)[0].strip()
    return ""


def _is_bot_player(player: dict[str, Any]) -> bool:
    for key in ("bBot", "IsBot", "is_bot", "Bot", "bot"):
        val = player.get(key)
        if isinstance(val, bool) and val:
            return True
    return False


def _extract_is_mvp(
    payload: dict[str, Any],
    result: MatchResult,
    *,
    playlist_id: int | None = None,
    local_player_name: str = "",
) -> bool:
    """Determine whether the local player earned MVP in a won match."""
    if result != "W":
        return False

    # 1) Direct boolean flags (if sent by Stats API or custom bridge)
    for key in ("is_mvp", "IsMVP", "bIsMVP", "isMvp"):
        if isinstance(payload.get(key), bool):
            return payload[key]
    if isinstance(payload.get("mvp"), bool):
        return payload["mvp"]
    if isinstance(payload.get("MVP"), bool):
        return payload["MVP"]

    # 2) Explicit MVP player object or name
    mvp_raw = payload.get("mvp_player") or payload.get("MVPPlayer") or payload.get("MVP")
    if isinstance(mvp_raw, dict):
        if mvp_raw.get("IsLocal") or mvp_raw.get("is_local") or mvp_raw.get("bIsLocal"):
            return True
        if local_player_name.strip():
            mvp_name = str(mvp_raw.get("Name") or mvp_raw.get("name") or "").strip().lower()
            if mvp_name and mvp_name == local_player_name.strip().lower():
                return True
    elif isinstance(mvp_raw, str) and local_player_name.strip():
        if mvp_raw.strip().lower() == local_player_name.strip().lower():
            return True

    # 3) Derive MVP from official Rocket League scoreboard (`Players` list):
    #    In team playlists (not 1v1), the winning team's top-scoring player is MVP.
    if playlist_id == 10:
        return False

    players_raw = _extract_players_list(payload)
    if not players_raw:
        return False

    local_player = _find_local_player(players_raw, local_player_name=local_player_name)
    if local_player is None:
        return False

    local_team = _extract_player_team(local_player)
    if local_team is None:
        return False

    teammates = [
        p
        for p in players_raw
        if isinstance(p, dict) and _extract_player_team(p) == local_team
    ]
    # Require a team match (2+ teammates, or explicitly a team playlist even if a teammate left).
    if len(teammates) < 2 and playlist_id not in TEAM_PLAYLIST_IDS:
        return False

    local_score = _extract_player_score(local_player)
    if local_score <= 0:
        return False

    max_team_score = max(_extract_player_score(p) for p in teammates)
    return local_score >= max_team_score


def parse_stats_api_message(
    raw_message: dict[str, Any],
    *,
    local_player_name: str = "",
) -> MatchStartedEvent | MatchEndedEvent | None:
    """Convert a decoded JSON payload from TAStatsAPI into a domain event."""
    if not isinstance(raw_message, dict):
        return None

    merged = _flatten_envelope(raw_message)

    # If local_team isn't explicitly set, infer it from Players when available.
    if (
        merged.get("local_team") is None
        and merged.get("LocalTeam") is None
        and merged.get("LocalTeamNum") is None
    ):
        players_raw = _extract_players_list(merged)
        if players_raw:
            local_player = _find_local_player(players_raw, local_player_name=local_player_name)
            if local_player is not None:
                inferred_team = _extract_player_team(local_player)
                if inferred_team is not None:
                    merged["LocalTeamNum"] = inferred_team

    event_name = str(
        merged.get("event")
        or merged.get("Event")
        or merged.get("type")
        or merged.get("Type")
        or ""
    ).strip().lower()
    if ":" in event_name:
        event_name = event_name.split(":", 1)[1].strip()

    playlist_id = _extract_playlist_id(merged)
    match_guid_raw = (
        merged.get("MatchGuid")
        or merged.get("MatchGUID")
        or merged.get("match_guid")
        or merged.get("match_id")
    )
    match_guid = str(match_guid_raw) if match_guid_raw else None

    if event_name in _MATCH_START_EVENTS:
        return MatchStartedEvent(
            playlist_id=playlist_id,
            match_guid=match_guid,
            timestamp=utc_now(),
        )

    if event_name in _MATCH_END_EVENTS:
        if _is_cancelled_match_payload(merged):
            return None
        score_for, score_against, result = _extract_scores_and_result(merged)
        is_mvp = _extract_is_mvp(
            merged,
            result,
            playlist_id=playlist_id,
            local_player_name=local_player_name,
        )
        return MatchEndedEvent(
            playlist_id=playlist_id,
            result=result,
            score_for=score_for,
            score_against=score_against,
            match_guid=match_guid,
            is_mvp=is_mvp,
            timestamp=utc_now(),
        )

    return None


class StatsApiSessionTracker:
    """Stateful interpreter over the live TAStatsAPI stream.

    Caches `Players`, `Teams`, and `LocalTeamNum` from periodic `UpdateState`
    frames so that `MatchEnded` can accurately resolve both score and MVP status.
    """

    def __init__(self, *, local_player_name: str = "") -> None:
        self._local_player_name = local_player_name
        self._last_players: list[dict[str, Any]] = []
        self._last_teams: list[dict[str, Any]] = []
        self._local_team_num: int | None = None
        self._last_playlist_id: int | None = None
        self._current_match_guid: str | None = None
        self._match_started_real_play: bool = False
        self._emitted_end_guids: set[str] = set()
        self._lobby_players_by_id: dict[str, LobbyPlayerInfo] = {}
        self._last_emitted_roster_sig: tuple[str, ...] = ()
        self._pending_lobby_roster: LobbyRosterEvent | None = None
        self._kickoff_emitted_guids: set[str] = set()
        self._pending_kickoff_guid: str | None = None
        self._pending_cancelled_match: tuple[int | None, str] | None = None
        # Personal live-match telemetry (local player ONLY, never rivals)
        self._arena: str = ""
        self._went_overtime: bool = False
        self._overtime_seconds: float = 0.0
        self._min_regulation_seconds: float | None = None
        self._last_clock_seconds: float | None = None
        self._last_is_overtime: bool = False
        self._local_player_id: str = ""
        self._local_nickname: str = ""
        self._local_stats: dict[str, int] = self._empty_local_stats()
        self._local_loadout_json: str = "{}"
        self._goals_timeline: list[MatchGoalTelemetry] = []
        self._last_score_pair: tuple[int, int] = (0, 0)
        self._last_goal_monotonic: float = 0.0
        self._goal_replay_ended_since_last_goal: bool = True
        self._prev_local_goals: int = 0
        self._prev_local_assists: int = 0
        self._personal_events: list[MatchEventTelemetry] = []
        self._pending_match_telemetry: MatchTelemetryEvent | None = None

    @staticmethod
    def _empty_local_stats() -> dict[str, int]:
        return {
            "score": 0,
            "goals": 0,
            "assists": 0,
            "saves": 0,
            "shots": 0,
            "demos": 0,
            "touches": 0,
            "car_touches": 0,
        }

    def _reset_active_match(self) -> None:
        self._last_players = []
        self._last_teams = []
        self._local_team_num = None
        self._last_playlist_id = None
        self._current_match_guid = None
        self._match_started_real_play = False
        self._lobby_players_by_id = {}
        self._last_emitted_roster_sig = ()
        self._pending_lobby_roster = None
        self._pending_kickoff_guid = None
        self._arena = ""
        self._went_overtime = False
        self._overtime_seconds = 0.0
        self._min_regulation_seconds = None
        self._last_clock_seconds = None
        self._last_is_overtime = False
        self._local_player_id = ""
        self._local_nickname = ""
        self._local_stats = self._empty_local_stats()
        self._local_loadout_json = "{}"
        self._goals_timeline = []
        self._last_score_pair = (0, 0)
        self._last_goal_monotonic = 0.0
        self._goal_replay_ended_since_last_goal = True
        self._prev_local_goals = 0
        self._prev_local_assists = 0
        self._personal_events = []

    def pop_pending_lobby_roster(self) -> LobbyRosterEvent | None:
        evt = self._pending_lobby_roster
        self._pending_lobby_roster = None
        return evt

    def pop_pending_kickoff_guid(self) -> str | None:
        guid = self._pending_kickoff_guid
        self._pending_kickoff_guid = None
        return guid

    def pop_pending_match_telemetry(self) -> MatchTelemetryEvent | None:
        evt = self._pending_match_telemetry
        self._pending_match_telemetry = None
        return evt

    def pop_pending_cancelled_match(self) -> tuple[int | None, str] | None:
        cancelled = self._pending_cancelled_match
        self._pending_cancelled_match = None
        return cancelled

    def _is_cancelled_end(self, payload: dict[str, Any]) -> bool:
        if _is_cancelled_match_payload(payload):
            return True
        if _has_explicit_match_outcome(payload):
            return False
        score_for, score_against, _ = _extract_scores_and_result(payload)
        return score_for == 0 and score_against == 0 and not self._match_started_real_play

    def _handle_cancelled_match(
        self,
        *,
        match_guid: str | None,
        playlist_id: int | None,
        reason: str,
    ) -> None:
        guid_key = (match_guid or self._current_match_guid or "").strip()
        if guid_key:
            self._emitted_end_guids.add(guid_key)
        pl = playlist_id if playlist_id is not None else self._last_playlist_id
        self._pending_cancelled_match = (pl, guid_key)
        get_logger().info(
            "[StatsAPI] Partido cancelado (%s, pl=%s guid=%s) -> ignorado sin registrar.",
            reason,
            pl,
            guid_key or "-",
        )
        self._reset_active_match()

    def _is_local_ref(self, ref: Any) -> bool:
        """Return True if a player dict/string reference identifies the local player."""
        if ref is None:
            return False
        local_name_low = (self._local_nickname or self._local_player_name).strip().lower()
        local_id_low = self._local_player_id.strip().lower()
        if isinstance(ref, dict):
            if ref.get("IsLocal") or ref.get("is_local") or ref.get("bIsLocal"):
                return True
            ref_name = _extract_player_name(ref).strip().lower()
            ref_id = _extract_player_id(ref, ref_name).strip().lower()
            if local_id_low and ref_id and ref_id == local_id_low:
                return True
            if local_name_low and ref_name and ref_name == local_name_low:
                return True
            return False
        if isinstance(ref, str):
            val = ref.strip().lower()
            if not val:
                return False
            if local_id_low and val == local_id_low:
                return True
            if local_name_low and val == local_name_low:
                return True
        return False

    def _update_local_telemetry(self, local_p: dict[str, Any]) -> None:
        """Update cached stats for ONLY the local player (never rivals/teammates)."""
        name = _extract_player_name(local_p)
        if name:
            self._local_nickname = name
        pid = _extract_player_id(local_p, name)
        if pid:
            self._local_player_id = pid

        field_map = (
            ("score", ("Score", "score")),
            ("goals", ("Goals", "goals")),
            ("assists", ("Assists", "assists")),
            ("saves", ("Saves", "saves")),
            ("shots", ("Shots", "shots")),
            ("demos", ("Demos", "demos", "Demolishes", "demolishes")),
            ("touches", ("Touches", "touches")),
            ("car_touches", ("CarTouches", "car_touches")),
        )
        for target_key, source_keys in field_map:
            for sk in source_keys:
                val = _coerce_int(local_p.get(sk))
                if val is not None and val >= 0:
                    if val > self._local_stats[target_key]:
                        self._local_stats[target_key] = val
                    break

        loadout = local_p.get("Loadout") if "Loadout" in local_p else local_p.get("loadout")
        if loadout and self._local_loadout_json == "{}":
            try:
                serialized = json.dumps(loadout, ensure_ascii=False, sort_keys=True)
                if serialized and serialized not in ("null", "{}", "[]"):
                    self._local_loadout_json = serialized
            except (TypeError, ValueError):
                pass

    def _record_goal_from_event(self, merged: dict[str, Any]) -> None:
        """Capture an explicit GoalScored event (team + local scorer/assister + speed)."""
        scorer_ref = (
            merged.get("Scorer")
            or merged.get("scorer")
            or merged.get("ScorerPlayer")
            or merged.get("scorer_player")
        )
        assister_ref = (
            merged.get("Assister")
            or merged.get("assister")
            or merged.get("AssisterPlayer")
            or merged.get("assister_player")
        )
        scored_by_local = self._is_local_ref(scorer_ref)
        assisted_by_local = self._is_local_ref(assister_ref)

        scoring_team = _coerce_int(
            merged.get("ScorerTeamNum")
            if merged.get("ScorerTeamNum") is not None
            else merged.get("TeamNum")
            if merged.get("TeamNum") is not None
            else merged.get("team_num")
        )
        if scoring_team is None and isinstance(scorer_ref, dict):
            scoring_team = _extract_player_team(scorer_ref)

        is_for_us: bool | None = None
        if scoring_team in (0, 1) and self._local_team_num in (0, 1):
            is_for_us = scoring_team == self._local_team_num
        elif scored_by_local or assisted_by_local:
            is_for_us = True
        if is_for_us is None:
            return

        goal_speed = _coerce_float(
            merged.get("GoalSpeed")
            if merged.get("GoalSpeed") is not None
            else merged.get("goal_speed")
            if merged.get("goal_speed") is not None
            else merged.get("BallSpeed")
            if merged.get("BallSpeed") is not None
            else merged.get("goalspeed")
        )

        # Rocket League's TAStatsAPI emits:
        # 1) a second dummy GoalScored packet with GoalSpeed=0.0 at the exact same clock, AND
        # 2) sometimes an UpdateState score change milliseconds BEFORE GoalScored (which
        #    _detect_score_change_goal recorded with goal_speed=None).
        # Use REAL wall-clock time (time.monotonic()) + GoalReplayEnd boundary so a genuine
        # 0:01 -> 0:00 kickoff keep-up goal (separated by replay + kickoff countdown in real
        # time) is NEVER mistaken for a duplicate!
        now_mono = time.monotonic()
        if self._goals_timeline and not self._goal_replay_ended_since_last_goal:
            last_g = self._goals_timeline[-1]
            same_ot = last_g.is_overtime == self._last_is_overtime
            real_dt = now_mono - self._last_goal_monotonic
            clock_diff = (
                abs(last_g.clock_seconds - self._last_clock_seconds)
                if (self._last_clock_seconds is not None and last_g.clock_seconds is not None)
                else None
            )
            if same_ot and clock_diff is not None and clock_diff < 0.5 and (
                (goal_speed is not None and goal_speed <= 0.0)
                or (scorer_ref is None and assister_ref is None)
            ):
                return
            if (
                same_ot
                and last_g.is_for_us == is_for_us
                and last_g.goal_speed is None
                and real_dt <= 2.5
            ):
                self._goals_timeline[-1] = MatchGoalTelemetry(
                    goal_index=last_g.goal_index,
                    clock_seconds=last_g.clock_seconds,
                    is_overtime=last_g.is_overtime,
                    is_for_us=is_for_us,
                    scored_by_local=last_g.scored_by_local or scored_by_local,
                    assisted_by_local=last_g.assisted_by_local or assisted_by_local,
                    goal_speed=round(goal_speed, 2) if (goal_speed is not None and goal_speed > 0.0) else None,
                    score_for_after=last_g.score_for_after,
                    score_against_after=last_g.score_against_after,
                )
                self._prev_local_goals = max(self._prev_local_goals, self._local_stats["goals"])
                self._prev_local_assists = max(self._prev_local_assists, self._local_stats["assists"])
                return

        prev_for, prev_against = self._last_score_pair
        new_for = prev_for + (1 if is_for_us else 0)
        new_against = prev_against + (0 if is_for_us else 1)
        self._last_score_pair = (new_for, new_against)

        if self._goals_timeline:
            last_g = self._goals_timeline[-1]
            if last_g.score_for_after == new_for and last_g.score_against_after == new_against:
                return

        self._goals_timeline.append(
            MatchGoalTelemetry(
                goal_index=len(self._goals_timeline) + 1,
                clock_seconds=self._last_clock_seconds,
                is_overtime=self._last_is_overtime,
                is_for_us=is_for_us,
                scored_by_local=scored_by_local,
                assisted_by_local=assisted_by_local,
                goal_speed=round(goal_speed, 2) if goal_speed is not None else None,
                score_for_after=new_for,
                score_against_after=new_against,
            )
        )
        self._last_goal_monotonic = now_mono
        self._goal_replay_ended_since_last_goal = False
        self._prev_local_goals = max(self._prev_local_goals, self._local_stats["goals"])
        self._prev_local_assists = max(self._prev_local_assists, self._local_stats["assists"])

    def _detect_score_change_goal(self, teams: list[dict[str, Any]]) -> None:
        """Fallback goal-timeline recorder when TAStatsAPI updates Teams score without GoalScored."""
        if self._local_team_num not in (0, 1):
            return
        score_for, score_against, _ = _extract_scores_and_result(
            {"Teams": teams, "LocalTeamNum": self._local_team_num}
        )
        prev_for, prev_against = self._last_score_pair
        if score_for < prev_for or score_against < prev_against:
            return
        if score_for == prev_for and score_against == prev_against:
            self._prev_local_goals = self._local_stats["goals"]
            self._prev_local_assists = self._local_stats["assists"]
            return

        # One or both sides incremented; avoid duplicating a GoalScored event that already
        # recorded this exact goal within 2.5s of REAL wall-clock time (before GoalReplayEnd).
        now_mono = time.monotonic()

        def _already_recorded_recently(for_us: bool) -> bool:
            if not self._goals_timeline or self._goal_replay_ended_since_last_goal:
                return False
            last_g = self._goals_timeline[-1]
            if last_g.is_for_us != for_us or last_g.is_overtime != self._last_is_overtime:
                return False
            return (now_mono - self._last_goal_monotonic) <= 2.5

        if score_for > prev_for and not _already_recorded_recently(True):
            scored_by_local = self._local_stats["goals"] > self._prev_local_goals
            assisted_by_local = (
                not scored_by_local
                and self._local_stats["assists"] > self._prev_local_assists
            )
            self._goals_timeline.append(
                MatchGoalTelemetry(
                    goal_index=len(self._goals_timeline) + 1,
                    clock_seconds=self._last_clock_seconds,
                    is_overtime=self._last_is_overtime,
                    is_for_us=True,
                    scored_by_local=scored_by_local,
                    assisted_by_local=assisted_by_local,
                    goal_speed=None,
                    score_for_after=score_for,
                    score_against_after=score_against,
                )
            )
            self._last_goal_monotonic = now_mono
            self._goal_replay_ended_since_last_goal = False
        if score_against > prev_against and not _already_recorded_recently(False):
            self._goals_timeline.append(
                MatchGoalTelemetry(
                    goal_index=len(self._goals_timeline) + 1,
                    clock_seconds=self._last_clock_seconds,
                    is_overtime=self._last_is_overtime,
                    is_for_us=False,
                    scored_by_local=False,
                    assisted_by_local=False,
                    goal_speed=None,
                    score_for_after=score_for,
                    score_against_after=score_against,
                )
            )
            self._last_goal_monotonic = now_mono
            self._goal_replay_ended_since_last_goal = False
        self._last_score_pair = (score_for, score_against)
        self._prev_local_goals = self._local_stats["goals"]
        self._prev_local_assists = self._local_stats["assists"]

    def _record_personal_event(self, event_name: str, merged: dict[str, Any]) -> None:
        """Keep ONLY personal stat events belonging to the local player (drop rivals/teammates)."""
        if not self._current_match_guid or len(self._personal_events) >= 200:
            return
        main_ref = (
            merged.get("MainTarget")
            or merged.get("main_target")
            or merged.get("Player")
            or merged.get("player")
            or merged.get("PlayerName")
            or merged.get("PrimaryId")
        )
        # If a player target is present, require it to be the local player.
        if main_ref is not None and not self._is_local_ref(main_ref):
            return
        stat_type = str(
            merged.get("EventName")
            or merged.get("StatName")
            or merged.get("stat_name")
            or merged.get("Type")
            or event_name
        ).strip()
        if not stat_type:
            return
        compact_payload: dict[str, Any] = {}
        for k in ("EventName", "StatName", "stat_name", "StatValue", "Value", "Points"):
            if k in merged and merged[k] is not None:
                compact_payload[k] = merged[k]
        try:
            payload_json = json.dumps(compact_payload, ensure_ascii=False, sort_keys=True)
        except (TypeError, ValueError):
            payload_json = "{}"
        self._personal_events.append(
            MatchEventTelemetry(
                event_type=stat_type,
                clock_seconds=self._last_clock_seconds,
                is_overtime=self._last_is_overtime,
                payload_json=payload_json,
            )
        )

    def _finalize_match_telemetry(
        self,
        *,
        match_guid: str | None,
        playlist_id: int | None,
        result: MatchResult,
        score_for: int,
        score_against: int,
        is_mvp: bool,
        ended_early: bool,
        played_at: Any,
    ) -> None:
        """Package accumulated personal telemetry into a single write-ready event."""
        guid = (match_guid or self._current_match_guid or "").strip()
        if not guid:
            return
        if self._went_overtime:
            duration_sec = 300 + round(max(0.0, self._overtime_seconds))
        elif self._min_regulation_seconds is not None:
            duration_sec = max(0, round(300.0 - min(300.0, self._min_regulation_seconds)))
        else:
            duration_sec = 0

        self._pending_match_telemetry = MatchTelemetryEvent(
            match_guid=guid,
            playlist_id=playlist_id if playlist_id is not None else self._last_playlist_id,
            arena=self._arena,
            result=result,
            score_for=score_for,
            score_against=score_against,
            went_overtime=self._went_overtime,
            overtime_seconds=round(max(0.0, self._overtime_seconds)),
            duration_seconds=duration_sec,
            ended_early=ended_early,
            is_mvp=is_mvp,
            local_player_id=self._local_player_id,
            local_nickname=self._local_nickname or self._local_player_name,
            local_team_num=self._local_team_num,
            score=self._local_stats["score"],
            goals=self._local_stats["goals"],
            assists=self._local_stats["assists"],
            saves=self._local_stats["saves"],
            shots=self._local_stats["shots"],
            demos=self._local_stats["demos"],
            touches=self._local_stats["touches"],
            car_touches=self._local_stats["car_touches"],
            loadout_json=self._local_loadout_json,
            goals_timeline=tuple(self._goals_timeline),
            events=tuple(self._personal_events),
            played_at=played_at,
        )

    def _refresh_lobby_players(self, players: list[dict[str, Any]]) -> None:
        """Accumulate non-local players (teammates & opponents) for active online matches."""
        if not self._current_match_guid or self._local_team_num not in (0, 1):
            return
        if self._last_playlist_id is not None and self._last_playlist_id not in PLAYLISTS:
            return

        local_p = _find_local_player(players, local_player_name=self._local_player_name)
        local_name_low = self._local_player_name.strip().lower()
        local_id = (
            _extract_player_id(local_p, _extract_player_name(local_p))
            if local_p is not None
            else ""
        )

        for entry in players:
            if not isinstance(entry, dict) or _is_bot_player(entry):
                continue
            if entry is local_p or entry.get("IsLocal") or entry.get("is_local") or entry.get("bIsLocal"):
                continue
            name = _extract_player_name(entry)
            if not name:
                continue
            if local_name_low and name.lower() == local_name_low:
                continue
            pid = _extract_player_id(entry, name)
            if not pid or (local_id and pid == local_id):
                continue
            team_num = _extract_player_team(entry)
            if team_num not in (0, 1):
                continue
            relation: PlayerRelation = "teammate" if team_num == self._local_team_num else "opponent"
            self._lobby_players_by_id[pid] = LobbyPlayerInfo(
                player_id=pid,
                nickname=name,
                relation=relation,
                platform=_extract_platform_from_id(pid),
            )

        if not self._lobby_players_by_id:
            return

        teammates = tuple(
            p for p in self._lobby_players_by_id.values() if p.relation == "teammate"
        )
        opponents = tuple(
            p for p in self._lobby_players_by_id.values() if p.relation == "opponent"
        )
        sig = tuple(
            sorted(f"{p.relation}:{p.player_id}:{p.nickname}" for p in self._lobby_players_by_id.values())
        )
        if sig != self._last_emitted_roster_sig and self._current_match_guid not in self._kickoff_emitted_guids:
            self._last_emitted_roster_sig = sig
            self._pending_lobby_roster = LobbyRosterEvent(
                match_guid=self._current_match_guid,
                playlist_id=self._last_playlist_id,
                teammates=teammates,
                opponents=opponents,
                timestamp=utc_now(),
            )

    def _mark_kickoff_started(self) -> None:
        if (
            self._current_match_guid
            and self._current_match_guid not in self._kickoff_emitted_guids
        ):
            self._kickoff_emitted_guids.add(self._current_match_guid)
            self._pending_kickoff_guid = self._current_match_guid

    def set_local_player_name(self, name: str) -> None:
        self._local_player_name = name.strip()

    def process_message(
        self, raw_message: dict[str, Any]
    ) -> MatchStartedEvent | MatchEndedEvent | None:
        if not isinstance(raw_message, dict):
            return None

        merged = _flatten_envelope(raw_message)
        event_name = str(
            merged.get("event")
            or merged.get("Event")
            or merged.get("type")
            or merged.get("Type")
            or ""
        ).strip().lower()
        # Strip optional namespace prefixes like "game:update_state" / "game:match_ended".
        if ":" in event_name:
            event_name = event_name.split(":", 1)[1].strip()

        if event_name in _MATCH_START_EVENTS:
            guid_raw = merged.get("MatchGuid") or merged.get("MatchGUID") or merged.get("match_guid")
            guid = str(guid_raw).strip() if guid_raw else None
            if guid is None or guid != self._current_match_guid:
                self._reset_active_match()
                self._current_match_guid = guid
            pl = _extract_playlist_id(merged)
            if pl is not None:
                self._last_playlist_id = pl
            return parse_stats_api_message(merged, local_player_name=self._local_player_name)

        if event_name in _GOAL_ACTIVITY_EVENTS:
            guid_raw = merged.get("MatchGuid") or merged.get("MatchGUID") or merged.get("match_guid")
            guid = str(guid_raw).strip() if guid_raw else None
            if guid and not self._current_match_guid:
                self._current_match_guid = guid
            if self._current_match_guid and (guid is None or guid == self._current_match_guid):
                self._match_started_real_play = True
                self._mark_kickoff_started()
                if event_name in _GOAL_SCORED_EVENTS:
                    self._record_goal_from_event(merged)
                else:
                    # GoalReplayWillEnd / GoalReplayEnd -> returning to kickoff; next goal is always distinct
                    self._goal_replay_ended_since_last_goal = True
            return None

        if event_name in _STAT_FEED_EVENTS:
            self._record_personal_event(event_name, merged)
            return None

        if event_name in ("updatestate", "update_state"):
            pl = _extract_playlist_id(merged)
            if pl is not None:
                self._last_playlist_id = pl

            guid_raw = merged.get("MatchGuid") or merged.get("MatchGUID") or merged.get("match_guid")
            if guid_raw:
                guid_str = str(guid_raw).strip()
                if guid_str:
                    self._current_match_guid = guid_str

            arena_raw = merged.get("Arena") or merged.get("arena") or merged.get("MapName")
            if isinstance(arena_raw, str) and arena_raw.strip():
                self._arena = arena_raw.strip()

            # Read clock + overtime first so any goal detected on this frame gets the exact clock.
            is_ot = merged.get("bOvertime") is True or merged.get("is_overtime") is True
            time_raw = (
                merged.get("TimeSeconds")
                if merged.get("TimeSeconds") is not None
                else merged.get("time_seconds")
            )
            time_val = _coerce_float(time_raw)
            if time_val is not None and time_val >= 0.0:
                self._last_clock_seconds = time_val
            self._last_is_overtime = is_ot

            if is_ot:
                self._went_overtime = True
                self._match_started_real_play = True
                self._mark_kickoff_started()
                if time_val is not None and time_val > self._overtime_seconds:
                    self._overtime_seconds = time_val
            elif time_val is not None:
                if 0.0 <= time_val <= 300.5:
                    if self._min_regulation_seconds is None or time_val < self._min_regulation_seconds:
                        self._min_regulation_seconds = time_val
                if 0.0 <= time_val <= 299.5:
                    self._mark_kickoff_started()
                if 0.0 <= time_val <= 285.0:
                    self._match_started_real_play = True

            players = _extract_players_list(merged)
            if players:
                self._last_players = players
                local_p = _find_local_player(
                    self._last_players, local_player_name=self._local_player_name
                )
                if local_p is not None:
                    self._local_team_num = _extract_player_team(local_p)
                    self._update_local_telemetry(local_p)
                self._refresh_lobby_players(players)

            teams = _extract_teams_list(merged)
            if teams:
                self._last_teams = teams
                for t_entry in teams:
                    if isinstance(t_entry, dict):
                        sc = _coerce_int(
                            t_entry.get("Score")
                            if t_entry.get("Score") is not None
                            else t_entry.get("score")
                            if t_entry.get("score") is not None
                            else t_entry.get("Goals")
                            if t_entry.get("Goals") is not None
                            else t_entry.get("goals")
                        )
                        if sc is not None and sc > 0:
                            self._match_started_real_play = True
                            self._mark_kickoff_started()
                self._detect_score_change_goal(teams)

            is_ended = (
                merged.get("IsMatchEnded") is True
                or merged.get("bIsMatchEnded") is True
                or merged.get("is_match_ended") is True
            )
            if is_ended:
                if (
                    self._current_match_guid is not None
                    and self._current_match_guid in self._emitted_end_guids
                ):
                    return None
                synthetic = dict(merged)
                synthetic["Event"] = "MatchEnded"
                if self._local_team_num is not None and synthetic.get("LocalTeamNum") is None:
                    synthetic["LocalTeamNum"] = self._local_team_num
                if self._last_playlist_id is not None and _extract_playlist_id(synthetic) is None:
                    synthetic["PlaylistId"] = self._last_playlist_id
                if self._is_cancelled_end(synthetic):
                    self._handle_cancelled_match(
                        match_guid=self._current_match_guid,
                        playlist_id=_extract_playlist_id(synthetic),
                        reason="UpdateState IsMatchEnded sin ganador",
                    )
                    return None
                evt = parse_stats_api_message(
                    synthetic, local_player_name=self._local_player_name
                )
                if isinstance(evt, MatchEndedEvent):
                    if evt.playlist_id is not None and evt.playlist_id not in PLAYLISTS:
                        if self._current_match_guid:
                            self._emitted_end_guids.add(self._current_match_guid)
                        get_logger().info(
                            "[StatsAPI] Ignorado partido no competitivo (pl=%s guid=%s).",
                            evt.playlist_id,
                            evt.match_guid or self._current_match_guid,
                        )
                        return None
                    if self._current_match_guid:
                        self._emitted_end_guids.add(self._current_match_guid)
                    if self._lobby_players_by_id:
                        evt = MatchEndedEvent(
                            playlist_id=evt.playlist_id,
                            result=evt.result,
                            score_for=evt.score_for,
                            score_against=evt.score_against,
                            match_guid=evt.match_guid or self._current_match_guid,
                            is_mvp=evt.is_mvp,
                            lobby_players=tuple(self._lobby_players_by_id.values()),
                            timestamp=evt.timestamp,
                        )
                    self._finalize_match_telemetry(
                        match_guid=evt.match_guid or self._current_match_guid,
                        playlist_id=evt.playlist_id,
                        result=evt.result,
                        score_for=evt.score_for,
                        score_against=evt.score_against,
                        is_mvp=evt.is_mvp,
                        ended_early=False,
                        played_at=evt.timestamp,
                    )
                return evt
            return None

        if event_name in _MATCH_END_EVENTS:
            enriched = dict(merged)
            if not _extract_players_list(enriched) and self._last_players:
                enriched["Players"] = self._last_players
            if not _extract_teams_list(enriched) and self._last_teams:
                enriched["Teams"] = self._last_teams
            if (
                enriched.get("LocalTeamNum") is None
                and enriched.get("LocalTeam") is None
                and enriched.get("local_team") is None
                and self._local_team_num is not None
            ):
                enriched["LocalTeamNum"] = self._local_team_num
            if _extract_playlist_id(enriched) is None and self._last_playlist_id is not None:
                enriched["PlaylistId"] = self._last_playlist_id

            raw_guid = (
                enriched.get("MatchGuid")
                or enriched.get("MatchGUID")
                or enriched.get("match_guid")
                or enriched.get("match_id")
            )
            guid_candidate = str(raw_guid).strip() if raw_guid else self._current_match_guid
            if guid_candidate is not None and guid_candidate in self._emitted_end_guids:
                return None

            if self._is_cancelled_end(enriched):
                self._handle_cancelled_match(
                    match_guid=guid_candidate,
                    playlist_id=_extract_playlist_id(enriched),
                    reason="MatchEnded sin ganador / cancelado",
                )
                return None

            evt = parse_stats_api_message(enriched, local_player_name=self._local_player_name)
            if isinstance(evt, MatchEndedEvent):
                guid_key = evt.match_guid or self._current_match_guid
                if evt.playlist_id is not None and evt.playlist_id not in PLAYLISTS:
                    if guid_key is not None:
                        self._emitted_end_guids.add(guid_key)
                    get_logger().info(
                        "[StatsAPI] Ignorado partido no competitivo (pl=%s guid=%s).",
                        evt.playlist_id,
                        guid_key,
                    )
                    return None
                if guid_key is not None:
                    if guid_key in self._emitted_end_guids:
                        return None
                    self._emitted_end_guids.add(guid_key)
                if self._lobby_players_by_id:
                    evt = MatchEndedEvent(
                        playlist_id=evt.playlist_id,
                        result=evt.result,
                        score_for=evt.score_for,
                        score_against=evt.score_against,
                        match_guid=guid_key,
                        is_mvp=evt.is_mvp,
                        lobby_players=tuple(self._lobby_players_by_id.values()),
                        timestamp=evt.timestamp,
                    )
                self._finalize_match_telemetry(
                    match_guid=guid_key,
                    playlist_id=evt.playlist_id,
                    result=evt.result,
                    score_for=evt.score_for,
                    score_against=evt.score_against,
                    is_mvp=evt.is_mvp,
                    ended_early=False,
                    played_at=evt.timestamp,
                )
            return evt

        if event_name in _MATCH_DESTROYED_EVENTS:
            destroyed_raw = (
                merged.get("MatchGuid") or merged.get("MatchGUID") or merged.get("match_guid")
            )
            destroyed_guid = str(destroyed_raw).strip() if destroyed_raw else ""
            guid_key = destroyed_guid
            playlist_id = self._last_playlist_id
            had_real_play = self._match_started_real_play
            saved_teams = list(self._last_teams)
            saved_local_team = self._local_team_num
            saved_lobby_players = tuple(self._lobby_players_by_id.values())

            # Early leave / abandon after a teammate rage-quit fires MatchDestroyed
            # without MatchEnded. Record it as a Loss only for real ranked matches
            # (non-empty MatchGuid, ranked playlist 10/11/13, and actual play elapsed).
            abandoned_evt: MatchEndedEvent | None = None
            if (
                guid_key
                and guid_key not in self._emitted_end_guids
                and had_real_play
                and playlist_id in PLAYLISTS
            ):
                self._emitted_end_guids.add(guid_key)
                score_payload: dict[str, Any] = {}
                if saved_teams:
                    score_payload["Teams"] = saved_teams
                if saved_local_team is not None:
                    score_payload["LocalTeamNum"] = saved_local_team
                score_for, score_against, _inferred = _extract_scores_and_result(score_payload)
                now_ts = utc_now()
                self._finalize_match_telemetry(
                    match_guid=guid_key,
                    playlist_id=playlist_id,
                    result="L",
                    score_for=score_for,
                    score_against=score_against,
                    is_mvp=False,
                    ended_early=True,
                    played_at=now_ts,
                )
                get_logger().info(
                    "[StatsAPI] Abandono/salida anticipada detectada en MatchDestroyed "
                    "(pl=%d score=%d-%d guid=%s) -> registrando como derrota (L).",
                    playlist_id,
                    score_for,
                    score_against,
                    guid_key,
                )
                abandoned_evt = MatchEndedEvent(
                    playlist_id=playlist_id,
                    result="L",
                    score_for=score_for,
                    score_against=score_against,
                    match_guid=guid_key,
                    is_mvp=False,
                    lobby_players=saved_lobby_players,
                    timestamp=now_ts,
                )
            elif (
                guid_key
                and guid_key not in self._emitted_end_guids
                and not had_real_play
                and playlist_id in PLAYLISTS
            ):
                self._emitted_end_guids.add(guid_key)
                self._pending_cancelled_match = (playlist_id, guid_key)
                get_logger().info(
                    "[StatsAPI] Partido destruido antes de empezar (pl=%d guid=%s) -> cancelado/ignorado.",
                    playlist_id,
                    guid_key,
                )

            self._reset_active_match()
            return abandoned_evt

        return None


def decode_json_stream(buffer: str) -> tuple[list[dict[str, Any]], str]:
    """Decode zero or more JSON objects from a streaming text buffer.

    Handles both newline-delimited JSON and concatenated JSON objects cleanly.
    Returns (decoded_objects, remaining_unparsed_buffer).
    """
    decoder = json.JSONDecoder()
    objects: list[dict[str, Any]] = []
    idx = 0
    length = len(buffer)

    while idx < length:
        while idx < length and buffer[idx] in " \t\r\n\x00":
            idx += 1
        if idx >= length:
            break
        try:
            obj, end_idx = decoder.raw_decode(buffer, idx)
        except json.JSONDecodeError:
            # Wait for more bytes unless the buffer contains garbage before '{'.
            next_brace = buffer.find("{", idx + 1)
            if buffer[idx] != "{" and next_brace != -1:
                idx = next_brace
                continue
            break
        if isinstance(obj, dict):
            objects.append(obj)
        idx = end_idx

    return objects, buffer[idx:]


class StatsApiClientWorker(QObject):
    """Qt worker maintaining a resilient connection to 127.0.0.1:49123."""

    match_started = Signal(object)  # MatchStartedEvent
    match_ended = Signal(object)  # MatchEndedEvent
    match_cancelled = Signal(object, str)  # (playlist_id | None, match_guid)
    match_destroyed = Signal(str)  # match_guid ("" for offline/freeplay)
    lobby_roster_updated = Signal(object)  # LobbyRosterEvent
    kickoff_started = Signal(str)  # match_guid (countdown finished -> kickoff GO)
    match_telemetry_ready = Signal(object)  # MatchTelemetryEvent
    connection_changed = Signal(bool)

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 49123,
        *,
        local_player_name: str = "",
        debug_log: bool = False,
        reconnect_initial_sec: float = 2.0,
        reconnect_max_sec: float = 5.0,
    ) -> None:
        super().__init__()
        self._host = host
        self._port = port
        self._debug_log = debug_log
        self._seen_debug_events: set[str] = set()
        self._tracker = StatsApiSessionTracker(local_player_name=local_player_name)
        self._reconnect_initial = reconnect_initial_sec
        self._reconnect_max = reconnect_max_sec
        self._stop_event = threading.Event()
        self._active_socket: socket.socket | None = None
        self._socket_lock = threading.Lock()

    def set_local_player_name(self, name: str) -> None:
        self._tracker.set_local_player_name(name)

    def stop(self) -> None:
        self._stop_event.set()
        with self._socket_lock:
            if self._active_socket is not None:
                try:
                    self._active_socket.close()
                except OSError:
                    pass

    def run(self) -> None:
        """Connect, read JSON events, and auto-reconnect if Rocket League restarts."""
        backoff = self._reconnect_initial
        connected = False

        while not self._stop_event.is_set():
            sock: socket.socket | None = None
            try:
                sock = socket.create_connection((self._host, self._port), timeout=2.0)
                sock.settimeout(1.0)
                with self._socket_lock:
                    self._active_socket = sock

                backoff = self._reconnect_initial
                if not connected:
                    connected = True
                    self.connection_changed.emit(True)

                self._read_loop(sock)
            except OSError:
                pass
            finally:
                with self._socket_lock:
                    self._active_socket = None
                if sock is not None:
                    try:
                        sock.close()
                    except OSError:
                        pass
                if connected:
                    connected = False
                    self.connection_changed.emit(False)

            if not self._stop_event.is_set():
                self._stop_event.wait(backoff)
                backoff = min(self._reconnect_max, backoff * 1.5)

    def _read_loop(self, sock: socket.socket) -> None:
        logger = get_logger()
        buffer = ""
        logged_update_sample = False
        logged_player_sample = False
        logged_loadout_sample = False
        logged_other_events: set[str] = set()
        while not self._stop_event.is_set():
            try:
                chunk = sock.recv(4096)
            except socket.timeout:
                continue
            if not chunk:
                # Server closed connection (game exited).
                return
            buffer += chunk.decode("utf-8", errors="replace")
            decoded, buffer = decode_json_stream(buffer)
            for payload in decoded:
                ev_name = str(
                    payload.get("Event")
                    or payload.get("event")
                    or payload.get("Type")
                    or payload.get("type")
                    or ""
                )
                ev_low = ev_name.lower()
                if ev_name:
                    if "updatestate" in ev_low or "update_state" in ev_low:
                        flat = _flatten_envelope(payload)
                        if not logged_update_sample:
                            logged_update_sample = True
                            logger.info(
                                "[StatsAPI] Sample %s decoded_keys=%s",
                                ev_name,
                                sorted(k for k in flat.keys() if k not in ("Event", "Data", "event", "data")),
                            )
                        if not logged_player_sample:
                            p_list = _extract_players_list(flat)
                            if p_list:
                                logged_player_sample = True
                                logger.info(
                                    "[StatsAPI] Sample Player keys=%s",
                                    sorted(p_list[0].keys()),
                                )
                        if not logged_loadout_sample:
                            p_list = _extract_players_list(flat)
                            if p_list:
                                for p_item in p_list:
                                    lo = p_item.get("Loadout") if isinstance(p_item, dict) else None
                                    if lo:
                                        logged_loadout_sample = True
                                        logger.info(
                                            "[StatsAPI] Sample Loadout: %s",
                                            str(lo)[:240],
                                        )
                                        break
                    elif "end" in ev_low or "created" in ev_low or "destroy" in ev_low:
                        logger.info(
                            "[StatsAPI] Raw %s: %s",
                            ev_name,
                            str(payload)[:400],
                        )
                    elif ev_low not in logged_other_events:
                        logged_other_events.add(ev_low)
                        logger.info(
                            "[StatsAPI] Sample Event %s: %s",
                            ev_name,
                            str(payload)[:320],
                        )
                if self._debug_log:
                    if ev_name and (
                        ev_name not in self._seen_debug_events or "end" in ev_low
                    ):
                        self._seen_debug_events.add(ev_name)
                        print(f"[DEBUG-STATSAPI] {ev_name}: {str(payload)[:400]}", flush=True)
                event = self._tracker.process_message(payload)
                cancelled_match = self._tracker.pop_pending_cancelled_match()
                if cancelled_match is not None:
                    c_pid, c_guid = cancelled_match
                    logger.info(
                        "[StatsAPI] -> MatchCancelled playlist=%s guid=%s",
                        c_pid,
                        c_guid,
                    )
                    self.match_cancelled.emit(c_pid, c_guid)
                roster_evt = self._tracker.pop_pending_lobby_roster()
                if roster_evt is not None:
                    self.lobby_roster_updated.emit(roster_evt)
                kickoff_guid = self._tracker.pop_pending_kickoff_guid()
                if kickoff_guid is not None:
                    self.kickoff_started.emit(kickoff_guid)
                telemetry_evt = self._tracker.pop_pending_match_telemetry()
                if telemetry_evt is not None:
                    self.match_telemetry_ready.emit(telemetry_evt)
                norm_ev = ev_low.split(":", 1)[1].strip() if ":" in ev_low else ev_low
                if norm_ev in _MATCH_DESTROYED_EVENTS:
                    flat_destroy = _flatten_envelope(payload)
                    destroyed_guid = str(
                        flat_destroy.get("MatchGuid")
                        or flat_destroy.get("MatchGUID")
                        or flat_destroy.get("match_guid")
                        or ""
                    )
                    self.match_destroyed.emit(destroyed_guid)
                if isinstance(event, MatchStartedEvent):
                    logger.info(
                        "[StatsAPI] -> MatchStarted playlist=%s guid=%s",
                        event.playlist_id,
                        event.match_guid,
                    )
                    self.match_started.emit(event)
                elif isinstance(event, MatchEndedEvent):
                    logger.info(
                        "[StatsAPI] -> MatchEnded playlist=%s result=%s score=%d-%d mvp=%s guid=%s",
                        event.playlist_id,
                        event.result,
                        event.score_for,
                        event.score_against,
                        event.is_mvp,
                        event.match_guid,
                    )
                    self.match_ended.emit(event)
