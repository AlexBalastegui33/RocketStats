"""Session business logic: per-playlist tracking, streaks, MMR reconciliation, MVP, and F10 restore."""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta

from src.database import TrackerDatabase
from src.diagnostics import get_logger
from src.models import (
    DEFAULT_PLAYLIST_ID,
    PLAYLISTS,
    LiveScoreEvent,
    MatchEndedEvent,
    MatchRecord,
    MatchResult,
    MatchStartedEvent,
    PlaylistSessionStats,
    SessionSnapshot,
    SkillUpdateEvent,
    playlist_display_name,
    playlist_short_name,
    utc_now,
)

# Window in which an MMR update emitted just before MatchEndedEvent can be
# paired with that match (covers Rocket League writing StartMatchmaking's
# PartyLeaderMMR 2-10s before StatsAPI emits MatchEnded when hitting Play Again).
PRE_MATCH_END_SKILL_WINDOW = timedelta(seconds=30)

# Window in which duplicate MatchEnded events from both StatsAPI and Launch.log
# for the same match are merged instead of double-counted.
MATCH_DEDUP_WINDOW = timedelta(seconds=45)

# Default approximate per-match MMR delta when a playlist has no prior reconciled history.
DEFAULT_ESTIMATED_DELTA = 10

# Number of most recent reconciled matches in the same playlist (across sessions)
# averaged to compute the pending ≈ MMR estimate.
ESTIMATED_DELTA_LOOKBACK = 5


