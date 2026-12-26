"""Domain models and event structures for RocketStats."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Literal

MatchResult = Literal["W", "L"]
MatchStatus = Literal["pending", "reconciled"]
PlayerRelation = Literal["teammate", "opponent"]


@dataclass(frozen=True)
class PlaylistInfo:
    """Metadata describing a Rocket League playlist."""

    playlist_id: int
    short_name: str
    display_name: str


PLAYLISTS: dict[int, PlaylistInfo] = {
    10: PlaylistInfo(playlist_id=10, short_name="1v1", display_name="Ranked Duel (1v1)"),
    11: PlaylistInfo(playlist_id=11, short_name="2v2", display_name="Ranked Doubles (2v2)"),
    13: PlaylistInfo(playlist_id=13, short_name="3v3", display_name="Ranked Standard (3v3)"),
    34: PlaylistInfo(playlist_id=34, short_name="Torneos", display_name="Torneos"),
    27: PlaylistInfo(playlist_id=27, short_name="Hoops", display_name="Hoops"),
    28: PlaylistInfo(playlist_id=28, short_name="Rumble", display_name="Rumble"),
    29: PlaylistInfo(playlist_id=29, short_name="Dropshot", display_name="Dropshot"),
    30: PlaylistInfo(playlist_id=30, short_name="Snow Day", display_name="Snow Day"),
    63: PlaylistInfo(playlist_id=63, short_name="Heatseeker", display_name="Ranked Heatseeker"),
    61: PlaylistInfo(playlist_id=61, short_name="4v4", display_name="Ranked Quads (4v4)"),
}

CORE_PLAYLIST_IDS: tuple[int, ...] = (11, 13, 10)
EXTRA_PLAYLIST_IDS: tuple[int, ...] = (34, 27, 28, 29, 30, 63, 61)
PLAYLIST_DISPLAY_ORDER: tuple[int, ...] = CORE_PLAYLIST_IDS + EXTRA_PLAYLIST_IDS
TEAM_PLAYLIST_IDS: frozenset[int] = frozenset(pid for pid in PLAYLISTS if pid != 10)

DEFAULT_PLAYLIST_ID = 11


def utc_now() -> datetime:
    """Return a timezone-aware UTC timestamp."""
    return datetime.now(timezone.utc)


def playlist_short_name(playlist_id: int) -> str:
    """Return compact label such as '2v2', '3v3', '1v1'."""
    info = PLAYLISTS.get(playlist_id)
    if info is not None:
        return info.short_name
    return f"PL{playlist_id}"


def playlist_display_name(playlist_id: int) -> str:
    """Return full human-readable playlist name."""
    info = PLAYLISTS.get(playlist_id)
    if info is not None:
        return info.display_name
    return f"Playlist {playlist_id}"


def format_mmr_delta(delta: int | None) -> str:
    """Format an MMR delta cleanly (+18, -9, +0, or … when pending)."""
    if delta is None:
        return "…"
    if delta > 0:
        return f"+{delta}"
    if delta < 0:
        return f"{delta}"
    return "+0"


@dataclass
class MatchRecord:
    """Represents a single recorded match within a session."""

    id: int | None
    session_id: int
    sequence_number: int
    playlist_id: int
    result: MatchResult
    score_for: int
    score_against: int
    mmr_before: int | None
    mmr_after: int | None
    mmr_delta: int | None
    status: MatchStatus
    played_at: datetime
    match_guid: str | None = None
    is_mvp: bool = False
    estimated_mmr_delta: int | None = None

    @property
    def playlist_label(self) -> str:
        return playlist_short_name(self.playlist_id)

    @property
    def score_text(self) -> str:
        return f"{self.score_for}-{self.score_against}"

    @property
    def delta_text(self) -> str:
        return format_mmr_delta(self.mmr_delta)

    @property
    def is_pending(self) -> bool:
        return self.status == "pending"


@dataclass
class PlaylistSessionStats:
    """Aggregated session metrics for a single playlist."""

    playlist_id: int
    short_name: str
    display_name: str
    start_mmr: int | None = None
    current_mmr: int | None = None
    wins: int = 0
    losses: int = 0
    mvps: int = 0
    streak_type: MatchResult | None = None
    streak_count: int = 0
    mmr_history: list[int] = field(default_factory=list)
    pending_matches: int = 0
    estimated_mmr: int | None = None
    estimated_net_delta: int | None = None
    current_tier: int | None = None
    current_division: int | None = None

    @property
    def matches_played(self) -> int:
        return self.wins + self.losses

    @property
    def win_rate(self) -> float:
        total = self.matches_played
        if total == 0:
            return 0.0
        return (self.wins / total) * 100.0

    @property
    def net_mmr_delta(self) -> int | None:
        if self.start_mmr is None or self.current_mmr is None:
            return None
        return self.current_mmr - self.start_mmr

    @property
    def net_mmr_delta_text(self) -> str:
        if self.net_mmr_delta is None:
            return "+0"
        return format_mmr_delta(self.net_mmr_delta)

    @property
    def streak_text(self) -> str:
        if self.streak_count <= 0 or self.streak_type is None:
            return "—"
        return f"{self.streak_count}{self.streak_type}"


@dataclass
class SessionSnapshot:
    """Immutable-like view of the active session state for UI rendering."""

    session_id: int
    started_at: datetime
    last_activity_at: datetime
    active_playlist_id: int
    in_match: bool
    total_matches: int
    playlists: dict[int, PlaylistSessionStats]
    matches: list[MatchRecord]
    can_restore_previous: bool = False
    total_mvps: int = 0

    @property
    def active_playlist(self) -> PlaylistSessionStats:
        stats = self.playlists.get(self.active_playlist_id)
        if stats is not None:
            return stats
        return PlaylistSessionStats(
            playlist_id=self.active_playlist_id,
            short_name=playlist_short_name(self.active_playlist_id),
            display_name=playlist_display_name(self.active_playlist_id),
        )

    def recent_matches(self, limit: int = 8) -> list[MatchRecord]:
        """Return up to `limit` most recent matches, newest first."""
        if limit <= 0:
            return []
        return list(reversed(self.matches[-limit:]))


@dataclass(frozen=True)
class SkillUpdateEvent:
    """Emitted when Launch.log or an API source reports a player's skill/MMR update."""

    playlist_id: int
    mmr: int
    mu: float | None = None
    sigma: float | None = None
    tier: int | None = None
    division: int | None = None
    observed_delta: int | None = None
    timestamp: datetime = field(default_factory=utc_now)
    source: str = "launch_log"


