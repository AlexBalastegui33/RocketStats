"""Real-time Launch.log tailer and parser (EAC-safe, file-read only)."""

from __future__ import annotations

import os
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from src.collectors.log_patterns import (
    DEBUG_LOG_KEYWORDS,
    EARLY_LEAVE_DISCONNECT_PATTERN,
    LOCAL_EPIC_ACCOUNT_ID_PATTERN,
    LOCAL_MENU_LOAD_PATTERN,
    LOCAL_PLAYER_ID_PATTERNS,
    LOCAL_PLAYER_NAME_PATTERNS,
    MATCH_CANCELLED_LOG_PATTERN,
    MATCH_ENDED_LOG_PATTERN,
    MATCHMAKING_CANCEL_PATTERN,
    MATCHMAKING_PARTY_SIZE_PATTERN,
    MATCHMAKING_START_PATTERN,
    MU_ONLY_PATTERN,
    PARTY_CREATED_PATTERN,
    PARTY_EXITED_PATTERN,
    PARTY_JOIN_LOBBY_PATTERN,
    PARTY_LEADER_MMR_PATTERN,
    PARTY_LEADER_SET_PATTERN,
    PARTY_LOGIN_STATUS_PATTERN,
    PARTY_MEMBER_STATUS_PATTERN,
    PLAYLIST_CONTEXT_PATTERN,
    RESERVATION_JOIN_PATTERN,
    REWARD_MATCH_ID_PATTERN,
    RICH_PRESENCE_IN_MATCH_PATTERN,
    RICH_PRESENCE_MENU_PATTERN,
    RICH_PRESENCE_SCORE_PATTERN,
    SKILL_DIRECT_MMR_PATTERNS,
    SKILL_MU_PATTERNS,
    START_MATCHMAKING_PLAYLISTS_PATTERN,
    mu_to_mmr,
)
from src.diagnostics import get_logger
from src.models import (
    PLAYLISTS,
    LiveScoreEvent,
    MatchEndedEvent,
    MatchResult,
    MatchStartedEvent,
    SkillUpdateEvent,
    utc_now,
)


@dataclass
class _ActiveLogMatch:
    playlist_id: int
    reservation_id: str | None = None
    match_guid: str | None = None
    score_for: int = 0
    score_against: int = 0
    seen_presence: bool = False
    clock_ticked: bool = False
    cancelled: bool = False
    ended: bool = False

    @property
    def has_real_play(self) -> bool:
        return self.clock_ticked or self.score_for > 0 or self.score_against > 0


