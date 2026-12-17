"""Lean EAC-safe post-match scoreboard OCR confirmer (Windows native Windows.Media.Ocr).

Design principles:
- Post-match SCOREBOARD ONLY (never scrapes menus or Competitive playlist cards).
- Requires BOTH a scoreboard table header (`SCOREBOARD`/`SCORE`/`GOALS`/`ASSISTS`/`SAVES`/`SHOTS`)
  AND the local player's display name on the same row.
- Skips capture automatically when Rocket League is not the active foreground window.
- Zero memory reading, zero process handles, zero extra pip dependencies, ~0% CPU during gameplay.
"""

from __future__ import annotations

import ctypes
import json
import os
import queue
import re
import subprocess
import sys
import tempfile
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QGuiApplication, QImage

from src.diagnostics import get_active_log_path, get_logger
from src.models import MatchResult
from src.system.game_watcher import is_rocket_league_title

_SCOREBOARD_HEADERS = (
    "SCOREBOARD",
    "SCORE",
    "GOALS",
    "ASSISTS",
    "SAVES",
    "SHOTS",
    # Spanish / French / German / Portuguese localized clients
    "MARCADOR",
    "PUNTUACIÓN",
    "PUNTUACION",
    "PUNTOS",
    "GOLES",
    "ASISTENCIAS",
    "PARADAS",
    "TIROS",
    "BUTS",
    "ARRÊTS",
    "ARRETS",
    "TORE",
    "SCHÜSSE",
    "GOLS",
    "DEFESAS",
)
_SCORE_COL_HEADERS = (
    "SCORE",
    "PUNTUACIÓN",
    "PUNTUACION",
    "PUNTOS",
    "PUNKTE",
    "PONTUAÇÃO",
    "PONTUACAO",
)
_TEAM_PAIR_HEADERS = (
    ("ORANGE", "BLUE"),
    ("NARANJA", "AZUL"),
)
_MENU_EARLY_EXIT_MARKERS = (
    "SEARCHING",
    "CANCEL SEARCH",
    "UPDATING PING",
    "PLAY OFFLINE",
    "PRIVATE MATCH",
    "TOURNAMENTS",
    "ESTIMATED QUEUE",
    "BUSCANDO",
    "CANCELAR BÚSQUEDA",
    "CANCELAR BUSQUEDA",
    "PARTIDA PRIVADA",
    "TORNEOS",
)

# Tight post-match scoreboard band (21%..87% width, 14%..74% height):
# excludes chat & left post-match menu while keeping generous margin around delta/MMR/stats.
_CROP_X = 0.21
_CROP_Y = 0.14
_CROP_W = 0.66
_CROP_H = 0.60

# Matches "+15 1456.i.", "-16 1429 .i-", "−15 1441", "1456", "+9 1624", etc.
_MMR_WITH_DELTA_RE = re.compile(r"(?P<delta>[+\-\u2212\u2013\u2014]\s*\d{1,2})\s+(?P<mmr>\d{3,4})\b")
_STANDALONE_DELTA_RE = re.compile(r"^\s*(?P<delta>[+\-\u2212\u2013\u2014]\s*\d{1,2})\s*$")
_MMR_ONLY_RE = re.compile(r"\b(?P<mmr>\d{3,4})\b")
_SCORE_VAL_RE = re.compile(r"^(?P<badge>[^0-9A-Za-z\s]{1,3}\s*)?(?P<score>\d{2,4})$")
_INLINE_MVP_SCORE_RE = re.compile(r"(?P<badge>[@*©®★☆◉●○])\s*(?P<score>\d{2,4})\b")

_POWERSHELL_OCR_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$ImgPath = $env:ROCKETSTATS_OCR_IMG
Add-Type -AssemblyName System.Runtime.WindowsRuntime
[void][Windows.Storage.StorageFile,Windows.Storage,ContentType=WindowsRuntime]
[void][Windows.Graphics.Imaging.BitmapDecoder,Windows.Graphics.Imaging,ContentType=WindowsRuntime]
[void][Windows.Media.Ocr.OcrEngine,Windows.Media.Ocr,ContentType=WindowsRuntime]

function Await-WinRT($WinRtTask, $ResultType) {
    $asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
        $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
        $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
    })[0]
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    return $netTask.Result
}

