"""Pure analytics engine & matching rules for the RocketStats Club page and overlay.

Zero Qt dependencies — operates on `ClubConfig`, `TrackerDatabase`, and optionally
`MatchTelemetryDatabase` so all calculations are fast, deterministic, and unit-testable.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from src.config import AppConfig, _sanitize_club_members, _sanitize_hex_color
from src.database import TrackerDatabase
from src.models import MatchTelemetryEvent, format_mmr_delta, playlist_short_name
from src.stats_analytics import clean_goals_timeline, format_duration_mmss
from src.telemetry_database import MatchTelemetryDatabase

_MONTH_SHORT_ES: tuple[str, ...] = (
    "",
    "ene",
    "feb",
    "mar",
    "abr",
    "may",
    "jun",
    "jul",
    "ago",
    "sep",
    "oct",
    "nov",
    "dic",
)

# Default accents when user leaves club primary / secondary on "DEFAULT"
DEFAULT_CLUB_PRIMARY_HEX = "#38BDF8"
DEFAULT_CLUB_SECONDARY_HEX = "#FBBF24"


@dataclass(frozen=True)
class ClubMember:
    """Single configured member of the user's club."""

    player_id: str
    nickname: str
    platform: str = ""

    @property
    def key(self) -> str:
        pid = self.player_id.strip().lower()
        if pid:
            return f"id:{pid}"
        return f"nick:{self.nickname.strip().lower()}"

    @property
    def display_name(self) -> str:
        return self.nickname.strip() or self.player_id.strip()

    def to_dict(self) -> dict[str, str]:
        return {
            "player_id": self.player_id.strip(),
            "nickname": self.display_name,
            "platform": self.platform.strip(),
        }

    @classmethod
    def from_dict(cls, data: dict[str, str]) -> ClubMember | None:
        pid = str(data.get("player_id") or "").strip()
        nick = str(data.get("nickname") or "").strip()
        plat = str(data.get("platform") or "").strip()
        if not pid and not nick:
            return None
        return cls(player_id=pid, nickname=nick or pid, platform=plat)


@dataclass(frozen=True)
class ClubConfig:
    """User's single club identity, colors, and roster."""

    name: str = ""
    primary_color: str = ""
    secondary_color: str = ""
    members: tuple[ClubMember, ...] = ()

    @property
    def is_configured(self) -> bool:
        return bool(self.name.strip() or self.members)

    @property
    def effective_primary_color(self) -> str:
        return self.primary_color or DEFAULT_CLUB_PRIMARY_HEX

    @property
    def effective_secondary_color(self) -> str:
        return self.secondary_color or DEFAULT_CLUB_SECONDARY_HEX

    @classmethod
    def from_app_config(cls, config: AppConfig) -> ClubConfig:
        members: list[ClubMember] = []
        for raw in _sanitize_club_members(config.club_members):
            m = ClubMember.from_dict(raw)
            if m is not None:
                members.append(m)
        return cls(
            name=config.club_name.strip(),
            primary_color=_sanitize_hex_color(config.club_primary_color),
            secondary_color=_sanitize_hex_color(config.club_secondary_color),
            members=tuple(members),
        )

    def apply_to_app_config(self, config: AppConfig) -> None:
        config.club_name = self.name.strip()
        config.club_primary_color = _sanitize_hex_color(self.primary_color)
        config.club_secondary_color = _sanitize_hex_color(self.secondary_color)
        config.club_members = [m.to_dict() for m in self.members]


def _normalize_text(val: str) -> str:
    return val.strip().lower()


def match_club_member(
    club: ClubConfig,
    *,
    player_id: str = "",
    nickname: str = "",
    alt_nicknames: Iterable[str] = (),
) -> ClubMember | None:
    """Return the configured `ClubMember` matching the given player, or None."""
    if not club.members:
        return None
    pid_norm = _normalize_text(player_id)
    if pid_norm:
        for member in club.members:
            if member.player_id and _normalize_text(member.player_id) == pid_norm:
                return member

    candidate_nicks: set[str] = set()
    if nickname.strip():
        candidate_nicks.add(_normalize_text(nickname))
    for alt in alt_nicknames:
        if alt and alt.strip():
            candidate_nicks.add(_normalize_text(alt))

    if candidate_nicks:
        for member in club.members:
            m_nick = _normalize_text(member.nickname)
            if m_nick and m_nick in candidate_nicks:
                return member
    return None