class LaunchLogParser:
    """Stateful line parser for Rocket League's Launch.log.

    Extracts:
    - Skill/MMR updates (`Pre-divide PartyLeaderMMR` + `StartMatchmaking`, plus legacy `Mu=`/`NewMMR=` formats)
    - Live and post-match final scores from Rich Presence
    - Ranked match start/end events (including early forfeits / instant leaves where
      StatsAPI skips `MatchEnded`)
    - Local player display name auto-discovery
    """

    def __init__(
        self,
        *,
        debug_log: bool = False,
        debug_sink: Callable[[str], None] | None = None,
    ) -> None:
        self._debug_log = debug_log
        self._debug_sink = debug_sink or (lambda msg: print(msg, file=sys.stdout, flush=True))
        self._last_playlist_id: int | None = None
        self._pending_party_leader_mu: float | None = None
        self._active_match: _ActiveLogMatch | None = None
        self._detected_player_name: str | None = None
        self._detected_player_platform: str | None = None
        self._detected_player_id: str | None = None
        self._detected_primary_id: bool = False
        self._in_training: bool = False
        self._is_searching: bool = False
        self._menu_entered_count: int = 0
        self._in_party: bool = False
        self._party_size: int = 1
        self._party_lobby_uid: str | None = None
        self._created_lobby_uid: str | None = None
        self._party_leader_identity: tuple[str, str] | None = None
        self._is_party_leader_hint: bool = True
        self._pending_cancelled_match: tuple[int | None, str] | None = None

    @property
    def last_playlist_id(self) -> int | None:
        return self._last_playlist_id

    @property
    def detected_player_name(self) -> str | None:
        return self._detected_player_name

    @property
    def detected_player_identity(self) -> tuple[str, str] | None:
        if self._detected_player_platform and self._detected_player_id:
            return (self._detected_player_platform, self._detected_player_id)
        return None

    @property
    def in_training(self) -> bool:
        return self._in_training

    @property
    def is_searching(self) -> bool:
        return self._is_searching

    @property
    def menu_entered_count(self) -> int:
        return self._menu_entered_count

    @property
    def in_party(self) -> bool:
        """Return True when the local player is in a party with 2+ members."""
        return self._in_party

    @property
    def party_size(self) -> int:
        return self._party_size

    @property
    def party_leader_identity(self) -> tuple[str, str] | None:
        return self._party_leader_identity

    @property
    def is_party_leader(self) -> bool:
        if not self._in_party:
            return True
        if (
            self._party_leader_identity is not None
            and self.detected_player_identity is not None
        ):
            return self._party_leader_identity == self.detected_player_identity
        return self._is_party_leader_hint

    @property
    def party_state(self) -> tuple[bool, int, bool]:
        """Return (in_party, party_size, is_party_leader)."""
        return (self._in_party, self._party_size, self.is_party_leader)

    def reset_party_state(self) -> None:
        """Reset party membership and leader tracking to solo defaults."""
        self._in_party = False
        self._party_size = 1
        self._party_lobby_uid = None
        self._created_lobby_uid = None
        self._party_leader_identity = None
        self._is_party_leader_hint = True
        self._pending_party_leader_mu = None

    def reset_session_state(self) -> None:
        """Reset transient per-launch state after Launch.log rotation or stale seed."""
        self.reset_party_state()
        self._active_match = None
        self._in_training = False
        self._is_searching = False
        self._pending_cancelled_match = None

    def pop_pending_cancelled_match(self) -> tuple[int | None, str] | None:
        cancelled = self._pending_cancelled_match
        self._pending_cancelled_match = None
        return cancelled

    def _update_party_state(self, cleaned: str) -> None:
        """Track party membership, size, and leader directly from Launch.log Party: lines."""
        login_match = PARTY_LOGIN_STATUS_PATTERN.search(cleaned)
        if login_match:
            if login_match.group("in_party").lower() == "false":
                self.reset_party_state()
            return

        created_match = PARTY_CREATED_PATTERN.search(cleaned)
        if created_match:
            lobby_uid = created_match.group("lobby_uid").strip()
            self._created_lobby_uid = lobby_uid
            self._party_lobby_uid = lobby_uid
            self._party_leader_identity = self.detected_player_identity
            self._is_party_leader_hint = True
            return

        join_match = PARTY_JOIN_LOBBY_PATTERN.search(cleaned)
        if join_match:
            lobby_uid = join_match.group("lobby_uid").strip()
            self._party_lobby_uid = lobby_uid
            if self._created_lobby_uid != lobby_uid:
                self._in_party = True
                self._party_size = max(self._party_size, 2)
                self._is_party_leader_hint = False
                self._party_leader_identity = None
                self._pending_party_leader_mu = None
            return

        member_match = PARTY_MEMBER_STATUS_PATTERN.search(cleaned)
        if member_match:
            members = int(member_match.group("members"))
            was_in_party = self._in_party
            self._party_size = max(1, members)
            self._in_party = members >= 2
            if not self._in_party:
                self._party_leader_identity = None
                self._is_party_leader_hint = True
            if was_in_party != self._in_party:
                self._pending_party_leader_mu = None
            return

        if PARTY_EXITED_PATTERN.search(cleaned):
            self.reset_party_state()
            return

        leader_match = PARTY_LEADER_SET_PATTERN.search(cleaned)
        if leader_match:
            leader_id = (
                leader_match.group("platform").strip().lower(),
                leader_match.group("player_id").strip(),
            )
            self._party_leader_identity = leader_id
            if self.detected_player_identity is not None:
                self._is_party_leader_hint = leader_id == self.detected_player_identity
                if leader_id != self.detected_player_identity:
                    self._in_party = True
                    self._party_size = max(self._party_size, 2)
                    self._pending_party_leader_mu = None
            return

        mm_size_match = MATCHMAKING_PARTY_SIZE_PATTERN.search(cleaned)
        if mm_size_match:
            members = int(mm_size_match.group("members"))
            was_in_party = self._in_party
            self._party_size = max(1, members)
            self._in_party = members >= 2
            if not self._in_party:
                self._party_leader_identity = None
                self._is_party_leader_hint = True
                self._created_lobby_uid = None
                self._party_lobby_uid = None
            if was_in_party != self._in_party:
                self._pending_party_leader_mu = None

    def is_debug_relevant(self, line: str) -> bool:
        lowered = line.lower()
        return any(keyword in lowered for keyword in DEBUG_LOG_KEYWORDS)

    def parse_live_score(self, line: str) -> LiveScoreEvent | None:
        """Extract live or post-match final Rich Presence score & playlist."""
        in_match = RICH_PRESENCE_IN_MATCH_PATTERN.search(line)
        if in_match:
            playlist_id = int(in_match.group("playlist"))
            self._last_playlist_id = playlist_id
            return LiveScoreEvent(
                playlist_id=playlist_id,
                score_for=int(in_match.group("score_for")),
                score_against=int(in_match.group("score_against")),
                is_final=False,
                timestamp=utc_now(),
            )

        any_score = RICH_PRESENCE_SCORE_PATTERN.search(line)
        if any_score:
            playlist_id = int(any_score.group("playlist"))
            self._last_playlist_id = playlist_id
            return LiveScoreEvent(
                playlist_id=playlist_id,
                score_for=int(any_score.group("score_for")),
                score_against=int(any_score.group("score_against")),
                is_final=True,
                timestamp=utc_now(),
            )

        return None

    def parse_events(
        self, line: str
    ) -> list[SkillUpdateEvent | LiveScoreEvent | MatchStartedEvent | MatchEndedEvent]:
        """Parse a single Launch.log line into zero or more domain events."""
        cleaned = line.strip()
        if not cleaned:
            return []

        events: list[
            SkillUpdateEvent | LiveScoreEvent | MatchStartedEvent | MatchEndedEvent
        ] = []

        # Auto-discover local player display name on RL boot for Stats API MVP detection.
        for name_pat in LOCAL_PLAYER_NAME_PATTERNS:
            name_match = name_pat.search(cleaned)
            if name_match:
                cand = name_match.group("name").strip()
                if cand and cand.lower() != "none":
                    self._detected_player_name = cand
                break

        # Auto-discover local player platform + account ID for the private PsyNet MMR bridge.
        for id_pat in LOCAL_PLAYER_ID_PATTERNS:
            id_match = id_pat.search(cleaned)
            if id_match:
                plat = id_match.group("platform").strip().lower()
                pid_val = id_match.group("player_id").strip()
                if plat and pid_val:
                    self._detected_player_platform = plat
                    self._detected_player_id = pid_val
                    self._detected_primary_id = True
                break
        else:
            if not self._detected_primary_id:
                epic_match = LOCAL_EPIC_ACCOUNT_ID_PATTERN.search(cleaned)
                if epic_match:
                    self._detected_player_platform = "epic"
                    self._detected_player_id = epic_match.group("player_id").strip()

        # Matchmaking search start / cancel detection (used by RankViewer auto-visibility).
        if MATCHMAKING_START_PATTERN.search(cleaned):
            self._is_searching = True
        elif MATCHMAKING_CANCEL_PATTERN.search(cleaned):
            self._is_searching = False

        # Skill / MMR parsing (preserves exact parse_line behavior).
        skill_event = self.parse_line(cleaned)
        if skill_event is not None:
            events.append(skill_event)

        # Official Match GUID from RewardDrop notification.
        reward_match = REWARD_MATCH_ID_PATTERN.search(cleaned)
        if reward_match and self._active_match is not None:
            self._active_match.match_guid = reward_match.group("match_id")

        # Ranked match join via server reservation.
        res_match = RESERVATION_JOIN_PATTERN.search(cleaned)
        if res_match:
            pid = int(res_match.group("playlist"))
            res_id = res_match.group("res_id")
            if pid in PLAYLISTS:
                self._in_training = False
                self._is_searching = False
                # If a prior active match never received an end event, close it first.
                if (
                    self._active_match is not None
                    and not self._active_match.ended
                    and self._active_match.reservation_id != res_id
                    and self._active_match.seen_presence
                ):
                    finalized = self._finalize_active_match()
                    if finalized is not None:
                        events.append(finalized)

                if (
                    self._active_match is None
                    or self._active_match.reservation_id != res_id
                ):
                    self._active_match = _ActiveLogMatch(
                        playlist_id=pid,
                        reservation_id=res_id,
                    )
                    self._last_playlist_id = pid
                    events.append(
                        MatchStartedEvent(
                            playlist_id=pid,
                            match_guid=res_id,
                            timestamp=utc_now(),
                        )
                    )
            return events

        # Rich Presence live / final scores.
        in_match_presence = RICH_PRESENCE_IN_MATCH_PATTERN.search(cleaned)
        score_event = self.parse_live_score(cleaned)
        if score_event is not None:
            events.append(score_event)
            if score_event.playlist_id in PLAYLISTS:
                self._in_training = False
                if not score_event.is_final:
                    self._is_searching = False
                    clock_ticked = False
                    if in_match_presence is not None:
                        clock_sec = (
                            int(in_match_presence.group("clock_min")) * 60
                            + int(in_match_presence.group("clock_sec"))
                        )
                        clock_ticked = clock_sec < 300
                    if self._active_match is None or self._active_match.ended:
                        self._active_match = _ActiveLogMatch(
                            playlist_id=score_event.playlist_id,
                            score_for=score_event.score_for,
                            score_against=score_event.score_against,
                            seen_presence=True,
                            clock_ticked=clock_ticked,
                        )
                        events.append(
                            MatchStartedEvent(
                                playlist_id=score_event.playlist_id,
                                timestamp=utc_now(),
                            )
                        )
                    else:
                        self._active_match.playlist_id = score_event.playlist_id
                        self._active_match.score_for = score_event.score_for
                        self._active_match.score_against = score_event.score_against
                        self._active_match.seen_presence = True
                        if clock_ticked:
                            self._active_match.clock_ticked = True
                elif self._active_match is not None:
                    self._active_match.score_for = score_event.score_for
                    self._active_match.score_against = score_event.score_against
            return events

        # Explicit match cancellation in Launch.log (e.g. Not Enough Players).
        if MATCH_CANCELLED_LOG_PATTERN.search(cleaned):
            if self._active_match is not None and not self._active_match.ended:
                self._active_match.cancelled = True
                self._active_match.ended = True
                self._pending_cancelled_match = (
                    self._active_match.playlist_id,
                    self._active_match.match_guid or self._active_match.reservation_id or "",
                )
            return events

        # Normal match end in Launch.log (`Party: Ranked Game Finished` / `ScriptLog: Match Ended`).
        if MATCH_ENDED_LOG_PATTERN.search(cleaned):
            if self._active_match is not None and not self._active_match.ended:
                if self._active_match.seen_presence:
                    finalized = self._finalize_active_match()
                    if finalized is not None:
                        events.append(finalized)
                else:
                    self._active_match.ended = True
                    self._pending_cancelled_match = (
                        self._active_match.playlist_id,
                        self._active_match.match_guid or self._active_match.reservation_id or "",
                    )
            return events

        # Early forfeit / instant leave disconnect or return to Main Menu / Training.
        is_early_leave = bool(EARLY_LEAVE_DISCONNECT_PATTERN.search(cleaned))
        is_local_menu = bool(LOCAL_MENU_LOAD_PATTERN.search(cleaned))
        is_rich_menu = bool(RICH_PRESENCE_MENU_PATTERN.search(cleaned))
        if is_early_leave or is_local_menu or is_rich_menu:
            if "in training" in cleaned.lower():
                self._in_training = True
            elif is_local_menu or "main menu" in cleaned.lower():
                self._in_training = False
            if self._active_match is not None and not self._active_match.ended:
                if self._active_match.seen_presence:
                    finalized = self._finalize_active_match()
                    if finalized is not None:
                        events.append(finalized)
                else:
                    self._active_match.ended = True
                    self._pending_cancelled_match = (
                        self._active_match.playlist_id,
                        self._active_match.match_guid or self._active_match.reservation_id or "",
                    )
            if is_local_menu or is_rich_menu:
                self._active_match = None
                self._menu_entered_count += 1
            return events

        return events

    def _finalize_active_match(self) -> MatchEndedEvent | None:
        assert self._active_match is not None
        active = self._active_match
        active.ended = True
        if active.cancelled or not active.has_real_play:
            self._pending_cancelled_match = (
                active.playlist_id,
                active.match_guid or active.reservation_id or "",
            )
            return None
        result: MatchResult = "W" if active.score_for > active.score_against else "L"
        return MatchEndedEvent(
            playlist_id=active.playlist_id,
            result=result,
            score_for=active.score_for,
            score_against=active.score_against,
            match_guid=active.match_guid or active.reservation_id,
            timestamp=utc_now(),
        )

    def parse_line(self, line: str) -> SkillUpdateEvent | None:
        """Parse a single Launch.log line into a SkillUpdateEvent if matched."""
        cleaned = line.strip()
        if not cleaned:
            return None

        if self._debug_log and self.is_debug_relevant(cleaned):
            self._debug_sink(f"[DEBUG-LOG] {cleaned}")

        # Keep party membership / leader state up to date before evaluating MMR lines.
        self._update_party_state(cleaned)

        # While in a party (2+ members), Rocket League's Launch.log PartyLeaderMMR can
        # report another player's MMR; still update playlist context, but suppress local
        # MMR updates so only the PsyNet server bridge updates personal MMR.
        if self._in_party:
            start_mm_match = START_MATCHMAKING_PLAYLISTS_PATTERN.search(cleaned)
            if start_mm_match:
                playlist_ids = [
                    int(part.strip())
                    for part in start_mm_match.group("playlists").split(",")
                    if part.strip().isdigit()
                ]
                self._pending_party_leader_mu = None
                if len(playlist_ids) == 1:
                    self._last_playlist_id = playlist_ids[0]
                return None
            pl_match = PLAYLIST_CONTEXT_PATTERN.search(cleaned)
            if pl_match:
                self._last_playlist_id = int(pl_match.group("playlist"))
            return None

        # 0a) Current Rocket League patch: `Matchmaking: Pre-divide PartyLeaderMMR: 71.7221`
        leader_match = PARTY_LEADER_MMR_PATTERN.search(cleaned)
        if leader_match:
            self._pending_party_leader_mu = float(leader_match.group("mu"))
            return None

        # 0b) `Matchmaking: StartMatchmaking at ... for playlists 11 on game server ...`
        start_mm_match = START_MATCHMAKING_PLAYLISTS_PATTERN.search(cleaned)
        if start_mm_match:
            playlist_ids = [
                int(part.strip())
                for part in start_mm_match.group("playlists").split(",")
                if part.strip().isdigit()
            ]
            pending_mu = self._pending_party_leader_mu
            self._pending_party_leader_mu = None
            if len(playlist_ids) == 1:
                playlist_id = playlist_ids[0]
                self._last_playlist_id = playlist_id
                if pending_mu is not None:
                    return SkillUpdateEvent(
                        playlist_id=playlist_id,
                        mmr=mu_to_mmr(pending_mu),
                        mu=pending_mu,
                        timestamp=utc_now(),
                        source="launch_log",
                    )
            return None

        # 1) Playlist + Mu pattern (preferred: uses exact TrueSkill formula).
        for pattern in SKILL_MU_PATTERNS:
            match = pattern.search(cleaned)
            if match:
                playlist_id = int(match.group("playlist"))
                mu = float(match.group("mu"))
                sigma_raw = match.groupdict().get("sigma")
                sigma = float(sigma_raw) if sigma_raw is not None else None
                self._last_playlist_id = playlist_id
                return SkillUpdateEvent(
                    playlist_id=playlist_id,
                    mmr=mu_to_mmr(mu),
                    mu=mu,
                    sigma=sigma,
                    timestamp=utc_now(),
                    source="launch_log",
                )

        # 2) Playlist + direct MMR pattern.
        for pattern in SKILL_DIRECT_MMR_PATTERNS:
            match = pattern.search(cleaned)
            if match:
                playlist_id = int(match.group("playlist"))
                mmr_value = round(float(match.group("mmr")))
                self._last_playlist_id = playlist_id
                return SkillUpdateEvent(
                    playlist_id=playlist_id,
                    mmr=mmr_value,
                    timestamp=utc_now(),
                    source="launch_log",
                )

        # 3) Update playlist context from matchmaking / join / rich presence lines.
        pl_match = PLAYLIST_CONTEXT_PATTERN.search(cleaned)
        if pl_match:
            self._last_playlist_id = int(pl_match.group("playlist"))

        # 4) Fallback Mu-only line using the most recently seen playlist context.
        if self._last_playlist_id is not None:
            mu_match = MU_ONLY_PATTERN.search(cleaned)
            if mu_match:
                mu = float(mu_match.group("mu"))
                sigma_raw = mu_match.groupdict().get("sigma")
                sigma = float(sigma_raw) if sigma_raw is not None else None
                return SkillUpdateEvent(
                    playlist_id=self._last_playlist_id,
                    mmr=mu_to_mmr(mu),
                    mu=mu,
                    sigma=sigma,
                    timestamp=utc_now(),
                    source="launch_log",
                )

        return None


