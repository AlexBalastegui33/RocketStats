"""EAC-safe post-match scoreboard MMR & MVP reader using Windows native OCR.

Captures ONLY a cropped region of the desktop compositor via Qt (`QScreen.grabWindow`)
once at the end of a match (~3.5s after MatchEnded) and runs Windows' built-in
`Windows.Media.Ocr` engine in a hidden background subprocess.
- Zero memory reading, zero process handles, zero injection (100% EAC-safe).
- Zero extra pip dependencies.
- 0% CPU during gameplay (runs only once when a match finishes).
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
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QGuiApplication

from src.diagnostics import get_logger
from src.models import MatchResult
from src.system.game_watcher import is_rocket_league_title

_SCOREBOARD_HEADERS = ("SCOREBOARD", "SCORE", "GOALS", "ASSISTS", "SAVES", "SHOTS")

# Matches "+15 1456.i.", "-16 1429 .i-", "−15 1441", "1456", "+9 1624", etc.
_MMR_WITH_DELTA_RE = re.compile(r"(?P<delta>[+\-\u2212\u2013\u2014]\s*\d{1,2})\s+(?P<mmr>\d{3,4})\b")
_STANDALONE_DELTA_RE = re.compile(r"^\s*(?P<delta>[+\-\u2212\u2013\u2014]\s*\d{1,2})\s*$")
_MMR_ONLY_RE = re.compile(r"\b(?P<mmr>\d{3,4})\b")
_SCORE_VAL_RE = re.compile(r"^(?P<badge>[^0-9A-Za-z\s]{1,3}\s*)?(?P<score>\d{2,4})$")
_INLINE_MVP_SCORE_RE = re.compile(r"(?P<badge>[@*©®★☆◉●○])\s*(?P<score>\d{2,4})\b")

# Competitive playlist selection screen card labels (for Main Menu MMR sync after early leave)
_COMPETITIVE_MENU_MARKERS = ("DIVISION", "GRAND", "CHAMPION", "DIAMOND", "PLATINUM", "UNRANKED", "REWARD", "EWARD")
_PLAYLIST_MENU_KEYWORDS: dict[int, tuple[str, ...]] = {
    10: ("1V1", "DUEL", "SOLO DUEL"),
    11: ("2V2", "DOUBLES", "UBLES"),
    13: ("3V3", "STANDARD", "NDARD"),
}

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
    """Validated post-match MMR & MVP reading extracted from the scoreboard."""

    mmr: int | None = None
    delta: int | None = None
    is_mvp: bool | None = None


def _normalize_alnum(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def _find_player_line(lines: list[OcrLine], player_name: str) -> OcrLine | None:
    target = _normalize_alnum(player_name)
    if len(target) < 3:
        return None

    # Prefer lines in the upper scoreboard region (exclude bottom-left party bar if full image).
    matches: list[OcrLine] = []
    for line in lines:
        norm = _normalize_alnum(line.text)
        if not norm:
            continue
        if target in norm or (len(target) >= 6 and target[:-2] in norm):
            matches.append(line)

    if not matches:
        return None
    # The scoreboard player row is always higher on screen than the bottom-left party widget.
    matches.sort(key=lambda ln: ln.y)
    return matches[0]


def _split_player_line(text: str, player_name: str) -> tuple[str, str]:
    """Split a merged OCR line like '+12 1428 [ESTA] AlexBalastegui @ 937' into (prefix, suffix)."""
    lowered = text.lower()
    target = player_name.strip().lower()
    idx = lowered.find(target)
    if idx == -1 and len(target) >= 6:
        idx = lowered.find(target[:-2])
    if idx == -1:
        return "", ""
    # Exclude clan tag right before the player's name (e.g. "[ESTA] ") from prefix.
    prefix_raw = text[:idx].rstrip()
    clan_match = re.search(r"\[[^\]]{1,6}\]\s*$", prefix_raw)
    if clan_match:
        prefix_raw = prefix_raw[: clan_match.start()].rstrip()
    suffix_raw = text[idx + len(target) :].strip()
    return prefix_raw, suffix_raw


def _extract_mmr_from_text(
    text: str,
    *,
    expected_mmr: int | None,
    expected_result: MatchResult | None,
) -> tuple[int | None, int | None]:
    """Try extracting (mmr, optional_delta) from a single OCR text snippet."""
    m_full = _MMR_WITH_DELTA_RE.search(text)
    if m_full:
        raw_delta = (
            m_full.group("delta")
            .replace(" ", "")
            .replace("\u2212", "-")
            .replace("\u2013", "-")
            .replace("\u2014", "-")
        )
        cand_delta = int(raw_delta)
        cand_mmr = int(m_full.group("mmr"))
        if _is_plausible_mmr(cand_mmr, cand_delta, expected_mmr, expected_result):
            return cand_mmr, cand_delta

    # Pick the rightmost plausible 3-4 digit number in the prefix (closest to player name).
    for m_only in reversed(list(_MMR_ONLY_RE.finditer(text))):
        cand_mmr = int(m_only.group("mmr"))
        if _is_plausible_mmr(cand_mmr, None, expected_mmr, expected_result):
            return cand_mmr, None
    return None, None


def parse_scoreboard_ocr_lines(
    lines: list[OcrLine],
    *,
    player_name: str,
    expected_mmr: int | None = None,
    expected_result: MatchResult | None = None,
) -> ScoreboardOcrResult | None:
    """Extract validated (mmr, delta, is_mvp) for `player_name` from OCR lines."""
    if not lines or not player_name.strip():
        return None

    upper_blob = " ".join(ln.text.upper() for ln in lines)
    header_hits = sum(1 for h in _SCOREBOARD_HEADERS if h in upper_blob)
    if header_hits < 1:
        return None

    player_line = _find_player_line(lines, player_name)
    if player_line is None:
        return None

    row_tol = max(28.0, player_line.h * 1.6)
    row_lines = [ln for ln in lines if abs(ln.y - player_line.y) <= row_tol]

    # 1) First check inline prefix inside `player_line.text` itself!
    #    Windows OCR frequently merges `+12 1428 [ESTA] AlexBalastegui @ 937` into one line.
    inline_prefix, inline_suffix = _split_player_line(player_line.text, player_name)
    mmr_val, delta_val = _extract_mmr_from_text(
        inline_prefix,
        expected_mmr=expected_mmr,
        expected_result=expected_result,
    )

    # 2) Fallback: look in separate OCR lines to the LEFT of the player name on the same row.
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
        # Sometimes OCR puts `+ 12` in a separate box to the left of `1428 [ESTA] Name`.
        for ln in left_lines:
            md = _STANDALONE_DELTA_RE.match(ln.text)
            if md:
                raw_d = (
                    md.group("delta")
                    .replace(" ", "")
                    .replace("\u2212", "-")
                    .replace("\u2013", "-")
                    .replace("\u2014", "-")
                )
                cand_d = int(raw_d)
                if _is_plausible_mmr(mmr_val, cand_d, expected_mmr, expected_result):
                    delta_val = cand_d
                    break

    # 3) Check MVP in the inline suffix (`@ 937`) or separate SCORE column to the right.
    is_mvp: bool | None = None
    if expected_result == "W":
        if inline_suffix and _INLINE_MVP_SCORE_RE.search(inline_suffix):
            is_mvp = True
        else:
            score_headers = [ln for ln in lines if ln.text.strip().upper() == "SCORE"]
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


def parse_competitive_menu_ocr_lines(
    lines: list[OcrLine],
    *,
    playlist_id: int,
    expected_mmr: int | None = None,
    expected_result: MatchResult | None = None,
) -> ScoreboardOcrResult | None:
    """Read live playlist MMR from Rocket League's Play -> Competitive card screen.

    Example OCR lines from the 2v2 Competitive card:
      'DOUBLES' / '2v2', 'GRAND CHAMPION I', 'DIVISION I', '1428 .i-'
    """
    keywords = _PLAYLIST_MENU_KEYWORDS.get(playlist_id)
    if not lines or not keywords:
        return None

    upper_blob = " ".join(ln.text.upper() for ln in lines)
    if not any(marker in upper_blob for marker in _COMPETITIVE_MENU_MARKERS):
        return None

    anchor_lines = [
        ln for ln in lines if any(kw in ln.text.upper() for kw in keywords)
    ]
    if not anchor_lines:
        return None

    # Find the closest plausible MMR line vertically/horizontally inside the same playlist card.
    best_cand: tuple[float, int] | None = None
    for anchor in anchor_lines:
        for ln in lines:
            # Skip lines like "3/10 WINS" or reward counters.
            if "/" in ln.text or "WIN" in ln.text.upper():
                continue
            dx = abs(ln.x - anchor.x)
            dy = abs(ln.y - anchor.y)
            if dx > 280.0 or dy > 320.0:
                continue
            for m in _MMR_ONLY_RE.finditer(ln.text):
                cand = int(m.group("mmr"))
                if _is_plausible_mmr(cand, None, expected_mmr, expected_result):
                    dist = dx + dy
                    if best_cand is None or dist < best_cand[0]:
                        best_cand = (dist, cand)

    if best_cand is None:
        return None
    return ScoreboardOcrResult(mmr=best_cand[1], delta=None, is_mvp=None)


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
        if abs(mmr - expected_mmr) > 85:
            return False
        if expected_result == "W" and mmr < expected_mmr:
            return False
        if expected_result == "L" and mmr > expected_mmr:
            return False
    return True


def run_windows_ocr_on_file(image_path: Path) -> list[OcrLine]:
    """Run built-in Windows.Media.Ocr on an image file without any console window."""
    if sys.platform != "win32" or not image_path.exists():
        return []

    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    cmd = [
        "powershell.exe",
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy",
        "Bypass",
        "-Command",
        _POWERSHELL_OCR_SCRIPT,
    ]
    env = dict(os.environ)
    env["ROCKETSTATS_OCR_IMG"] = str(image_path)
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=8.0,
            creationflags=creation_flags,
            env=env,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []

    raw_out = proc.stdout.strip()
    if proc.returncode != 0 or not raw_out:
        return []

    try:
        parsed = json.loads(raw_out)
    except json.JSONDecodeError:
        return []

    if isinstance(parsed, dict):
        parsed = [parsed]
    if not isinstance(parsed, list):
        return []

    lines: list[OcrLine] = []
    for item in parsed:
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


def _find_rocket_league_rect() -> tuple[int, int, int, int] | None:
    """Return (x, y, width, height) of Rocket League's window on Windows (read-only)."""
    if sys.platform != "win32":
        return None

    user32 = ctypes.windll.user32
    found_hwnd: int | None = None

    hwnd = user32.FindWindowW("LaunchUnrealUWindowsClient", None)
    if hwnd:
        length = user32.GetWindowTextLengthW(ctypes.c_void_p(hwnd))
        if length > 0:
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(ctypes.c_void_p(hwnd), buf, length + 1)
            if is_rocket_league_title(buf.value):
                found_hwnd = int(hwnd)

    if found_hwnd is None:
        return None

    rect = wintypes.RECT()
    if not user32.GetWindowRect(ctypes.c_void_p(found_hwnd), ctypes.byref(rect)):
        return None
    w = rect.right - rect.left
    h = rect.bottom - rect.top
    if w < 400 or h < 300:
        return None
    return rect.left, rect.top, w, h


