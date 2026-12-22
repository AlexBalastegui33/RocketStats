"""Utility to update `assets/ranks/thresholds.json` from official Tracker Network data.

Supported input sources (no Cloudflare/anti-bot bypass):
1. Official TRN Developers API key (`--trn-api-key` or `TRN_API_KEY` env var):
       python tools/update_thresholds.py --fetch-api --playlists 11 13 10
2. Local file exported from your own browser (saved HTML, TRN JSON, or copy-pasted
   table text from `rocketleague.tracker.network/rocket-league/distribution?playlist=11`):
       python tools/update_thresholds.py --playlist 11 --from-file tabla_2v2.txt

Automatically formats `assets/ranks/thresholds.json` in human-readable layout and
syncs `dist/RocketStats/assets/ranks/thresholds.json` if present.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import urllib.error
import urllib.request
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_THRESHOLDS_PATH = PROJECT_ROOT / "assets" / "ranks" / "thresholds.json"
DIST_THRESHOLDS_PATH = (
    PROJECT_ROOT / "dist" / "RocketStats" / "assets" / "ranks" / "thresholds.json"
)

PLAYLIST_NAMES: dict[int, str] = {
    10: "Ranked Duel (1v1)",
    11: "Ranked Doubles (2v2)",
    13: "Ranked Standard (3v3)",
    27: "Hoops",
    28: "Rumble",
    29: "Dropshot",
    30: "Snow Day",
    34: "Tournaments",
    61: "Ranked Quads (4v4)",
    63: "Ranked Heatseeker",
}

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

TIER_NAME_TO_ID: dict[str, int] = {
    name.lower(): idx for idx, name in enumerate(TIER_NAMES) if idx > 0
}
DIV_ROMANS: tuple[str, ...] = ("I", "II", "III", "IV")

# Matches MMR ranges like "1,368 - 1,397", "-100 — 112", or single "1,862+"
_RANGE_RE = re.compile(
    r"(?P<lo>-?\d{1,4}(?:,\d{3})?)\s*(?:[-–—]\s*(?P<hi>-?\d{1,4}(?:,\d{3})?)|(?P<plus>\+))"
)
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_TRN_TABLE_RE = re.compile(
    r"<table\b[^>]*class=[\"'][^\"']*trn-table[^\"']*[\"'][^>]*>.*?<tbody\b[^>]*>(.*?)</tbody>",
    re.S | re.I,
)
_TR_RE = re.compile(r"<tr\b[^>]*>(.*?)</tr>", re.S | re.I)
_TD_RE = re.compile(r"<td\b[^>]*>(.*?)</td>", re.S | re.I)
_TIER_NAME_DIV_RE = re.compile(
    r"<div\b[^>]*class=[\"'][^\"']*\bname\b[^\"']*[\"'][^>]*>(.*?)</div>",
    re.S | re.I,
)
_DROPDOWN_SELECTED_RE = re.compile(
    r"class=[\"']dropdown__selected[\"'].*?class=[\"']label[^\"']*[\"'][^>]*>(.*?)</span>",
    re.S | re.I,
)
_SAVED_URL_PLAYLIST_RE = re.compile(r"distribution\?playlist=(\d+)", re.I)

_PLAYLIST_LABEL_TO_ID: dict[str, int] = {
    "ranked duel 1v1": 10,
    "ranked duel (1v1)": 10,
    "ranked doubles 2v2": 11,
    "ranked doubles (2v2)": 11,
    "ranked standard 3v3": 13,
    "ranked standard (3v3)": 13,
    "hoops": 27,
    "rumble": 28,
    "dropshot": 29,
    "snowday": 30,
    "snow day": 30,
    "tournament matches": 34,
    "tournaments": 34,
    "ranked 4v4 quads": 61,
    "ranked quads 4v4": 61,
    "ranked quads (4v4)": 61,
    "quads": 61,
    "ranked heatseeker": 63,
    "heatseeker": 63,
    "heatseeker doubles": 63,
}


def detect_playlist_from_html(raw_html: str) -> int | None:
    """Detect playlist ID from RLTracker's selected dropdown label or saved URL comment."""
    m_sel = _DROPDOWN_SELECTED_RE.search(raw_html)
    if m_sel:
        label = _HTML_TAG_RE.sub("", m_sel.group(1)).strip().lower()
        if label in _PLAYLIST_LABEL_TO_ID:
            return _PLAYLIST_LABEL_TO_ID[label]
    m_url = _SAVED_URL_PLAYLIST_RE.search(raw_html)
    if m_url:
        return int(m_url.group(1))
    return None