class IncrementalLogTailer:
    """Incrementally tails Launch.log and cleanly handles truncation/rotation."""

    def __init__(self, log_path: Path, *, start_from_beginning: bool = False) -> None:
        self._path = log_path
        self._start_from_beginning = start_from_beginning
        self._initialized = False
        self._offset = 0
        self._file_signature: tuple[int, int, int] | None = None
        self._partial_line = ""
        self._rotated_on_last_poll = False

    @property
    def path(self) -> Path:
        return self._path

    @property
    def rotated_on_last_poll(self) -> bool:
        return self._rotated_on_last_poll

    def _signature_for_stat(self, st: os.stat_result) -> tuple[int, int, int]:
        return (st.st_dev, st.st_ino, getattr(st, "st_ctime_ns", int(st.st_ctime * 1e9)))

    def poll_lines(self) -> list[str]:
        """Read any newly appended complete lines since the last poll."""
        self._rotated_on_last_poll = False
        try:
            st = self._path.stat()
        except FileNotFoundError:
            self._offset = 0
            self._file_signature = None
            self._partial_line = ""
            self._initialized = True
            return []
        except OSError:
            return []

        signature = self._signature_for_stat(st)

        if not self._initialized:
            self._initialized = True
            self._file_signature = signature
            if not self._start_from_beginning:
                self._offset = st.st_size
                return []

        # Detect file rotation or truncation (Rocket League recreates Launch.log on launch).
        if (
            self._file_signature is not None
            and (signature != self._file_signature or st.st_size < self._offset)
        ):
            self._offset = 0
            self._partial_line = ""
            self._file_signature = signature
            self._rotated_on_last_poll = True
        elif self._file_signature is None:
            self._file_signature = signature

        if st.st_size <= self._offset:
            return []

        try:
            with self._path.open("r", encoding="utf-8", errors="replace") as handle:
                handle.seek(self._offset)
                chunk = handle.read()
                self._offset = handle.tell()
        except OSError:
            return []

        if not chunk:
            return []

        combined = self._partial_line + chunk
        lines = combined.splitlines(keepends=True)
        complete_lines: list[str] = []
        self._partial_line = ""

        for raw_line in lines:
            if raw_line.endswith(("\n", "\r")):
                complete_lines.append(raw_line.rstrip("\r\n"))
            else:
                self._partial_line = raw_line

        return complete_lines