class SessionManager:
    """Manages Rocket League session state across playlists and persists to SQLite."""

    def __init__(
        self,
        db: TrackerDatabase,
        *,
        default_playlist_id: int = DEFAULT_PLAYLIST_ID,
        session_timeout_hours: float = 3.0,
        auto_detect_playlist: bool = True,
        start_new_on_init: bool = False,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._db = db
        self._default_playlist_id = default_playlist_id
        self._session_timeout = timedelta(hours=session_timeout_hours)
        self._auto_detect_playlist = auto_detect_playlist
        self._clock = clock
        self._lock = threading.RLock()

        self._session_id: int = -1
        self._started_at: datetime = self._clock()
        self._last_activity_at: datetime = self._started_at
        self._active_playlist_id: int = default_playlist_id
        self._in_match: bool = False
        self._in_training: bool = False
        self._current_match_playlist_id: int | None = None

        # Restore-previous-session state (F10): allowed ONLY until 1st match starts.
        self._has_started_first_match: bool = False
        self._restorable_session_id: int | None = None

        # Per-playlist MMR boundaries: playlist_id -> [start_mmr, current_mmr]
        self._playlist_mmr: dict[int, list[int | None]] = {}
        self._playlist_rank: dict[int, tuple[int, int]] = {}
        self._playlist_start_from_seed: set[int] = set()
        self._matches: list[MatchRecord] = []

        # Tracks an MMR change that arrived right before MatchEndedEvent.
        # playlist_id -> (mmr_before, mmr_after, event_timestamp)
        self._recent_pre_end_skill: dict[int, tuple[int, int, datetime]] = {}

        # Tracks the most recent mathematically distributed mixed (W+L) batch per playlist
        # so an exact observed_delta arriving seconds later can still refine it retroactively.
        # playlist_id -> (baseline_mmr, [match_ids_in_batch])
        self._last_distributed_batch: dict[int, tuple[int, list[int]]] = {}

        # Latest Rich Presence score fallback observed from Launch.log during a match.
        self._last_live_score: LiveScoreEvent | None = None

        # Tracks a recently cancelled match (e.g. not enough players) so stray 0-0 fallbacks
        # from Launch.log seconds later are suppressed cleanly.
        self._recent_cancelled_match: tuple[int | None, datetime] | None = None

        self._listeners: list[Callable[[SessionSnapshot], None]] = []

        now = self._clock()
        if start_new_on_init:
            self._start_session_for_game_launch(now)
        else:
            self._load_or_create_session(now)

    def add_listener(self, callback: Callable[[SessionSnapshot], None]) -> None:
        with self._lock:
            if callback not in self._listeners:
                self._listeners.append(callback)

    def remove_listener(self, callback: Callable[[SessionSnapshot], None]) -> None:
        with self._lock:
            if callback in self._listeners:
                self._listeners.remove(callback)

    def _notify(self) -> None:
        snapshot = self.get_snapshot()
        with self._lock:
            listeners = list(self._listeners)
        for cb in listeners:
            cb(snapshot)

    @property
    def can_restore_previous(self) -> bool:
        with self._lock:
            return (
                self._restorable_session_id is not None
                and not self._has_started_first_match
                and len(self._matches) == 0
            )

    def _refresh_restorable_candidate(self) -> None:
        if self._has_started_first_match or self._matches:
            self._restorable_session_id = None
            return
        prev = self._db.get_previous_restorable_session(exclude_session_id=self._session_id)
        self._restorable_session_id = int(prev["id"]) if prev is not None else None  # type: ignore[arg-type]

    def _load_or_create_session(self, now: datetime) -> None:
        with self._lock:
            latest = self._db.get_latest_open_session()
            if latest is not None:
                last_activity = latest["last_activity_at"]
                assert isinstance(last_activity, datetime)
                if now - last_activity <= self._session_timeout:
                    self._load_session_row(latest)
                    self._has_started_first_match = len(self._matches) > 0
                    self._refresh_restorable_candidate()
                    return
                self._db.close_session(int(latest["id"]), now)  # type: ignore[arg-type]

            self._open_fresh_session(now, carry_over_mmr=False)
            self._refresh_restorable_candidate()

    def _load_session_row(self, row: dict[str, object]) -> None:
        self._session_id = int(row["id"])  # type: ignore[arg-type]
        self._started_at = row["started_at"]  # type: ignore[assignment]
        self._last_activity_at = row["last_activity_at"]  # type: ignore[assignment]
        self._active_playlist_id = int(row["active_playlist_id"])  # type: ignore[arg-type]
        stored_playlists = self._db.get_session_playlists(self._session_id)
        self._playlist_mmr = {
            pid: [bounds[0], bounds[1]] for pid, bounds in stored_playlists.items()
        }
        self._playlist_start_from_seed = set()
        self._matches = self._db.get_session_matches(self._session_id)

    def _open_fresh_session(self, now: datetime, *, carry_over_mmr: bool) -> None:
        previous_mmr: dict[int, int] = {}
        if carry_over_mmr:
            for pid, bounds in self._playlist_mmr.items():
                if bounds[1] is not None:
                    previous_mmr[pid] = bounds[1]

        self._session_id = self._db.create_session(now, self._active_playlist_id)
        self._started_at = now
        self._last_activity_at = now
        self._in_match = False
        self._in_training = False
        self._current_match_playlist_id = None
        self._has_started_first_match = False
        self._matches = []
        self._playlist_mmr = {}
        self._playlist_rank = {}
        self._playlist_start_from_seed = set()
        self._recent_pre_end_skill.clear()
        self._last_live_score = None
        self._recent_cancelled_match = None

        for pid, mmr in previous_mmr.items():
            self._playlist_mmr[pid] = [mmr, mmr]
            self._db.upsert_session_playlist(self._session_id, pid, mmr, mmr)

    def _start_session_for_game_launch(self, now: datetime) -> None:
        """Close any previous open session and begin a clean session for a new RL launch."""
        latest = self._db.get_latest_open_session()
        if latest is not None:
            latest_id = int(latest["id"])  # type: ignore[arg-type]
            latest_matches = self._db.get_session_matches(latest_id)
            if latest_matches:
                self._db.close_session(latest_id, now)
            else:
                # Discard empty placeholder session so the DB stays clean.
                self._db.delete_session(latest_id)

        if self._auto_detect_playlist:
            last_pid = self._db.get_last_played_playlist_id()
            if last_pid is not None and last_pid in PLAYLISTS:
                self._active_playlist_id = last_pid

        self._open_fresh_session(now, carry_over_mmr=False)
        self._refresh_restorable_candidate()

    def on_game_launched(self, now: datetime | None = None) -> SessionSnapshot:
        """Called automatically whenever Rocket League opens: starts a fresh session
        and enables F10 restore of the prior session until the 1st match begins.
        """
        ts = now if now is not None else self._clock()
        with self._lock:
            if self._session_id != -1:
                if self._matches:
                    self._db.close_session(self._session_id, ts)
                else:
                    self._db.delete_session(self._session_id)
                self._session_id = -1
            self._start_session_for_game_launch(ts)
        self._notify()
        return self.get_snapshot()

    def on_game_closed(self, now: datetime | None = None) -> SessionSnapshot:
        """Called automatically when Rocket League exits: finalizes session cleanly."""
        ts = now if now is not None else self._clock()
        with self._lock:
            self._in_match = False
            self._current_match_playlist_id = None
            self._last_live_score = None
            if self._session_id != -1:
                if self._matches:
                    self._db.close_session(self._session_id, ts)
                else:
                    self._db.delete_session(self._session_id)
                    self._session_id = -1
        self._notify()
        return self.get_snapshot()

    def restore_previous_session(self, now: datetime | None = None) -> bool:
        """Restore the last session with matches (F10), ONLY before the 1st match starts."""
        ts = now if now is not None else self._clock()
        with self._lock:
            if not self.can_restore_previous:
                return False
            target_id = self._restorable_session_id
            assert target_id is not None

            # Keep any fresh MMR readings already read since RL reopened.
            fresh_mmr: dict[int, int] = {
                pid: bounds[1]
                for pid, bounds in self._playlist_mmr.items()
                if bounds[1] is not None
            }
            empty_session_id = self._session_id

            reopened = self._db.reopen_session(target_id, ts)
            if reopened is None:
                self._restorable_session_id = None
                return False

            if empty_session_id != -1 and empty_session_id != target_id:
                self._db.delete_session(empty_session_id)

            self._load_session_row(reopened)
            self._has_started_first_match = False
            self._restorable_session_id = None
            self._in_match = False
            self._recent_pre_end_skill.clear()

            # Apply any newer MMR observed after reopening RL while keeping start_mmr intact.
            for pid, new_mmr in fresh_mmr.items():
                bounds = self._playlist_mmr.get(pid)
                if bounds is None:
                    self._playlist_mmr[pid] = [new_mmr, new_mmr]
                    self._db.upsert_session_playlist(self._session_id, pid, new_mmr, new_mmr)
                elif bounds[1] != new_mmr:
                    bounds[1] = new_mmr
                    self._db.upsert_session_playlist(
                        self._session_id, pid, bounds[0], new_mmr
                    )

        self._notify()
        return True

    def _rotate_if_expired(self, event_time: datetime) -> bool:
        """Start a new session if inactivity exceeded the configured timeout."""
        if self._session_id == -1:
            self._open_fresh_session(event_time, carry_over_mmr=False)
            self._refresh_restorable_candidate()
            return True
        if event_time - self._last_activity_at > self._session_timeout:
            if self._matches:
                self._db.close_session(self._session_id, event_time)
            else:
                self._db.delete_session(self._session_id)
            self._open_fresh_session(event_time, carry_over_mmr=False)
            self._refresh_restorable_candidate()
            return True
        return False

    def start_new_session(self, now: datetime | None = None) -> SessionSnapshot:
        """Manually close the current session and begin a fresh one."""
        ts = now if now is not None else self._clock()
        with self._lock:
            if self._session_id != -1:
                if self._matches:
                    self._db.close_session(self._session_id, ts)
                else:
                    self._db.delete_session(self._session_id)
            self._open_fresh_session(ts, carry_over_mmr=True)
            self._refresh_restorable_candidate()
        self._notify()
        return self.get_snapshot()

    def set_active_playlist(self, playlist_id: int) -> SessionSnapshot:
        """Manually switch the displayed playlist."""
        with self._lock:
            self._active_playlist_id = playlist_id
            if self._session_id != -1:
                self._db.update_session_activity(
                    self._session_id,
                    self._last_activity_at,
                    active_playlist_id=playlist_id,
                )
        self._notify()
        return self.get_snapshot()

    def set_auto_detect_playlist(self, enabled: bool) -> None:
        with self._lock:
            self._auto_detect_playlist = enabled

    def set_in_training(self, in_training: bool) -> None:
        with self._lock:
            self._in_training = in_training

    def handle_live_score_update(self, event: LiveScoreEvent) -> None:
        """Cache latest Rich Presence score and upgrade recently ended match if final."""
        updated = False
        with self._lock:
            if (
                event.is_final
                and event.score_for == 0
                and event.score_against == 0
                and self._recent_cancelled_match is not None
                and abs(event.timestamp - self._recent_cancelled_match[1]) <= MATCH_DEDUP_WINDOW
            ):
                return
            self._last_live_score = event
            if self._current_match_playlist_id is None:
                self._current_match_playlist_id = event.playlist_id

            # Clockless post-match Rich Presence (e.g. `DFH Stadium (4 - 0)`) arrives
            # ~5-10s after MatchEnded with the exact final score. Upgrade recent match if stale.
            if event.is_final and self._matches:
                last = self._matches[-1]
                if (
                    last.playlist_id == event.playlist_id
                    and abs(event.timestamp - last.played_at) <= MATCH_DEDUP_WINDOW
                    and (
                        event.score_for + event.score_against
                        > last.score_for + last.score_against
                    )
                ):
                    last.score_for = event.score_for
                    last.score_against = event.score_against
                    if event.score_for != event.score_against:
                        last.result = "W" if event.score_for > event.score_against else "L"
                    if last.id is not None:
                        self._db.update_match_details(
                            last.id,
                            result=last.result,
                            score_for=last.score_for,
                            score_against=last.score_against,
                            is_mvp=last.is_mvp,
                            match_guid=last.match_guid,
                        )
                    updated = True
        if updated:
            self._notify()

    def mark_latest_match_mvp(self, playlist_id: int, is_mvp: bool = True) -> bool:
        """Update MVP status on the latest won match of `playlist_id`."""
        if not is_mvp:
            return False
        updated = False
        with self._lock:
            for match in reversed(self._matches):
                if match.playlist_id != playlist_id:
                    continue
                if match.result == "W" and not match.is_mvp:
                    match.is_mvp = True
                    if match.id is not None:
                        self._db.update_match_details(
                            match.id,
                            result=match.result,
                            score_for=match.score_for,
                            score_against=match.score_against,
                            is_mvp=True,
                            match_guid=match.match_guid,
                        )
                    updated = True
                break
        if updated:
            self._notify()
        return updated

    def handle_match_started(self, event: MatchStartedEvent) -> SessionSnapshot:
        """Handle start of a match (locks out F10 previous-session restore)."""
        ts = event.timestamp
        with self._lock:
            if self._in_training and event.playlist_id is None and event.match_guid is None:
                get_logger().info("[Session] Ignorado MatchStarted sin playlist/guid en Free Play.")
                return self.get_snapshot()
            self._rotate_if_expired(ts)
            self._in_match = True
            self._in_training = False
            self._has_started_first_match = True
            self._restorable_session_id = None
            self._last_live_score = None
            self._recent_cancelled_match = None
            self._last_activity_at = ts
            if event.playlist_id is not None:
                self._current_match_playlist_id = event.playlist_id
                if self._auto_detect_playlist:
                    self._active_playlist_id = event.playlist_id
            self._db.update_session_activity(
                self._session_id,
                self._last_activity_at,
                active_playlist_id=self._active_playlist_id,
            )
        self._notify()
        return self.get_snapshot()

    def handle_match_cancelled(
        self,
        *,
        playlist_id: int | None = None,
        match_guid: str | None = None,
        timestamp: datetime | None = None,
    ) -> SessionSnapshot:
        """Undo transient in-match state when a match is cancelled before starting."""
        ts = timestamp if timestamp is not None else self._clock()
        with self._lock:
            self._in_match = False
            self._current_match_playlist_id = None
            self._last_live_score = None
            self._recent_cancelled_match = (playlist_id, ts)
            if not self._matches:
                # As if the cancelled match never happened: preserve F10 session restore.
                self._has_started_first_match = False
                self._refresh_restorable_candidate()
        get_logger().info(
            "[Session] Partido cancelado ignorado (pl=%s guid=%s) -> estado restaurado como si no hubiera ocurrido.",
            playlist_id,
            match_guid,
        )
        self._notify()
        return self.get_snapshot()

    def handle_match_ended(self, event: MatchEndedEvent) -> SessionSnapshot:
        """Record a finished match (including MVP flag and instant-leave pending MMR)."""
        ts = event.timestamp
        logger = get_logger()
        with self._lock:
            # Suppress stray 0-0 MatchEnded fallbacks emitted seconds after an explicit cancellation.
            if (
                self._recent_cancelled_match is not None
                and event.score_for == 0
                and event.score_against == 0
                and abs(ts - self._recent_cancelled_match[1]) <= MATCH_DEDUP_WINDOW
                and (
                    self._recent_cancelled_match[0] is None
                    or event.playlist_id is None
                    or event.playlist_id == self._recent_cancelled_match[0]
                )
            ):
                logger.info(
                    "[Session] Ignorado MatchEnded 0-0 tras partido cancelado reciente "
                    "(pl=%s guid=%s).",
                    event.playlist_id,
                    event.match_guid,
                )
                self._in_match = False
                self._current_match_playlist_id = None
                self._last_live_score = None
                return self.get_snapshot()

            # Guard against phantom Free Play / Training / menu disconnects (0-0, no guid, no live score).
            is_empty_event = (
                event.score_for == 0
                and event.score_against == 0
                and event.match_guid is None
                and self._last_live_score is None
            )
            if is_empty_event and (self._in_training or (event.playlist_id is None and not self._in_match)):
                logger.info(
                    "[Session] Ignorado MatchEnded fantasma (Free Play / sin datos): "
                    "in_training=%s in_match=%s playlist=%s",
                    self._in_training,
                    self._in_match,
                    event.playlist_id,
                )
                self._in_match = False
                return self.get_snapshot()

            self._rotate_if_expired(ts)
            self._in_match = False
            self._in_training = False
            self._has_started_first_match = True
            self._restorable_session_id = None

            live_fallback = self._last_live_score
            self._last_live_score = None

            playlist_id = (
                event.playlist_id
                if event.playlist_id is not None
                else (
                    self._current_match_playlist_id
                    if self._current_match_playlist_id is not None
                    else (
                        live_fallback.playlist_id
                        if live_fallback is not None
                        else self._active_playlist_id
                    )
                )
            )
            self._current_match_playlist_id = None
            if self._auto_detect_playlist:
                self._active_playlist_id = playlist_id

            score_for = event.score_for
            score_against = event.score_against
            result: MatchResult = event.result
            if (
                score_for == 0
                and score_against == 0
                and live_fallback is not None
                and (live_fallback.score_for > 0 or live_fallback.score_against > 0)
            ):
                score_for = live_fallback.score_for
                score_against = live_fallback.score_against
                result = "W" if score_for > score_against else "L"

            # Merge instead of duplicating when both StatsAPI and Launch.log report
            # the same match end within MATCH_DEDUP_WINDOW.
            if self._matches:
                last = self._matches[-1]
                same_guid = (
                    event.match_guid is not None
                    and last.match_guid is not None
                    and event.match_guid == last.match_guid
                )
                same_recent = (
                    last.playlist_id == playlist_id
                    and abs(ts - last.played_at) <= MATCH_DEDUP_WINDOW
                )
                if same_guid or same_recent:
                    changed = False
                    if event.is_mvp and not last.is_mvp:
                        last.is_mvp = True
                        changed = True
                    if event.match_guid and not last.match_guid:
                        last.match_guid = event.match_guid
                        changed = True
                    if (score_for + score_against) > (last.score_for + last.score_against):
                        last.score_for = score_for
                        last.score_against = score_against
                        if score_for != score_against:
                            last.result = "W" if score_for > score_against else "L"
                        changed = True
                    if changed and last.id is not None:
                        self._db.update_match_details(
                            last.id,
                            result=last.result,
                            score_for=last.score_for,
                            score_against=last.score_against,
                            is_mvp=last.is_mvp,
                            match_guid=last.match_guid,
                        )
                        self._notify()
                    if event.lobby_players and last.id is not None:
                        enc_guid = (
                            last.match_guid
                            or event.match_guid
                            or f"match:{last.id}"
                        )
                        self._db.record_match_encounters(
                            match_id=last.id,
                            match_guid=enc_guid,
                            playlist_id=last.playlist_id,
                            result=last.result,
                            score_for=last.score_for,
                            score_against=last.score_against,
                            players=event.lobby_players,
                            played_at=last.played_at,
                        )
                    return self.get_snapshot()

            bounds = self._playlist_mmr.get(playlist_id)
            current_mmr = bounds[1] if bounds is not None else None

            # Check if Launch.log already emitted the updated MMR seconds ago.
            pre_skill = self._recent_pre_end_skill.pop(playlist_id, None)
            if (
                pre_skill is not None
                and abs(ts - pre_skill[2]) <= PRE_MATCH_END_SKILL_WINDOW
                and pre_skill[0] != pre_skill[1]
            ):
                mmr_before, mmr_after, _ = pre_skill
                mmr_delta: int | None = mmr_after - mmr_before
                status = "reconciled"
            else:
                mmr_before = current_mmr
                mmr_after = None
                mmr_delta = None
                status = "pending"

            record = MatchRecord(
                id=None,
                session_id=self._session_id,
                sequence_number=len(self._matches) + 1,
                playlist_id=playlist_id,
                result=result,
                score_for=score_for,
                score_against=score_against,
                mmr_before=mmr_before,
                mmr_after=mmr_after,
                mmr_delta=mmr_delta,
                status=status,
                played_at=ts,
                match_guid=event.match_guid,
                is_mvp=event.is_mvp,
            )
            self._db.insert_match(record)
            self._matches.append(record)
            if event.lobby_players:
                enc_guid = (
                    record.match_guid
                    or f"match:{record.id if record.id is not None else int(ts.timestamp())}"
                )
                saved_enc = self._db.record_match_encounters(
                    match_id=record.id,
                    match_guid=enc_guid,
                    playlist_id=record.playlist_id,
                    result=record.result,
                    score_for=record.score_for,
                    score_against=record.score_against,
                    players=event.lobby_players,
                    played_at=ts,
                )
                logger.info(
                    "[Session] Registrados %d jugador(es) del lobby para partido #%d (guid=%s)",
                    saved_enc,
                    record.sequence_number,
                    enc_guid,
                )
            logger.info(
                "[Session] Partido #%d registrado: session=%d pl=%d %s %d-%d "
                "mmr=%s->%s (%s) status=%s mvp=%s guid=%s",
                record.sequence_number,
                self._session_id,
                record.playlist_id,
                record.result,
                record.score_for,
                record.score_against,
                record.mmr_before,
                record.mmr_after,
                record.mmr_delta,
                record.status,
                record.is_mvp,
                record.match_guid,
            )

            self._last_activity_at = ts
            self._db.update_session_activity(
                self._session_id,
                self._last_activity_at,
                active_playlist_id=self._active_playlist_id,
            )
        self._notify()
        return self.get_snapshot()

    def handle_skill_update(self, event: SkillUpdateEvent) -> SessionSnapshot:
        """Process an MMR update from Launch.log, persist MMR history, and reconcile pending matches."""
        ts = event.timestamp
        pid = event.playlist_id
        new_mmr = event.mmr

        with self._lock:
            self._rotate_if_expired(ts)

            if event.tier is not None and event.division is not None:
                self._playlist_rank[pid] = (event.tier, event.division)

            bounds = self._playlist_mmr.get(pid)
            pending = [
                m for m in self._matches if m.playlist_id == pid and m.status == "pending"
            ]

            # Guard against stale Rocket League client PartyLeaderMMR cache in Launch.log:
            # after an early leave is reconciled by PsyNet Bridge / OCR (e.g. 1378 -> 1369),
            # queuing the next match can still log the old cached 1378 from before the loss.
            # When no match is active or pending, ignore any launch_log rollback to an older
            # pre-match MMR (or within 3 minutes of the last reconciled match without gameplay).
            if (
                event.source in ("launch_log", "launch_log_seed")
                and not pending
                and not self._in_match
                and self._last_live_score is None
                and bounds is not None
                and bounds[1] is not None
                and new_mmr != bounds[1]
            ):
                pl_matches = [m for m in self._matches if m.playlist_id == pid]
                last_pl = pl_matches[-1] if pl_matches else None
                if (
                    last_pl is not None
                    and last_pl.status == "reconciled"
                    and last_pl.mmr_after == bounds[1]
                ):
                    matches_earlier_mmr = (
                        new_mmr == bounds[0]
                        or any(
                            m.mmr_before == new_mmr or m.mmr_after == new_mmr
                            for m in pl_matches
                        )
                    )
                    too_soon_for_new_match = (ts - last_pl.played_at) < timedelta(minutes=3)
                    if matches_earlier_mmr or too_soon_for_new_match:
                        get_logger().info(
                            "[Session] Ignorado MMR obsoleto de %s en pl=%d (%d) -> se mantiene %d",
                            event.source,
                            pid,
                            new_mmr,
                            bounds[1],
                        )
                        self._last_activity_at = ts
                        self._db.update_session_activity(self._session_id, ts)
                        return self.get_snapshot()

            mmr_changed = bounds is None or bounds[1] != new_mmr

            if mmr_changed:
                self._db.insert_mmr_snapshot(
                    session_id=self._session_id,
                    playlist_id=pid,
                    mmr=new_mmr,
                    mu=event.mu,
                    sigma=event.sigma,
                    source=event.source,
                    recorded_at=ts,
                )

            if bounds is None or bounds[0] is None:
                # If a skill source reports both final MMR and exact match delta (e.g. +15 -> 1456)
                # on the first match of a playlist, reconstruct the true starting MMR automatically.
                if pending and event.observed_delta is not None and len(pending) == 1:
                    inferred_before = new_mmr - event.observed_delta
                    self._playlist_mmr[pid] = [inferred_before, new_mmr]
                    self._db.upsert_session_playlist(
                        self._session_id, pid, inferred_before, new_mmr
                    )
                    last_pending = pending[0]
                    last_pending.mmr_before = inferred_before
                    last_pending.mmr_after = new_mmr
                    last_pending.mmr_delta = event.observed_delta
                    last_pending.status = "reconciled"
                    if last_pending.id is not None:
                        self._db.update_match_reconciliation(
                            last_pending.id,
                            mmr_before=inferred_before,
                            mmr_after=new_mmr,
                            mmr_delta=event.observed_delta,
                            status="reconciled",
                        )
                    get_logger().info(
                        "[Session] Reconstruido MMR inicial de pl=%d: %d -> %d (%+d)",
                        pid,
                        inferred_before,
                        new_mmr,
                        event.observed_delta,
                    )
                else:
                    self._playlist_mmr[pid] = [new_mmr, new_mmr]
                    if event.source == "launch_log_seed":
                        self._playlist_start_from_seed.add(pid)
                    else:
                        self._playlist_start_from_seed.discard(pid)
                    self._db.upsert_session_playlist(self._session_id, pid, new_mmr, new_mmr)
                    if pending:
                        last_pending = pending[-1]
                        if last_pending.mmr_before is None and last_pending.id is not None:
                            last_pending.mmr_after = new_mmr
                            last_pending.status = "reconciled"
                            self._db.update_match_reconciliation(
                                last_pending.id,
                                mmr_before=None,
                                mmr_after=new_mmr,
                                mmr_delta=None,
                                status="reconciled",
                            )
            elif pending:
                baseline = (
                    pending[0].mmr_before
                    if pending[0].mmr_before is not None
                    else bounds[1]
                )
                if baseline is not None and new_mmr == baseline:
                    has_wins = any(m.result == "W" for m in pending)
                    has_losses = any(m.result == "L" for m in pending)
                    after_last_match = (ts - pending[-1].played_at) >= timedelta(seconds=3)
                    # When pending contains BOTH wins and losses (e.g. an abandoned loss followed
                    # by a win), a net-zero MMR change (912 -> 912) is genuine rather than stale.
                    allow_net_zero = (
                        has_wins
                        and has_losses
                        and after_last_match
                        and event.source != "launch_log_seed"
                    )
                    if not allow_net_zero:
                        # Stale/duplicate MMR report after an instant leave: do NOT record a false +0.
                        get_logger().info(
                            "[Session] MMR repetido (%d) para pl=%d con %d partido(s) pendiente(s) -> ignorado (sin falso +0)",
                            new_mmr,
                            pid,
                            len(pending),
                        )
                        self._last_activity_at = ts
                        self._db.update_session_activity(self._session_id, ts)
                        return self.get_snapshot()

                if baseline is not None:
                    self._reconcile_pending_matches(
                        pending,
                        baseline,
                        new_mmr,
                        observed_delta=event.observed_delta,
                    )
                    get_logger().info(
                        "[Session] Conciliado(s) %d partido(s) en pl=%d: %d -> %d (%+d) fuente=%s",
                        len(pending),
                        pid,
                        baseline,
                        new_mmr,
                        new_mmr - baseline,
                        event.source,
                    )
                bounds[1] = new_mmr
                self._db.upsert_session_playlist(self._session_id, pid, bounds[0], new_mmr)
            else:
                prev_mmr = bounds[1]
                has_pl_matches = any(m.playlist_id == pid for m in self._matches)
                if (
                    event.observed_delta is not None
                    and prev_mmr is not None
                    and new_mmr == prev_mmr
                ):
                    self._refine_recent_combined_pair(pid, new_mmr, event.observed_delta)
                elif prev_mmr is not None and new_mmr != prev_mmr:
                    if (
                        pid in self._playlist_start_from_seed
                        and event.source != "launch_log_seed"
                        and not has_pl_matches
                        and not self._in_match
                    ):
                        # Replace stale un-rotated Launch.log startup seed (from previous session)
                        # with the true live starting MMR for this session!
                        bounds[0] = new_mmr
                        bounds[1] = new_mmr
                        self._playlist_start_from_seed.discard(pid)
                        self._recent_pre_end_skill.pop(pid, None)
                        self._db.upsert_session_playlist(self._session_id, pid, new_mmr, new_mmr)
                        get_logger().info(
                            "[Session] MMR inicial de pl=%d actualizado antes del 1.er partido: %d -> %d",
                            pid,
                            prev_mmr,
                            new_mmr,
                        )
                    else:
                        # Record unconditionally: Rocket League often logs StartMatchmaking
                        # (with the updated PartyLeaderMMR) 2-5s before StatsAPI fires MatchEnded.
                        self._recent_pre_end_skill[pid] = (prev_mmr, new_mmr, ts)
                        bounds[1] = new_mmr
                        self._db.upsert_session_playlist(self._session_id, pid, bounds[0], new_mmr)

            if self._auto_detect_playlist and event.source not in (
                "launch_log_seed",
                "psynet_bridge_init",
                "psynet_bridge_manual",
            ):
                self._active_playlist_id = pid

            self._last_activity_at = ts
            self._db.update_session_activity(
                self._session_id,
                self._last_activity_at,
                active_playlist_id=self._active_playlist_id,
            )

        self._notify()
        return self.get_snapshot()

    @staticmethod
    def _delta_matches_result(result: MatchResult, delta: int) -> bool:
        if abs(delta) > 65:
            return False
        if result == "W":
            return delta >= 0
        return delta <= 0

    def _refine_recent_combined_pair(
        self,
        playlist_id: int,
        new_mmr: int,
        observed_delta: int,
    ) -> bool:
        """Refine a recently combined/distributed mixed batch using an exact scoreboard delta."""
        pl_matches = [m for m in self._matches if m.playlist_id == playlist_id]
        if len(pl_matches) < 2:
            return False

        # Prefer tracked distributed batch (supports 2+ matches); fall back to legacy 2-match pair.
        batch_info = self._last_distributed_batch.get(playlist_id)
        if batch_info is not None:
            baseline, batch_ids = batch_info
            batch_matches = [m for m in pl_matches if m.id is not None and m.id in batch_ids]
            if (
                len(batch_matches) >= 2
                and batch_matches[-1].id == pl_matches[-1].id
                and batch_matches[-1].mmr_after == new_mmr
                and batch_matches[-1].mmr_delta != observed_delta
            ):
                mid_mmr = new_mmr - observed_delta
                earlier = batch_matches[:-1]
                earlier_delta = mid_mmr - baseline
                earlier_same = len({m.result for m in earlier}) == 1
                earlier_dir_ok = (
                    (earlier[0].result == "W" and earlier_delta >= 0)
                    or (earlier[0].result == "L" and earlier_delta <= 0)
                )
                if (
                    self._delta_matches_result(batch_matches[-1].result, observed_delta)
                    and earlier_same
                    and earlier_dir_ok
                    and abs(earlier_delta) <= 65 * len(earlier)
                ):
                    count = len(earlier)
                    sign = 1 if earlier_delta >= 0 else -1
                    quotient, remainder = divmod(abs(earlier_delta), count)
                    cursor = baseline
                    for idx, match in enumerate(earlier):
                        piece = sign * (quotient + (1 if idx < remainder else 0))
                        after = cursor + piece
                        match.mmr_before = cursor
                        match.mmr_after = after
                        match.mmr_delta = piece
                        match.status = "reconciled"
                        if match.id is not None:
                            self._db.update_match_reconciliation(
                                match.id,
                                mmr_before=cursor,
                                mmr_after=after,
                                mmr_delta=piece,
                                status="reconciled",
                            )
                        cursor = after

                    last_m = batch_matches[-1]
                    last_m.mmr_before = mid_mmr
                    last_m.mmr_after = new_mmr
                    last_m.mmr_delta = observed_delta
                    last_m.status = "reconciled"
                    if last_m.id is not None:
                        self._db.update_match_reconciliation(
                            last_m.id,
                            mmr_before=mid_mmr,
                            mmr_after=new_mmr,
                            mmr_delta=observed_delta,
                            status="reconciled",
                        )
                    self._last_distributed_batch.pop(playlist_id, None)
                    get_logger().info(
                        "[Session] Lote combinado refinado en pl=%d (%d partidos -> último %+d = %d)",
                        playlist_id,
                        len(batch_matches),
                        observed_delta,
                        new_mmr,
                    )
                    return True

        prev_m = pl_matches[-2]
        last_m = pl_matches[-1]
        if (
            prev_m.mmr_delta is not None
            or last_m.mmr_after != new_mmr
            or last_m.mmr_before is None
            or last_m.mmr_delta == observed_delta
        ):
            return False

        baseline = last_m.mmr_before
        mid_mmr = new_mmr - observed_delta
        prev_delta = mid_mmr - baseline
        if not (
            self._delta_matches_result(prev_m.result, prev_delta)
            and self._delta_matches_result(last_m.result, observed_delta)
        ):
            return False

        prev_m.mmr_before = baseline
        prev_m.mmr_after = mid_mmr
        prev_m.mmr_delta = prev_delta
        prev_m.status = "reconciled"
        last_m.mmr_before = mid_mmr
        last_m.mmr_after = new_mmr
        last_m.mmr_delta = observed_delta
        last_m.status = "reconciled"
        if prev_m.id is not None:
            self._db.update_match_reconciliation(
                prev_m.id,
                mmr_before=baseline,
                mmr_after=mid_mmr,
                mmr_delta=prev_delta,
                status="reconciled",
            )
        if last_m.id is not None:
            self._db.update_match_reconciliation(
                last_m.id,
                mmr_before=mid_mmr,
                mmr_after=new_mmr,
                mmr_delta=observed_delta,
                status="reconciled",
            )
        get_logger().info(
            "[Session] Par combinado refinado en pl=%d: #%d (%+d -> %d), #%d (%+d -> %d)",
            playlist_id,
            prev_m.sequence_number,
            prev_delta,
            mid_mmr,
            last_m.sequence_number,
            observed_delta,
            new_mmr,
        )
        return True

    def _reconcile_pending_matches(
        self,
        pending: list[MatchRecord],
        baseline: int,
        new_mmr: int,
        *,
        observed_delta: int | None = None,
    ) -> None:
        """Reconcile one or more pending matches against the newly observed MMR."""
        total_delta = new_mmr - baseline

        if len(pending) == 1:
            match = pending[0]
            match.mmr_before = baseline
            match.mmr_after = new_mmr
            match.mmr_delta = total_delta
            match.status = "reconciled"
            if match.id is not None:
                self._db.update_match_reconciliation(
                    match.id,
                    mmr_before=baseline,
                    mmr_after=new_mmr,
                    mmr_delta=total_delta,
                    status="reconciled",
                )
            return

        # When scoreboard OCR gives the exact delta of the final match (`pending[-1]`),
        # anchor `pending[-1]` to that exact delta and split the remaining delta across `pending[:-1]`.
        if (
            len(pending) >= 2
            and observed_delta is not None
            and self._delta_matches_result(pending[-1].result, observed_delta)
        ):
            mid_mmr = new_mmr - observed_delta
            earlier = pending[:-1]
            earlier_delta = mid_mmr - baseline
            earlier_same_result = len({m.result for m in earlier}) == 1
            earlier_dir_ok = (
                (earlier[0].result == "W" and earlier_delta >= 0)
                or (earlier[0].result == "L" and earlier_delta <= 0)
            )
            if earlier_same_result and earlier_dir_ok and abs(earlier_delta) <= 65 * len(earlier):
                count = len(earlier)
                sign = 1 if earlier_delta >= 0 else -1
                quotient, remainder = divmod(abs(earlier_delta), count)
                cursor = baseline
                for idx, match in enumerate(earlier):
                    piece = sign * (quotient + (1 if idx < remainder else 0))
                    after = cursor + piece
                    match.mmr_before = cursor
                    match.mmr_after = after
                    match.mmr_delta = piece
                    match.status = "reconciled"
                    if match.id is not None:
                        self._db.update_match_reconciliation(
                            match.id,
                            mmr_before=cursor,
                            mmr_after=after,
                            mmr_delta=piece,
                            status="reconciled",
                        )
                    cursor = after

                last_m = pending[-1]
                last_m.mmr_before = mid_mmr
                last_m.mmr_after = new_mmr
                last_m.mmr_delta = observed_delta
                last_m.status = "reconciled"
                if last_m.id is not None:
                    self._db.update_match_reconciliation(
                        last_m.id,
                        mmr_before=mid_mmr,
                        mmr_after=new_mmr,
                        mmr_delta=observed_delta,
                        status="reconciled",
                    )
                return

        same_result = len({m.result for m in pending}) == 1
        direction_matches = (
            (pending[0].result == "W" and total_delta > 0)
            or (pending[0].result == "L" and total_delta < 0)
        )

        if same_result and direction_matches:
            count = len(pending)
            sign = 1 if total_delta >= 0 else -1
            quotient, remainder = divmod(abs(total_delta), count)
            cursor = baseline
            for idx, match in enumerate(pending):
                piece = sign * (quotient + (1 if idx < remainder else 0))
                after = cursor + piece
                match.mmr_before = cursor
                match.mmr_after = after
                match.mmr_delta = piece
                match.status = "reconciled"
                if match.id is not None:
                    self._db.update_match_reconciliation(
                        match.id,
                        mmr_before=cursor,
                        mmr_after=after,
                        mmr_delta=piece,
                        status="reconciled",
                    )
                cursor = after
            self._last_distributed_batch.pop(pending[0].playlist_id, None)
            return

        # Mixed W + L pending batch (e.g. L + L + W with net -10): distribute MMR logically
        # so every Win receives a positive gain, every Loss receives a negative drop,
        # magnitudes stay close to the player's typical match delta, and sum == total_delta.
        wins = [m for m in pending if m.result == "W"]
        losses = [m for m in pending if m.result == "L"]
        if wins and losses:
            pid = pending[0].playlist_id
            typical_mag = max(5, self._estimate_delta_magnitude(pid))
            w_count = len(wins)
            l_count = len(losses)
            min_unit = max(1, min(5, typical_mag // 2))
            raw_sw = round(((w_count + l_count) * typical_mag + total_delta) / 2.0)
            sum_w = max(w_count * min_unit, total_delta + l_count * min_unit, raw_sw)
            sum_l = sum_w - total_delta

            w_q, w_rem = divmod(sum_w, w_count)
            l_q, l_rem = divmod(sum_l, l_count)
            w_idx = 0
            l_idx = 0
            cursor = baseline
            for match in pending:
                if match.result == "W":
                    piece = w_q + (1 if w_idx < w_rem else 0)
                    w_idx += 1
                else:
                    piece = -(l_q + (1 if l_idx < l_rem else 0))
                    l_idx += 1
                after = cursor + piece
                match.mmr_before = cursor
                match.mmr_after = after
                match.mmr_delta = piece
                match.status = "reconciled"
                if match.id is not None:
                    self._db.update_match_reconciliation(
                        match.id,
                        mmr_before=cursor,
                        mmr_after=after,
                        mmr_delta=piece,
                        status="reconciled",
                    )
                cursor = after

            batch_ids = [m.id for m in pending if m.id is not None]
            if batch_ids:
                self._last_distributed_batch[pid] = (baseline, batch_ids)
            get_logger().info(
                "[Session] Distribución lógica de lote mixto en pl=%d (%dW/%dL, neto %+d): %s",
                pid,
                w_count,
                l_count,
                total_delta,
                ", ".join(f"#{m.sequence_number}({m.result} {m.mmr_delta:+d})" for m in pending),
            )
            return

        for match in pending[:-1]:
            match.mmr_before = None
            match.mmr_after = None
            match.mmr_delta = None
            match.status = "reconciled"
            if match.id is not None:
                self._db.update_match_reconciliation(
                    match.id,
                    mmr_before=None,
                    mmr_after=None,
                    mmr_delta=None,
                    status="reconciled",
                )

        last = pending[-1]
        last.mmr_before = baseline
        last.mmr_after = new_mmr
        last.mmr_delta = total_delta
        last.status = "reconciled"
        if last.id is not None:
            self._db.update_match_reconciliation(
                last.id,
                mmr_before=baseline,
                mmr_after=new_mmr,
                mmr_delta=total_delta,
                status="reconciled",
            )

    def _compute_streak(self, matches: list[MatchRecord]) -> tuple[MatchResult | None, int]:
        if not matches:
            return None, 0
        latest = matches[-1].result
        count = 0
        for match in reversed(matches):
            if match.result == latest:
                count += 1
            else:
                break
        return latest, count

    def _estimate_delta_magnitude(self, playlist_id: int) -> int:
        """Estimate per-match MMR magnitude from the last 5 reconciled matches in this playlist (default 10)."""
        recent_deltas = self._db.get_recent_reconciled_deltas(
            playlist_id, limit=ESTIMATED_DELTA_LOOKBACK
        )
        if not recent_deltas:
            return DEFAULT_ESTIMATED_DELTA
        mags = [abs(d) for d in recent_deltas]
        return round(sum(mags) / len(mags))

    def get_snapshot(self) -> SessionSnapshot:
        """Build a consistent point-in-time snapshot for the UI."""
        with self._lock:
            playlist_ids = set(PLAYLISTS.keys())
            playlist_ids.update(self._playlist_mmr.keys())
            playlist_ids.update(m.playlist_id for m in self._matches)
            playlist_ids.add(self._active_playlist_id)

            pending_playlists = {m.playlist_id for m in self._matches if m.status == "pending"}
            est_mag_by_pl = {
                pid: self._estimate_delta_magnitude(pid) for pid in pending_playlists
            }
            snapshot_matches: list[MatchRecord] = []
            for m in self._matches:
                if m.status == "pending":
                    mag = est_mag_by_pl.get(m.playlist_id, DEFAULT_ESTIMATED_DELTA)
                    est_delta = mag if m.result == "W" else -mag
                    snapshot_matches.append(replace(m, estimated_mmr_delta=est_delta))
                else:
                    snapshot_matches.append(replace(m, estimated_mmr_delta=None))

            playlists: dict[int, PlaylistSessionStats] = {}
            for pid in sorted(playlist_ids):
                pl_matches = [m for m in snapshot_matches if m.playlist_id == pid]
                bounds = self._playlist_mmr.get(pid)
                start_mmr = bounds[0] if bounds is not None else None
                current_mmr = bounds[1] if bounds is not None else None

                wins = sum(1 for m in pl_matches if m.result == "W")
                losses = sum(1 for m in pl_matches if m.result == "L")
                mvps = sum(1 for m in pl_matches if m.is_mvp)
                pending_matches_list = [m for m in pl_matches if m.status == "pending"]
                pending_count = len(pending_matches_list)
                streak_type, streak_count = self._compute_streak(pl_matches)

                history: list[int] = []
                if start_mmr is not None:
                    history.append(start_mmr)
                for match in pl_matches:
                    if match.mmr_after is not None:
                        history.append(match.mmr_after)
                if current_mmr is not None and (not history or history[-1] != current_mmr):
                    history.append(current_mmr)

                estimated_mmr: int | None = None
                estimated_net_delta: int | None = None
                if pending_count > 0:
                    est_pending_sum = sum(
                        m.estimated_mmr_delta or 0 for m in pending_matches_list
                    )
                    if current_mmr is not None:
                        estimated_mmr = current_mmr + est_pending_sum
                        estimated_net_delta = (
                            estimated_mmr - start_mmr
                            if start_mmr is not None
                            else est_pending_sum
                        )
                    else:
                        estimated_net_delta = est_pending_sum

                rank_info = self._playlist_rank.get(pid)
                playlists[pid] = PlaylistSessionStats(
                    playlist_id=pid,
                    short_name=playlist_short_name(pid),
                    display_name=playlist_display_name(pid),
                    start_mmr=start_mmr,
                    current_mmr=current_mmr,
                    wins=wins,
                    losses=losses,
                    mvps=mvps,
                    streak_type=streak_type,
                    streak_count=streak_count,
                    mmr_history=history,
                    pending_matches=pending_count,
                    estimated_mmr=estimated_mmr,
                    estimated_net_delta=estimated_net_delta,
                    current_tier=rank_info[0] if rank_info is not None else None,
                    current_division=rank_info[1] if rank_info is not None else None,
                )

            return SessionSnapshot(
                session_id=self._session_id,
                started_at=self._started_at,
                last_activity_at=self._last_activity_at,
                active_playlist_id=self._active_playlist_id,
                in_match=self._in_match,
                total_matches=len(snapshot_matches),
                playlists=playlists,
                matches=snapshot_matches,
                can_restore_previous=self.can_restore_previous,
                total_mvps=sum(1 for m in snapshot_matches if m.is_mvp),
            )
