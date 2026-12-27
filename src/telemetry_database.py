"""Dedicated SQLite database for personal live-match telemetry (`data/match_telemetry.db`).

Stores ONLY the local player's own match stats, goal timeline, and personal discrete
events (never opponent or teammate stats). Linked to `data/tracker.db` via `match_guid`.
"""

from __future__ import annotations

import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

from src.models import (
    MatchEventTelemetry,
    MatchGoalTelemetry,
    MatchResult,
    MatchTelemetryEvent,
)


def _to_iso(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat()


def _from_iso(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


class MatchTelemetryDatabase:
    """Thread-safe SQLite store for personal Rocket League match telemetry."""

    def __init__(self, db_path: str | Path) -> None:
        self._path_str = str(db_path)
        if self._path_str != ":memory:":
            Path(self._path_str).parent.mkdir(parents=True, exist_ok=True)

        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self._path_str, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._initialize_schema()

    def _initialize_schema(self) -> None:
        with self._lock:
            self._conn.execute("PRAGMA foreign_keys = ON;")
            if self._path_str != ":memory:":
                self._conn.execute("PRAGMA journal_mode = WAL;")
                self._conn.execute("PRAGMA synchronous = NORMAL;")

            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS match_details (
                    match_guid TEXT PRIMARY KEY,
                    playlist_id INTEGER,
                    arena TEXT NOT NULL DEFAULT '',
                    played_at TEXT NOT NULL,
                    result TEXT NOT NULL,
                    score_for INTEGER NOT NULL DEFAULT 0,
                    score_against INTEGER NOT NULL DEFAULT 0,
                    went_overtime INTEGER NOT NULL DEFAULT 0,
                    overtime_seconds INTEGER NOT NULL DEFAULT 0,
                    duration_seconds INTEGER NOT NULL DEFAULT 0,
                    ended_early INTEGER NOT NULL DEFAULT 0,
                    is_mvp INTEGER NOT NULL DEFAULT 0,
                    local_player_id TEXT NOT NULL DEFAULT '',
                    local_nickname TEXT NOT NULL DEFAULT '',
                    local_team_num INTEGER,
                    score INTEGER NOT NULL DEFAULT 0,
                    goals INTEGER NOT NULL DEFAULT 0,
                    assists INTEGER NOT NULL DEFAULT 0,
                    saves INTEGER NOT NULL DEFAULT 0,
                    shots INTEGER NOT NULL DEFAULT 0,
                    demos INTEGER NOT NULL DEFAULT 0,
                    touches INTEGER NOT NULL DEFAULT 0,
                    car_touches INTEGER NOT NULL DEFAULT 0,
                    loadout_json TEXT NOT NULL DEFAULT '{}'
                );

                CREATE INDEX IF NOT EXISTS idx_match_details_played
                    ON match_details(played_at DESC);
                CREATE INDEX IF NOT EXISTS idx_match_details_playlist
                    ON match_details(playlist_id, played_at DESC);
                CREATE INDEX IF NOT EXISTS idx_match_details_arena
                    ON match_details(arena);

                CREATE TABLE IF NOT EXISTS match_goals (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    match_guid TEXT NOT NULL REFERENCES match_details(match_guid) ON DELETE CASCADE,
                    goal_index INTEGER NOT NULL,
                    clock_seconds REAL,
                    is_overtime INTEGER NOT NULL DEFAULT 0,
                    is_for_us INTEGER NOT NULL DEFAULT 0,
                    scored_by_local INTEGER NOT NULL DEFAULT 0,
                    assisted_by_local INTEGER NOT NULL DEFAULT 0,
                    goal_speed REAL,
                    score_for_after INTEGER NOT NULL DEFAULT 0,
                    score_against_after INTEGER NOT NULL DEFAULT 0,
                    UNIQUE(match_guid, goal_index)
                );

                CREATE INDEX IF NOT EXISTS idx_match_goals_guid
                    ON match_goals(match_guid, goal_index);

                CREATE TABLE IF NOT EXISTS match_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    match_guid TEXT NOT NULL REFERENCES match_details(match_guid) ON DELETE CASCADE,
                    event_type TEXT NOT NULL,
                    clock_seconds REAL,
                    is_overtime INTEGER NOT NULL DEFAULT 0,
                    payload_json TEXT NOT NULL DEFAULT '{}'
                );

                CREATE INDEX IF NOT EXISTS idx_match_events_guid
                    ON match_events(match_guid, id);
                CREATE INDEX IF NOT EXISTS idx_match_events_type
                    ON match_events(event_type);
                """
            )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def save_match_telemetry(self, telemetry: MatchTelemetryEvent) -> bool:
        """Persist personal match stats, goal timeline, and events in one atomic transaction.

        Idempotent by `match_guid`: if the same match arrives twice (e.g. MatchEnded + fallback),
        updates the row with the richer stats and replaces child rows cleanly.
        """
        guid = telemetry.match_guid.strip()
        if not guid:
            return False

        played_iso = _to_iso(telemetry.played_at)
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO match_details (
                    match_guid, playlist_id, arena, played_at, result,
                    score_for, score_against, went_overtime, overtime_seconds,
                    duration_seconds, ended_early, is_mvp,
                    local_player_id, local_nickname, local_team_num,
                    score, goals, assists, saves, shots, demos, touches, car_touches,
                    loadout_json
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(match_guid) DO UPDATE SET
                    playlist_id = COALESCE(excluded.playlist_id, match_details.playlist_id),
                    arena = CASE WHEN excluded.arena != '' THEN excluded.arena ELSE match_details.arena END,
                    result = excluded.result,
                    score_for = MAX(match_details.score_for, excluded.score_for),
                    score_against = MAX(match_details.score_against, excluded.score_against),
                    went_overtime = MAX(match_details.went_overtime, excluded.went_overtime),
                    overtime_seconds = MAX(match_details.overtime_seconds, excluded.overtime_seconds),
                    duration_seconds = MAX(match_details.duration_seconds, excluded.duration_seconds),
                    ended_early = MIN(match_details.ended_early, excluded.ended_early),
                    is_mvp = MAX(match_details.is_mvp, excluded.is_mvp),
                    local_player_id = CASE WHEN excluded.local_player_id != '' THEN excluded.local_player_id ELSE match_details.local_player_id END,
                    local_nickname = CASE WHEN excluded.local_nickname != '' THEN excluded.local_nickname ELSE match_details.local_nickname END,
                    local_team_num = COALESCE(excluded.local_team_num, match_details.local_team_num),
                    score = MAX(match_details.score, excluded.score),
                    goals = MAX(match_details.goals, excluded.goals),
                    assists = MAX(match_details.assists, excluded.assists),
                    saves = MAX(match_details.saves, excluded.saves),
                    shots = MAX(match_details.shots, excluded.shots),
                    demos = MAX(match_details.demos, excluded.demos),
                    touches = MAX(match_details.touches, excluded.touches),
                    car_touches = MAX(match_details.car_touches, excluded.car_touches),
                    loadout_json = CASE
                        WHEN excluded.loadout_json != '{}' AND excluded.loadout_json != ''
                        THEN excluded.loadout_json
                        ELSE match_details.loadout_json
                    END
                """,
                (
                    guid,
                    telemetry.playlist_id,
                    telemetry.arena.strip(),
                    played_iso,
                    telemetry.result,
                    int(telemetry.score_for),
                    int(telemetry.score_against),
                    1 if telemetry.went_overtime else 0,
                    max(0, int(telemetry.overtime_seconds)),
                    max(0, int(telemetry.duration_seconds)),
                    1 if telemetry.ended_early else 0,
                    1 if telemetry.is_mvp else 0,
                    telemetry.local_player_id.strip(),
                    telemetry.local_nickname.strip(),
                    telemetry.local_team_num,
                    max(0, int(telemetry.score)),
                    max(0, int(telemetry.goals)),
                    max(0, int(telemetry.assists)),
                    max(0, int(telemetry.saves)),
                    max(0, int(telemetry.shots)),
                    max(0, int(telemetry.demos)),
                    max(0, int(telemetry.touches)),
                    max(0, int(telemetry.car_touches)),
                    telemetry.loadout_json or "{}",
                ),
            )

            if telemetry.goals_timeline:
                self._conn.execute("DELETE FROM match_goals WHERE match_guid = ?", (guid,))
                self._conn.executemany(
                    """
                    INSERT OR REPLACE INTO match_goals (
                        match_guid, goal_index, clock_seconds, is_overtime,
                        is_for_us, scored_by_local, assisted_by_local,
                        goal_speed, score_for_after, score_against_after
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            guid,
                            int(g.goal_index),
                            g.clock_seconds,
                            1 if g.is_overtime else 0,
                            1 if g.is_for_us else 0,
                            1 if g.scored_by_local else 0,
                            1 if g.assisted_by_local else 0,
                            g.goal_speed,
                            int(g.score_for_after),
                            int(g.score_against_after),
                        )
                        for g in telemetry.goals_timeline
                    ],
                )

            if telemetry.events:
                self._conn.execute("DELETE FROM match_events WHERE match_guid = ?", (guid,))
                self._conn.executemany(
                    """
                    INSERT INTO match_events (
                        match_guid, event_type, clock_seconds, is_overtime, payload_json
                    )
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            guid,
                            ev.event_type.strip(),
                            ev.clock_seconds,
                            1 if ev.is_overtime else 0,
                            ev.payload_json or "{}",
                        )
                        for ev in telemetry.events
                        if ev.event_type.strip()
                    ],
                )

            self._conn.commit()
            return True

    def get_match_goals(self, match_guid: str) -> list[MatchGoalTelemetry]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT goal_index, clock_seconds, is_overtime, is_for_us,
                       scored_by_local, assisted_by_local, goal_speed,
                       score_for_after, score_against_after
                FROM match_goals
                WHERE match_guid = ?
                ORDER BY goal_index ASC
                """,
                (match_guid.strip(),),
            ).fetchall()
            return [
                MatchGoalTelemetry(
                    goal_index=int(r["goal_index"]),
                    clock_seconds=float(r["clock_seconds"]) if r["clock_seconds"] is not None else None,
                    is_overtime=bool(r["is_overtime"]),
                    is_for_us=bool(r["is_for_us"]),
                    scored_by_local=bool(r["scored_by_local"]),
                    assisted_by_local=bool(r["assisted_by_local"]),
                    goal_speed=float(r["goal_speed"]) if r["goal_speed"] is not None else None,
                    score_for_after=int(r["score_for_after"]),
                    score_against_after=int(r["score_against_after"]),
                )
                for r in rows
            ]

    def get_match_events(self, match_guid: str) -> list[MatchEventTelemetry]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT event_type, clock_seconds, is_overtime, payload_json
                FROM match_events
                WHERE match_guid = ?
                ORDER BY id ASC
                """,
                (match_guid.strip(),),
            ).fetchall()
            return [
                MatchEventTelemetry(
                    event_type=str(r["event_type"]),
                    clock_seconds=float(r["clock_seconds"]) if r["clock_seconds"] is not None else None,
                    is_overtime=bool(r["is_overtime"]),
                    payload_json=str(r["payload_json"] or "{}"),
                )
                for r in rows
            ]

    def _row_to_telemetry(self, row: sqlite3.Row, *, include_children: bool = False) -> MatchTelemetryEvent:
        guid = str(row["match_guid"])
        res: MatchResult = "W" if row["result"] == "W" else "L"
        goals = tuple(self.get_match_goals(guid)) if include_children else ()
        events = tuple(self.get_match_events(guid)) if include_children else ()
        return MatchTelemetryEvent(
            match_guid=guid,
            playlist_id=int(row["playlist_id"]) if row["playlist_id"] is not None else None,
            arena=str(row["arena"] or ""),
            result=res,
            score_for=int(row["score_for"]),
            score_against=int(row["score_against"]),
            went_overtime=bool(row["went_overtime"]),
            overtime_seconds=int(row["overtime_seconds"]),
            duration_seconds=int(row["duration_seconds"]),
            ended_early=bool(row["ended_early"]),
            is_mvp=bool(row["is_mvp"]),
            local_player_id=str(row["local_player_id"] or ""),
            local_nickname=str(row["local_nickname"] or ""),
            local_team_num=int(row["local_team_num"]) if row["local_team_num"] is not None else None,
            score=int(row["score"]),
            goals=int(row["goals"]),
            assists=int(row["assists"]),
            saves=int(row["saves"]),
            shots=int(row["shots"]),
            demos=int(row["demos"]),
            touches=int(row["touches"]),
            car_touches=int(row["car_touches"]),
            loadout_json=str(row["loadout_json"] or "{}"),
            goals_timeline=goals,
            events=events,
            played_at=_from_iso(str(row["played_at"])),
        )

    def get_match_detail(self, match_guid: str) -> MatchTelemetryEvent | None:
        """Fetch full telemetry (including goals & events) for a single match_guid."""
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM match_details WHERE match_guid = ?",
                (match_guid.strip(),),
            ).fetchone()
            if row is None:
                return None
            return self._row_to_telemetry(row, include_children=True)

    def get_matches_by_guids(
        self,
        match_guids: list[str] | tuple[str, ...] | set[str],
        *,
        include_goals: bool = True,
        include_events: bool = False,
    ) -> dict[str, MatchTelemetryEvent]:
        """Batch-fetch telemetry for multiple match_guids without N+1 SQL queries."""
        clean_guids = sorted({g.strip() for g in match_guids if g and g.strip()})
        if not clean_guids:
            return {}

        result: dict[str, MatchTelemetryEvent] = {}
        chunk_size = 400
        with self._lock:
            for idx in range(0, len(clean_guids), chunk_size):
                chunk = clean_guids[idx : idx + chunk_size]
                placeholders = ",".join("?" for _ in chunk)
                detail_rows = self._conn.execute(
                    f"SELECT * FROM match_details WHERE match_guid IN ({placeholders})",
                    chunk,
                ).fetchall()
                if not detail_rows:
                    continue

                goals_by_guid: dict[str, list[MatchGoalTelemetry]] = {}
                if include_goals:
                    g_rows = self._conn.execute(
                        f"""
                        SELECT match_guid, goal_index, clock_seconds, is_overtime, is_for_us,
                               scored_by_local, assisted_by_local, goal_speed,
                               score_for_after, score_against_after
                        FROM match_goals
                        WHERE match_guid IN ({placeholders})
                        ORDER BY match_guid ASC, goal_index ASC, id ASC
                        """,
                        chunk,
                    ).fetchall()
                    for r in g_rows:
                        goals_by_guid.setdefault(str(r["match_guid"]), []).append(
                            MatchGoalTelemetry(
                                goal_index=int(r["goal_index"]),
                                clock_seconds=(
                                    float(r["clock_seconds"])
                                    if r["clock_seconds"] is not None
                                    else None
                                ),
                                is_overtime=bool(r["is_overtime"]),
                                is_for_us=bool(r["is_for_us"]),
                                scored_by_local=bool(r["scored_by_local"]),
                                assisted_by_local=bool(r["assisted_by_local"]),
                                goal_speed=(
                                    float(r["goal_speed"])
                                    if r["goal_speed"] is not None
                                    else None
                                ),
                                score_for_after=int(r["score_for_after"]),
                                score_against_after=int(r["score_against_after"]),
                            )
                        )

                events_by_guid: dict[str, list[MatchEventTelemetry]] = {}
                if include_events:
                    e_rows = self._conn.execute(
                        f"""
                        SELECT match_guid, event_type, clock_seconds, is_overtime, payload_json
                        FROM match_events
                        WHERE match_guid IN ({placeholders})
                        ORDER BY match_guid ASC, id ASC
                        """,
                        chunk,
                    ).fetchall()
                    for r in e_rows:
                        events_by_guid.setdefault(str(r["match_guid"]), []).append(
                            MatchEventTelemetry(
                                event_type=str(r["event_type"]),
                                clock_seconds=(
                                    float(r["clock_seconds"])
                                    if r["clock_seconds"] is not None
                                    else None
                                ),
                                is_overtime=bool(r["is_overtime"]),
                                payload_json=str(r["payload_json"] or "{}"),
                            )
                        )

                for row in detail_rows:
                    guid = str(row["match_guid"])
                    base = self._row_to_telemetry(row, include_children=False)
                    if include_goals or include_events:
                        result[guid] = MatchTelemetryEvent(
                            match_guid=base.match_guid,
                            playlist_id=base.playlist_id,
                            arena=base.arena,
                            result=base.result,
                            score_for=base.score_for,
                            score_against=base.score_against,
                            went_overtime=base.went_overtime,
                            overtime_seconds=base.overtime_seconds,
                            duration_seconds=base.duration_seconds,
                            ended_early=base.ended_early,
                            is_mvp=base.is_mvp,
                            local_player_id=base.local_player_id,
                            local_nickname=base.local_nickname,
                            local_team_num=base.local_team_num,
                            score=base.score,
                            goals=base.goals,
                            assists=base.assists,
                            saves=base.saves,
                            shots=base.shots,
                            demos=base.demos,
                            touches=base.touches,
                            car_touches=base.car_touches,
                            loadout_json=base.loadout_json,
                            goals_timeline=tuple(goals_by_guid.get(guid, ())),
                            events=tuple(events_by_guid.get(guid, ())),
                            played_at=base.played_at,
                        )
                    else:
                        result[guid] = base
        return result

    def list_recent_matches(
        self,
        *,
        playlist_id: int | None = None,
        limit: int = 100,
    ) -> list[MatchTelemetryEvent]:
        """List recent personal match telemetry rows (newest first)."""
        sql = "SELECT * FROM match_details"
        params: list[object] = []
        if playlist_id is not None:
            sql += " WHERE playlist_id = ?"
            params.append(playlist_id)
        sql += " ORDER BY played_at DESC LIMIT ?"
        params.append(max(1, int(limit)))
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
            return [self._row_to_telemetry(r, include_children=False) for r in rows]

    def get_career_averages(self, *, playlist_id: int | None = None) -> dict[str, float | int]:
        """Return personal aggregate averages (score, goals, assists, saves, shots, demos, touches)."""
        where = "WHERE playlist_id = ?" if playlist_id is not None else ""
        params: tuple[object, ...] = (playlist_id,) if playlist_id is not None else ()
        with self._lock:
            row = self._conn.execute(
                f"""
                SELECT
                    COUNT(*) AS matches,
                    AVG(score) AS avg_score,
                    AVG(goals) AS avg_goals,
                    AVG(assists) AS avg_assists,
                    AVG(saves) AS avg_saves,
                    AVG(shots) AS avg_shots,
                    AVG(demos) AS avg_demos,
                    AVG(touches) AS avg_touches,
                    AVG(car_touches) AS avg_car_touches,
                    SUM(goals) AS total_goals,
                    SUM(shots) AS total_shots
                FROM match_details
                {where}
                """,
                params,
            ).fetchone()
            if row is None or not row["matches"]:
                return {
                    "matches": 0,
                    "avg_score": 0.0,
                    "avg_goals": 0.0,
                    "avg_assists": 0.0,
                    "avg_saves": 0.0,
                    "avg_shots": 0.0,
                    "avg_demos": 0.0,
                    "avg_touches": 0.0,
                    "avg_car_touches": 0.0,
                    "shooting_pct": 0.0,
                }
            total_goals = int(row["total_goals"] or 0)
            total_shots = int(row["total_shots"] or 0)
            shooting_pct = (total_goals / total_shots * 100.0) if total_shots > 0 else 0.0
            return {
                "matches": int(row["matches"]),
                "avg_score": round(float(row["avg_score"] or 0.0), 2),
                "avg_goals": round(float(row["avg_goals"] or 0.0), 2),
                "avg_assists": round(float(row["avg_assists"] or 0.0), 2),
                "avg_saves": round(float(row["avg_saves"] or 0.0), 2),
                "avg_shots": round(float(row["avg_shots"] or 0.0), 2),
                "avg_demos": round(float(row["avg_demos"] or 0.0), 2),
                "avg_touches": round(float(row["avg_touches"] or 0.0), 2),
                "avg_car_touches": round(float(row["avg_car_touches"] or 0.0), 2),
                "shooting_pct": round(shooting_pct, 1),
            }