$file = Await-WinRT ([Windows.Storage.StorageFile]::GetFileFromPathAsync($ImgPath)) ([Windows.Storage.StorageFile])
$stream = Await-WinRT ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
$decoder = Await-WinRT ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
$bitmap = Await-WinRT ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if ($null -eq $engine) {
    Write-Output '[]'
    exit 0
}
$result = Await-WinRT ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
$out = @()
foreach ($line in $result.Lines) {
    $words = @($line.Words)
    if ($words.Length -gt 0) {
        $w0 = $words[0].BoundingRect
        $out += [PSCustomObject]@{
            x = [math]::Round([double]$w0.X, 1)
            y = [math]::Round([double]$w0.Y, 1)
            w = [math]::Round([double]$w0.Width, 1)
            h = [math]::Round([double]$w0.Height, 1)
            text = [string]$line.Text
        }
    }
}
ConvertTo-Json -InputObject $out -Compress
"""


@dataclass(frozen=True)
class OcrLine:
    """Single recognized text line with pixel bounding origin."""

    x: float
    y: float
    h: float
    text: str


@dataclass(frozen=True)
class ScoreboardOcrResult:
    """Validated post-match MMR, delta, and optional MVP flag extracted from scoreboard."""

    mmr: int | None
    delta: int | None = None
    is_mvp: bool | None = None


def _normalize_name(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def _find_player_line(lines: list[OcrLine], player_name: str) -> OcrLine | None:
    target = _normalize_name(player_name)
    if len(target) < 3:
        return None
    matches: list[OcrLine] = []
    for ln in lines:
        norm = _normalize_name(ln.text)
        if not norm:
            continue
        if target in norm or (len(norm) >= 6 and norm in target):
            matches.append(ln)
    if not matches:
        return None
    return min(matches, key=lambda ln: ln.x)


def _split_player_line(line_text: str, player_name: str) -> tuple[str, str]:
    """Split a merged OCR line like '+12 1428 [ESTA] AlexBalastegui @ 937' into (prefix, suffix)."""
    m = re.search(re.escape(player_name.strip()), line_text, re.IGNORECASE)
    if m:
        return line_text[: m.start()], line_text[m.end() :]
    clean_target = _normalize_name(player_name)
    if len(clean_target) >= 4:
        m2 = re.search(re.escape(clean_target[:6]), line_text, re.IGNORECASE)
        if m2:
            return line_text[: m2.start()], line_text[m2.end() :]
    return "", ""


def _normalize_delta_text(raw: str) -> int:
    cleaned = (
        raw.replace(" ", "")
        .replace("\u2212", "-")
        .replace("\u2013", "-")
        .replace("\u2014", "-")
    )
    return int(cleaned)


def _is_plausible_mmr(
    mmr: int,
    delta: int | None,
    expected_mmr: int | None,
    expected_result: MatchResult | None,
) -> bool:
    if not (100 <= mmr <= 3000):
        return False
    if delta is not None:
        if abs(delta) > 65:
            return False
        if expected_result == "W" and delta < 0:
            return False
        if expected_result == "L" and delta > 0:
            return False
    if expected_mmr is not None:
        # When an explicit signed delta (`+11 1449`) was read directly off the scoreboard,
        # prior un-reconciled instant-leave matches can make final MMR lower than `expected_mmr`
        # even on a Win (e.g. previous -12 Loss + current +11 Win -> 1449 < 1450).
        max_drift = 140 if delta is not None else 85
        if abs(mmr - expected_mmr) > max_drift:
            return False
        if delta is None:
            if expected_result == "W" and mmr < expected_mmr:
                return False
            if expected_result == "L" and mmr > expected_mmr:
                return False
    return True


# Rocket League's custom slashed-zero font causes Windows OCR to read '0' as '@', 'Ü', 'O', etc.
_OCR_DIGIT_LOOKALIKES: dict[str, str] = {
    "@": "0",
    "O": "0",
    "o": "0",
    "Q": "0",
    "Ø": "0",
    "ø": "0",
    "Ü": "0",
    "ü": "0",
    "Ö": "0",
    "ö": "0",
    "°": "0",
    "l": "1",
    "I": "1",
}
_OCR_MMR_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9])([0-9@OoQØøÜüÖö°lI]{3,4})(?![A-Za-z0-9])")
_OCR_DELTA_TOKEN_RE = re.compile(
    r"(?P<sign>[+\-\u2212\u2013\u2014]\s*)(?P<num>[0-9@OoQØøÜüÖö°lI]{1,2})(?![A-Za-z0-9])"
)


def _normalize_ocr_numeric_tokens(text: str) -> str:
    """Repair Rocket League's slashed-zero OCR glyphs (e.g. '14@7' -> '1407', '141Ü' -> '1410').

    Only repairs tokens that already contain real ASCII digits so normal words are never altered.
    """
    def _fix_mmr(match: re.Match[str]) -> str:
        tok = match.group(1)
        real_digits = sum(ch.isdigit() for ch in tok)
        if real_digits < 2:
            return tok
        return "".join(_OCR_DIGIT_LOOKALIKES.get(ch, ch) for ch in tok)

    def _fix_delta(match: re.Match[str]) -> str:
        sign = match.group("sign")
        num = match.group("num")
        if sum(ch.isdigit() for ch in num) < 1:
            return match.group(0)
        fixed = "".join(_OCR_DIGIT_LOOKALIKES.get(ch, ch) for ch in num)
        return f"{sign}{fixed}"

    repaired = _OCR_DELTA_TOKEN_RE.sub(_fix_delta, text)
    return _OCR_MMR_TOKEN_RE.sub(_fix_mmr, repaired)


def _extract_mmr_from_text(
    text: str,
    *,
    expected_mmr: int | None,
    expected_result: MatchResult | None,
) -> tuple[int | None, int | None]:
    """Try extracting (mmr, optional_delta) from a single scoreboard OCR snippet."""
    if not text.strip():
        return None, None

    cleaned = _normalize_ocr_numeric_tokens(text)

    m_full = _MMR_WITH_DELTA_RE.search(cleaned)
    if m_full:
        cand_delta = _normalize_delta_text(m_full.group("delta"))
        cand_mmr = int(m_full.group("mmr"))
        if _is_plausible_mmr(cand_mmr, cand_delta, expected_mmr, expected_result):
            return cand_mmr, cand_delta

    # Pick the rightmost plausible 3-4 digit number in the prefix (closest to player name).
    for m_only in reversed(list(_MMR_ONLY_RE.finditer(cleaned))):
        cand_mmr = int(m_only.group("mmr"))
        if _is_plausible_mmr(cand_mmr, None, expected_mmr, expected_result):
            return cand_mmr, None
    return None, None


def _has_scoreboard_context(upper_blob: str) -> bool:
    if any(h in upper_blob for h in _SCOREBOARD_HEADERS):
        return True
    return any(a in upper_blob and b in upper_blob for a, b in _TEAM_PAIR_HEADERS)


def is_main_menu_or_searching(lines: list[OcrLine]) -> bool:
    """Return True if OCR clearly shows the Main Menu or matchmaking queue (not a scoreboard)."""
    if not lines:
        return False
    upper_blob = " ".join(ln.text.upper() for ln in lines)
    if _has_scoreboard_context(upper_blob):
        return False
    return any(marker in upper_blob for marker in _MENU_EARLY_EXIT_MARKERS)


def parse_scoreboard_ocr_lines(
    lines: list[OcrLine],
    *,
    player_name: str,
    expected_mmr: int | None = None,
    expected_result: MatchResult | None = None,
) -> ScoreboardOcrResult | None:
    """Extract validated (mmr, delta, is_mvp) for `player_name` strictly from a scoreboard."""
    if not lines or not player_name.strip():
        return None

    upper_blob = " ".join(ln.text.upper() for ln in lines)
    if not _has_scoreboard_context(upper_blob):
        return None

    player_line = _find_player_line(lines, player_name)
    if player_line is None:
        return None

    row_tol = max(28.0, player_line.h * 1.6)
    row_lines = [ln for ln in lines if abs(ln.y - player_line.y) <= row_tol]

    # 1) Check inline prefix inside `player_line.text` (merged row like '+12 1428 [ESTA] Name @ 937').
    inline_prefix, inline_suffix = _split_player_line(player_line.text, player_name)
    mmr_val, delta_val = _extract_mmr_from_text(
        inline_prefix,
        expected_mmr=expected_mmr,
        expected_result=expected_result,
    )

    # 2) Fallback: separate OCR boxes to the LEFT of the player name on the same row.
    left_lines = sorted(
        (ln for ln in row_lines if ln.x < player_line.x - 10.0),
        key=lambda ln: ln.x,
        reverse=True,
    )
    if mmr_val is None:
        for ln in left_lines:
            cand_mmr, cand_delta = _extract_mmr_from_text(
                ln.text,
                expected_mmr=expected_mmr,
                expected_result=expected_result,
            )
            if cand_mmr is not None:
                mmr_val, delta_val = cand_mmr, cand_delta
                break
    elif delta_val is None:
        for ln in left_lines:
            md = _STANDALONE_DELTA_RE.match(_normalize_ocr_numeric_tokens(ln.text))
            if md:
                cand_d = _normalize_delta_text(md.group("delta"))
                if _is_plausible_mmr(mmr_val, cand_d, expected_mmr, expected_result):
                    delta_val = cand_d
                    break

    # 3) Confirm MVP on a won match from inline badge or SCORE column.
    is_mvp: bool | None = None
    if expected_result == "W":
        if inline_suffix and _INLINE_MVP_SCORE_RE.search(inline_suffix):
            is_mvp = True
        else:
            score_headers = [
                ln for ln in lines if ln.text.strip().upper() in _SCORE_COL_HEADERS
            ]
            score_x = score_headers[0].x if score_headers else None
            right_score_lines = [
                ln
                for ln in row_lines
                if ln.x > player_line.x + 10.0 and _SCORE_VAL_RE.match(ln.text.strip())
            ]

            player_score_line: OcrLine | None = None
            if score_x is not None:
                near_score_col = [ln for ln in right_score_lines if abs(ln.x - score_x) <= 120.0]
                if near_score_col:
                    player_score_line = min(near_score_col, key=lambda ln: abs(ln.x - score_x))
            elif right_score_lines:
                player_score_line = min(right_score_lines, key=lambda ln: ln.x)

            if player_score_line is not None:
                m_score = _SCORE_VAL_RE.match(player_score_line.text.strip())
                if m_score:
                    has_star_glyph = bool(m_score.group("badge"))
                    player_score = int(m_score.group("score"))
                    if has_star_glyph:
                        is_mvp = True
                    elif score_x is not None:
                        team_scores: list[int] = []
                        for ln in lines:
                            if abs(ln.x - score_x) <= 90.0 and abs(ln.y - player_line.y) <= 180.0:
                                ms = _SCORE_VAL_RE.match(ln.text.strip())
                                if ms:
                                    team_scores.append(int(ms.group("score")))
                        if len(team_scores) >= 2:
                            is_mvp = player_score >= max(team_scores) and player_score > 0

    if mmr_val is None and is_mvp is None:
        return None
    return ScoreboardOcrResult(mmr=mmr_val, delta=delta_val, is_mvp=is_mvp)


def run_windows_ocr_on_file(image_path: Path) -> list[OcrLine]:
    """Run built-in Windows.Media.Ocr on an image file without any console window."""
    if sys.platform != "win32" or not image_path.exists():
        return []

    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    env = os.environ.copy()
    env["ROCKETSTATS_OCR_IMG"] = str(image_path)
    try:
        proc = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-WindowStyle",
                "Hidden",
                "-Command",
                _POWERSHELL_OCR_SCRIPT,
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            creationflags=creation_flags,
            env=env,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        get_logger().warning("[ScoreboardOCR] Error ejecutando Windows OCR: %s", exc)
        return []

    raw = (proc.stdout or "").strip()
    if proc.returncode != 0 or not raw:
        if proc.stderr:
            get_logger().warning(
                "[ScoreboardOCR] PowerShell OCR rc=%s stderr=%s",
                proc.returncode,
                proc.stderr.strip()[:240],
            )
        return []

    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return []

    items = [parsed] if isinstance(parsed, dict) else (parsed if isinstance(parsed, list) else [])
    lines: list[OcrLine] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        text = str(item.get("text", "")).strip()
        if not text:
            continue
        try:
            lines.append(
                OcrLine(
                    x=float(item.get("x", 0.0)),
                    y=float(item.get("y", 0.0)),
                    h=float(item.get("h", 20.0)),
                    text=text,
                )
            )
        except (TypeError, ValueError):
            continue
    return lines


def format_ocr_debug_report(
    lines: list[OcrLine],
    result: ScoreboardOcrResult | None,
    *,
    reason: str,
    playlist_id: int,
    player_name: str,
    expected_mmr: int | None,
    expected_result: MatchResult | None,
    elapsed_ms: float,
) -> str:
    """Format a human-readable snapshot of the raw Windows OCR output and parsed result."""
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    header = [
        f"=== RocketStats Last Scoreboard OCR ({now_str}) ===",
        (
            f"reason={reason}  playlist={playlist_id}  player={player_name!r}  "
            f"expected_mmr={expected_mmr}  expected_result={expected_result}  "
            f"elapsed={elapsed_ms:.0f}ms  lines={len(lines)}"
        ),
        (
            f"RESULT: mmr={result.mmr}  delta={result.delta}  is_mvp={result.is_mvp}"
            if result is not None
            else "RESULT: None (sin marcador post-partido válido)"
        ),
        "--- RAW OCR LINES (ordenadas por Y, X) ---",
    ]
    sorted_lines = sorted(lines, key=lambda ln: (ln.y, ln.x))
    body = [
        f"  ({ln.x:6.1f}, {ln.y:6.1f}, h={ln.h:4.1f}) | {ln.text}"
        for ln in sorted_lines
    ]
    if not body:
        body = ["  (sin texto reconocido)"]
    return "\n".join(header + body) + "\n"


def _write_last_ocr_report(report: str) -> None:
    try:
        out_path = get_active_log_path().parent / "last_ocr_output.txt"
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(report, encoding="utf-8")
    except OSError:
        pass


def test_ocr_on_image(
    image_path: Path,
    *,
    player_name: str,
    expected_mmr: int | None = None,
    expected_result: MatchResult | None = None,
    apply_scoreboard_crop: bool = True,
) -> tuple[list[OcrLine], ScoreboardOcrResult | None, float]:
    """Run the exact production crop + Windows.Media.Ocr pipeline on any PNG/JPG screenshot."""
    src_path = Path(image_path)
    tmp_crop: Path | None = None
    target_path = src_path

    try:
        if apply_scoreboard_crop:
            img = QImage(str(src_path))
            if not img.isNull() and img.width() >= 640 and img.height() >= 360:
                crop_x = int(img.width() * _CROP_X)
                crop_y = int(img.height() * _CROP_Y)
                crop_w = int(img.width() * _CROP_W)
                crop_h = int(img.height() * _CROP_H)
                cropped = img.copy(crop_x, crop_y, crop_w, crop_h)
                fd, tmp_name = tempfile.mkstemp(prefix="rocketstats_test_ocr_", suffix=".png")
                os.close(fd)
                tmp_crop = Path(tmp_name)
                if cropped.save(str(tmp_crop), "PNG"):
                    target_path = tmp_crop

        t0 = time.perf_counter()
        lines = run_windows_ocr_on_file(target_path)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        result = parse_scoreboard_ocr_lines(
            lines,
            player_name=player_name,
            expected_mmr=expected_mmr,
            expected_result=expected_result,
        )
        return lines, result, elapsed_ms
    finally:
        if tmp_crop is not None:
            try:
                tmp_crop.unlink(missing_ok=True)
            except OSError:
                pass


def _find_foreground_rocket_league_rect() -> tuple[int, int, int, int] | None:
    """Return Rocket League's window rect ONLY if RL is currently the foreground window."""
    if sys.platform != "win32":
        return None
    user32 = ctypes.windll.user32
    hwnd = user32.GetForegroundWindow()
    if not hwnd or not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
        return None

    length = user32.GetWindowTextLengthW(hwnd)
    if length <= 0 or length > 256:
        return None
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buf, length + 1)
    if not is_rocket_league_title(buf.value):
        return None

    rect = wintypes.RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        return None
    w = rect.right - rect.left
    h = rect.bottom - rect.top
    if w < 640 or h < 360:
        return None
    return (int(rect.left), int(rect.top), int(w), int(h))