def is_club_match_teammates(club: ClubConfig, teammates: Sequence[Any]) -> bool:
    """Return True iff the match has >= 1 teammate AND every teammate is a club member.

    Applies identically to 2v2, 3v3, 4v4, Hoops, Rumble, etc.:
    - 1v1 (0 teammates) -> False
    - 2v2 with 1 club mate (even if club has 4 members) -> True
    - 3v3 with 2 club mates -> True
    - 3v3 with 1 club mate + 1 random -> False
    """
    if not club.members or not teammates:
        return False
    for mate in teammates:
        if isinstance(mate, dict):
            pid = str(mate.get("player_id") or "")
            nick = str(mate.get("nickname") or mate.get("nickname_at_match") or "")
            alts: list[str] = []
            last_nick = str(mate.get("last_nickname") or "")
            if last_nick:
                alts.append(last_nick)
            prev = mate.get("previous_nicknames")
            if isinstance(prev, (list, tuple)):
                alts.extend(str(x) for x in prev if x)
        else:
            pid = str(getattr(mate, "player_id", "") or "")
            nick = str(getattr(mate, "nickname", "") or "")
            alts = list(getattr(mate, "previous_nicknames", ()) or ())
        if match_club_member(club, player_id=pid, nickname=nick, alt_nicknames=alts) is None:
            return False
    return True


def _short_match_meta(row: ClubMatchRow) -> str:
    local_dt = (
        row.played_at.replace(tzinfo=timezone.utc).astimezone()
        if row.played_at.tzinfo is None
        else row.played_at.astimezone()
    )
    mon = _MONTH_SHORT_ES[local_dt.month]
    pl = playlist_short_name(row.playlist_id)
    return f"{row.result} {row.score_for}-{row.score_against} · {pl} · {local_dt.day} {mon}"


@dataclass(frozen=True)
class ClubMatchRow:
    """Single full-club match enriched with lineup and optional telemetry data."""

    match_guid: str
    played_at: datetime
    playlist_id: int
    result: str
    score_for: int
    score_against: int
    mmr_delta: int | None
    session_id: int | None
    member_keys: tuple[str, ...]
    teammate_names: tuple[str, ...]
    arena: str = ""
    went_overtime: bool = False
    overtime_seconds: int = 0
    has_telemetry: bool = False
    max_deficit_overcome: int = 0
    deficit_score_label: str = ""
    max_lead_blown: int = 0
    lead_blown_score_label: str = ""


@dataclass(frozen=True)
class ClubKpiSummary:
    """Aggregated KPI summary for the filtered club matches."""

    matches: int = 0
    wins: int = 0
    losses: int = 0
    net_mmr_delta: int = 0
    mmr_matches_count: int = 0
    goals_for: int = 0
    goals_against: int = 0
    clean_sheets: int = 0
    current_streak_result: str = ""
    current_streak_count: int = 0
    best_win_streak: int = 0
    overtime_wins: int = 0
    overtime_losses: int = 0

    @property
    def winrate(self) -> float:
        return (self.wins / self.matches * 100.0) if self.matches > 0 else 0.0

    @property
    def avg_mmr_delta(self) -> float:
        return (
            self.net_mmr_delta / self.mmr_matches_count
            if self.mmr_matches_count > 0
            else 0.0
        )

    @property
    def avg_goals_for(self) -> float:
        return (self.goals_for / self.matches) if self.matches > 0 else 0.0

    @property
    def avg_goals_against(self) -> float:
        return (self.goals_against / self.matches) if self.matches > 0 else 0.0

    @property
    def goal_diff(self) -> int:
        return self.goals_for - self.goals_against

    @property
    def avg_goal_diff(self) -> float:
        return (self.goal_diff / self.matches) if self.matches > 0 else 0.0


@dataclass(frozen=True)
class ClubRecord:
    """Single collective Club Hall of Fame record card."""

    key: str
    title: str
    value_text: str
    detail_text: str
    color_hex: str
    match_guid: str | None = None
    has_telemetry: bool = False