@dataclass(frozen=True)
class MatchStartedEvent:
    """Emitted when the Stats API or log indicates a match has started."""

    playlist_id: int | None = None
    match_guid: str | None = None
    is_reservation: bool = False
    timestamp: datetime = field(default_factory=utc_now)


@dataclass(frozen=True)
class LobbyPlayerInfo:
    """Another player (teammate or opponent) present in an online match."""

    player_id: str
    nickname: str
    relation: PlayerRelation
    platform: str = ""


@dataclass(frozen=True)
class LobbyRosterEvent:
    """Emitted during pre-kickoff / match start with all non-local players split by team."""

    match_guid: str
    playlist_id: int | None
    teammates: tuple[LobbyPlayerInfo, ...]
    opponents: tuple[LobbyPlayerInfo, ...]
    timestamp: datetime = field(default_factory=utc_now)


@dataclass(frozen=True)
class PlayerRoleStats:
    """Historical record for one player in a specific role (teammate OR opponent)."""

    player_id: str
    nickname: str
    relation: PlayerRelation
    encounters: int
    wins: int
    losses: int
    last_result: MatchResult | None = None
    last_score_for: int | None = None
    last_score_against: int | None = None
    last_played_at: datetime | None = None
    last_seen_at: datetime | None = None
    last_seen_matches_ago: int | None = None
    previous_nicknames: tuple[str, ...] = ()

    @property
    def win_rate(self) -> float | None:
        total = self.wins + self.losses
        if total <= 0:
            return None
        return (self.wins / total) * 100.0