def _parse_trn_html_table(raw_html: str) -> list[dict[str, object]] | None:
    """Parse RLTracker's rendered `<table class="trn-table">` preserving exact Div I–IV columns."""
    m_table = _TRN_TABLE_RE.search(raw_html)
    if not m_table:
        return None
    tbody = m_table.group(1)

    by_tier: dict[int, dict[str, dict[str, int]]] = {}
    for row_html in _TR_RE.findall(tbody):
        cells = _TD_RE.findall(row_html)
        if len(cells) < 2:
            continue

        m_name = _TIER_NAME_DIV_RE.search(cells[0])
        raw_name = m_name.group(1) if m_name else _HTML_TAG_RE.sub(" ", cells[0])
        tier_label = " ".join(raw_name.replace("&nbsp;", " ").split()).lower()
        tier_id = TIER_NAME_TO_ID.get(tier_label)
        if tier_id is None:
            continue

        max_divs = 1 if tier_id == 22 else 4
        divs: dict[str, dict[str, int]] = {}
        for div_idx, cell_html in enumerate(cells[1 : 1 + max_divs]):
            cell_txt = _HTML_TAG_RE.sub(" ", cell_html).replace("&nbsp;", " ").strip()
            rm = _RANGE_RE.search(cell_txt)
            if rm:
                lo = _parse_int(rm.group("lo"))
                hi = _parse_int(rm.group("hi")) if rm.group("hi") else lo + 200
                divs[DIV_ROMANS[div_idx]] = {"min": lo, "max": hi}
        by_tier[tier_id] = divs

    if len(by_tier) < 10:
        return None

    return [
        {"tier": t, "name": TIER_NAMES[t], "divisions": by_tier[t]}
        for t in sorted(by_tier.keys())
    ]


def _parse_int(raw: str) -> int:
    return int(raw.replace(",", "").strip())


def parse_trn_distribution_json(payload: dict[str, object]) -> list[dict[str, object]]:
    """Parse official TRN distribution JSON (`data.data` entries) into structured rank rows."""
    data_obj = payload.get("data", payload)
    entries = data_obj.get("data") if isinstance(data_obj, dict) else None
    if not isinstance(entries, list):
        raise ValueError("JSON sin lista `data.data` de distribución de rangos.")

    by_tier: dict[int, dict[str, dict[str, int]]] = {}
    for item in entries:
        if not isinstance(item, dict):
            continue
        tier = int(item.get("tier", 0))
        if tier < 1 or tier >= len(TIER_NAMES):
            continue
        div_idx = int(item.get("division", 0))
        if div_idx < 0 or div_idx > 3:
            continue
        lo = int(item["minMMR"])
        hi = int(item["maxMMR"])
        by_tier.setdefault(tier, {})[DIV_ROMANS[div_idx]] = {"min": lo, "max": hi}

    if not by_tier:
        raise ValueError("No se encontraron filas de rangos válidas en el JSON.")

    return [
        {"tier": t, "name": TIER_NAMES[t], "divisions": by_tier[t]}
        for t in sorted(by_tier.keys())
    ]


