"""SQLite persistence layer for Rocket League sessions and matches."""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Iterable
from datetime import datetime, timezone
from pathlib import Path

from src.models import (
    LobbyPlayerInfo,
    MatchRecord,
    MatchResult,
    MatchStatus,
    PlayerEncounterRecord,
    PlayerHistorySummary,
    PlayerRelation,
    PlayerRoleStats,
)


def _to_iso(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat()


def _from_iso(value: str) -> datetime:
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


class TrackerDatabase:
    """Thread-safe SQLite repository for sessions, per-playlist MMR, and matches."""

    def __init__(self, db_path: str | Path) -> None:
        self._db_path = str(db_path)
        if self._db_path != ":memory:":
            Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(
            self._db_path,
            check_same_thread=False,
            timeout=10.0,
        )
        self._conn.row_factory = sqlite3.Row
        self._initialize_schema()

    def _initialize_schema(self) -> None:
        with self._lock:
            cur = self._conn.cursor()
            cur.execute("PRAGMA foreign_keys = ON;")
            if self._db_path != ":memory:":
                cur.execute("PRAGMA journal_mode = WAL;")
            cur.executescript(
                """
                CREATE TABLE IF NOT EXISTS sessions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    started_at TEXT NOT NULL,
                    last_activity_at TEXT NOT NULL,
                    ended_at TEXT,
                    active_playlist_id INTEGER NOT NULL DEFAULT 11
                );

                CREATE TABLE IF NOT EXISTS session_playlists (
                    session_id INTEGER NOT NULL,
                    playlist_id INTEGER NOT NULL,
                    start_mmr INTEGER,
                    current_mmr INTEGER,
                    PRIMARY KEY (session_id, playlist_id),
                    FOREIGN KEY (session_id) REFERENCES sessions(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS matches (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id INTEGER NOT NULL,
                    sequence_number INTEGER NOT NULL,
                    playlist_id INTEGER NOT NULL,
                    result TEXT NOT NULL CHECK(result IN ('W', 'L')),
                    score_for INTEGER NOT NULL DEFAULT 0,
                    score_against INTEGER NOT NULL DEFAULT 0,
                    mmr_before INTEGER,
                    mmr_after INTEGER,
                    mmr_delta INTEGER,
                    status TEXT NOT NULL CHECK(status IN ('pending', 'reconciled')),
                    match_guid TEXT,
                    is_mvp INTEGER NOT NULL DEFAULT 0,
                    played_at TEXT NOT NULL,
                    FOREIGN KEY (session_id) REFERENCES sessions(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS mmr_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id INTEGER,
                    playlist_id INTEGER NOT NULL,
                    mmr INTEGER NOT NULL,
                    mu REAL,
                    sigma REAL,
                    source TEXT NOT NULL DEFAULT 'launch_log',
                    recorded_at TEXT NOT NULL,
                    FOREIGN KEY (session_id) REFERENCES sessions(id) ON DELETE SET NULL
                );

                CREATE INDEX IF NOT EXISTS idx_matches_session_seq
                    ON matches (session_id, sequence_number);

                CREATE INDEX IF NOT EXISTS idx_matches_session_playlist_status
                    ON matches (session_id, playlist_id, status);

                CREATE INDEX IF NOT EXISTS idx_matches_playlist_status_id
                    ON matches (playlist_id, status, id DESC);

                CREATE INDEX IF NOT EXISTS idx_matches_played_at
                    ON matches (played_at DESC);

                CREATE INDEX IF NOT EXISTS idx_mmr_history_playlist_time
                    ON mmr_history (playlist_id, recorded_at);

                CREATE TABLE IF NOT EXISTS players (
                    player_id TEXT PRIMARY KEY,
                    platform TEXT NOT NULL DEFAULT '',
                    last_nickname TEXT NOT NULL,
                    previous_nicknames TEXT NOT NULL DEFAULT '[]',
                    first_seen_at TEXT NOT NULL,
                    last_seen_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS player_encounters (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    match_id INTEGER,
                    match_guid TEXT NOT NULL,
                    player_id TEXT NOT NULL,
                    nickname_at_match TEXT NOT NULL,
                    playlist_id INTEGER NOT NULL,
                    relation TEXT NOT NULL CHECK(relation IN ('teammate', 'opponent')),
                    result TEXT NOT NULL CHECK(result IN ('W', 'L')),
                    score_for INTEGER NOT NULL DEFAULT 0,
                    score_against INTEGER NOT NULL DEFAULT 0,
                    played_at TEXT NOT NULL,
                    UNIQUE(match_guid, player_id),
                    FOREIGN KEY (match_id) REFERENCES matches(id) ON DELETE SET NULL,
                    FOREIGN KEY (player_id) REFERENCES players(player_id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_encounters_player_time
                    ON player_encounters (player_id, played_at DESC);

                CREATE INDEX IF NOT EXISTS idx_encounters_player_relation
                    ON player_encounters (player_id, relation);

                CREATE INDEX IF NOT EXISTS idx_encounters_played_at
                    ON player_encounters (played_at DESC);
                """
            )
            # Safe schema migration for databases created before `is_mvp` existed.
            cols = {
                row["name"]
                for row in cur.execute("PRAGMA table_info(matches)").fetchall()
            }
            if "is_mvp" not in cols:
                cur.execute(
                    "ALTER TABLE matches ADD COLUMN is_mvp INTEGER NOT NULL DEFAULT 0"
                )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def create_session(self, started_at: datetime, active_playlist_id: int) -> int:
        ts = _to_iso(started_at)
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO sessions (started_at, last_activity_at, ended_at, active_playlist_id)
                VALUES (?, ?, NULL, ?)
                """,
                (ts, ts, active_playlist_id),
            )
            self._conn.commit()
            assert cur.lastrowid is not None
            return int(cur.lastrowid)

    def get_latest_open_session(self) -> dict[str, object] | None:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT id, started_at, last_activity_at, ended_at, active_playlist_id
                FROM sessions
                WHERE ended_at IS NULL
                ORDER BY id DESC
                LIMIT 1
                """
            ).fetchone()
            if row is None:
                return None
            return {
                "id": int(row["id"]),
                "started_at": _from_iso(row["started_at"]),
                "last_activity_at": _from_iso(row["last_activity_at"]),
                "ended_at": _from_iso(row["ended_at"]) if row["ended_at"] else None,
                "active_playlist_id": int(row["active_playlist_id"]),
            }

    def close_session(self, session_id: int, ended_at: datetime) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE sessions SET ended_at = ? WHERE id = ?",
                (_to_iso(ended_at), session_id),
            )
            self._conn.commit()

    def reopen_session(self, session_id: int, last_activity_at: datetime) -> dict[str, object] | None:
        with self._lock:
            self._conn.execute(
                "UPDATE sessions SET ended_at = NULL, last_activity_at = ? WHERE id = ?",
                (_to_iso(last_activity_at), session_id),
            )
            self._conn.commit()
            row = self._conn.execute(
                """
                SELECT id, started_at, last_activity_at, ended_at, active_playlist_id
                FROM sessions
                WHERE id = ?
                """,
                (session_id,),
            ).fetchone()
            if row is None:
                return None
            return {
                "id": int(row["id"]),
                "started_at": _from_iso(row["started_at"]),
                "last_activity_at": _from_iso(row["last_activity_at"]),
                "ended_at": None,
                "active_playlist_id": int(row["active_playlist_id"]),
            }

    def delete_session(self, session_id: int) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
            self._conn.commit()

    def get_previous_restorable_session(
        self, exclude_session_id: int | None = None
    ) -> dict[str, object] | None:
        """Return the most recent prior session that contains at least one match."""
        with self._lock:
            if exclude_session_id is not None:
                row = self._conn.execute(
                    """
                    SELECT s.id, s.started_at, s.last_activity_at, s.ended_at, s.active_playlist_id
                    FROM sessions s
                    WHERE s.id != ?
                      AND EXISTS (SELECT 1 FROM matches m WHERE m.session_id = s.id)
                    ORDER BY s.id DESC
                    LIMIT 1
                    """,
                    (exclude_session_id,),
                ).fetchone()
            else:
                row = self._conn.execute(
                    """
                    SELECT s.id, s.started_at, s.last_activity_at, s.ended_at, s.active_playlist_id
                    FROM sessions s
                    WHERE EXISTS (SELECT 1 FROM matches m WHERE m.session_id = s.id)
                    ORDER BY s.id DESC
                    LIMIT 1
                    """
                ).fetchone()
            if row is None:
                return None
            return {
                "id": int(row["id"]),
                "started_at": _from_iso(row["started_at"]),
                "last_activity_at": _from_iso(row["last_activity_at"]),
                "ended_at": _from_iso(row["ended_at"]) if row["ended_at"] else None,
                "active_playlist_id": int(row["active_playlist_id"]),
            }

    def get_last_played_playlist_id(self) -> int | None:
        """Return the playlist_id of the most recently played match (or latest session)."""
        with self._lock:
            row = self._conn.execute(
                """
                SELECT playlist_id
                FROM matches
                ORDER BY id DESC
                LIMIT 1
                """
            ).fetchone()
            if row is not None and row["playlist_id"] is not None:
                return int(row["playlist_id"])

            sess_row = self._conn.execute(
                """
                SELECT active_playlist_id
                FROM sessions
                ORDER BY id DESC
                LIMIT 1
                """
            ).fetchone()
            if sess_row is not None and sess_row["active_playlist_id"] is not None:
                return int(sess_row["active_playlist_id"])
            return None

    def insert_mmr_snapshot(
        self,
        *,
        session_id: int | None,
        playlist_id: int,
        mmr: int,
        recorded_at: datetime,
        mu: float | None = None,
        sigma: float | None = None,
        source: str = "launch_log",
    ) -> int:
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO mmr_history (
                    session_id, playlist_id, mmr, mu, sigma, source, recorded_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (session_id, playlist_id, mmr, mu, sigma, source, _to_iso(recorded_at)),
            )
            self._conn.commit()
            assert cur.lastrowid is not None
            return int(cur.lastrowid)

    def get_mmr_history(
        self,
        playlist_id: int | None = None,
        limit: int | None = None,
    ) -> list[dict[str, object]]:
        with self._lock:
            sql = """
                SELECT id, session_id, playlist_id, mmr, mu, sigma, source, recorded_at
                FROM mmr_history
            """
            params: list[object] = []
            if playlist_id is not None:
                sql += " WHERE playlist_id = ?"
                params.append(playlist_id)
            sql += " ORDER BY id ASC"
            if limit is not None:
                sql += " LIMIT ?"
                params.append(limit)
            rows = self._conn.execute(sql, params).fetchall()
            return [
                {
                    "id": int(r["id"]),
                    "session_id": int(r["session_id"]) if r["session_id"] is not None else None,
                    "playlist_id": int(r["playlist_id"]),
                    "mmr": int(r["mmr"]),
                    "mu": float(r["mu"]) if r["mu"] is not None else None,
                    "sigma": float(r["sigma"]) if r["sigma"] is not None else None,
                    "source": str(r["source"]),
                    "recorded_at": _from_iso(r["recorded_at"]),
                }
                for r in rows
            ]

    def update_session_activity(
        self,
        session_id: int,
        last_activity_at: datetime,
        active_playlist_id: int | None = None,
    ) -> None:
        with self._lock:
            if active_playlist_id is not None:
                self._conn.execute(
                    """
                    UPDATE sessions
                    SET last_activity_at = ?, active_playlist_id = ?
                    WHERE id = ?
                    """,
                    (_to_iso(last_activity_at), active_playlist_id, session_id),
                )
            else:
                self._conn.execute(
                    "UPDATE sessions SET last_activity_at = ? WHERE id = ?",
                    (_to_iso(last_activity_at), session_id),
                )
            self._conn.commit()

    def upsert_session_playlist(
        self,
        session_id: int,
        playlist_id: int,
        start_mmr: int | None,
        current_mmr: int | None,
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO session_playlists (session_id, playlist_id, start_mmr, current_mmr)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(session_id, playlist_id) DO UPDATE SET
                    start_mmr = COALESCE(session_playlists.start_mmr, excluded.start_mmr),
                    current_mmr = excluded.current_mmr
                """,
                (session_id, playlist_id, start_mmr, current_mmr),
            )
            self._conn.commit()

    def get_session_playlists(self, session_id: int) -> dict[int, tuple[int | None, int | None]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT playlist_id, start_mmr, current_mmr
                FROM session_playlists
                WHERE session_id = ?
                """,
                (session_id,),
            ).fetchall()
            return {
                int(r["playlist_id"]): (
                    int(r["start_mmr"]) if r["start_mmr"] is not None else None,
                    int(r["current_mmr"]) if r["current_mmr"] is not None else None,
                )
                for r in rows
            }

    def insert_match(self, record: MatchRecord) -> MatchRecord:
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO matches (
                    session_id,
                    sequence_number,
                    playlist_id,
                    result,
                    score_for,
                    score_against,
                    mmr_before,
                    mmr_after,
                    mmr_delta,
                    status,
                    match_guid,
                    is_mvp,
                    played_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.session_id,
                    record.sequence_number,
                    record.playlist_id,
                    record.result,
                    record.score_for,
                    record.score_against,
                    record.mmr_before,
                    record.mmr_after,
                    record.mmr_delta,
                    record.status,
                    record.match_guid,
                    1 if record.is_mvp else 0,
                    _to_iso(record.played_at),
                ),
            )
            self._conn.commit()
            assert cur.lastrowid is not None
            record.id = int(cur.lastrowid)
            return record

    def update_match_reconciliation(
        self,
        match_id: int,
        mmr_before: int | None,
        mmr_after: int | None,
        mmr_delta: int | None,
        status: MatchStatus = "reconciled",
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                UPDATE matches
                SET mmr_before = ?, mmr_after = ?, mmr_delta = ?, status = ?
                WHERE id = ?
                """,
                (mmr_before, mmr_after, mmr_delta, status, match_id),
            )
            self._conn.commit()

    def update_match_details(
        self,
        match_id: int,
        *,
        result: MatchResult,
        score_for: int,
        score_against: int,
        is_mvp: bool,
        match_guid: str | None = None,
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                UPDATE matches
                SET result = ?, score_for = ?, score_against = ?, is_mvp = ?,
                    match_guid = COALESCE(match_guid, ?)
                WHERE id = ?
                """,
                (
                    result,
                    score_for,
                    score_against,
                    1 if is_mvp else 0,
                    match_guid,
                    match_id,
                ),
            )
            self._conn.commit()

    def get_session_matches(self, session_id: int) -> list[MatchRecord]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT
                    id,
                    session_id,
                    sequence_number,
                    playlist_id,
                    result,
                    score_for,
                    score_against,
                    mmr_before,
                    mmr_after,
                    mmr_delta,
                    status,
                    match_guid,
                    is_mvp,
                    played_at
                FROM matches
                WHERE session_id = ?
                ORDER BY sequence_number ASC, id ASC
                """,
                (session_id,),
            ).fetchall()
            result: list[MatchRecord] = []
            for row in rows:
                match_result: MatchResult = "W" if row["result"] == "W" else "L"
                match_status: MatchStatus = (
                    "pending" if row["status"] == "pending" else "reconciled"
                )
                result.append(
                    MatchRecord(
                        id=int(row["id"]),
                        session_id=int(row["session_id"]),
                        sequence_number=int(row["sequence_number"]),
                        playlist_id=int(row["playlist_id"]),
                        result=match_result,
                        score_for=int(row["score_for"]),
                        score_against=int(row["score_against"]),
                        mmr_before=(
                            int(row["mmr_before"]) if row["mmr_before"] is not None else None
                        ),
                        mmr_after=(
                            int(row["mmr_after"]) if row["mmr_after"] is not None else None
                        ),
                        mmr_delta=(
                            int(row["mmr_delta"]) if row["mmr_delta"] is not None else None
                        ),
                        status=match_status,
                        match_guid=row["match_guid"],
                        is_mvp=bool(row["is_mvp"]),
                        played_at=_from_iso(row["played_at"]),
                    )
                )
            return result

    def get_all_matches(self, playlist_id: int | None = None) -> list[MatchRecord]:
        """Return all recorded matches chronologically across all sessions."""
        with self._lock:
            sql = """
                SELECT
                    id,
                    session_id,
                    sequence_number,
                    playlist_id,
                    result,
                    score_for,
                    score_against,
                    mmr_before,
                    mmr_after,
                    mmr_delta,
                    status,
                    match_guid,
                    is_mvp,
                    played_at
                FROM matches
            """
            params: list[object] = []
            if playlist_id is not None:
                sql += " WHERE playlist_id = ?"
                params.append(playlist_id)
            sql += " ORDER BY played_at ASC, id ASC"
            rows = self._conn.execute(sql, params).fetchall()
            result: list[MatchRecord] = []
            for row in rows:
                match_result: MatchResult = "W" if row["result"] == "W" else "L"
                match_status: MatchStatus = (
                    "pending" if row["status"] == "pending" else "reconciled"
                )
                result.append(
                    MatchRecord(
                        id=int(row["id"]),
                        session_id=int(row["session_id"]),
                        sequence_number=int(row["sequence_number"]),
                        playlist_id=int(row["playlist_id"]),
                        result=match_result,
                        score_for=int(row["score_for"]),
                        score_against=int(row["score_against"]),
                        mmr_before=(
                            int(row["mmr_before"]) if row["mmr_before"] is not None else None
                        ),
                        mmr_after=(
                            int(row["mmr_after"]) if row["mmr_after"] is not None else None
                        ),
                        mmr_delta=(
                            int(row["mmr_delta"]) if row["mmr_delta"] is not None else None
                        ),
                        status=match_status,
                        match_guid=row["match_guid"],
                        is_mvp=bool(row["is_mvp"]),
                        played_at=_from_iso(row["played_at"]),
                    )
                )
            return result

    def get_recent_reconciled_deltas(self, playlist_id: int, limit: int = 5) -> list[int]:
        """Return the most recent single-match reconciled MMR deltas for a playlist across all sessions."""
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT mmr_delta
                FROM matches
                WHERE playlist_id = ?
                  AND status = 'reconciled'
                  AND mmr_delta IS NOT NULL
                  AND ABS(mmr_delta) BETWEEN 5 AND 25
                ORDER BY id DESC
                LIMIT ?
                """,
                (playlist_id, limit),
            ).fetchall()
            return [int(r["mmr_delta"]) for r in rows]

    def has_match_guid(self, session_id: int, match_guid: str) -> bool:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT 1
                FROM matches
                WHERE session_id = ? AND match_guid = ?
                LIMIT 1
                """,
                (session_id, match_guid),
            ).fetchone()
            return row is not None

    # ---- Players & Teammates/Opponents H2H History ----
    @staticmethod
    def _infer_platform(player_id: str, explicit_platform: str = "") -> str:
        if explicit_platform.strip():
            return explicit_platform.strip()
        if "|" in player_id:
            head = player_id.split("|", 1)[0].strip()
            if head:
                return head
        return ""

    @staticmethod
    def _parse_prev_nicknames(raw: str | None) -> tuple[str, ...]:
        if not raw:
            return ()
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                return tuple(str(x) for x in parsed if isinstance(x, str) and x.strip())
        except json.JSONDecodeError:
            pass
        return ()

    def record_match_encounters(
        self,
        *,
        match_id: int | None,
        match_guid: str,
        playlist_id: int,
        result: MatchResult,
        score_for: int,
        score_against: int,
        players: Iterable[LobbyPlayerInfo],
        played_at: datetime,
    ) -> int:
        """Persist all teammates/opponents from a finished match (deduplicated by match_guid+player_id)."""
        clean_guid = match_guid.strip()
        if not clean_guid:
            return 0
        ts = _to_iso(played_at)
        inserted = 0
        with self._lock:
            for p in players:
                pid = p.player_id.strip()
                nick = p.nickname.strip()
                if not pid or not nick:
                    continue
                platform = self._infer_platform(pid, p.platform)
                existing = self._conn.execute(
                    """
                    SELECT platform, last_nickname, previous_nicknames, last_seen_at
                    FROM players
                    WHERE player_id = ?
                    """,
                    (pid,),
                ).fetchone()
                if existing is None:
                    self._conn.execute(
                        """
                        INSERT INTO players (
                            player_id, platform, last_nickname, previous_nicknames,
                            first_seen_at, last_seen_at
                        )
                        VALUES (?, ?, ?, '[]', ?, ?)
                        """,
                        (pid, platform, nick, ts, ts),
                    )
                else:
                    old_nick = str(existing["last_nickname"] or "")
                    prev_list = list(self._parse_prev_nicknames(existing["previous_nicknames"]))
                    if old_nick and old_nick != nick:
                        if old_nick not in prev_list:
                            prev_list.append(old_nick)
                        prev_list = [x for x in prev_list if x != nick][-10:]
                    new_platform = platform or str(existing["platform"] or "")
                    old_last_seen = str(existing["last_seen_at"] or "")
                    new_last_seen = ts if ts >= old_last_seen else old_last_seen
                    self._conn.execute(
                        """
                        UPDATE players
                        SET platform = ?, last_nickname = ?, previous_nicknames = ?, last_seen_at = ?
                        WHERE player_id = ?
                        """,
                        (new_platform, nick, json.dumps(prev_list, ensure_ascii=False), new_last_seen, pid),
                    )

                cur = self._conn.execute(
                    """
                    INSERT OR IGNORE INTO player_encounters (
                        match_id, match_guid, player_id, nickname_at_match,
                        playlist_id, relation, result, score_for, score_against, played_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        match_id,
                        clean_guid,
                        pid,
                        nick,
                        playlist_id,
                        p.relation,
                        result,
                        score_for,
                        score_against,
                        ts,
                    ),
                )
                if cur.rowcount and cur.rowcount > 0:
                    inserted += 1
            self._conn.commit()
        return inserted

    def _count_matches_since_encounter(
        self,
        encounter_row: sqlite3.Row,
        *,
        exclude_match_guid: str | None = None,
    ) -> int:
        """Return 1-based match distance since `encounter_row` (1 = immediately previous match)."""
        last_enc_id = int(encounter_row["id"])
        last_match_id = (
            int(encounter_row["match_id"]) if encounter_row["match_id"] is not None else None
        )
        last_match_guid = str(encounter_row["match_guid"])
        last_played_at_iso = str(encounter_row["played_at"])

        row = self._conn.execute(
            """
            SELECT COUNT(*) AS cnt
            FROM (
                SELECT
                    COALESCE(NULLIF(TRIM(match_guid), ''), 'match:' || id) AS match_key,
                    MAX(played_at) AS played_at,
                    MAX(id) AS m_id,
                    0 AS e_id
                FROM matches
                GROUP BY COALESCE(NULLIF(TRIM(match_guid), ''), 'match:' || id)
                UNION ALL
                SELECT
                    e.match_guid AS match_key,
                    MAX(e.played_at) AS played_at,
                    0 AS m_id,
                    MAX(e.id) AS e_id
                FROM player_encounters e
                WHERE e.match_id IS NULL
                  AND NOT EXISTS (
                      SELECT 1 FROM matches m WHERE m.match_guid = e.match_guid
                  )
                GROUP BY e.match_guid
            ) am
            WHERE am.match_key != ?
              AND (? IS NULL OR am.m_id != ?)
              AND (? IS NULL OR am.match_key != ?)
              AND (
                  am.played_at > ?
                  OR (
                      am.played_at = ?
                      AND (
                          (am.m_id > 0 AND ? IS NOT NULL AND am.m_id > ?)
                          OR (am.m_id = 0 AND ? IS NULL AND am.e_id > ?)
                      )
                  )
              )
            """,
            (
                last_match_guid,
                last_match_id,
                last_match_id,
                exclude_match_guid,
                exclude_match_guid,
                last_played_at_iso,
                last_played_at_iso,
                last_match_id,
                last_match_id,
                last_match_id,
                last_enc_id,
            ),
        ).fetchone()
        matches_after = int(row["cnt"] or 0) if row is not None else 0
        return matches_after + 1

    def get_player_role_stats(
        self,
        player_id: str,
        relation: PlayerRelation,
        *,
        fallback_nickname: str = "",
        exclude_match_guid: str | None = None,
    ) -> PlayerRoleStats:
        """Return historical W/L, last match in `relation`, and overall recency for one player."""
        pid = player_id.strip()
        clean_exclude = (exclude_match_guid or "").strip() or None
        with self._lock:
            p_row = self._conn.execute(
                "SELECT last_nickname, previous_nicknames FROM players WHERE player_id = ?",
                (pid,),
            ).fetchone()
            if clean_exclude is not None:
                agg = self._conn.execute(
                    """
                    SELECT
                        COUNT(*) AS cnt,
                        SUM(CASE WHEN result = 'W' THEN 1 ELSE 0 END) AS wins,
                        SUM(CASE WHEN result = 'L' THEN 1 ELSE 0 END) AS losses
                    FROM player_encounters
                    WHERE player_id = ? AND relation = ? AND match_guid != ?
                    """,
                    (pid, relation, clean_exclude),
                ).fetchone()
                last_row = self._conn.execute(
                    """
                    SELECT result, score_for, score_against, played_at
                    FROM player_encounters
                    WHERE player_id = ? AND relation = ? AND match_guid != ?
                    ORDER BY played_at DESC, id DESC
                    LIMIT 1
                    """,
                    (pid, relation, clean_exclude),
                ).fetchone()
                any_last_row = self._conn.execute(
                    """
                    SELECT id, match_id, match_guid, played_at
                    FROM player_encounters
                    WHERE player_id = ? AND match_guid != ?
                    ORDER BY played_at DESC, id DESC
                    LIMIT 1
                    """,
                    (pid, clean_exclude),
                ).fetchone()
            else:
                agg = self._conn.execute(
                    """
                    SELECT
                        COUNT(*) AS cnt,
                        SUM(CASE WHEN result = 'W' THEN 1 ELSE 0 END) AS wins,
                        SUM(CASE WHEN result = 'L' THEN 1 ELSE 0 END) AS losses
                    FROM player_encounters
                    WHERE player_id = ? AND relation = ?
                    """,
                    (pid, relation),
                ).fetchone()
                last_row = self._conn.execute(
                    """
                    SELECT result, score_for, score_against, played_at
                    FROM player_encounters
                    WHERE player_id = ? AND relation = ?
                    ORDER BY played_at DESC, id DESC
                    LIMIT 1
                    """,
                    (pid, relation),
                ).fetchone()
                any_last_row = self._conn.execute(
                    """
                    SELECT id, match_id, match_guid, played_at
                    FROM player_encounters
                    WHERE player_id = ?
                    ORDER BY played_at DESC, id DESC
                    LIMIT 1
                    """,
                    (pid,),
                ).fetchone()

            encounters = int(agg["cnt"] or 0) if agg is not None else 0
            wins = int(agg["wins"] or 0) if agg is not None else 0
            losses = int(agg["losses"] or 0) if agg is not None else 0
            nickname = (
                fallback_nickname.strip()
                or (str(p_row["last_nickname"]) if p_row is not None else pid)
            )
            prev_nicks = (
                self._parse_prev_nicknames(p_row["previous_nicknames"])
                if p_row is not None
                else ()
            )
            last_result: MatchResult | None = None
            last_sf: int | None = None
            last_sa: int | None = None
            last_at: datetime | None = None
            if last_row is not None:
                last_result = "W" if last_row["result"] == "W" else "L"
                last_sf = int(last_row["score_for"])
                last_sa = int(last_row["score_against"])
                last_at = _from_iso(last_row["played_at"])

            last_seen_at: datetime | None = None
            last_seen_matches_ago: int | None = None
            if any_last_row is not None:
                last_seen_at = _from_iso(any_last_row["played_at"])
                last_seen_matches_ago = self._count_matches_since_encounter(
                    any_last_row,
                    exclude_match_guid=clean_exclude,
                )

            return PlayerRoleStats(
                player_id=pid,
                nickname=nickname,
                relation=relation,
                encounters=encounters,
                wins=wins,
                losses=losses,
                last_result=last_result,
                last_score_for=last_sf,
                last_score_against=last_sa,
                last_played_at=last_at,
                last_seen_at=last_seen_at,
                last_seen_matches_ago=last_seen_matches_ago,
                previous_nicknames=prev_nicks,
            )

    def get_all_players_h2h_summary(
        self,
        *,
        playlist_id: int | None = None,
        relation: PlayerRelation | None = None,
        search: str = "",
    ) -> list[PlayerHistorySummary]:
        """List all known players ordered by most frequent encounters with opponent & teammate H2H."""
        where_parts: list[str] = []
        params: list[object] = []
        if playlist_id is not None:
            where_parts.append("e.playlist_id = ?")
            params.append(playlist_id)
        if relation is not None:
            where_parts.append("e.relation = ?")
            params.append(relation)
        clean_q = search.strip().lower()
        if clean_q:
            like = f"%{clean_q}%"
            where_parts.append(
                "(LOWER(p.last_nickname) LIKE ? OR LOWER(p.previous_nicknames) LIKE ? OR LOWER(p.player_id) LIKE ?)"
            )
            params.extend([like, like, like])

        where_sql = f"WHERE {' AND '.join(where_parts)}" if where_parts else ""
        sql = f"""
            WITH latest_enc AS (
                SELECT
                    player_id,
                    result,
                    relation,
                    ROW_NUMBER() OVER (
                        PARTITION BY player_id
                        ORDER BY played_at DESC, id DESC
                    ) AS rn
                FROM player_encounters
            )
            SELECT
                p.player_id,
                p.platform,
                p.last_nickname,
                p.previous_nicknames,
                p.first_seen_at,
                MAX(e.played_at) AS last_match_at,
                COUNT(e.id) AS total_encounters,
                SUM(CASE WHEN e.relation = 'opponent' AND e.result = 'W' THEN 1 ELSE 0 END) AS opp_wins,
                SUM(CASE WHEN e.relation = 'opponent' AND e.result = 'L' THEN 1 ELSE 0 END) AS opp_losses,
                SUM(CASE WHEN e.relation = 'teammate' AND e.result = 'W' THEN 1 ELSE 0 END) AS mate_wins,
                SUM(CASE WHEN e.relation = 'teammate' AND e.result = 'L' THEN 1 ELSE 0 END) AS mate_losses,
                le.result AS last_result,
                le.relation AS last_relation
            FROM players p
            INNER JOIN player_encounters e ON e.player_id = p.player_id
            LEFT JOIN latest_enc le ON le.player_id = p.player_id AND le.rn = 1
            {where_sql}
            GROUP BY p.player_id
            ORDER BY total_encounters DESC, last_match_at DESC, p.last_nickname COLLATE NOCASE ASC
        """
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
            summaries: list[PlayerHistorySummary] = []
            for row in rows:
                pid = str(row["player_id"])
                last_res: MatchResult | None = (
                    ("W" if row["last_result"] == "W" else "L")
                    if row["last_result"] is not None
                    else None
                )
                last_rel: PlayerRelation | None = (
                    ("teammate" if row["last_relation"] == "teammate" else "opponent")
                    if row["last_relation"] is not None
                    else None
                )

                summaries.append(
                    PlayerHistorySummary(
                        player_id=pid,
                        platform=str(row["platform"] or ""),
                        last_nickname=str(row["last_nickname"]),
                        previous_nicknames=self._parse_prev_nicknames(row["previous_nicknames"]),
                        total_encounters=int(row["total_encounters"] or 0),
                        opp_wins=int(row["opp_wins"] or 0),
                        opp_losses=int(row["opp_losses"] or 0),
                        mate_wins=int(row["mate_wins"] or 0),
                        mate_losses=int(row["mate_losses"] or 0),
                        first_seen_at=_from_iso(row["first_seen_at"]),
                        last_seen_at=_from_iso(row["last_match_at"]),
                        last_result=last_res,
                        last_relation=last_rel,
                    )
                )
            return summaries

    def get_player_encounters(
        self,
        player_id: str,
        *,
        playlist_id: int | None = None,
    ) -> list[PlayerEncounterRecord]:
        """Return chronological (newest-first) encounters with a specific player."""
        sql = """
            SELECT id, match_id, match_guid, player_id, nickname_at_match,
                   playlist_id, relation, result, score_for, score_against, played_at
            FROM player_encounters
            WHERE player_id = ?
        """
        params: list[object] = [player_id.strip()]
        if playlist_id is not None:
            sql += " AND playlist_id = ?"
            params.append(playlist_id)
        sql += " ORDER BY played_at DESC, id DESC"
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
            out: list[PlayerEncounterRecord] = []
            for row in rows:
                rel: PlayerRelation = (
                    "teammate" if row["relation"] == "teammate" else "opponent"
                )
                res: MatchResult = "W" if row["result"] == "W" else "L"
                out.append(
                    PlayerEncounterRecord(
                        id=int(row["id"]),
                        match_id=int(row["match_id"]) if row["match_id"] is not None else None,
                        match_guid=str(row["match_guid"]),
                        player_id=str(row["player_id"]),
                        nickname_at_match=str(row["nickname_at_match"]),
                        playlist_id=int(row["playlist_id"]),
                        relation=rel,
                        result=res,
                        score_for=int(row["score_for"]),
                        score_against=int(row["score_against"]),
                        played_at=_from_iso(row["played_at"]),
                    )
                )
            return out

    def get_match_by_guid(self, match_guid: str) -> MatchRecord | None:
        """Return the MatchRecord matching `match_guid` (newest if duplicated)."""
        clean = match_guid.strip()
        if not clean:
            return None
        with self._lock:
            row = self._conn.execute(
                """
                SELECT
                    id, session_id, sequence_number, playlist_id, result,
                    score_for, score_against, mmr_before, mmr_after, mmr_delta,
                    status, match_guid, is_mvp, played_at
                FROM matches
                WHERE match_guid = ?
                ORDER BY id DESC
                LIMIT 1
                """,
                (clean,),
            ).fetchone()
            if row is None:
                return None
            match_result: MatchResult = "W" if row["result"] == "W" else "L"
            match_status: MatchStatus = (
                "pending" if row["status"] == "pending" else "reconciled"
            )
            return MatchRecord(
                id=int(row["id"]),
                session_id=int(row["session_id"]),
                sequence_number=int(row["sequence_number"]),
                playlist_id=int(row["playlist_id"]),
                result=match_result,
                score_for=int(row["score_for"]),
                score_against=int(row["score_against"]),
                mmr_before=int(row["mmr_before"]) if row["mmr_before"] is not None else None,
                mmr_after=int(row["mmr_after"]) if row["mmr_after"] is not None else None,
                mmr_delta=int(row["mmr_delta"]) if row["mmr_delta"] is not None else None,
                status=match_status,
                match_guid=row["match_guid"],
                is_mvp=bool(row["is_mvp"]),
                played_at=_from_iso(row["played_at"]),
            )

    def get_match_lobby_encounters(self, match_guid: str) -> list[PlayerEncounterRecord]:
        """Return all teammate/opponent encounter rows recorded for a single `match_guid`."""
        clean = match_guid.strip()
        if not clean:
            return []
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT id, match_id, match_guid, player_id, nickname_at_match,
                       playlist_id, relation, result, score_for, score_against, played_at
                FROM player_encounters
                WHERE match_guid = ?
                ORDER BY CASE WHEN relation = 'teammate' THEN 0 ELSE 1 END,
                         nickname_at_match COLLATE NOCASE ASC
                """,
                (clean,),
            ).fetchall()
            out: list[PlayerEncounterRecord] = []
            for row in rows:
                rel: PlayerRelation = (
                    "teammate" if row["relation"] == "teammate" else "opponent"
                )
                res: MatchResult = "W" if row["result"] == "W" else "L"
                out.append(
                    PlayerEncounterRecord(
                        id=int(row["id"]),
                        match_id=int(row["match_id"]) if row["match_id"] is not None else None,
                        match_guid=str(row["match_guid"]),
                        player_id=str(row["player_id"]),
                        nickname_at_match=str(row["nickname_at_match"]),
                        playlist_id=int(row["playlist_id"]),
                        relation=rel,
                        result=res,
                        score_for=int(row["score_for"]),
                        score_against=int(row["score_against"]),
                        played_at=_from_iso(row["played_at"]),
                    )
                )
            return out

    def get_all_teammate_encounters_for_club(self) -> list[dict[str, object]]:
        """Return all teammate encounter rows enriched with player nicknames and match metadata.

        Used by Club analytics to identify full-club matches and filter by member lineups.
        """
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT
                    e.match_guid,
                    e.match_id,
                    e.player_id,
                    e.nickname_at_match,
                    e.playlist_id,
                    e.result,
                    e.score_for,
                    e.score_against,
                    e.played_at,
                    p.last_nickname,
                    p.previous_nicknames,
                    p.platform,
                    m.session_id AS m_session_id,
                    m.mmr_delta AS m_mmr_delta,
                    m.is_mvp AS m_is_mvp,
                    m.result AS m_result,
                    m.score_for AS m_score_for,
                    m.score_against AS m_score_against
                FROM player_encounters e
                LEFT JOIN players p ON p.player_id = e.player_id
                LEFT JOIN matches m ON m.id = COALESCE(
                    e.match_id,
                    (SELECT m2.id FROM matches m2 WHERE m2.match_guid = e.match_guid ORDER BY m2.id DESC LIMIT 1)
                )
                WHERE e.relation = 'teammate'
                ORDER BY e.played_at ASC, e.id ASC
                """
            ).fetchall()
            out: list[dict[str, object]] = []
            for row in rows:
                prev_raw = row["previous_nicknames"] or "[]"
                try:
                    prev_list = json.loads(prev_raw)
                    prev_nicks = tuple(
                        str(x).strip() for x in prev_list if isinstance(x, str) and x.strip()
                    )
                except json.JSONDecodeError:
                    prev_nicks = ()
                out.append(
                    {
                        "match_guid": str(row["match_guid"]),
                        "match_id": int(row["match_id"]) if row["match_id"] is not None else None,
                        "player_id": str(row["player_id"]),
                        "nickname_at_match": str(row["nickname_at_match"]),
                        "last_nickname": str(row["last_nickname"] or row["nickname_at_match"]),
                        "previous_nicknames": prev_nicks,
                        "platform": str(row["platform"] or ""),
                        "playlist_id": int(row["playlist_id"]),
                        "result": "W" if (row["m_result"] or row["result"]) == "W" else "L",
                        "score_for": int(
                            row["m_score_for"] if row["m_score_for"] is not None else row["score_for"]
                        ),
                        "score_against": int(
                            row["m_score_against"]
                            if row["m_score_against"] is not None
                            else row["score_against"]
                        ),
                        "played_at": _from_iso(row["played_at"]),
                        "session_id": int(row["m_session_id"])
                        if row["m_session_id"] is not None
                        else None,
                        "mmr_delta": int(row["m_mmr_delta"])
                        if row["m_mmr_delta"] is not None
                        else None,
                        "is_mvp": bool(row["m_is_mvp"]) if row["m_is_mvp"] is not None else False,
                    }
                )
            return out