class ScoreboardOcrWorker(QObject):
    """Lightweight post-match scoreboard OCR confirmer (0% CPU during gameplay)."""

    ocr_completed = Signal(int, object)  # (playlist_id, ScoreboardOcrResult)
    menu_detected = Signal()  # Emitted when player already left scoreboard to Main Menu/Queue

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._queue: queue.Queue[
            tuple[Path, int, str, int | None, MatchResult | None, str]
        ] = queue.Queue(maxsize=2)
        self._worker_lock = threading.Lock()
        self._worker_running = False

    def trigger_capture(
        self,
        *,
        playlist_id: int,
        player_name: str,
        expected_mmr: int | None,
        expected_result: MatchResult | None,
        reason: str = "post_match",
    ) -> bool:
        """Capture ONLY Rocket League's scoreboard band when RL is in foreground."""
        logger = get_logger()
        if sys.platform != "win32" or not player_name.strip():
            return False

        temp_path = self._capture_scoreboard_crop()
        if temp_path is None:
            logger.info(
                "[ScoreboardOCR] Omitido (RL no está en primer plano o captura vacía, reason=%s)",
                reason,
            )
            return False

        try:
            self._queue.put_nowait(
                (temp_path, playlist_id, player_name, expected_mmr, expected_result, reason)
            )
        except queue.Full:
            temp_path.unlink(missing_ok=True)
            return False

        logger.info(
            "[ScoreboardOCR] Marcador encolado (reason=%s pl=%d expected_mmr=%s result=%s)",
            reason,
            playlist_id,
            expected_mmr,
            expected_result,
        )
        self._ensure_worker_started()
        return True

    def _ensure_worker_started(self) -> None:
        with self._worker_lock:
            if self._worker_running:
                return
            self._worker_running = True
            threading.Thread(target=self._drain_queue, daemon=True).start()

    def _capture_scoreboard_crop(self) -> Path | None:
        rect = _find_foreground_rocket_league_rect()
        if rect is None:
            return None
        screens = QGuiApplication.screens()
        if not screens:
            return None

        target_screen = QGuiApplication.primaryScreen()
        rx, ry, rw, rh = rect
        dpr = max(1.0, float(target_screen.devicePixelRatio()))
        for scr in screens:
            sdpr = max(1.0, float(scr.devicePixelRatio()))
            if scr.geometry().contains(int((rx + rw // 2) / sdpr), int((ry + rh // 2) / sdpr)):
                target_screen = scr
                dpr = sdpr
                break

        geo = target_screen.geometry()
        lx = rx / dpr
        ly = ry / dpr
        lw = rw / dpr
        lh = rh / dpr
        # Tight post-match scoreboard band (21%..87% width, 14%..74% height).
        crop_x = int((lx - geo.x()) + lw * _CROP_X)
        crop_y = int((ly - geo.y()) + lh * _CROP_Y)
        crop_w = int(lw * _CROP_W)
        crop_h = int(lh * _CROP_H)

        pixmap = target_screen.grabWindow(0, crop_x, crop_y, crop_w, crop_h)
        if pixmap.isNull():
            return None

        fd, tmp_name = tempfile.mkstemp(prefix="rocketstats_sb_", suffix=".png")
        os.close(fd)
        tmp_path = Path(tmp_name)
        if not pixmap.save(str(tmp_path), "PNG"):
            tmp_path.unlink(missing_ok=True)
            return None
        return tmp_path

    def _drain_queue(self) -> None:
        logger = get_logger()
        while True:
            try:
                (
                    image_path,
                    playlist_id,
                    player_name,
                    expected_mmr,
                    expected_result,
                    reason,
                ) = self._queue.get_nowait()
            except queue.Empty:
                with self._worker_lock:
                    if self._queue.empty():
                        self._worker_running = False
                        return
                continue

            try:
                t0 = time.perf_counter()
                lines = run_windows_ocr_on_file(image_path)
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                result = parse_scoreboard_ocr_lines(
                    lines,
                    player_name=player_name,
                    expected_mmr=expected_mmr,
                    expected_result=expected_result,
                )
                _write_last_ocr_report(
                    format_ocr_debug_report(
                        lines,
                        result,
                        reason=reason,
                        playlist_id=playlist_id,
                        player_name=player_name,
                        expected_mmr=expected_mmr,
                        expected_result=expected_result,
                        elapsed_ms=elapsed_ms,
                    )
                )
                if result is not None:
                    logger.info(
                        "[ScoreboardOCR] Confirmado (reason=%s pl=%d %.0fms) -> mmr=%s delta=%s mvp=%s",
                        reason,
                        playlist_id,
                        elapsed_ms,
                        result.mmr,
                        result.delta,
                        result.is_mvp,
                    )
                    self.ocr_completed.emit(playlist_id, result)
                else:
                    sample = [ln.text for ln in lines[:10]]
                    if is_main_menu_or_searching(lines):
                        logger.info(
                            "[ScoreboardOCR] Menú/Cola detectado (reason=%s pl=%d %.0fms) -> cancelando reintentos",
                            reason,
                            playlist_id,
                            elapsed_ms,
                        )
                        self.menu_detected.emit()
                    else:
                        logger.info(
                            "[ScoreboardOCR] Sin marcador post-partido (reason=%s pl=%d %.0fms lines=%d sample=%s)",
                            reason,
                            playlist_id,
                            elapsed_ms,
                            len(lines),
                            sample,
                        )
            finally:
                try:
                    image_path.unlink(missing_ok=True)
                except OSError:
                    pass