def parse_distribution_text_or_html(raw_text: str) -> list[dict[str, object]]:
    """Parse either saved HTML or copy-pasted text from RLTracker's distribution page.

    Prioritizes RLTracker's rendered `<table class="trn-table">` (which reflects the
    currently selected playlist and preserves exact Division I–IV columns even when
    individual cells are `—`), then embedded TRN API JSON, then plain text.
    """
    html_rows = _parse_trn_html_table(raw_text)
    if html_rows is not None:
        return html_rows

    # If the saved file contains an embedded TRN API JSON blob with `"data": [..."minMMR"...]`,
    # parse it directly.
    if '"minMMR"' in raw_text:
        m = re.search(r'"data"\s*:\s*(\[\s*\{[^\]]*"minMMR"[^\]]*\])', raw_text, re.S)
        if m:
            try:
                entries = json.loads(m.group(1))
                return parse_trn_distribution_json({"data": {"data": entries}})
            except (json.JSONDecodeError, ValueError):
                pass

    cleaned = _HTML_TAG_RE.sub("\n", raw_text)
    cleaned = cleaned.replace("&nbsp;", " ").replace("\u00a0", " ")
    lines = [ln.strip() for ln in cleaned.splitlines() if ln.strip()]

    by_tier: dict[int, dict[str, dict[str, int]]] = {}
    current_tier: int | None = None
    collected_ranges: list[tuple[int, int]] = []

    def _flush() -> None:
        nonlocal current_tier, collected_ranges
        if current_tier is None or not collected_ranges:
            current_tier = None
            collected_ranges = []
            return
        max_divs = 1 if current_tier == 22 else 4
        divs: dict[str, dict[str, int]] = {}
        for idx, (lo, hi) in enumerate(collected_ranges[:max_divs]):
            divs[DIV_ROMANS[idx]] = {"min": lo, "max": hi}
        if divs:
            by_tier[current_tier] = divs
        current_tier = None
        collected_ranges = []

    # Match longer tier names first ("Grand Champion III" before "Champion III" / "Champion I").
    ordered_names = sorted(TIER_NAME_TO_ID.items(), key=lambda kv: len(kv[0]), reverse=True)

    for line in lines:
        low = line.lower()
        matched_tier: int | None = None
        for name_low, tid in ordered_names:
            if low == name_low or low.startswith(name_low + " ") or low.startswith(name_low + "\t"):
                matched_tier = tid
                break

        if matched_tier is not None:
            _flush()
            current_tier = matched_tier
            # Also check if ranges are on the exact same line (tab-separated copy-paste)
            for rm in _RANGE_RE.finditer(line):
                lo = _parse_int(rm.group("lo"))
                hi = _parse_int(rm.group("hi")) if rm.group("hi") else lo + 200
                collected_ranges.append((lo, hi))
            continue

        if current_tier is not None:
            for rm in _RANGE_RE.finditer(line):
                lo = _parse_int(rm.group("lo"))
                hi = _parse_int(rm.group("hi")) if rm.group("hi") else lo + 200
                collected_ranges.append((lo, hi))

    _flush()

    if len(by_tier) < 10:
        raise ValueError(
            f"Solo se detectaron {len(by_tier)} rangos. Asegúrate de copiar la tabla completa "
            "desde https://rocketleague.tracker.network/rocket-league/distribution"
        )

    return [
        {"tier": t, "name": TIER_NAMES[t], "divisions": by_tier[t]}
        for t in sorted(by_tier.keys())
    ]