@dataclass(frozen=True)
class ClubMemberStat:
    """Participation count for a club member across club matches (shown on lineup pills)."""

    member: ClubMember
    matches: int = 0
    wins: int = 0
    losses: int = 0


@dataclass(frozen=True)
class ClubDataset:
    """Complete analytics payload rendered by the Club desktop page."""

    club: ClubConfig
    all_club_matches_count: int
    matches: tuple[ClubMatchRow, ...]  # newest first
    kpis: ClubKpiSummary
    records: tuple[ClubRecord, ...]
    member_stats: tuple[ClubMemberStat, ...]


def _extract_comeback_and_choke(
    telemetry: MatchTelemetryEvent,
    result: str,
    score_for: int,
    score_against: int,
) -> tuple[int, str, int, str]:
    """Compute (max_deficit_overcome, deficit_lbl, max_lead_blown, lead_lbl) from cleaned goals."""
    cleaned = clean_goals_timeline(
        telemetry.goals_timeline,
        expected_total=score_for + score_against,
    )
    if not cleaned:
        return 0, "", 0, ""

    max_deficit = 0
    deficit_lbl = ""
    max_lead = 0
    lead_lbl = ""
    for g in cleaned:
        diff = g.score_for_after - g.score_against_after
        if diff < 0 and abs(diff) > max_deficit:
            max_deficit = abs(diff)
            deficit_lbl = f"{g.score_for_after}-{g.score_against_after}"
        if diff > 0 and diff > max_lead:
            max_lead = diff
            lead_lbl = f"{g.score_for_after}-{g.score_against_after}"

    if result == "W":
        return max_deficit, deficit_lbl, 0, ""
    return 0, "", max_lead, lead_lbl


def _compute_kpis(chronological_matches: list[ClubMatchRow]) -> ClubKpiSummary:
    if not chronological_matches:
        return ClubKpiSummary()

    wins = sum(1 for m in chronological_matches if m.result == "W")
    losses = len(chronological_matches) - wins
    mmr_deltas = [m.mmr_delta for m in chronological_matches if m.mmr_delta is not None]
    goals_for = sum(m.score_for for m in chronological_matches)
    goals_against = sum(m.score_against for m in chronological_matches)
    clean_sheets = sum(
        1 for m in chronological_matches if m.result == "W" and m.score_against == 0
    )
    ot_wins = sum(1 for m in chronological_matches if m.went_overtime and m.result == "W")
    ot_losses = sum(1 for m in chronological_matches if m.went_overtime and m.result == "L")

    best_win = 0
    cur_win = 0
    for m in chronological_matches:
        if m.result == "W":
            cur_win += 1
            if cur_win > best_win:
                best_win = cur_win
        else:
            cur_win = 0

    last_res = chronological_matches[-1].result
    cur_streak = 0
    for m in reversed(chronological_matches):
        if m.result == last_res:
            cur_streak += 1
        else:
            break

    return ClubKpiSummary(
        matches=len(chronological_matches),
        wins=wins,
        losses=losses,
        net_mmr_delta=sum(mmr_deltas),
        mmr_matches_count=len(mmr_deltas),
        goals_for=goals_for,
        goals_against=goals_against,
        clean_sheets=clean_sheets,
        current_streak_result=last_res,
        current_streak_count=cur_streak,
        best_win_streak=best_win,
        overtime_wins=ot_wins,
        overtime_losses=ot_losses,
    )


