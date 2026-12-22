"""Pure data aggregation and analytics for the RocketStats Desktop Dashboard."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from src.database import TrackerDatabase
from src.models import PLAYLIST_DISPLAY_ORDER, PLAYLISTS, MatchRecord
from src.rank_thresholds import (
    RANK_BRONZE_I,
    RANK_SUPERSONIC_LEGEND,
    RankProgress,
    compute_rank_progress,
    infer_tier_division,
    load_playlist_thresholds,
    resolve_threshold_playlist_id,
    tier_name,
)


@dataclass(frozen=True)
class MmrHistoryPoint:
    """Single chronological MMR sample for the historical chart."""

    timestamp: datetime
    mmr: int
    tier: int
    division: int
    delta: int | None = None
    result: str | None = None
    source: str = "history"


@dataclass(frozen=True)
class PeriodSummary:
    """Aggregated MMR delta & W/L stats for a rolling period (day / week / month)."""

    label: str
    days: int
    net_delta: int
    wins: int
    losses: int
    mvps: int
    has_data: bool

    @property
    def total_matches(self) -> int:
        return self.wins + self.losses

    @property
    def winrate(self) -> float | None:
        if self.total_matches <= 0:
            return None
        return (self.wins / self.total_matches) * 100.0


@dataclass(frozen=True)
class DayActivity:
    """Summary of all matches played on a specific local calendar date."""

    day: date
    matches: int
    wins: int
    losses: int
    mvps: int
    net_delta: int
    end_mmr: int | None


@dataclass(frozen=True)
class RankBand:
    """MMR band for a competitive tier (used to draw rank-guided horizontal lines on chart)."""

    tier: int
    name: str
    min_mmr: int
    max_mmr: int
    division_thresholds: tuple[tuple[int, int], ...] = ()


@dataclass(frozen=True)
class PlaylistSummaryBadge:
    """Compact playlist summary shown on the top selector tabs."""

    playlist_id: int
    short_name: str
    display_name: str
    latest_mmr: int | None
    tier: int | None
    total_matches: int


@dataclass(frozen=True)
class DashboardDataset:
    """Full dataset rendered by the RocketStats Desktop Dashboard for one playlist."""

    playlist_id: int
    short_name: str
    display_name: str
    latest_mmr: int | None
    latest_mmr_at: datetime | None
    peak_mmr: int | None
    rank_progress: RankProgress | None
    total_wins: int
    total_losses: int
    total_mvps: int
    period_day: PeriodSummary
    period_week: PeriodSummary
    period_month: PeriodSummary
    history_points: list[MmrHistoryPoint]
    day_activities: dict[date, DayActivity]
    matches_newest_first: list[MatchRecord]
    rank_bands: list[RankBand]
    playlist_badges: list[PlaylistSummaryBadge]


def _to_local_date(dt: datetime) -> date:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone().date()


def get_playlist_rank_bands(playlist_id: int) -> list[RankBand]:
    """Build contiguous per-tier `(tier, name, min_mmr, max_mmr, division_thresholds)` bands."""
    tables = load_playlist_thresholds()
    resolved = resolve_threshold_playlist_id(playlist_id)
    rows = tables.get(resolved) or tables.get(11) or ()
    by_tier: dict[int, tuple[int, int]] = {}
    divs_by_tier: dict[int, list[tuple[int, int]]] = {}
    for tier, div, lo, hi in rows:
        if tier < RANK_BRONZE_I or tier > RANK_SUPERSONIC_LEGEND:
            continue
        if tier not in by_tier:
            by_tier[tier] = (lo, hi)
            divs_by_tier[tier] = []
        else:
            prev_lo, prev_hi = by_tier[tier]
            by_tier[tier] = (min(prev_lo, lo), max(prev_hi, hi))
        if div > 0 and tier < RANK_SUPERSONIC_LEGEND:
            divs_by_tier[tier].append((div, lo))

    bands: list[RankBand] = []
    for tier in sorted(by_tier.keys()):
        lo, hi = by_tier[tier]
        div_marks = tuple(sorted(divs_by_tier.get(tier, []), key=lambda item: item[0]))
        bands.append(
            RankBand(
                tier=tier,
                name=tier_name(tier),
                min_mmr=lo,
                max_mmr=hi,
                division_thresholds=div_marks,
            )
        )
    return bands


def _build_history_series(
    playlist_id: int,
    raw_history: list[dict[str, object]],
    matches: list[MatchRecord],
) -> list[MmrHistoryPoint]:
    """Merge `mmr_history` snapshots and reconciled matches into a clean, noise-free timeline."""
    merged: list[tuple[datetime, int, int | None, str | None, str, int]] = []

    for idx, snap in enumerate(raw_history):
        ts = snap["recorded_at"]
        mmr = int(snap["mmr"])  # type: ignore[arg-type]
        src = str(snap.get("source") or "history")
        assert isinstance(ts, datetime)
        merged.append((ts, mmr, None, None, src, idx))

    offset = len(raw_history) + 1
    for idx, match in enumerate(matches):
        if match.mmr_after is not None:
            merged.append(
                (
                    match.played_at,
                    match.mmr_after,
                    match.mmr_delta,
                    match.result,
                    "match",
                    offset + idx,
                )
            )
        elif match.mmr_before is not None and not raw_history:
            merged.append(
                (
                    match.played_at,
                    match.mmr_before,
                    None,
                    None,
                    "match_before",
                    offset + idx,
                )
            )

    merged.sort(key=lambda item: (item[0], item[5]))

    points: list[MmrHistoryPoint] = []
    for ts, mmr, delta, result, src, _order in merged:
        # Collapse back-to-back duplicate MMR snapshots (e.g. startup init + OCR same MMR)
        # while keeping match points that carry result/delta metadata.
        if points:
            prev = points[-1]
            same_mmr = prev.mmr == mmr
            close_in_time = abs((ts - prev.timestamp).total_seconds()) <= 90.0
            if same_mmr:
                if src == "match" and prev.source != "match" and close_in_time:
                    tier, div = infer_tier_division(playlist_id, mmr)
                    points[-1] = MmrHistoryPoint(
                        timestamp=ts,
                        mmr=mmr,
                        tier=tier,
                        division=div,
                        delta=delta,
                        result=result,
                        source=src,
                    )
                    continue
                if src != "match":
                    # Avoid flat redundant startup/log snapshots at the exact same MMR.
                    continue

        tier, div = infer_tier_division(playlist_id, mmr)
        points.append(
            MmrHistoryPoint(
                timestamp=ts,
                mmr=mmr,
                tier=tier,
                division=div,
                delta=delta,
                result=result,
                source=src,
            )
        )

    if len(points) >= 3:
        cleaned: list[MmrHistoryPoint] = [points[0]]
        for idx in range(1, len(points) - 1):
            cur = points[idx]
            prev = cleaned[-1]
            nxt = points[idx + 1]
            if (
                cur.source != "match"
                and abs(prev.mmr - nxt.mmr) <= 120
                and abs(cur.mmr - prev.mmr) >= 250
                and abs(cur.mmr - nxt.mmr) >= 250
            ):
                # Drop isolated single-sample OCR/log glitches that would squash the Y-axis.
                continue
            cleaned.append(cur)
        cleaned.append(points[-1])
        return cleaned

    return points


def _compute_period_summary(
    *,
    label: str,
    days: int,
    now_utc: datetime,
    matches: list[MatchRecord],
    history_points: list[MmrHistoryPoint],
) -> PeriodSummary:
    cutoff = now_utc - timedelta(days=days)
    in_window_matches = [m for m in matches if m.played_at >= cutoff]

    wins = sum(1 for m in in_window_matches if m.result == "W")
    losses = sum(1 for m in in_window_matches if m.result == "L")
    mvps = sum(1 for m in in_window_matches if m.is_mvp)

    reconciled_deltas = [
        m.mmr_delta
        for m in in_window_matches
        if m.status == "reconciled" and m.mmr_delta is not None
    ]

    if reconciled_deltas:
        net_delta = sum(reconciled_deltas)
        has_data = True
    else:
        # Fallback to MMR history delta across the window if snapshots exist without matches.
        in_window_pts = [p for p in history_points if p.timestamp >= cutoff]
        before_pts = [p for p in history_points if p.timestamp < cutoff]
        if in_window_pts:
            baseline = before_pts[-1].mmr if before_pts else in_window_pts[0].mmr
            net_delta = in_window_pts[-1].mmr - baseline
            has_data = bool(in_window_matches) or (len(in_window_pts) >= 2) or bool(before_pts)
        else:
            net_delta = 0
            has_data = bool(in_window_matches)

    return PeriodSummary(
        label=label,
        days=days,
        net_delta=net_delta,
        wins=wins,
        losses=losses,
        mvps=mvps,
        has_data=has_data,
    )


def _compute_day_activities(matches: list[MatchRecord]) -> dict[date, DayActivity]:
    grouped: dict[date, list[MatchRecord]] = {}
    for m in matches:
        day = _to_local_date(m.played_at)
        grouped.setdefault(day, []).append(m)

    out: dict[date, DayActivity] = {}
    for day, day_matches in grouped.items():
        wins = sum(1 for m in day_matches if m.result == "W")
        losses = sum(1 for m in day_matches if m.result == "L")
        mvps = sum(1 for m in day_matches if m.is_mvp)
        net_delta = sum(
            m.mmr_delta
            for m in day_matches
            if m.status == "reconciled" and m.mmr_delta is not None
        )
        end_mmr = None
        for m in reversed(day_matches):
            if m.mmr_after is not None:
                end_mmr = m.mmr_after
                break
        out[day] = DayActivity(
            day=day,
            matches=len(day_matches),
            wins=wins,
            losses=losses,
            mvps=mvps,
            net_delta=net_delta,
            end_mmr=end_mmr,
        )
    return out


def build_dashboard_dataset(
    db: TrackerDatabase,
    playlist_id: int,
    *,
    now: datetime | None = None,
) -> DashboardDataset:
    """Load and compute all dashboard metrics, chart points, and calendar data from SQLite."""
    now_utc = (
        now.astimezone(timezone.utc)
        if now is not None and now.tzinfo is not None
        else (now.replace(tzinfo=timezone.utc) if now is not None else datetime.now(timezone.utc))
    )

    badges: list[PlaylistSummaryBadge] = []
    for pid in PLAYLIST_DISPLAY_ORDER:
        info = PLAYLISTS[pid]
        pl_hist = db.get_mmr_history(playlist_id=pid)
        pl_matches = db.get_all_matches(playlist_id=pid)
        latest_val: int | None = None
        latest_ts: datetime | None = None
        if pl_hist:
            latest_val = int(pl_hist[-1]["mmr"])  # type: ignore[arg-type]
            latest_ts = pl_hist[-1]["recorded_at"]  # type: ignore[assignment]
        for m in reversed(pl_matches):
            if m.mmr_after is not None:
                if latest_ts is None or m.played_at >= latest_ts:
                    latest_val = m.mmr_after
                    latest_ts = m.played_at
                break
        pl_tier = infer_tier_division(pid, latest_val)[0] if latest_val is not None else None
        badges.append(
            PlaylistSummaryBadge(
                playlist_id=pid,
                short_name=info.short_name,
                display_name=info.display_name,
                latest_mmr=latest_val,
                tier=pl_tier,
                total_matches=len(pl_matches),
            )
        )

    pid = playlist_id if playlist_id in PLAYLISTS else 11
    pl_info = PLAYLISTS[pid]
    raw_history = db.get_mmr_history(playlist_id=pid)
    matches_asc = db.get_all_matches(playlist_id=pid)
    history_points = _build_history_series(pid, raw_history, matches_asc)

    # Latest recorded MMR & timestamp across both mmr_history and reconciled matches
    latest_mmr: int | None = None
    latest_mmr_at: datetime | None = None
    if raw_history:
        latest_mmr = int(raw_history[-1]["mmr"])  # type: ignore[arg-type]
        latest_mmr_at = raw_history[-1]["recorded_at"]  # type: ignore[assignment]
    for m in reversed(matches_asc):
        if m.mmr_after is not None:
            if latest_mmr_at is None or m.played_at >= latest_mmr_at:
                latest_mmr = m.mmr_after
                latest_mmr_at = m.played_at
            break

    peak_candidates = [p.mmr for p in history_points]
    if latest_mmr is not None:
        peak_candidates.append(latest_mmr)
    peak_mmr = max(peak_candidates) if peak_candidates else None

    rank_progress = (
        compute_rank_progress(pid, latest_mmr) if latest_mmr is not None else None
    )

    total_wins = sum(1 for m in matches_asc if m.result == "W")
    total_losses = sum(1 for m in matches_asc if m.result == "L")
    total_mvps = sum(1 for m in matches_asc if m.is_mvp)

    period_day = _compute_period_summary(
        label="Último día",
        days=1,
        now_utc=now_utc,
        matches=matches_asc,
        history_points=history_points,
    )
    period_week = _compute_period_summary(
        label="Última semana",
        days=7,
        now_utc=now_utc,
        matches=matches_asc,
        history_points=history_points,
    )
    period_month = _compute_period_summary(
        label="Último mes",
        days=30,
        now_utc=now_utc,
        matches=matches_asc,
        history_points=history_points,
    )

    return DashboardDataset(
        playlist_id=pid,
        short_name=pl_info.short_name,
        display_name=pl_info.display_name,
        latest_mmr=latest_mmr,
        latest_mmr_at=latest_mmr_at,
        peak_mmr=peak_mmr,
        rank_progress=rank_progress,
        total_wins=total_wins,
        total_losses=total_losses,
        total_mvps=total_mvps,
        period_day=period_day,
        period_week=period_week,
        period_month=period_month,
        history_points=history_points,
        day_activities=_compute_day_activities(matches_asc),
        matches_newest_first=list(reversed(matches_asc)),
        rank_bands=get_playlist_rank_bands(pid),
        playlist_badges=badges,
    )