class ScoreboardOcrWorker(QObject):
    """Captures scoreboard crops on the GUI thread (3ms) and OCRs them sequentially.

    Uses a bounded queue processed by an on-demand daemon thread so back-to-back
    captures (e.g. +5.5s and +8.8s) are NEVER dropped while an earlier OCR pass
    is still running, while keeping 0 idle threads during gameplay or sleep.
    """

    ocr_completed = Signal(int, object)  # (playlist_id, ScoreboardOcrResult)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._queue: queue.Queue[
            tuple[Path, int, str, int | None, MatchResult | None, str]
        ] = queue.Queue(maxsize=4)
        self._worker_lock = threading.Lock()
        self._worker_running = False

    def trigger_capture(
        self,
        *,
        playlist_id: int,
        player_name: str,
        expected_mmr: int | None,
        expected_result: MatchResult | None,
        reason: str = "timer",
    ) -> bool:
        """Grab the scoreboard region immediately (GUI thread) and queue OCR in background."""
        logger = get_logger()
        if sys.platform != "win32" or not player_name.strip():
            return False

        temp_path = self._capture_scoreboard_crop()
        if temp_path is None:
            logger.info("[ScoreboardOCR] Captura vacía (reason=%s pl=%d)", reason, playlist_id)
            return False

        try:
            self._queue.put_nowait(
                (temp_path, playlist_id, player_name, expected_mmr, expected_result, reason)
            )
        except queue.Full:
            temp_path.unlink(missing_ok=True)
            logger.info("[ScoreboardOCR] Cola llena, captura descartada (reason=%s)", reason)
            return False

        logger.info(
            "[ScoreboardOCR] Captura encolada (reason=%s pl=%d expected_mmr=%s result=%s)",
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
            thread = threading.Thread(target=self._drain_queue, daemon=True)
            thread.start()

    def _capture_scoreboard_crop(self) -> Path | None:
        rect = _find_rocket_league_rect()
        screens = QGuiApplication.screens()
        if not screens:
            return None

        target_screen = QGuiApplication.primaryScreen()
        if rect is not None:
            rx, ry, rw, rh = rect
            dpr = max(1.0, float(target_screen.devicePixelRatio()))
            cx, cy = int((rx + rw // 2) / dpr), int((ry + rh // 2) / dpr)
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
            # Wide scoreboard band (16%..84% width, 14%..74% height) covering 1v1/2v2/3v3 top & bottom teams.
            crop_x = int((lx - geo.x()) + lw * 0.16)
            crop_y = int((ly - geo.y()) + lh * 0.14)
            crop_w = int(lw * 0.68)
            crop_h = int(lh * 0.60)
        else:
            geo = target_screen.geometry()
            crop_x = int(geo.width() * 0.16)
            crop_y = int(geo.height() * 0.14)
            crop_w = int(geo.width() * 0.68)
            crop_h = int(geo.height() * 0.60)

        pixmap = target_screen.grabWindow(0, crop_x, crop_y, crop_w, crop_h)
        if pixmap.isNull():
            return None

        fd, tmp_name = tempfile.mkstemp(prefix="rocketstats_ocr_", suffix=".png")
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
                lines = run_windows_ocr_on_file(image_path)
                result = parse_scoreboard_ocr_lines(
                    lines,
                    player_name=player_name,
                    expected_mmr=expected_mmr,
                    expected_result=expected_result,
                )
                source_kind = "scoreboard"
                if result is None:
                    result = parse_competitive_menu_ocr_lines(
                        lines,
                        playlist_id=playlist_id,
                        expected_mmr=expected_mmr,
                        expected_result=expected_result,
                    )
                    source_kind = "competitive_menu"

                if result is not None:
                    logger.info(
                        "[ScoreboardOCR] OK (%s, reason=%s pl=%d lines=%d) -> mmr=%s delta=%s mvp=%s",
                        source_kind,
                        reason,
                        playlist_id,
                        len(lines),
                        result.mmr,
                        result.delta,
                        result.is_mvp,
                    )
                    self.ocr_completed.emit(playlist_id, result)
                else:
                    sample = [ln.text for ln in lines[:12]]
                    logger.info(
                        "[ScoreboardOCR] Sin lectura válida (reason=%s pl=%d lines=%d sample=%s)",
                        reason,
                        playlist_id,
                        len(lines),
                        sample,
                    )
            finally:
                image_path.unlink(missing_ok=True)
                self._queue.task_done()
