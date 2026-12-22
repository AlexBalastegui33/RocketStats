"""Rocket League rank & division MMR threshold lookup (Tracker Network distribution)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from src.config import PROJECT_ROOT, default_app_data_dir

RANK_UNRANKED = 0
RANK_BRONZE_I = 1
RANK_SUPERSONIC_LEGEND = 22

TIER_NAMES: tuple[str, ...] = (
    "Unranked",
    "Bronze I",
    "Bronze II",
    "Bronze III",
    "Silver I",
    "Silver II",
    "Silver III",
    "Gold I",
    "Gold II",
    "Gold III",
    "Platinum I",
    "Platinum II",
    "Platinum III",
    "Diamond I",
    "Diamond II",
    "Diamond III",
    "Champion I",
    "Champion II",
    "Champion III",
    "Grand Champion I",
    "Grand Champion II",
    "Grand Champion III",
    "Supersonic Legend",
)

DIV_ROMAN: tuple[str, ...] = ("I", "II", "III", "IV")


@dataclass(frozen=True)
class RankProgress:
    """Current rank/division together with promotion and demotion MMR targets."""

    playlist_id: int
    current_mmr: int
    current_tier: int
    current_div: int
    current_div_label: str
    next_tier: int
    next_div: int
    next_div_label: str
    next_mmr: int
    delta_up: int
    prev_tier: int
    prev_div: int
    prev_div_label: str
    prev_mmr: int
    delta_down: int
    progress_ratio: float


# Muted, dark-mode-safe RGB accents per Rocket League rank family
_RANK_FAMILY_RGB: tuple[tuple[int, int, int], ...] = (
    (148, 163, 184),  # 0: Unranked (neutral slate)
    (184, 122, 74),   # 1..3: Bronze
    (166, 180, 198),  # 4..6: Silver
    (216, 174, 72),   # 7..9: Gold
    (64, 192, 206),   # 10..12: Platinum
    (76, 148, 244),   # 13..15: Diamond
    (168, 108, 242),  # 16..18: Champion
    (226, 78, 98),    # 19..21: Grand Champion
    (226, 232, 244),  # 22: Supersonic Legend
)


def rank_tint_rgb(tier: int) -> tuple[int, int, int]:
    """Return a muted RGB tuple representing the Rocket League rank family."""
    if tier <= 0:
        return _RANK_FAMILY_RGB[0]
    if tier <= 3:
        return _RANK_FAMILY_RGB[1]
    if tier <= 6:
        return _RANK_FAMILY_RGB[2]
    if tier <= 9:
        return _RANK_FAMILY_RGB[3]
    if tier <= 12:
        return _RANK_FAMILY_RGB[4]
    if tier <= 15:
        return _RANK_FAMILY_RGB[5]
    if tier <= 18:
        return _RANK_FAMILY_RGB[6]
    if tier <= 21:
        return _RANK_FAMILY_RGB[7]
    return _RANK_FAMILY_RGB[8]


def tier_name(tier: int) -> str:
    if 0 <= tier < len(TIER_NAMES):
        return TIER_NAMES[tier]
    return f"Tier {tier}"


def division_label(tier: int, division: int) -> str:
    """Return compact label like `DIV III`, `SSL`, or empty string for Unranked."""
    if tier <= RANK_UNRANKED:
        return ""
    if tier >= RANK_SUPERSONIC_LEGEND:
        return "SSL"
    clamped = max(0, min(3, division))
    return f"DIV {DIV_ROMAN[clamped]}"


def resolve_ranks_asset_dir() -> Path:
    """Locate `assets/ranks` in packaged `dist/` first, falling back to project source."""
    for base in (default_app_data_dir(), PROJECT_ROOT):
        cand = base / "assets" / "ranks"
        if cand.is_dir():
            return cand
    return PROJECT_ROOT / "assets" / "ranks"


def resolve_rank_icon_path(tier: int) -> Path:
    """Return path to `assets/ranks/<tier>.png`."""
    clamped = max(0, min(RANK_SUPERSONIC_LEGEND, int(tier)))
    return resolve_ranks_asset_dir() / f"{clamped}.png"


@lru_cache(maxsize=1)
def load_playlist_thresholds() -> dict[int, tuple[tuple[int, int, int, int], ...]]:
    """Load `(tier, div, min_mmr, max_mmr)` tables per playlist from `assets/ranks/thresholds.json`."""
    path = resolve_ranks_asset_dir() / "thresholds.json"
    if not path.is_file():
        return {}
    raw = json.loads(path.read_text(encoding="utf-8"))
    roman_to_idx = {r: idx for idx, r in enumerate(DIV_ROMAN)}
    out: dict[int, tuple[tuple[int, int, int, int], ...]] = {}
    for pid_str, entry in raw.items():
        pid = int(pid_str)
        rows: list[tuple[int, int, int, int]] = []
        if isinstance(entry, dict) and isinstance(entry.get("ranks"), list):
            for rank in entry["ranks"]:
                if not isinstance(rank, dict):
                    continue
                tier = int(rank["tier"])
                divs = rank.get("divisions")
                if not isinstance(divs, dict):
                    continue
                for div_key, bounds in divs.items():
                    if not isinstance(bounds, dict):
                        continue
                    div_idx = roman_to_idx.get(str(div_key).strip().upper())
                    if div_idx is None:
                        continue
                    rows.append((tier, div_idx, int(bounds["min"]), int(bounds["max"])))
        elif isinstance(entry, list):
            # Backwards-compatible fallback for flat [tier, div, min, max] lists.
            for item in entry:
                if len(item) == 4:
                    rows.append((int(item[0]), int(item[1]), int(item[2]), int(item[3])))
        rows.sort(key=lambda r: (r[0], r[1]))
        out[pid] = tuple(rows)
    return out


# Fallback threshold mapping for newer competitive extra modes when `thresholds.json`
# does not yet contain a dedicated table (Quads 4v4 and Heatseeker follow the Extra Modes scale).
_FALLBACK_THRESHOLD_PLAYLIST: dict[int, int] = {
    61: 27,
    63: 27,
}


def resolve_threshold_playlist_id(playlist_id: int) -> int:
    """Resolve the best available threshold table ID for `playlist_id`."""
    tables = load_playlist_thresholds()
    if playlist_id in tables:
        return playlist_id
    fallback_id = _FALLBACK_THRESHOLD_PLAYLIST.get(playlist_id)
    if fallback_id is not None and fallback_id in tables:
        return fallback_id
    return 11


def _get_rows(playlist_id: int) -> tuple[tuple[int, int, int, int], ...]:
    tables = load_playlist_thresholds()
    resolved = resolve_threshold_playlist_id(playlist_id)
    return tables.get(resolved) or tables.get(11) or ()


def _lookup_entry(playlist_id: int, tier: int, div: int) -> tuple[int, int] | None:
    for r_tier, r_div, min_mmr, max_mmr in _get_rows(playlist_id):
        if r_tier == tier and r_div == div:
            return (min_mmr, max_mmr)
    return None


def infer_tier_division(playlist_id: int, mmr: int) -> tuple[int, int]:
    """Infer `(tier, division_0based)` from MMR for the given competitive playlist."""
    rows = _get_rows(playlist_id)
    if not rows:
        return (RANK_UNRANKED, 0)
    if mmr <= rows[0][2]:
        return (rows[0][0], rows[0][1])

    for r_tier, r_div, min_mmr, max_mmr in rows:
        if min_mmr <= mmr <= max_mmr:
            return (r_tier, r_div)

    best_tier, best_div = rows[0][0], rows[0][1]
    for r_tier, r_div, min_mmr, _max_mmr in rows:
        if mmr >= min_mmr:
            best_tier, best_div = r_tier, r_div
        else:
            break
    return (best_tier, best_div)


def _step_up(tier: int, div: int) -> tuple[int, int]:
    if tier >= RANK_SUPERSONIC_LEGEND:
        return (RANK_SUPERSONIC_LEGEND, 0)
    if div >= 3:
        return (tier + 1, 0)
    return (tier, div + 1)


def _step_down(tier: int, div: int) -> tuple[int, int]:
    if tier <= RANK_BRONZE_I and div <= 0:
        return (RANK_BRONZE_I, 0)
    if tier >= RANK_SUPERSONIC_LEGEND:
        return (RANK_SUPERSONIC_LEGEND - 1, 3)
    if div <= 0:
        return (tier - 1, 3)
    return (tier, div - 1)


def compute_rank_progress(
    playlist_id: int,
    mmr: int,
    *,
    tier: int | None = None,
    division: int | None = None,
) -> RankProgress:
    """Compute next promotion & previous demotion MMR thresholds and slider ratio."""
    pid = resolve_threshold_playlist_id(playlist_id)

    use_explicit = False
    cur_tier = RANK_BRONZE_I
    cur_div = 0
    if (
        tier is not None
        and division is not None
        and RANK_BRONZE_I <= tier <= RANK_SUPERSONIC_LEGEND
    ):
        clean_div = 0 if tier >= RANK_SUPERSONIC_LEGEND else max(0, min(3, division))
        next_t_chk, next_d_chk = _step_up(tier, clean_div)
        prev_t_chk, prev_d_chk = _step_down(tier, clean_div)
        next_bounds = _lookup_entry(pid, next_t_chk, next_d_chk)
        prev_bounds = _lookup_entry(pid, prev_t_chk, prev_d_chk)
        upper_ok = (
            tier >= RANK_SUPERSONIC_LEGEND
            or next_bounds is None
            or mmr < next_bounds[0]
        )
        lower_ok = (
            (tier == RANK_BRONZE_I and clean_div == 0)
            or prev_bounds is None
            or mmr > prev_bounds[1]
        )
        if upper_ok and lower_ok:
            cur_tier, cur_div = tier, clean_div
            use_explicit = True

    if not use_explicit:
        cur_tier, cur_div = infer_tier_division(pid, mmr)

    cur_bounds = _lookup_entry(pid, cur_tier, cur_div) or (mmr - 20, mmr + 20)

    if cur_tier == RANK_BRONZE_I and cur_div == 0:
        prev_tier, prev_div = RANK_BRONZE_I, 0
        next_tier, next_div = RANK_BRONZE_I, 1
        next_entry = _lookup_entry(pid, next_tier, next_div)
        prev_mmr = cur_bounds[0]
        next_mmr = next_entry[0] if next_entry is not None else cur_bounds[1]
    elif cur_tier >= RANK_SUPERSONIC_LEGEND:
        prev_tier, prev_div = RANK_SUPERSONIC_LEGEND - 1, 3
        next_tier, next_div = RANK_SUPERSONIC_LEGEND, 0
        prev_entry = _lookup_entry(pid, prev_tier, prev_div)
        prev_mmr = prev_entry[1] if prev_entry is not None else cur_bounds[0]
        next_mmr = max(cur_bounds[1], mmr + 50)
    else:
        prev_tier, prev_div = _step_down(cur_tier, cur_div)
        next_tier, next_div = _step_up(cur_tier, cur_div)
        prev_entry = _lookup_entry(pid, prev_tier, prev_div)
        next_entry = _lookup_entry(pid, next_tier, next_div)
        prev_mmr = prev_entry[1] if prev_entry is not None else cur_bounds[0]
        next_mmr = next_entry[0] if next_entry is not None else cur_bounds[1]

    if next_mmr <= prev_mmr:
        next_mmr = prev_mmr + 1

    ratio = (mmr - prev_mmr) / float(next_mmr - prev_mmr)
    ratio = max(0.0, min(1.0, ratio))

    return RankProgress(
        playlist_id=pid,
        current_mmr=mmr,
        current_tier=cur_tier,
        current_div=cur_div,
        current_div_label=division_label(cur_tier, cur_div),
        next_tier=next_tier,
        next_div=next_div,
        next_div_label=division_label(next_tier, next_div),
        next_mmr=next_mmr,
        delta_up=max(0, next_mmr - mmr),
        prev_tier=prev_tier,
        prev_div=prev_div,
        prev_div_label=division_label(prev_tier, prev_div),
        prev_mmr=prev_mmr,
        delta_down=max(0, mmr - prev_mmr),
        progress_ratio=ratio,
    )