class LogWatcherWorker(QObject):
    """Qt worker that monitors Launch.log on a background QThread."""

    skill_updated = Signal(object)  # SkillUpdateEvent
    live_score_updated = Signal(object)  # LiveScoreEvent
    match_started = Signal(object)  # MatchStartedEvent
    match_ended = Signal(object)  # MatchEndedEvent
    match_cancelled = Signal(object, str)  # (playlist_id | None, match_guid)
    training_state_changed = Signal(bool)
    searching_state_changed = Signal(bool)
    party_state_changed = Signal(bool, int, bool)  # (in_party, party_size, is_party_leader)
    menu_entered = Signal()
    player_name_detected = Signal(str)
    player_id_detected = Signal(str, str)  # (platform, player_id)
    status_changed = Signal(str)

    def __init__(
        self,
        log_path: Path,
        *,
        debug_log: bool = False,
        poll_interval_sec: float = 0.5,
        seed_existing: bool = True,
    ) -> None:
        super().__init__()
        self._log_path = log_path
        self._debug_log = debug_log
        self._poll_interval_sec = poll_interval_sec
        self._seed_existing = seed_existing
        self._stop_event = threading.Event()
        self._parser = LaunchLogParser(debug_log=debug_log)
        self._tailer = IncrementalLogTailer(
            log_path,
            start_from_beginning=seed_existing,
        )
        self._emitted_player_name: str | None = None
        self._emitted_player_identity: tuple[str, str] | None = None
        self._emitted_training_state: bool | None = None
        self._emitted_searching_state: bool = False
        self._emitted_party_state: tuple[bool, int, bool] = (False, 1, True)
        self._emitted_menu_count: int = 0

    def stop(self) -> None:
        self._stop_event.set()

    def run(self) -> None:
        """Main worker loop meant to run inside a dedicated QThread."""
        logger = get_logger()
        self.status_changed.emit(f"Monitorizando {self._log_path}")
        logger.info("[LogWatcher] Monitorizando %s", self._log_path)

        # Initial seed pass: emit only the latest known MMR per playlist and player name
        # without replaying historical matches from an already-open game session.
        # Skip stale MMR seeds when Launch.log hasn't been touched recently (>30s), which
        # happens right when Rocket League launches before it truncates the previous session's log.
        if self._seed_existing:
            log_is_fresh = False
            try:
                st = self._log_path.stat()
                log_is_fresh = (time.time() - st.st_mtime) <= 30.0
            except OSError:
                log_is_fresh = False

            initial_lines = self._tailer.poll_lines()
            latest_by_playlist: dict[int, SkillUpdateEvent] = {}
            for line in initial_lines:
                for ev in self._parser.parse_events(line):
                    if isinstance(ev, SkillUpdateEvent):
                        latest_by_playlist[ev.playlist_id] = ev
            if self._parser.detected_player_name:
                self._emitted_player_name = self._parser.detected_player_name
                self.player_name_detected.emit(self._emitted_player_name)
            if self._parser.detected_player_identity is not None:
                self._emitted_player_identity = self._parser.detected_player_identity
                self.player_id_detected.emit(*self._emitted_player_identity)
            # Sync menu counter after historical seed so old Main Menu lines don't fire on live tail.
            self._emitted_menu_count = self._parser.menu_entered_count
            self._parser.pop_pending_cancelled_match()
            if log_is_fresh:
                if self._parser.party_state != self._emitted_party_state:
                    self._emitted_party_state = self._parser.party_state
                    logger.info(
                        "[LogWatcher] Seed PartyState in_party=%s members=%d is_leader=%s",
                        *self._emitted_party_state,
                    )
                    self.party_state_changed.emit(*self._emitted_party_state)
                if self._parser.in_party:
                    if latest_by_playlist:
                        logger.info(
                            "[LogWatcher] Seed MMR omitido porque estás en party (members=%d); usando solo PsyNet Bridge.",
                            self._parser.party_size,
                        )
                else:
                    for event in latest_by_playlist.values():
                        seeded = replace(event, source="launch_log_seed")
                        logger.info(
                            "[LogWatcher] Seed SkillUpdate playlist=%d mmr=%d mu=%s",
                            seeded.playlist_id,
                            seeded.mmr,
                            seeded.mu,
                        )
                        self.skill_updated.emit(seeded)
            else:
                self._parser.reset_session_state()
                if latest_by_playlist:
                    logger.info(
                        "[LogWatcher] Omitido seed antiguo de Launch.log (>30s sin cambios); esperando MMR real al buscar partido."
                    )

        while not self._stop_event.is_set():
            new_lines = self._tailer.poll_lines()
            if self._tailer.rotated_on_last_poll:
                self._parser.reset_session_state()
                if self._parser.party_state != self._emitted_party_state:
                    self._emitted_party_state = self._parser.party_state
                    logger.info(
                        "[LogWatcher] PartyState reiniciado tras rotación de Launch.log: in_party=%s members=%d is_leader=%s",
                        *self._emitted_party_state,
                    )
                    self.party_state_changed.emit(*self._emitted_party_state)
            for line in new_lines:
                for ev in self._parser.parse_events(line):
                    if isinstance(ev, SkillUpdateEvent):
                        logger.info(
                            "[LogWatcher] SkillUpdate playlist=%d mmr=%d mu=%s",
                            ev.playlist_id,
                            ev.mmr,
                            ev.mu,
                        )
                        self.skill_updated.emit(ev)
                    elif isinstance(ev, LiveScoreEvent):
                        if ev.is_final:
                            logger.info(
                                "[LogWatcher] FinalScore playlist=%d score=%d-%d",
                                ev.playlist_id,
                                ev.score_for,
                                ev.score_against,
                            )
                        self.live_score_updated.emit(ev)
                    elif isinstance(ev, MatchStartedEvent):
                        logger.info(
                            "[LogWatcher] MatchStarted playlist=%s guid=%s",
                            ev.playlist_id,
                            ev.match_guid,
                        )
                        self.match_started.emit(ev)
                    elif isinstance(ev, MatchEndedEvent):
                        logger.info(
                            "[LogWatcher] MatchEnded playlist=%s result=%s score=%d-%d guid=%s",
                            ev.playlist_id,
                            ev.result,
                            ev.score_for,
                            ev.score_against,
                            ev.match_guid,
                        )
                        self.match_ended.emit(ev)
                cancelled_match = self._parser.pop_pending_cancelled_match()
                if cancelled_match is not None:
                    c_pid, c_guid = cancelled_match
                    logger.info(
                        "[LogWatcher] MatchCancelled playlist=%s guid=%s",
                        c_pid,
                        c_guid,
                    )
                    self.match_cancelled.emit(c_pid, c_guid)
                if self._parser.in_training != self._emitted_training_state:
                    self._emitted_training_state = self._parser.in_training
                    logger.info("[LogWatcher] TrainingState=%s", self._emitted_training_state)
                    self.training_state_changed.emit(self._emitted_training_state)
                if self._parser.is_searching != self._emitted_searching_state:
                    self._emitted_searching_state = self._parser.is_searching
                    logger.info("[LogWatcher] SearchingState=%s", self._emitted_searching_state)
                    self.searching_state_changed.emit(self._emitted_searching_state)
                if self._parser.party_state != self._emitted_party_state:
                    self._emitted_party_state = self._parser.party_state
                    logger.info(
                        "[LogWatcher] PartyState in_party=%s members=%d is_leader=%s",
                        *self._emitted_party_state,
                    )
                    self.party_state_changed.emit(*self._emitted_party_state)
                if self._parser.menu_entered_count != self._emitted_menu_count:
                    self._emitted_menu_count = self._parser.menu_entered_count
                    logger.info("[LogWatcher] MenuEntered")
                    self.menu_entered.emit()
                if (
                    self._parser.detected_player_name
                    and self._parser.detected_player_name != self._emitted_player_name
                ):
                    self._emitted_player_name = self._parser.detected_player_name
                    logger.info("[LogWatcher] PlayerName=%s", self._emitted_player_name)
                    self.player_name_detected.emit(self._emitted_player_name)
                if (
                    self._parser.detected_player_identity is not None
                    and self._parser.detected_player_identity != self._emitted_player_identity
                ):
                    self._emitted_player_identity = self._parser.detected_player_identity
                    logger.info(
                        "[LogWatcher] PlayerID=%s|%s",
                        self._emitted_player_identity[0],
                        self._emitted_player_identity[1],
                    )
                    self.player_id_detected.emit(*self._emitted_player_identity)
            self._stop_event.wait(self._poll_interval_sec)