def _compute_records(
    chronological_matches: list[ClubMatchRow],
    kpis: ClubKpiSummary,
) -> tuple[ClubRecord, ...]:
    """Compute the 8 collective club records (4x2 color-coded grid)."""
    GREEN = "#34D399"
    YELLOW = "#FBBF24"
    BLUE = "#38BDF8"
    RED = "#FB7185"

    if not chronological_matches:
        return ()

    # 1. Mayor goleada (Green)
    wins = [m for m in chronological_matches if m.result == "W"]
    if wins:
        best_blowout = max(
            wins,
            key=lambda m: (m.score_for - m.score_against, m.score_for, m.played_at),
        )
        diff = best_blowout.score_for - best_blowout.score_against
        rec_blowout = ClubRecord(
            key="biggest_win",
            title="Mayor goleada",
            value_text=f"+{diff} ({best_blowout.score_for}-{best_blowout.score_against})",
            detail_text=_short_match_meta(best_blowout),
            color_hex=GREEN,
            match_guid=best_blowout.match_guid,
            has_telemetry=best_blowout.has_telemetry,
        )
    else:
        rec_blowout = ClubRecord(
            key="biggest_win",
            title="Mayor goleada",
            value_text="—",
            detail_text="Sin victorias todavía",
            color_hex=GREEN,
        )

    # 2. Más goles del club en un partido (Green)
    most_goals = max(
        chronological_matches,
        key=lambda m: (m.score_for, m.score_for - m.score_against, m.played_at),
    )
    rec_most_goals = ClubRecord(
        key="most_club_goals",
        title="Más goles del club",
        value_text=f"{most_goals.score_for} goles",
        detail_text=_short_match_meta(most_goals),
        color_hex=GREEN,
        match_guid=most_goals.match_guid,
        has_telemetry=most_goals.has_telemetry,
    )

    # 3. Mayor remontada (Green)
    comebacks = [m for m in wins if m.max_deficit_overcome > 0]
    if comebacks:
        best_cb = max(
            comebacks,
            key=lambda m: (m.max_deficit_overcome, m.score_for, m.played_at),
        )
        rec_comeback = ClubRecord(
            key="biggest_comeback",
            title="Mayor remontada",
            value_text=f"-{best_cb.max_deficit_overcome} ({best_cb.deficit_score_label})",
            detail_text=_short_match_meta(best_cb),
            color_hex=GREEN,
            match_guid=best_cb.match_guid,
            has_telemetry=best_cb.has_telemetry,
        )
    else:
        rec_comeback = ClubRecord(
            key="biggest_comeback",
            title="Mayor remontada",
            value_text="—",
            detail_text="Sin remontadas registradas",
            color_hex=GREEN,
        )

    # 4. Mejor racha (Yellow)
    if kpis.best_win_streak > 0:
        unit = "victoria" if kpis.best_win_streak == 1 else "victorias"
        cur_txt = (
            f"Actual: {kpis.current_streak_count}{kpis.current_streak_result}"
            if kpis.current_streak_count > 0
            else ""
        )
        rec_streak = ClubRecord(
            key="best_streak",
            title="Mejor racha",
            value_text=f"{kpis.best_win_streak} {unit}",
            detail_text=cur_txt or "Victorias seguidas",
            color_hex=YELLOW,
        )
    else:
        rec_streak = ClubRecord(
            key="best_streak",
            title="Mejor racha",
            value_text="0",
            detail_text="Sin victorias todavía",
            color_hex=YELLOW,
        )

    # 5. Prórroga más larga (Yellow)
    ot_matches = [
        m for m in chronological_matches if m.went_overtime and m.overtime_seconds > 0
    ]
    if ot_matches:
        longest_ot = max(ot_matches, key=lambda m: (m.overtime_seconds, m.played_at))
        rec_ot = ClubRecord(
            key="longest_overtime",
            title="Prórroga más larga",
            value_text=f"+{format_duration_mmss(longest_ot.overtime_seconds)}",
            detail_text=_short_match_meta(longest_ot),
            color_hex=YELLOW,
            match_guid=longest_ot.match_guid,
            has_telemetry=longest_ot.has_telemetry,
        )
    else:
        rec_ot = ClubRecord(
            key="longest_overtime",
            title="Prórroga más larga",
            value_text="—",
            detail_text="Sin prórrogas registradas",
            color_hex=YELLOW,
        )

    # 6. Mejor sesión (+MMR o más victorias en una sesión) (Blue)
    sessions_map: dict[int, list[ClubMatchRow]] = {}
    for m in chronological_matches:
        if m.session_id is not None:
            sessions_map.setdefault(m.session_id, []).append(m)
    if sessions_map:
        best_sess_rows = max(
            sessions_map.values(),
            key=lambda rows: (
                sum(r.mmr_delta for r in rows if r.mmr_delta is not None),
                sum(1 for r in rows if r.result == "W")
                - sum(1 for r in rows if r.result == "L"),
                rows[-1].played_at,
            ),
        )
        s_mmr = sum(r.mmr_delta for r in best_sess_rows if r.mmr_delta is not None)
        s_has_mmr = any(r.mmr_delta is not None for r in best_sess_rows)
        s_w = sum(1 for r in best_sess_rows if r.result == "W")
        s_l = len(best_sess_rows) - s_w
        dt_local = (
            best_sess_rows[-1].played_at.replace(tzinfo=timezone.utc).astimezone()
            if best_sess_rows[-1].played_at.tzinfo is None
            else best_sess_rows[-1].played_at.astimezone()
        )
        s_date = f"{dt_local.day} {_MONTH_SHORT_ES[dt_local.month]}"
        rec_session = ClubRecord(
            key="best_session",
            title="Mejor sesión",
            value_text=f"{format_mmr_delta(s_mmr)} MMR" if s_has_mmr else f"{s_w}W - {s_l}L",
            detail_text=f"{s_w}W - {s_l}L · {len(best_sess_rows)}p · {s_date}",
            color_hex=BLUE,
        )
    else:
        rec_session = ClubRecord(
            key="best_session",
            title="Mejor sesión",
            value_text="—",
            detail_text="Sin datos de sesión",
            color_hex=BLUE,
        )

    # 7. Mayor paliza recibida (Red)
    losses = [m for m in chronological_matches if m.result == "L"]
    if losses:
        worst_loss = max(
            losses,
            key=lambda m: (m.score_against - m.score_for, m.score_against, m.played_at),
        )
        ldiff = worst_loss.score_against - worst_loss.score_for
        rec_loss = ClubRecord(
            key="biggest_loss",
            title="Mayor paliza recibida",
            value_text=f"-{ldiff} ({worst_loss.score_for}-{worst_loss.score_against})",
            detail_text=_short_match_meta(worst_loss),
            color_hex=RED,
            match_guid=worst_loss.match_guid,
            has_telemetry=worst_loss.has_telemetry,
        )
    else:
        rec_loss = ClubRecord(
            key="biggest_loss",
            title="Mayor paliza recibida",
            value_text="—",
            detail_text="¡Invictos!",
            color_hex=RED,
        )

    # 8. Mayor Bufoneada (Red)
    chokes = [m for m in losses if m.max_lead_blown > 0]
    if chokes:
        worst_choke = max(
            chokes,
            key=lambda m: (m.max_lead_blown, m.score_against, m.played_at),
        )
        rec_choke = ClubRecord(
            key="biggest_choke",
            title="Mayor Bufoneada",
            value_text=f"+{worst_choke.max_lead_blown} ({worst_choke.lead_blown_score_label})",
            detail_text=_short_match_meta(worst_choke),
            color_hex=RED,
            match_guid=worst_choke.match_guid,
            has_telemetry=worst_choke.has_telemetry,
        )
    else:
        rec_choke = ClubRecord(
            key="biggest_choke",
            title="Mayor Bufoneada",
            value_text="—",
            detail_text="Sin ventajas desperdiciadas",
            color_hex=RED,
        )

    return (
        rec_blowout,
        rec_most_goals,
        rec_comeback,
        rec_streak,
        rec_ot,
        rec_session,
        rec_loss,
        rec_choke,
    )