@dataclass(frozen=True)
class PlayerEncounterRecord:
    """Single historical match played with or against a player."""

    id: int
    match_id: int | None
    match_guid: str
    player_id: str
    nickname_at_match: str
    playlist_id: int
    relation: PlayerRelation
    result: MatchResult
    score_for: int
    score_against: int
    played_at: datetime


@dataclass(frozen=True)
class PlayerHistorySummary:
    """Aggregated H2H history for one player across all matches (for the desktop app)."""

    player_id: str
    platform: str
    last_nickname: str
    previous_nicknames: tuple[str, ...]
    total_encounters: int
    opp_wins: int
    opp_losses: int
    mate_wins: int
    mate_losses: int
    first_seen_at: datetime
    last_seen_at: datetime
    last_result: MatchResult | None = None
    last_relation: PlayerRelation | None = None

    @property
    def opp_total(self) -> int:
        return self.opp_wins + self.opp_losses

    @property
    def mate_total(self) -> int:
        return self.mate_wins + self.mate_losses

    @property
    def opp_win_rate(self) -> float | None:
        if self.opp_total <= 0:
            return None
        return (self.opp_wins / self.opp_total) * 100.0

    @property
    def mate_win_rate(self) -> float | None:
        if self.mate_total <= 0:
            return None
        return (self.mate_wins / self.mate_total) * 100.0


@dataclass(frozen=True)
class MatchEndedEvent:
    """Emitted when a match concludes with score and win/loss outcome."""

    playlist_id: int | None
    result: MatchResult
    score_for: int
    score_against: int
    match_guid: str | None = None
    is_mvp: bool = False
    estimated_mmr_delta: int | None = None
    lobby_players: tuple[LobbyPlayerInfo, ...] = ()
    timestamp: datetime = field(default_factory=utc_now)


@dataclass(frozen=True)
class LiveScoreEvent:
    """Emitted from Launch.log Rich Presence as a resilient score/playlist fallback."""

    playlist_id: int
    score_for: int
    score_against: int
    is_final: bool = False
    timestamp: datetime = field(default_factory=utc_now)


@dataclass(frozen=True)
class MatchGoalTelemetry:
    """Single goal event in a match timeline (tracks team + whether local player scored/assisted)."""

    goal_index: int
    clock_seconds: float | None
    is_overtime: bool
    is_for_us: bool
    scored_by_local: bool = False
    assisted_by_local: bool = False
    goal_speed: float | None = None
    score_for_after: int = 0
    score_against_after: int = 0


@dataclass(frozen=True)
class MatchEventTelemetry:
    """Personal or match-level discrete event emitted by TAStatsAPI during gameplay."""

    event_type: str
    clock_seconds: float | None
    is_overtime: bool
    payload_json: str = "{}"


@dataclass(frozen=True)
class MatchTelemetryEvent:
    """Complete personal match statistics collected from TAStatsAPI for match_telemetry.db."""

    match_guid: str
    playlist_id: int | None
    arena: str
    result: MatchResult
    score_for: int
    score_against: int
    went_overtime: bool
    overtime_seconds: int
    duration_seconds: int
    ended_early: bool
    is_mvp: bool
    local_player_id: str
    local_nickname: str
    local_team_num: int | None
    score: int
    goals: int
    assists: int
    saves: int
    shots: int
    demos: int
    touches: int
    car_touches: int
    loadout_json: str = "{}"
    goals_timeline: tuple[MatchGoalTelemetry, ...] = ()
    events: tuple[MatchEventTelemetry, ...] = ()
    played_at: datetime = field(default_factory=utc_now)