def fetch_playlist_from_trn_api(
    playlist_id: int,
    api_key: str,
    *,
    timeout: float = 15.0,
) -> list[dict[str, object]]:
    """Fetch official distribution JSON using a TRN Developers API key."""
    url = f"https://api.tracker.gg/api/v1/rocket-league/distribution?playlist={playlist_id}"
    req = urllib.request.Request(
        url,
        headers={
            "TRN-Api-Key": api_key.strip(),
            "Accept": "application/json",
            "User-Agent": "RocketStats-ThresholdsUpdater/1.0",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 403:
            raise RuntimeError(
                "HTTP 403 de Tracker Network (Cloudflare / clave API requerida). "
                "Usa --trn-api-key con una clave oficial de https://tracker.gg/developers "
                "o importa el archivo guardado desde tu navegador con --from-file."
            ) from exc
        raise RuntimeError(f"Error HTTP {exc.code} consultando playlist {playlist_id}.") from exc
    return parse_trn_distribution_json(payload)


def format_thresholds_json(data: dict[str, dict[str, object]]) -> str:
    """Render thresholds dict into clean, human-editable JSON."""
    preferred_order = ["11", "13", "10", "34", "27", "28", "29", "30", "63", "61"]
    pids = [p for p in preferred_order if p in data] + [
        p for p in sorted(data.keys(), key=int) if p not in preferred_order
    ]

    lines = ["{"]
    for pi, pid in enumerate(pids):
        pl = data[pid]
        lines.append(f'  "{pid}": {{')
        lines.append(f'    "name": "{pl["name"]}",')
        lines.append('    "ranks": [')
        ranks = pl["ranks"]
        assert isinstance(ranks, list)
        for ri, rank in enumerate(ranks):
            lines.append("      {")
            lines.append(f'        "tier": {rank["tier"]},')
            lines.append(f'        "name": "{rank["name"]}",')
            lines.append('        "divisions": {')
            divs = list(rank["divisions"].items())
            for di, (dname, bounds) in enumerate(divs):
                comma = "," if di < len(divs) - 1 else ""
                lines.append(
                    f'          "{dname}": {{"min": {bounds["min"]}, "max": {bounds["max"]}}}{comma}'
                )
            lines.append("        }")
            rcomma = "," if ri < len(ranks) - 1 else ""
            lines.append(f"      }}{rcomma}")
        lines.append("    ]")
        pcomma = "," if pi < len(pids) - 1 else ""
        lines.append(f"  }}{pcomma}")
    lines.append("}")
    return "\n".join(lines) + "\n"


def _merge_playlist_ranks(
    existing_ranks: list[dict[str, object]] | None,
    new_ranks: list[dict[str, object]],
) -> tuple[list[dict[str, object]], list[str]]:
    """Replace populated divisions with fresh values while keeping fallbacks for empty `—` cells."""
    old_by_tier: dict[int, dict[str, dict[str, int]]] = {}
    if isinstance(existing_ranks, list):
        for item in existing_ranks:
            if isinstance(item, dict) and isinstance(item.get("divisions"), dict):
                old_by_tier[int(item["tier"])] = dict(item["divisions"])

    new_by_tier: dict[int, dict[str, dict[str, int]]] = {}
    for item in new_ranks:
        if isinstance(item, dict) and isinstance(item.get("divisions"), dict):
            new_by_tier[int(item["tier"])] = dict(item["divisions"])

    merged: list[dict[str, object]] = []
    kept_fallbacks: list[str] = []
    all_tiers = sorted(set(old_by_tier.keys()) | set(new_by_tier.keys()))
    for tier in all_tiers:
        if tier < 1 or tier >= len(TIER_NAMES):
            continue
        expected_divs = ("I",) if tier == 22 else DIV_ROMANS
        old_divs = old_by_tier.get(tier, {})
        new_divs = new_by_tier.get(tier, {})
        final_divs: dict[str, dict[str, int]] = {}
        for d in expected_divs:
            if d in new_divs:
                final_divs[d] = new_divs[d]
            elif d in old_divs:
                final_divs[d] = old_divs[d]
                kept_fallbacks.append(f"{TIER_NAMES[tier]} Div {d}")
        if final_divs:
            merged.append({"tier": tier, "name": TIER_NAMES[tier], "divisions": final_divs})
    return merged, kept_fallbacks


def update_thresholds_file(
    updates: dict[int, list[dict[str, object]]],
    *,
    target_path: Path = DEFAULT_THRESHOLDS_PATH,
    sync_dist: bool = True,
) -> Path:
    """Merge updated playlists into `thresholds.json` and optionally sync `dist/`."""
    existing: dict[str, dict[str, object]] = {}
    if target_path.is_file():
        raw = json.loads(target_path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            existing = raw

    for pid, ranks in updates.items():
        prev_pl = existing.get(str(pid))
        prev_ranks = prev_pl.get("ranks") if isinstance(prev_pl, dict) else None
        merged_ranks, fallbacks = _merge_playlist_ranks(prev_ranks, ranks)
        if fallbacks:
            print(
                f"[INFO] Playlist {pid}: celdas vacías ('—') conservaron fallback previo: "
                + ", ".join(fallbacks)
            )
        existing[str(pid)] = {
            "name": PLAYLIST_NAMES.get(pid, f"Playlist {pid}"),
            "ranks": merged_ranks,
        }

    target_path.parent.mkdir(parents=True, exist_ok=True)
    rendered = format_thresholds_json(existing)
    target_path.write_text(rendered, encoding="utf-8")

    if sync_dist and DIST_THRESHOLDS_PATH.parent.is_dir():
        shutil.copy2(target_path, DIST_THRESHOLDS_PATH)

    return target_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Actualiza assets/ranks/thresholds.json desde TRN API oficial o archivo local."
    )
    parser.add_argument(
        "--fetch-api",
        action="store_true",
        help="Descarga las tablas usando la API oficial de TRN Developers (requiere TRN_API_KEY).",
    )
    parser.add_argument(
        "--trn-api-key",
        default=os.environ.get("TRN_API_KEY", ""),
        help="Clave oficial TRN-Api-Key (o variable de entorno TRN_API_KEY).",
    )
    parser.add_argument(
        "--playlists",
        type=int,
        nargs="+",
        default=[11, 13, 10],
        help="Playlists a consultar con --fetch-api (por defecto: 11 13 10).",
    )
    parser.add_argument(
        "--playlist",
        type=int,
        default=None,
        help="ID de playlist al importar desde --from-file (10=1v1, 11=2v2, 13=3v3).",
    )
    parser.add_argument(
        "--from-file",
        type=Path,
        default=None,
        help="Ruta a archivo JSON, HTML guardado o texto copiado desde RLTracker en tu navegador.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_THRESHOLDS_PATH,
        help="Ruta destino de thresholds.json.",
    )
    args = parser.parse_args(argv)

    updates: dict[int, list[dict[str, object]]] = {}

    if args.from_file is not None:
        content = args.from_file.read_text(encoding="utf-8", errors="replace")
        pid = args.playlist if args.playlist is not None else detect_playlist_from_html(content)
        if pid is None:
            print("Error: debes indicar --playlist (ej. --playlist 11 para 2v2).", file=sys.stderr)
            return 2
        stripped = content.lstrip()
        if stripped.startswith("{"):
            ranks = parse_trn_distribution_json(json.loads(content))
        else:
            ranks = parse_distribution_text_or_html(content)
        updates[pid] = ranks
        populated = sum(len(r["divisions"]) for r in ranks)
        print(
            f"[OK] Playlist {pid} ({PLAYLIST_NAMES.get(pid, pid)}): "
            f"{len(ranks)} rangos ({populated} divisiones) importados desde {args.from_file}"
        )
    elif args.fetch_api:
        if not args.trn_api_key.strip():
            print(
                "Error: --fetch-api requiere --trn-api-key o variable TRN_API_KEY "
                "(solicítala gratis en https://tracker.gg/developers).",
                file=sys.stderr,
            )
            return 2
        for pid in args.playlists:
            ranks = fetch_playlist_from_trn_api(pid, args.trn_api_key)
            updates[pid] = ranks
            print(f"[OK] Playlist {pid}: {len(ranks)} rangos descargados vía TRN API")
    else:
        parser.print_help()
        return 1

    out = update_thresholds_file(updates, target_path=args.output)
    print(f"[OK] Guardado y formateado en: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
