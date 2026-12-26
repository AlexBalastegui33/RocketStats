"""Pure analytics engine for the RocketStats Personal Statistics page and Match Inspector.

Zero Qt dependencies — operates directly on `TrackerDatabase` and `MatchTelemetryDatabase`
so all calculations are fast, deterministic, and unit-testable.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from src.database import TrackerDatabase
from src.models import (
    MatchEventTelemetry,
    MatchGoalTelemetry,
    MatchRecord,
    MatchTelemetryEvent,
    PlayerEncounterRecord,
    PlayerRoleStats,
    playlist_short_name,
)
from src.telemetry_database import MatchTelemetryDatabase

# Human-readable arena names for common Rocket League internal map codes
_ARENA_NAME_MAP: dict[str, str] = {
    "stadium_p": "DFH Stadium",
    "stadium_day_p": "DFH Stadium (Día)",
    "stadium_foggy_p": "DFH Stadium (Tormenta)",
    "stadium_10a_p": "DFH Stadium (10º Aniv.)",
    "eurostadium_p": "Mannfield",
    "eurostadium_night_p": "Mannfield (Noche)",
    "eurostadium_dusk_p": "Mannfield (Atardecer)",
    "eurostadium_rainy_p": "Mannfield (Lluvia)",
    "utopiastadium_p": "Utopia Coliseum",
    "utopiastadium_dusk_p": "Utopia Coliseum (Atardecer)",
    "utopiastadium_snow_p": "Utopia Coliseum (Nieve)",
    "utopiastadium_lux_p": "Utopia Coliseum (Dorado)",
    "trainstation_p": "Urban Central",
    "trainstation_night_p": "Urban Central (Noche)",
    "trainstation_dawn_p": "Urban Central (Amanecer)",
    "park_p": "Beckwith Park",
    "park_night_p": "Beckwith Park (Noche)",
    "park_rainy_p": "Beckwith Park (Tormenta)",
    "park_snowy_p": "Beckwith Park (Nieve)",
    "cs_p": "Champions Field",
    "cs_day_p": "Champions Field (Día)",
    "cs_hw_p": "Champions Field (NFL)",
    "neotokyo_standard_p": "Neo Tokyo",
    "underwater_p": "AquaDome",
    "farm_grs_p": "Farmstead",
    "farm_night_p": "Farmstead (Noche)",
    "wasteland_grs_p": "Wasteland",
    "wasteland_night_s_p": "Wasteland (Noche)",
    "beach_p": "Salty Shores",
    "beach_night_grs_p": "Salty Shores (Noche)",
    "chn_stadium_p": "Forbidden Temple",
    "chn_stadium_day_p": "Forbidden Temple (Día)",
    "outlaw_oasis_p": "Deadeye Canyon (Oasis)",
    "outlaw_p": "Deadeye Canyon",
    "paname_dusk_p": "Estadio Vida",
    "ff_dusk_p": "Estadio Fuego",
    "uf_day_p": "Futuro Arena (Día)",
    "uf_night_p": "Futuro Arena (Noche)",
    "mall_day_p": "Sovereign Heights",
    "street_p": "Sovereign Heights (Noche)",
    "music_p": "Neon Fields",
    "swoosh_p": "Swoosh Arena",
    "arc_standard_p": "Starbase ARC",
    "hoopsstadium_p": "Dunk House",
    "shattershot_p": "Core 707",
}

# Special medals & notable stat events (excluding basic Shot/Goal/Save/Assist/Win counters)
MEDAL_CATALOG: dict[str, tuple[str, str, str]] = {
    # event_type -> (Spanish display label, category tag, accent hex)
    "EpicSave": ("Parada Épica", "Defensa", "#38BDF8"),
    "Savior": ("Salvador (3+ Salvadas)", "Defensa", "#0EA5E9"),
    "HatTrick": ("Hat-Trick (3+ Goles)", "Ataque", "#34D399"),
    "Playmaker": ("Playmaker (3+ Asist.)", "Juego", "#A78BFA"),
    "MVP": ("MVP", "Destacado", "#FBBF24"),
    "Demolish": ("Demolición", "Físico", "#FB7185"),
    "Extermination": ("Exterminio (7+ Demos)", "Físico", "#F43F5E"),
    "FlipReset": ("Flip Reset", "Mecánica", "#F59E0B"),
    "OvertimeGoal": ("Gol en Prórroga", "Clutch", "#10B981"),
    "LongGoal": ("Gol Lejano", "Ataque", "#60A5FA"),
    "AerialGoal": ("Gol Aéreo", "Mecánica", "#38BDF8"),
    "BicycleGoal": ("Gol de Chilena", "Mecánica", "#C084FC"),
    "BicycleHit": ("Chilena", "Mecánica", "#94A3B8"),
    "PoolShot": ("Pool Shot", "Especial", "#F472B6"),
    "TurtleGoal": ("Gol Tortuga", "Especial", "#F59E0B"),
    "BackwardsGoal": ("Gol de Espaldas", "Especial", "#A78BFA"),
    "HighFive": ("High Five", "Especial", "#FBBF24"),
    "LowFive": ("Low Five", "Especial", "#FCD34D"),
    "FirstTouch": ("Primer Toque", "Juego", "#94A3B8"),
    "Center": ("Centro", "Juego", "#94A3B8"),
    "Clear": ("Despeje", "Defensa", "#94A3B8"),
}

# Exclude stats already shown in the main 2x4 KPI cards (Victorias, Goles, Asistencias,
# Salvadas, MVP, Tiros, Demos) so the medals list only shows additional stats/medals.
_EXCLUDED_MEDAL_EVENTS: frozenset[str] = frozenset(
    {"Shot", "Goal", "Save", "Assist", "Win", "Loss", "MVP", "Demolish"}
)

# Metric definitions for the Trend chart
TREND_METRICS: tuple[tuple[str, str, str, str], ...] = (
    # (key, label, unit, color_hex)
    ("score", "Score", "pts", "#60A5FA"),
    ("goals", "Goles", "", "#34D399"),
    ("assists", "Asistencias", "", "#A78BFA"),
    ("saves", "Paradas", "", "#38BDF8"),
    ("shots", "Tiros", "", "#FBBF24"),
    ("shooting_pct", "Precisión", "%", "#10B981"),
    ("participation_pct", "Participación", "%", "#F472B6"),
    ("demos", "Demos", "", "#FB7185"),
)


def format_arena_name(arena_code: str) -> str:
    """Convert an internal RL map code like `TrainStation_Night_P` into a clean display name."""
    raw = arena_code.strip()
    if not raw:
        return "Estadio desconocido"
    mapped = _ARENA_NAME_MAP.get(raw.lower())
    if mapped is not None:
        return mapped
    cleaned = raw
    for suffix in ("_GRS_P", "_grs_p", "_Standard_P", "_standard_p", "_P", "_p"):
        if cleaned.endswith(suffix):
            cleaned = cleaned[: -len(suffix)]
            break
    cleaned = cleaned.replace("_", " ").strip()
    return cleaned.title() if cleaned else raw


def format_duration_mmss(seconds: int) -> str:
    """Format seconds into `M:SS`."""
    secs = max(0, int(seconds))
    return f"{secs // 60}:{secs % 60:02d}"


def format_clock_label(clock_seconds: float | None, is_overtime: bool) -> str:
    """Format an in-game clock timestamp such as `3:42` or `+0:28 OT`."""
    if clock_seconds is None:
        return "OT" if is_overtime else "—"
    secs = max(0, round(clock_seconds))
    txt = f"{secs // 60}:{secs % 60:02d}"
    return f"+{txt} OT" if is_overtime else txt


def clean_goals_timeline(
    goals: tuple[MatchGoalTelemetry, ...] | list[MatchGoalTelemetry],
    *,
    expected_total: int | None = None,
) -> list[MatchGoalTelemetry]:
    """Remove duplicate GoalScored (`goal_speed == 0.0`) and UpdateState (`goal_speed is None`)
    race rows at the same (±2s) clock timestamp, and normalize running score progression.
    """
    if not goals:
        return []

    has_excess = expected_total is not None and expected_total >= 0 and len(goals) > expected_total
    filtered: list[MatchGoalTelemetry] = []
    for g in goals:
        if filtered:
            prev = filtered[-1]
            same_ot = g.is_overtime == prev.is_overtime
            clock_diff = (
                abs(g.clock_seconds - prev.clock_seconds)
                if (g.clock_seconds is not None and prev.clock_seconds is not None)
                else None
            )
            # Case 1: Ghost dummy GoalScored (GoalSpeed=0.0) at identical clock (<0.5s)
            if same_ot and clock_diff is not None and clock_diff < 0.5 and (
                (g.goal_speed is not None and g.goal_speed <= 0.0)
                or (
                    not g.scored_by_local
                    and not g.assisted_by_local
                    and prev.goal_speed is not None
                    and prev.goal_speed > 0.0
                )
            ):
                continue

            # Case 2: Only collapse UpdateState fallback (goal_speed=None) + GoalScored
            # within ±2s when we actually have excess rows vs the known final score
            # (protects legitimate 0:01 -> 0:00 keep-up goals!).
            if (
                (has_excess or expected_total is None)
                and same_ot
                and prev.is_for_us == g.is_for_us
                and clock_diff is not None
                and clock_diff <= 2.0
            ):
                prev_has_speed = prev.goal_speed is not None and prev.goal_speed > 0.0
                curr_has_speed = g.goal_speed is not None and g.goal_speed > 0.0
                if not prev_has_speed and curr_has_speed:
                    filtered[-1] = MatchGoalTelemetry(
                        goal_index=prev.goal_index,
                        clock_seconds=g.clock_seconds,
                        is_overtime=g.is_overtime,
                        is_for_us=g.is_for_us,
                        scored_by_local=prev.scored_by_local or g.scored_by_local,
                        assisted_by_local=prev.assisted_by_local or g.assisted_by_local,
                        goal_speed=g.goal_speed,
                        score_for_after=g.score_for_after,
                        score_against_after=g.score_against_after,
                    )
                    continue
                if prev_has_speed and not curr_has_speed:
                    filtered[-1] = MatchGoalTelemetry(
                        goal_index=prev.goal_index,
                        clock_seconds=prev.clock_seconds,
                        is_overtime=prev.is_overtime,
                        is_for_us=prev.is_for_us,
                        scored_by_local=prev.scored_by_local or g.scored_by_local,
                        assisted_by_local=prev.assisted_by_local or g.assisted_by_local,
                        goal_speed=prev.goal_speed,
                        score_for_after=prev.score_for_after,
                        score_against_after=prev.score_against_after,
                    )
                    continue
        filtered.append(g)

    if expected_total is not None and expected_total >= 0 and len(filtered) > expected_total:
        with_speed = [g for g in filtered if g.goal_speed is not None and g.goal_speed > 0.0]
        if len(with_speed) == expected_total:
            filtered = with_speed

    # Normalize running score progression cleanly
    sf = 0
    sa = 0
    normalized: list[MatchGoalTelemetry] = []
    for idx, g in enumerate(filtered, start=1):
        if g.is_for_us:
            sf += 1
        else:
            sa += 1
        normalized.append(
            MatchGoalTelemetry(
                goal_index=idx,
                clock_seconds=g.clock_seconds,
                is_overtime=g.is_overtime,
                is_for_us=g.is_for_us,
                scored_by_local=g.scored_by_local,
                assisted_by_local=g.assisted_by_local,
                goal_speed=g.goal_speed if (g.goal_speed is None or g.goal_speed > 0.0) else None,
                score_for_after=sf,
                score_against_after=sa,
            )
        )
    return normalized


@dataclass(frozen=True)
class StatsKpiSummary:
    matches: int
    wins: int
    losses: int
    mvps: int
    total_goals: int
    total_assists: int
    total_saves: int
    total_shots: int
    total_demos: int
    total_touches: int
    total_car_touches: int
    avg_score: float
    avg_goals: float
    avg_assists: float
    avg_saves: float
    avg_shots: float
    avg_demos: float
    avg_touches: float
    avg_car_touches: float
    shooting_pct: float
    goal_participation_pct: float

    @property
    def winrate(self) -> float:
        return (self.wins / self.matches * 100.0) if self.matches > 0 else 0.0

    @property
    def mvp_rate(self) -> float:
        """Percentage of WON matches where the local player earned MVP."""
        return (self.mvps / self.wins * 100.0) if self.wins > 0 else 0.0


@dataclass(frozen=True)
class ExtraStatRow:
    label: str
    value_text: str
    detail_text: str


@dataclass(frozen=True)
class MedalCount:
    event_type: str
    label: str
    category: str
    color: str
    count: int
    per_match: float


@dataclass(frozen=True)
class PersonalRecord:
    key: str
    group: str  # "top" (3x2) or "bottom" (2x2)
    title: str
    value_text: str
    subtitle: str
    match_guid: str | None
    accent: str


@dataclass(frozen=True)
class ClutchMetric:
    key: str
    title: str
    subtitle: str
    wins: int
    losses: int

    @property
    def total(self) -> int:
        return self.wins + self.losses

    @property
    def winrate(self) -> float | None:
        if self.total <= 0:
            return None
        return (self.wins / self.total) * 100.0


@dataclass(frozen=True)
class TrendPoint:
    match_guid: str
    played_at: datetime
    playlist_id: int | None
    result: str
    score_text: str
    values: dict[str, float]


@dataclass(frozen=True)
class StatsDataset:
    playlist_id: int | None
    range_mode: str
    kpis: StatsKpiSummary
    medals: tuple[MedalCount, ...]
    extra_stats: tuple[ExtraStatRow, ...]
    records: tuple[PersonalRecord, ...]
    clutch: tuple[ClutchMetric, ...]
    trend_points: tuple[TrendPoint, ...]  # oldest -> newest
    matches_newest_first: tuple[MatchTelemetryEvent, ...]


@dataclass(frozen=True)
class LobbyPlayerBadge:
    player_id: str
    nickname: str
    relation: str
    role_stats: PlayerRoleStats | None = None


@dataclass(frozen=True)
class MatchInspectorData:
    match_guid: str
    playlist_id: int | None
    played_at: datetime
    result: str
    score_for: int
    score_against: int
    is_mvp: bool
    arena_name: str
    duration_seconds: int
    went_overtime: bool
    overtime_seconds: int
    ended_early: bool
    mmr_before: int | None
    mmr_after: int | None
    mmr_delta: int | None
    has_telemetry: bool
    score: int
    goals: int
    assists: int
    saves: int
    shots: int
    demos: int
    touches: int
    car_touches: int
    goals_timeline: tuple[MatchGoalTelemetry, ...]
    medals: tuple[tuple[str, str, str, int], ...]  # (event_type, label, color, count)
    teammates: tuple[LobbyPlayerBadge, ...]
    opponents: tuple[LobbyPlayerBadge, ...]

    @property
    def shooting_pct(self) -> float | None:
        if self.shots <= 0:
            return None
        return (self.goals / self.shots) * 100.0

    @property
    def goal_participation_pct(self) -> float | None:
        if self.score_for <= 0:
            return None
        return min(100.0, ((self.goals + self.assists) / self.score_for) * 100.0)


def _clamp100(val: float) -> float:
    return round(max(0.0, min(100.0, val)), 1)


def _format_short_date_es(dt: datetime) -> str:
    months = (
        "", "ene", "feb", "mar", "abr", "may", "jun",
        "jul", "ago", "sep", "oct", "nov", "dic",
    )
    local_dt = dt.replace(tzinfo=timezone.utc).astimezone() if dt.tzinfo is None else dt.astimezone()
    return f"{local_dt.day} {months[local_dt.month]}"


def _filter_matches_by_range(
    matches_newest_first: list[MatchTelemetryEvent],
    range_mode: str,
    now: datetime,
) -> list[MatchTelemetryEvent]:
    if range_mode == "last_10":
        return matches_newest_first[:10]
    if range_mode == "last_25":
        return matches_newest_first[:25]
    if range_mode == "last_50":
        return matches_newest_first[:50]
    if range_mode == "7d":
        cutoff = now - timedelta(days=7)
        return [m for m in matches_newest_first if m.played_at >= cutoff]
    if range_mode == "30d":
        cutoff = now - timedelta(days=30)
        return [m for m in matches_newest_first if m.played_at >= cutoff]
    return list(matches_newest_first)


def compute_rolling_average(values: list[float], window: int = 10) -> list[float]:
    """Compute a simple trailing moving average up to `window` points."""
    out: list[float] = []
    running = 0.0
    for idx, val in enumerate(values):
        running += val
        if idx >= window:
            running -= values[idx - window]
            out.append(running / window)
        else:
            out.append(running / (idx + 1))
    return out


def build_stats_dataset(
    telemetry_db: MatchTelemetryDatabase | None,
    *,
    playlist_id: int | None = None,
    range_mode: str = "all",
    now: datetime | None = None,
) -> StatsDataset:
    """Aggregate all personal telemetry analytics for the Estadísticas page."""
    ref_now = now if now is not None else datetime.now(timezone.utc)
    if telemetry_db is None:
        empty_kpis = StatsKpiSummary(0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
        return StatsDataset(
            playlist_id=playlist_id,
            range_mode=range_mode,
            kpis=empty_kpis,
            medals=(),
            extra_stats=(),
            records=(),
            clutch=(),
            trend_points=(),
            matches_newest_first=(),
        )

    raw_newest = telemetry_db.list_recent_matches(playlist_id=playlist_id, limit=5000)
    filtered_newest = _filter_matches_by_range(raw_newest, range_mode, ref_now)
    n = len(filtered_newest)
    if n == 0:
        empty_kpis = StatsKpiSummary(0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
        return StatsDataset(
            playlist_id=playlist_id,
            range_mode=range_mode,
            kpis=empty_kpis,
            medals=(),
            extra_stats=(),
            records=(),
            clutch=(),
            trend_points=(),
            matches_newest_first=(),
        )

    wins = sum(1 for m in filtered_newest if m.result == "W")
    losses = n - wins
    mvps = sum(1 for m in filtered_newest if m.is_mvp)

    tot_score = sum(m.score for m in filtered_newest)
    tot_goals = sum(m.goals for m in filtered_newest)
    tot_assists = sum(m.assists for m in filtered_newest)
    tot_saves = sum(m.saves for m in filtered_newest)
    tot_shots = sum(m.shots for m in filtered_newest)
    tot_demos = sum(m.demos for m in filtered_newest)
    tot_touches = sum(m.touches for m in filtered_newest)
    tot_car_touches = sum(m.car_touches for m in filtered_newest)
    tot_team_goals = sum(m.score_for for m in filtered_newest)

    shooting_pct = (tot_goals / tot_shots * 100.0) if tot_shots > 0 else 0.0
    participation_pct = (
        min(100.0, (tot_goals + tot_assists) / tot_team_goals * 100.0)
        if tot_team_goals > 0
        else 0.0
    )

    kpis = StatsKpiSummary(
        matches=n,
        wins=wins,
        losses=losses,
        mvps=mvps,
        total_goals=tot_goals,
        total_assists=tot_assists,
        total_saves=tot_saves,
        total_shots=tot_shots,
        total_demos=tot_demos,
        total_touches=tot_touches,
        total_car_touches=tot_car_touches,
        avg_score=round(tot_score / n, 1),
        avg_goals=round(tot_goals / n, 2),
        avg_assists=round(tot_assists / n, 2),
        avg_saves=round(tot_saves / n, 2),
        avg_shots=round(tot_shots / n, 2),
        avg_demos=round(tot_demos / n, 2),
        avg_touches=round(tot_touches / n, 1),
        avg_car_touches=round(tot_car_touches / n, 1),
        shooting_pct=round(shooting_pct, 1),
        goal_participation_pct=round(participation_pct, 1),
    )

    # Load goals & events for the filtered matches
    medal_counts: Counter[str] = Counter()
    fastest_goal: tuple[float, MatchTelemetryEvent] | None = None
    best_comeback: tuple[int, int, int, MatchTelemetryEvent] | None = None  # (deficit, worst_sf, worst_sa, match)
    biggest_choke: tuple[int, int, int, MatchTelemetryEvent] | None = None  # (lead, best_sf, best_sa, match)

    ot_w = ot_l = 0
    one_g_w = one_g_l = 0
    first_for_w = first_for_l = 0
    first_against_w = first_against_l = 0

    for m in filtered_newest:
        if m.went_overtime:
            if m.result == "W":
                ot_w += 1
            else:
                ot_l += 1
        if abs(m.score_for - m.score_against) == 1:
            if m.result == "W":
                one_g_w += 1
            else:
                one_g_l += 1

        raw_goals = telemetry_db.get_match_goals(m.match_guid)
        cleaned_goals = clean_goals_timeline(
            raw_goals,
            expected_total=m.score_for + m.score_against,
        )
        if cleaned_goals:
            first_g = cleaned_goals[0]
            if first_g.is_for_us:
                if m.result == "W":
                    first_for_w += 1
                else:
                    first_for_l += 1
            else:
                if m.result == "W":
                    first_against_w += 1
                else:
                    first_against_l += 1

            max_deficit = 0
            worst_score = (0, 0)
            max_lead = 0
            best_score_lead = (0, 0)

            for g in cleaned_goals:
                diff = g.score_for_after - g.score_against_after
                if diff < 0 and (-diff) > max_deficit:
                    max_deficit = -diff
                    worst_score = (g.score_for_after, g.score_against_after)
                if diff > 0 and diff > max_lead:
                    max_lead = diff
                    best_score_lead = (g.score_for_after, g.score_against_after)

                if g.scored_by_local and g.goal_speed is not None and g.goal_speed > 0.0:
                    if fastest_goal is None or g.goal_speed > fastest_goal[0]:
                        fastest_goal = (g.goal_speed, m)

            if m.result == "W" and max_deficit > 0:
                cand_cb = (max_deficit, worst_score[0], worst_score[1], m)
                if best_comeback is None or (
                    max_deficit,
                    m.score_for - m.score_against,
                    m.played_at,
                ) > (
                    best_comeback[0],
                    best_comeback[3].score_for - best_comeback[3].score_against,
                    best_comeback[3].played_at,
                ):
                    best_comeback = cand_cb

            if m.result == "L" and max_lead > 0:
                cand_ch = (max_lead, best_score_lead[0], best_score_lead[1], m)
                if biggest_choke is None or (
                    max_lead,
                    m.score_against - m.score_for,
                    m.played_at,
                ) > (
                    biggest_choke[0],
                    biggest_choke[3].score_against - biggest_choke[3].score_for,
                    biggest_choke[3].played_at,
                ):
                    biggest_choke = cand_ch

        evs = telemetry_db.get_match_events(m.match_guid)
        for ev in evs:
            if ev.event_type and ev.event_type not in _EXCLUDED_MEDAL_EVENTS:
                medal_counts[ev.event_type] += 1

    # Fallback: if no local-tagged goal speed existed, use fastest team goal speed
    if fastest_goal is None:
        for m in filtered_newest:
            cleaned_goals = clean_goals_timeline(
                telemetry_db.get_match_goals(m.match_guid),
                expected_total=m.score_for + m.score_against,
            )
            for g in cleaned_goals:
                if g.is_for_us and g.goal_speed is not None and g.goal_speed > 0.0:
                    if fastest_goal is None or g.goal_speed > fastest_goal[0]:
                        fastest_goal = (g.goal_speed, m)

    # ---- Medals Showcase ----
    medals_list: list[MedalCount] = []
    for ev_type, cnt in medal_counts.most_common():
        meta = MEDAL_CATALOG.get(ev_type)
        if meta is not None:
            label, cat, color = meta
        else:
            label, cat, color = (ev_type, "Especial", "#94A3B8")
        medals_list.append(
            MedalCount(
                event_type=ev_type,
                label=label,
                category=cat,
                color=color,
                count=cnt,
                per_match=round(cnt / n, 2),
            )
        )

    # ---- Clutch Stats (no goal-speed comparison per spec) ----
    clutch_metrics = (
        ClutchMetric(
            key="overtime",
            title="Prórrogas (OT)",
            subtitle="Winrate en tiempo extra",
            wins=ot_w,
            losses=ot_l,
        ),
        ClutchMetric(
            key="one_goal",
            title="Partidos a 1 gol",
            subtitle="Finales apretados (±1 gol)",
            wins=one_g_w,
            losses=one_g_l,
        ),
        ClutchMetric(
            key="scored_first",
            title="Marcando primero",
            subtitle="Al abrir el marcador",
            wins=first_for_w,
            losses=first_for_l,
        ),
        ClutchMetric(
            key="conceded_first",
            title="Remontadas",
            subtitle="Al encajar el primer gol",
            wins=first_against_w,
            losses=first_against_l,
        ),
    )

    # ---- Personal Records: 3x2 top grid + 2x2 bottom grid (strictly color-coded, no category headers) ----
    # Top 3x2:
    #   Row 0: Más Goles (Verde), Mayor goleada (Verde), Gol más rápido (Verde)
    #   Row 1: Más Asistencias (Morado), Más Salvadas (Azul), Más Demos (Rojo)
    # Bottom 2x2:
    #   Row 0: Máximo Score (Amarillo), Prórroga más larga (Amarillo)
    #   Row 1: Mayor remontada (Verde), Mayor Bufoneada (Rojo)
    def _rec_sub(m: MatchTelemetryEvent) -> str:
        pl_txt = playlist_short_name(m.playlist_id) if m.playlist_id is not None else "—"
        return f"{m.result} {m.score_for}-{m.score_against} · {pl_txt} · {_format_short_date_es(m.played_at)}"

    GREEN = "#34D399"
    PURPLE = "#A78BFA"
    BLUE = "#38BDF8"
    RED = "#FB7185"
    YELLOW = "#FBBF24"

    records_list: list[PersonalRecord] = []

    best_goals = max(filtered_newest, key=lambda m: (m.goals, m.score, m.played_at))
    records_list.append(
        PersonalRecord(
            "max_goals", "top", "Más Goles",
            f"{best_goals.goals}" if best_goals.goals > 0 else "—",
            _rec_sub(best_goals) if best_goals.goals > 0 else "Sin goles",
            best_goals.match_guid if best_goals.goals > 0 else None,
            GREEN,
        )
    )

    wins_list = [m for m in filtered_newest if m.result == "W" and m.score_for > m.score_against]
    if wins_list:
        biggest_win = max(
            wins_list,
            key=lambda m: (m.score_for - m.score_against, m.score_for, m.played_at),
        )
        diff = biggest_win.score_for - biggest_win.score_against
        records_list.append(
            PersonalRecord(
                "biggest_win", "top", "Mayor goleada",
                f"+{diff} ({biggest_win.score_for}-{biggest_win.score_against})",
                _rec_sub(biggest_win),
                biggest_win.match_guid,
                GREEN,
            )
        )
    else:
        records_list.append(
            PersonalRecord("biggest_win", "top", "Mayor goleada", "—", "Sin victorias", None, GREEN)
        )

    if fastest_goal is not None:
        spd, fm = fastest_goal
        records_list.append(
            PersonalRecord("fastest_goal", "top", "Gol más rápido", f"{spd:.1f} km/h", _rec_sub(fm), fm.match_guid, GREEN)
        )
    else:
        records_list.append(
            PersonalRecord("fastest_goal", "top", "Gol más rápido", "—", "Sin datos", None, GREEN)
        )

    best_assists = max(filtered_newest, key=lambda m: (m.assists, m.score, m.played_at))
    records_list.append(
        PersonalRecord(
            "max_assists", "top", "Más Asistencias",
            f"{best_assists.assists}" if best_assists.assists > 0 else "—",
            _rec_sub(best_assists) if best_assists.assists > 0 else "Sin asistencias",
            best_assists.match_guid if best_assists.assists > 0 else None,
            PURPLE,
        )
    )

    best_saves = max(filtered_newest, key=lambda m: (m.saves, m.score, m.played_at))
    records_list.append(
        PersonalRecord(
            "max_saves", "top", "Más Salvadas",
            f"{best_saves.saves}" if best_saves.saves > 0 else "—",
            _rec_sub(best_saves) if best_saves.saves > 0 else "Sin salvadas",
            best_saves.match_guid if best_saves.saves > 0 else None,
            BLUE,
        )
    )

    best_demos = max(filtered_newest, key=lambda m: (m.demos, m.score, m.played_at))
    records_list.append(
        PersonalRecord(
            "max_demos", "top", "Más Demos",
            f"{best_demos.demos}" if best_demos.demos > 0 else "—",
            _rec_sub(best_demos) if best_demos.demos > 0 else "Sin demos",
            best_demos.match_guid if best_demos.demos > 0 else None,
            RED,
        )
    )

    # Bottom 2x2
    best_score = max(filtered_newest, key=lambda m: (m.score, m.played_at))
    records_list.append(
        PersonalRecord("max_score", "bottom", "Máximo Score", f"{best_score.score} pts", _rec_sub(best_score), best_score.match_guid, YELLOW)
    )

    ot_matches = [m for m in filtered_newest if m.went_overtime and m.overtime_seconds > 0]
    if ot_matches:
        longest_ot = max(ot_matches, key=lambda m: (m.overtime_seconds, m.played_at))
        records_list.append(
            PersonalRecord(
                "longest_ot", "bottom", "Prórroga más larga",
                f"+{format_duration_mmss(longest_ot.overtime_seconds)}",
                _rec_sub(longest_ot),
                longest_ot.match_guid,
                YELLOW,
            )
        )
    else:
        records_list.append(
            PersonalRecord("longest_ot", "bottom", "Prórroga más larga", "—", "Sin prórrogas", None, YELLOW)
        )

    if best_comeback is not None:
        deficit, wsf, wsa, cm = best_comeback
        records_list.append(
            PersonalRecord(
                "biggest_comeback", "bottom", "Mayor remontada",
                f"-{deficit} ({wsf}-{wsa})",
                _rec_sub(cm),
                cm.match_guid,
                GREEN,
            )
        )
    else:
        records_list.append(
            PersonalRecord("biggest_comeback", "bottom", "Mayor remontada", "—", "Sin remontadas", None, GREEN)
        )

    if biggest_choke is not None:
        lead, bsf, bsa, chm = biggest_choke
        records_list.append(
            PersonalRecord(
                "biggest_choke", "bottom", "Mayor Bufoneada",
                f"+{lead} ({bsf}-{bsa})",
                _rec_sub(chm),
                chm.match_guid,
                RED,
            )
        )
    else:
        records_list.append(
            PersonalRecord("biggest_choke", "bottom", "Mayor Bufoneada", "—", "Sin bufoneadas", None, RED)
        )

    # Extra numeric stats not shown in the main 2x4 KPIs
    avg_dur = round(sum(m.duration_seconds for m in filtered_newest) / n) if n > 0 else 0
    extra_stats = (
        ExtraStatRow("Score medio", f"{kpis.avg_score:.0f}", f"{tot_score} pts totales"),
        ExtraStatRow("Toques al balón", f"{kpis.avg_touches:.1f}/p", f"{tot_touches} totales"),
        ExtraStatRow("Choques con coches", f"{kpis.avg_car_touches:.1f}/p", f"{tot_car_touches} totales"),
        ExtraStatRow("Duración media", format_duration_mmss(avg_dur), f"{ot_w + ot_l} prórrogas"),
    )

    # ---- Trend Points (oldest -> newest) ----
    trend_points: list[TrendPoint] = []
    for m in reversed(filtered_newest):
        sh_pct = (m.goals / m.shots * 100.0) if m.shots > 0 else 0.0
        part_pct = (
            min(100.0, (m.goals + m.assists) / m.score_for * 100.0)
            if m.score_for > 0
            else 0.0
        )
        trend_points.append(
            TrendPoint(
                match_guid=m.match_guid,
                played_at=m.played_at,
                playlist_id=m.playlist_id,
                result=m.result,
                score_text=f"{m.score_for}-{m.score_against}",
                values={
                    "score": float(m.score),
                    "goals": float(m.goals),
                    "assists": float(m.assists),
                    "saves": float(m.saves),
                    "shots": float(m.shots),
                    "shooting_pct": round(sh_pct, 1),
                    "participation_pct": round(part_pct, 1),
                    "demos": float(m.demos),
                },
            )
        )

    return StatsDataset(
        playlist_id=playlist_id,
        range_mode=range_mode,
        kpis=kpis,
        medals=tuple(medals_list),
        extra_stats=extra_stats,
        records=tuple(records_list),
        clutch=clutch_metrics,
        trend_points=tuple(trend_points),
        matches_newest_first=tuple(filtered_newest),
    )


def build_match_inspector_data(
    tracker_db: TrackerDatabase,
    telemetry_db: MatchTelemetryDatabase | None,
    match_guid: str | None,
    *,
    fallback_match: MatchRecord | None = None,
) -> MatchInspectorData | None:
    """Combine `match_telemetry.db` + `tracker.db` into a single Match Inspector model."""
    guid = (match_guid or (fallback_match.match_guid if fallback_match else "") or "").strip()
    tel = telemetry_db.get_match_detail(guid) if (telemetry_db is not None and guid) else None
    rec = tracker_db.get_match_by_guid(guid) if guid else fallback_match
    if rec is None:
        rec = fallback_match

    if tel is None and rec is None:
        return None

    # Lobby faces from player_encounters (cross-referenced with H2H stats)
    encounters: list[PlayerEncounterRecord] = (
        tracker_db.get_match_lobby_encounters(guid) if guid else []
    )
    teammates: list[LobbyPlayerBadge] = []
    opponents: list[LobbyPlayerBadge] = []
    for enc in encounters:
        role_stats = tracker_db.get_player_role_stats(
            enc.player_id,
            enc.relation,
            fallback_nickname=enc.nickname_at_match,
        )
        badge = LobbyPlayerBadge(
            player_id=enc.player_id,
            nickname=enc.nickname_at_match,
            relation=enc.relation,
            role_stats=role_stats,
        )
        if enc.relation == "teammate":
            teammates.append(badge)
        else:
            opponents.append(badge)

    if tel is not None:
        cleaned_goals = tuple(
            clean_goals_timeline(
                tel.goals_timeline,
                expected_total=tel.score_for + tel.score_against,
            )
        )
        ev_counter: Counter[str] = Counter(
            ev.event_type
            for ev in tel.events
            if ev.event_type and ev.event_type not in _EXCLUDED_MEDAL_EVENTS
        )
        medals_out: list[tuple[str, str, str, int]] = []
        for ev_type, cnt in ev_counter.most_common():
            meta = MEDAL_CATALOG.get(ev_type)
            label = meta[0] if meta is not None else ev_type
            color = meta[2] if meta is not None else "#94A3B8"
            medals_out.append((ev_type, label, color, cnt))

        return MatchInspectorData(
            match_guid=guid,
            playlist_id=tel.playlist_id if tel.playlist_id is not None else (rec.playlist_id if rec else None),
            played_at=tel.played_at,
            result=tel.result,
            score_for=tel.score_for,
            score_against=tel.score_against,
            is_mvp=tel.is_mvp or (rec.is_mvp if rec else False),
            arena_name=format_arena_name(tel.arena),
            duration_seconds=tel.duration_seconds,
            went_overtime=tel.went_overtime,
            overtime_seconds=tel.overtime_seconds,
            ended_early=tel.ended_early,
            mmr_before=rec.mmr_before if rec else None,
            mmr_after=rec.mmr_after if rec else None,
            mmr_delta=rec.mmr_delta if rec else None,
            has_telemetry=True,
            score=tel.score,
            goals=tel.goals,
            assists=tel.assists,
            saves=tel.saves,
            shots=tel.shots,
            demos=tel.demos,
            touches=tel.touches,
            car_touches=tel.car_touches,
            goals_timeline=cleaned_goals,
            medals=tuple(medals_out),
            teammates=tuple(teammates),
            opponents=tuple(opponents),
        )

    assert rec is not None
    return MatchInspectorData(
        match_guid=guid,
        playlist_id=rec.playlist_id,
        played_at=rec.played_at,
        result=rec.result,
        score_for=rec.score_for,
        score_against=rec.score_against,
        is_mvp=rec.is_mvp,
        arena_name="",
        duration_seconds=0,
        went_overtime=False,
        overtime_seconds=0,
        ended_early=False,
        mmr_before=rec.mmr_before,
        mmr_after=rec.mmr_after,
        mmr_delta=rec.mmr_delta,
        has_telemetry=False,
        score=0,
        goals=0,
        assists=0,
        saves=0,
        shots=0,
        demos=0,
        touches=0,
        car_touches=0,
        goals_timeline=(),
        medals=(),
        teammates=tuple(teammates),
        opponents=tuple(opponents),
    )