def build_club_dataset(
    db: TrackerDatabase,
    telemetry_db: MatchTelemetryDatabase | None,
    club: ClubConfig,
    *,
    selected_member_keys: set[str] | frozenset[str] | None = None,
    exact_lineup: bool = False,
    playlist_id: int | None = None,
) -> ClubDataset:
    """Build full club analytics filtered by optional lineup selection & playlist."""
    if not club.members:
        return ClubDataset(
            club=club,
            all_club_matches_count=0,
            matches=(),
            kpis=ClubKpiSummary(),
            records=(),
            member_stats=tuple(ClubMemberStat(member=m) for m in club.members),
        )

    raw_encounters = db.get_all_teammate_encounters_for_club()
    by_guid: dict[str, list[dict[str, object]]] = {}
    for enc in raw_encounters:
        guid = str(enc["match_guid"])
        by_guid.setdefault(guid, []).append(enc)

    club_by_guid: dict[str, list[dict[str, object]]] = {
        guid: mates
        for guid, mates in by_guid.items()
        if is_club_match_teammates(club, mates)
    }

    telemetry_by_guid: dict[str, MatchTelemetryEvent] = (
        telemetry_db.get_matches_by_guids(
            list(club_by_guid.keys()),
            include_goals=True,
            include_events=False,
        )
        if (telemetry_db is not None and club_by_guid)
        else {}
    )

    all_club_rows: list[ClubMatchRow] = []
    for guid, mates in club_by_guid.items():
        matched_members: list[ClubMember] = []
        seen_keys: set[str] = set()
        for mate in mates:
            member = match_club_member(
                club,
                player_id=str(mate["player_id"]),
                nickname=str(mate["nickname_at_match"]),
                alt_nicknames=(
                    str(mate["last_nickname"]),
                    *tuple(mate["previous_nicknames"]),  # type: ignore[arg-type]
                ),
            )
            if member is not None and member.key not in seen_keys:
                seen_keys.add(member.key)
                matched_members.append(member)

        # Preserve configured club roster ordering for clean display
        order_idx = {m.key: idx for idx, m in enumerate(club.members)}
        matched_members.sort(key=lambda m: order_idx.get(m.key, 999))

        first = mates[0]
        played_at = first["played_at"]
        assert isinstance(played_at, datetime)
        pl_id = int(first["playlist_id"])  # type: ignore[arg-type]
        result = "W" if first["result"] == "W" else "L"
        score_for = int(first["score_for"])  # type: ignore[arg-type]
        score_against = int(first["score_against"])  # type: ignore[arg-type]
        mmr_delta = first["mmr_delta"] if isinstance(first["mmr_delta"], int) else None
        session_id = first["session_id"] if isinstance(first["session_id"], int) else None

        tm = telemetry_by_guid.get(guid)
        arena = ""
        went_ot = False
        ot_secs = 0
        has_tel = False
        max_def = 0
        def_lbl = ""
        max_lead = 0
        lead_lbl = ""
        if tm is not None:
            has_tel = True
            arena = tm.arena
            went_ot = tm.went_overtime
            ot_secs = tm.overtime_seconds
            # Prefer telemetry score/result when consistent (matches StatsPage)
            max_def, def_lbl, max_lead, lead_lbl = _extract_comeback_and_choke(
                tm, result, score_for, score_against
            )

        all_club_rows.append(
            ClubMatchRow(
                match_guid=guid,
                played_at=played_at,
                playlist_id=pl_id,
                result=result,
                score_for=score_for,
                score_against=score_against,
                mmr_delta=mmr_delta,
                session_id=session_id,
                member_keys=tuple(m.key for m in matched_members),
                teammate_names=tuple(m.display_name for m in matched_members),
                arena=arena,
                went_overtime=went_ot,
                overtime_seconds=ot_secs,
                has_telemetry=has_tel,
                max_deficit_overcome=max_def,
                deficit_score_label=def_lbl,
                max_lead_blown=max_lead,
                lead_blown_score_label=lead_lbl,
            )
        )

    # Sort chronologically ascending for streaks & records
    all_club_rows.sort(key=lambda r: (r.played_at, r.match_guid))

    # Playlist filter
    playlist_rows = (
        [r for r in all_club_rows if r.playlist_id == playlist_id]
        if playlist_id is not None
        else list(all_club_rows)
    )

    # Per-member participation counts across playlist-filtered club matches
    member_stats: list[ClubMemberStat] = []
    for member in club.members:
        m_rows = [r for r in playlist_rows if member.key in r.member_keys]
        m_wins = sum(1 for r in m_rows if r.result == "W")
        member_stats.append(
            ClubMemberStat(
                member=member,
                matches=len(m_rows),
                wins=m_wins,
                losses=len(m_rows) - m_wins,
            )
        )

    # Lineup multi-select filter
    sel_keys = {k for k in (selected_member_keys or ()) if k}
    if sel_keys:
        if exact_lineup:
            filtered = [r for r in playlist_rows if set(r.member_keys) == sel_keys]
        else:
            filtered = [r for r in playlist_rows if sel_keys.issubset(set(r.member_keys))]
    else:
        filtered = playlist_rows

    kpis = _compute_kpis(filtered)
    records = _compute_records(filtered, kpis)
    newest_first = tuple(reversed(filtered))

    return ClubDataset(
        club=club,
        all_club_matches_count=len(all_club_rows),
        matches=newest_first,
        kpis=kpis,
        records=records,
        member_stats=tuple(member_stats),
    )
