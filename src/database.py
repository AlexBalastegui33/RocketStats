"""SQLite persistence layer for Rocket League sessions and matches."""

from __future__ import annotations

import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

from src.models import MatchRecord, MatchResult, MatchStatus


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

                CREATE INDEX IF NOT EXISTS idx_mmr_history_playlist_time
                    ON mmr_history (playlist_id, recorded_at);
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
