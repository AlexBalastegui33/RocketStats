"""Minimalist dark HUD overlay window with QPainter sparkline and Win32 click-through."""

from __future__ import annotations

import ctypes
from functools import lru_cache
import sys
from collections.abc import Callable

from PySide6.QtCore import QPoint, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QLinearGradient,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPen,
    QPixmap,
    QResizeEvent,
    QShowEvent,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from src.config import MAX_UI_SCALE, MIN_UI_SCALE, clamp_ui_scale
from src.dashboard_analytics import get_playlist_rank_bands
from src.models import (
    MatchRecord,
    PlaylistSessionStats,
    SessionSnapshot,
    format_mmr_delta,
)
from src.rank_thresholds import (
    DIV_ROMAN,
    RankProgress,
    compute_rank_progress,
    rank_tint_rgb,
    resolve_rank_icon_path,
    tier_name,
)
from src.ui.overlay_controls import (
    OverlayEyeButton,
    compute_overlay_f9_placement,
    f9_card_border_css,
    f9_drawer_stylesheet,
    sync_f9_drawer_dock,
)

# Palette constants (Modern Dark HUD)
COLOR_BG = "rgba(13, 17, 23, 224)"
COLOR_PANEL_BG = "rgba(22, 27, 34, 190)"
COLOR_BORDER_LOCKED = "rgba(255, 255, 255, 30)"
COLOR_BORDER_UNLOCKED = "rgba(56, 189, 248, 210)"
COLOR_TEXT_PRIMARY = "#F8FAFC"
COLOR_TEXT_SECONDARY = "#94A3B8"
COLOR_TEXT_MUTED = "#64748B"
COLOR_ACCENT = "#38BDF8"
COLOR_POSITIVE = "#10B981"  # Emerald green
COLOR_NEGATIVE = "#F43F5E"  # Coral red
COLOR_PENDING = "#F59E0B"  # Warm amber
COLOR_MVP = "#FBBF24"  # Gold star for MVP

# Win32 extended window styles for EAC-safe click-through overlay
GWL_EXSTYLE = -20
WS_EX_TRANSPARENT = 0x00000020
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020


def _apply_win32_click_through(hwnd: int, click_through: bool) -> None:
    """Toggle WS_EX_TRANSPARENT on a Windows HWND without hooks or injection."""
    if sys.platform != "win32" or hwnd == 0:
        return
    user32 = ctypes.windll.user32
    is_64bit = ctypes.sizeof(ctypes.c_void_p) == 8
    get_long = user32.GetWindowLongPtrW if is_64bit else user32.GetWindowLongW
    set_long = user32.SetWindowLongPtrW if is_64bit else user32.SetWindowLongW
    get_long.restype = ctypes.c_longlong if is_64bit else ctypes.c_long
    get_long.argtypes = [ctypes.c_void_p, ctypes.c_int]
    set_long.restype = ctypes.c_longlong if is_64bit else ctypes.c_long
    set_long.argtypes = [
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_longlong if is_64bit else ctypes.c_long,
    ]

    ex_style = get_long(hwnd, GWL_EXSTYLE)
    ex_style |= WS_EX_LAYERED | WS_EX_NOACTIVATE
    if click_through:
        ex_style |= WS_EX_TRANSPARENT
    else:
        ex_style &= ~WS_EX_TRANSPARENT

    set_long(hwnd, GWL_EXSTYLE, ex_style)
    user32.SetWindowPos(
        ctypes.c_void_p(hwnd),
        None,
        0,
        0,
        0,
        0,
        SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED,
    )


@lru_cache(maxsize=32)
def _load_overlay_rank_pixmap(tier: int) -> QPixmap:
    path = resolve_rank_icon_path(tier)
    if path.is_file():
        pm = QPixmap(str(path))
        if not pm.isNull():
            return pm
    return QPixmap()


class _DivisionBarWidget(QWidget):
    """Crisp pill-shaped horizontal division progress bar (desktop hero card aesthetic)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._ratio: float = 0.0
        self._bar_h: int = 5
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(8)

    def set_ratio(self, ratio: float) -> None:
        clamped = max(0.0, min(1.0, float(ratio)))
        if abs(clamped - self._ratio) >= 0.002:
            self._ratio = clamped
            self.update()

    def set_scale(self, scale: float) -> None:
        self._bar_h = max(4, round(5.0 * scale))
        self.setFixedHeight(self._bar_h + 4)
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        del event
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w = float(self.width())
        bh = float(self._bar_h)
        y = (float(self.height()) - bh) * 0.5
        r = bh * 0.5

        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, 22))
        p.drawRoundedRect(QRectF(0.0, y, w, bh), r, r)

        fill_w = w * self._ratio
        if fill_w >= 2.0:
            fill_w = max(bh, min(w, fill_w))
            grad = QLinearGradient(0.0, y, fill_w, y)
            grad.setColorAt(0.0, QColor("#38BDF8"))
            grad.setColorAt(1.0, QColor("#60A5FA"))
            p.setBrush(grad)
            p.drawRoundedRect(QRectF(0.0, y, fill_w, bh), r, r)


class _DivisionProgressCard(QFrame):
    """Compact F8 rank & division progress card matching the desktop hero card style."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("divisionProgressCard")
        self._scale: float = 1.0
        self._tier: int = 0
        self._progress: RankProgress | None = None

        row = QHBoxLayout(self)
        row.setContentsMargins(9, 6, 10, 6)
        row.setSpacing(9)
        self._row_layout = row

        self._icon_lbl = QLabel(self)
        self._icon_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._icon_lbl.setFixedSize(28, 28)
        row.addWidget(self._icon_lbl, 0, Qt.AlignmentFlag.AlignVCenter)

        right = QVBoxLayout()
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(3)
        self._right_layout = right

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(6)
        self._rank_lbl = QLabel("", self)
        self._rank_lbl.setObjectName("divCardRank")
        top.addWidget(self._rank_lbl, 1)

        self._mmr_lbl = QLabel("", self)
        self._mmr_lbl.setObjectName("divCardMmr")
        top.addWidget(self._mmr_lbl, 0)
        right.addLayout(top)

        bar_row = QHBoxLayout()
        bar_row.setContentsMargins(0, 0, 0, 0)
        bar_row.setSpacing(7)
        self._bar_row = bar_row

        self._down_lbl = QLabel("", self)
        self._down_lbl.setObjectName("divCardDelta")
        bar_row.addWidget(self._down_lbl, 0)

        self._bar = _DivisionBarWidget(self)
        bar_row.addWidget(self._bar, 1)

        self._up_lbl = QLabel("", self)
        self._up_lbl.setObjectName("divCardDelta")
        bar_row.addWidget(self._up_lbl, 0)
        right.addLayout(bar_row)

        row.addLayout(right, 1)

    @property
    def rank_text(self) -> str:
        return self._rank_lbl.text()

    @property
    def down_text(self) -> str:
        return self._down_lbl.text()

    @property
    def up_text(self) -> str:
        return self._up_lbl.text()

    @property
    def progress_ratio(self) -> float:
        return self._bar._ratio

    def set_scale(self, scale: float) -> None:
        self._scale = clamp_ui_scale(scale)
        s = self._scale
        self._row_layout.setContentsMargins(
            max(6, round(9 * s)),
            max(4, round(6 * s)),
            max(6, round(10 * s)),
            max(4, round(6 * s)),
        )
        self._row_layout.setSpacing(max(5, round(9 * s)))
        self._right_layout.setSpacing(max(2, round(3 * s)))
        self._bar_row.setSpacing(max(4, round(7 * s)))

        icon_sz = max(20, round(28 * s))
        self._icon_lbl.setFixedSize(icon_sz, icon_sz)
        self._render_icon()

        rank_font = QFont("Segoe UI")
        rank_font.setPointSizeF(max(5.5, 8.2 * s))
        rank_font.setWeight(QFont.Weight.DemiBold)
        self._rank_lbl.setFont(rank_font)

        mono_font = QFont("Cascadia Mono")
        mono_font.setPointSizeF(max(5.5, 7.6 * s))
        mono_font.setBold(True)
        self._mmr_lbl.setFont(mono_font)

        delta_font = QFont("Cascadia Mono")
        delta_font.setPointSizeF(max(5.5, 7.4 * s))
        self._down_lbl.setFont(delta_font)
        self._up_lbl.setFont(delta_font)

        self._bar.set_scale(s)

    def _render_icon(self) -> None:
        if self._tier <= 0:
            self._icon_lbl.clear()
            return
        pm = _load_overlay_rank_pixmap(self._tier)
        if pm.isNull():
            self._icon_lbl.clear()
            return
        sz = max(18, self._icon_lbl.width())
        self._icon_lbl.setPixmap(
            pm.scaled(
                sz,
                sz,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        )

    def set_progress(self, prog: RankProgress | None, *, is_estimated: bool = False) -> None:
        self._progress = prog
        if prog is None:
            self._tier = 0
            self._icon_lbl.clear()
            self._rank_lbl.setText("")
            self._mmr_lbl.setText("")
            self._down_lbl.setText("")
            self._up_lbl.setText("")
            self._bar.set_ratio(0.0)
            self.setVisible(False)
            return

        self._tier = prog.current_tier
        self._render_icon()

        rank_title = (
            f"{tier_name(prog.current_tier)} · {prog.current_div_label}"
            if prog.current_div_label
            else tier_name(prog.current_tier)
        )
        self._rank_lbl.setText(rank_title)
        self._mmr_lbl.setText(f"≈{prog.current_mmr}" if is_estimated else str(prog.current_mmr))

        if prog.current_tier == 1 and prog.current_div == 0:
            self._down_lbl.setText("—")
        else:
            self._down_lbl.setText(f"-{prog.delta_down}")

        if prog.current_tier >= 22:
            self._up_lbl.setText("SSL")
            self._bar.set_ratio(1.0)
        else:
            self._up_lbl.setText(f"+{prog.delta_up}")
            self._bar.set_ratio(prog.progress_ratio)

        self.setVisible(True)


class MmrSparklineWidget(QWidget):
    """Lightweight QPainter sparkline displaying session MMR evolution."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._history: list[int] = []
        self._start_mmr: int | None = None
        self._estimated_mmr: int | None = None
        self._playlist_id: int = 11
        self._scale: float = 1.0
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.set_scale(1.0)

    def set_scale(self, scale: float) -> None:
        self._scale = clamp_ui_scale(scale)
        min_h = max(76, round(118 * self._scale))
        max_h = max(84, round(128 * self._scale))
        self.setMinimumHeight(min_h)
        self.setMaximumHeight(max_h)
        self.updateGeometry()
        self.update()

    @staticmethod
    def compute_y_bounds(
        values: list[int],
        baseline: int,
        playlist_id: int,
    ) -> tuple[float, float]:
        """Compute Y-axis bounds with vertical headroom revealing nearby division lines."""
        min_v = min(min(values), baseline)
        max_v = max(max(values), baseline)
        raw_span = max_v - min_v
        base_pad = max(18.0, raw_span * 0.22)

        hi_prog = compute_rank_progress(playlist_id, max_v)
        lo_prog = compute_rank_progress(playlist_id, min_v)

        target_hi = max(float(max_v) + base_pad, float(hi_prog.next_mmr) + 12.0)
        target_lo = min(float(min_v) - base_pad, float(lo_prog.prev_mmr) - 10.0)

        max_extra = max(55.0, raw_span * 0.65)
        max_v_plot = min(target_hi, float(max_v) + max_extra)
        min_v_plot = max(target_lo, float(min_v) - max_extra)
        if max_v_plot <= min_v_plot:
            max_v_plot = float(max_v) + 20.0
            min_v_plot = float(min_v) - 20.0
        return min_v_plot, max_v_plot

    def set_data(
        self,
        history: list[int],
        start_mmr: int | None,
        estimated_mmr: int | None = None,
        playlist_id: int = 11,
    ) -> None:
        self._history = list(history)
        self._start_mmr = start_mmr
        self._estimated_mmr = estimated_mmr
        self._playlist_id = playlist_id
        self.update()

    @staticmethod
    def segment_color(prev_val: int, curr_val: int) -> QColor:
        """Return emerald green for ascending, coral red for descending, slate for flat."""
        if curr_val > prev_val:
            return QColor(COLOR_POSITIVE)
        if curr_val < prev_val:
            return QColor(COLOR_NEGATIVE)
        return QColor(COLOR_TEXT_SECONDARY)

    def paintEvent(self, event: QPaintEvent) -> None:
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        s = self._scale
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)

        # Subtle chart container background
        bg_path = QPainterPath()
        bg_path.addRoundedRect(rect, 8.0 * s, 8.0 * s)
        painter.fillPath(bg_path, QColor(20, 25, 33, 185))
        painter.setPen(QPen(QColor(255, 255, 255, 22), 1.0))
        painter.drawPath(bg_path)

        has_estimate = self._estimated_mmr is not None and len(self._history) >= 1
        all_values = (
            self._history + [self._estimated_mmr]
            if has_estimate and self._estimated_mmr is not None
            else self._history
        )
        if len(all_values) < 2:
            painter.setPen(QColor(COLOR_TEXT_MUTED))
            font = QFont("Segoe UI")
            font.setPointSizeF(max(5.5, 8.0 * s))
            painter.setFont(font)
            msg = (
                f"MMR base: {self._history[0]}  •  Esperando partidos..."
                if len(self._history) == 1
                else "Esperando actualización de MMR..."
            )
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, msg)
            return

        pad_left = 44.0 * s
        pad_right = 14.0 * s
        pad_top = 14.0 * s
        pad_bottom = 14.0 * s
        plot = QRectF(
            rect.left() + pad_left,
            rect.top() + pad_top,
            max(10.0, rect.width() - pad_left - pad_right),
            max(10.0, rect.height() - pad_top - pad_bottom),
        )

        values = all_values
        confirmed_count = len(self._history)
        baseline = self._start_mmr if self._start_mmr is not None else values[0]
        min_v_plot, max_v_plot = self.compute_y_bounds(values, baseline, self._playlist_id)

        span = max(1.0, max_v_plot - min_v_plot)

        def to_y(val: float) -> float:
            ratio = (val - min_v_plot) / span
            return plot.bottom() - ratio * plot.height()

        step_x = plot.width() / max(1, len(values) - 1)
        points = [QPointF(plot.left() + i * step_x, to_y(float(v))) for i, v in enumerate(values)]

        # Subtle rank-tinted horizontal bands + dashed division guides (matching desktop app)
        rank_bands = get_playlist_rank_bands(self._playlist_id)
        visible_bands = [
            b
            for b in rank_bands
            if b.max_mmr >= min_v_plot - 40 and b.min_mmr <= max_v_plot + 40
        ]
        if visible_bands:
            div_font = QFont("Cascadia Mono")
            div_font.setPointSizeF(max(5.5, 6.6 * s))
            painter.save()
            painter.setClipRect(plot)
            last_guide_label_y = -100.0
            for band in visible_bands:
                r, g, b_col = rank_tint_rgb(band.tier)
                next_band = next((nb for nb in rank_bands if nb.tier == band.tier + 1), None)
                band_top_mmr = (
                    next_band.min_mmr
                    if next_band is not None
                    else max(band.max_mmr, int(max_v_plot) + 50)
                )
                y_top = max(plot.top(), min(plot.bottom(), to_y(float(band_top_mmr))))
                y_bot = max(plot.top(), min(plot.bottom(), to_y(float(band.min_mmr))))
                if y_bot > y_top:
                    sub_alpha = 20 if (band.tier % 2 == 0) else 13
                    painter.fillRect(
                        QRectF(plot.left(), y_top, plot.width(), y_bot - y_top),
                        QColor(r, g, b_col, sub_alpha),
                    )
                    painter.fillRect(
                        QRectF(plot.left(), y_top, max(1.5, 2.0 * s), y_bot - y_top),
                        QColor(r, g, b_col, 90),
                    )

                if band.division_thresholds:
                    full_band_h = abs(to_y(float(band_top_mmr)) - to_y(float(band.min_mmr)))
                    per_div_px = full_band_h / 4.0
                    if per_div_px >= 10.0 * s:
                        div_pen = QPen(
                            QColor(r, g, b_col, 52),
                            max(0.8, 0.9 * s),
                            Qt.PenStyle.CustomDashLine,
                        )
                        div_pen.setDashPattern([3.0, 5.0])
                        for div_idx, div_mmr in band.division_thresholds:
                            y_div = to_y(float(div_mmr))
                            if plot.top() + 2.0 <= y_div <= plot.bottom() - 2.0:
                                painter.setPen(div_pen)
                                painter.drawLine(
                                    QPointF(plot.left() + 2.5 * s, y_div),
                                    QPointF(plot.right(), y_div),
                                )
                                if (
                                    per_div_px >= 14.0 * s
                                    and 0 <= div_idx < len(DIV_ROMAN)
                                    and abs(y_div - last_guide_label_y) >= 12.0 * s
                                ):
                                    last_guide_label_y = y_div
                                    painter.setFont(div_font)
                                    painter.setPen(QColor(r, g, b_col, 155))
                                    lbl_h = 10.5 * s
                                    if y_div >= plot.top() + lbl_h + 1.0:
                                        lbl_y = y_div - lbl_h - 0.5
                                        v_align = Qt.AlignmentFlag.AlignBottom
                                    else:
                                        lbl_y = y_div + 1.0
                                        v_align = Qt.AlignmentFlag.AlignTop
                                    painter.drawText(
                                        QRectF(plot.right() - 78.0 * s, lbl_y, 75.0 * s, lbl_h),
                                        Qt.AlignmentFlag.AlignRight | v_align,
                                        f"Div {DIV_ROMAN[div_idx]} · {div_mmr}",
                                    )

                y_line = to_y(float(band.min_mmr))
                if plot.top() <= y_line <= plot.bottom():
                    painter.setPen(QPen(QColor(r, g, b_col, 72), max(0.8, 1.0 * s)))
                    painter.drawLine(QPointF(plot.left(), y_line), QPointF(plot.right(), y_line))
                    if (
                        abs(y_line - last_guide_label_y) >= 12.0 * s
                        and y_line >= plot.top() + 11.0 * s
                    ):
                        last_guide_label_y = y_line
                        painter.setFont(div_font)
                        painter.setPen(QColor(r, g, b_col, 175))
                        painter.drawText(
                            QRectF(
                                plot.right() - 108.0 * s,
                                y_line - 11.0 * s,
                                105.0 * s,
                                10.5 * s,
                            ),
                            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignBottom,
                            f"{tier_name(band.tier)} · {band.min_mmr}",
                        )
            painter.restore()

        # Dashed baseline at session start MMR
        base_y = to_y(float(baseline))
        dash_pen = QPen(QColor(148, 163, 184, 95), max(1.0, 1.0 * s), Qt.PenStyle.DashLine)
        painter.setPen(dash_pen)
        painter.drawLine(QPointF(plot.left(), base_y), QPointF(plot.right(), base_y))

        # Draw each confirmed segment colored by its own direction:
        # ascending (win) = emerald green, descending (loss) = coral red, flat = slate.
        confirmed_points = points[:confirmed_count]
        if len(confirmed_points) >= 2:
            for idx in range(1, confirmed_count):
                seg_color = self.segment_color(values[idx - 1], values[idx])
                p0 = confirmed_points[idx - 1]
                p1 = confirmed_points[idx]

                # Per-segment subtle area fill under the line
                seg_area = QPainterPath()
                seg_area.moveTo(p0.x(), plot.bottom())
                seg_area.lineTo(p0)
                seg_area.lineTo(p1)
                seg_area.lineTo(p1.x(), plot.bottom())
                seg_area.closeSubpath()

                grad = QLinearGradient(0.0, plot.top(), 0.0, plot.bottom())
                top_fill = QColor(seg_color)
                top_fill.setAlpha(62)
                bot_fill = QColor(seg_color)
                bot_fill.setAlpha(4)
                grad.setColorAt(0.0, top_fill)
                grad.setColorAt(1.0, bot_fill)
                painter.fillPath(seg_area, grad)

            for idx in range(1, confirmed_count):
                seg_color = self.segment_color(values[idx - 1], values[idx])
                stroke_pen = QPen(seg_color, max(1.3, 2.0 * s))
                stroke_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                stroke_pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
                painter.setPen(stroke_pen)
                painter.drawLine(confirmed_points[idx - 1], confirmed_points[idx])

        # Dashed amber preview segment for pending estimated MMR
        if has_estimate and len(points) >= 2:
            est_pen = QPen(QColor(COLOR_PENDING), max(1.3, 1.9 * s), Qt.PenStyle.DashLine)
            est_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(est_pen)
            painter.drawLine(points[-2], points[-1])

        # Data points
        for idx, pt in enumerate(points):
            is_est_point = has_estimate and idx == len(points) - 1
            if is_est_point:
                dot_color = QColor(COLOR_PENDING)
            elif idx == 0:
                dot_color = QColor(COLOR_ACCENT)
            elif values[idx] > values[idx - 1]:
                dot_color = QColor(COLOR_POSITIVE)
            elif values[idx] < values[idx - 1]:
                dot_color = QColor(COLOR_NEGATIVE)
            else:
                dot_color = QColor(COLOR_TEXT_SECONDARY)

            radius = (3.2 if idx == len(points) - 1 else 2.3) * s
            painter.setPen(QPen(QColor(13, 17, 23), max(0.8, 1.0 * s)))
            painter.setBrush(dot_color)
            painter.drawEllipse(pt, radius, radius)

        # Left-axis plot top/bottom MMR labels (matching padded bounds accurately)
        axis_font = QFont("Consolas")
        axis_font.setPointSizeF(max(5.5, 8.0 * s))
        painter.setFont(axis_font)
        painter.setPen(QColor(COLOR_TEXT_MUTED))
        label_h = 14.0 * s
        painter.drawText(
            QRectF(rect.left() + 4.0 * s, plot.top() - 6.0 * s, pad_left - 8.0 * s, label_h),
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            str(round(max_v_plot)),
        )
        painter.drawText(
            QRectF(rect.left() + 4.0 * s, plot.bottom() - 8.0 * s, pad_left - 8.0 * s, label_h),
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            str(round(min_v_plot)),
        )


class _ResizeGripWidget(QWidget):
    """Subtle bottom-right corner handle shown only when unlocked (F9) to scale the HUD."""

    def __init__(self, overlay: OverlayWindow, parent: QWidget) -> None:
        super().__init__(parent)
        self._overlay = overlay
        self._dragging = False
        self._start_global = QPoint()
        self._start_scale = 1.0
        self._start_w = 1
        self._start_h = 1
        self.setCursor(Qt.CursorShape.SizeFDiagCursor)
        self.setToolTip("Arrastra para escalar el overlay")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

    @staticmethod
    def segment_color(prev_val: int, curr_val: int) -> QColor:
        """Return emerald green for ascending, coral red for descending, slate for flat."""
        if curr_val > prev_val:
            return QColor(COLOR_POSITIVE)
        if curr_val < prev_val:
            return QColor(COLOR_NEGATIVE)
        return QColor(COLOR_TEXT_SECONDARY)

    def paintEvent(self, event: QPaintEvent) -> None:
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        pen = QPen(QColor(56, 189, 248, 210), 1.6)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)

        w = float(self.width())
        h = float(self.height())
        # Three crisp diagonal grip lines in bottom-right corner
        for offset in (4.5, 8.5, 12.5):
            if offset < min(w, h) - 1.5:
                painter.drawLine(
                    QPointF(w - offset, h - 2.5),
                    QPointF(w - 2.5, h - offset),
                )

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if not self._overlay.is_locked and event.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            self._start_global = event.globalPosition().toPoint()
            self._start_scale = self._overlay.ui_scale
            self._start_w = max(1, self._overlay.width())
            self._start_h = max(1, self._overlay.height())
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._dragging and not self._overlay.is_locked:
            cur = event.globalPosition().toPoint()
            dx = float(cur.x() - self._start_global.x())
            dy = float(cur.y() - self._start_global.y())
            sw = float(self._start_w)
            sh = float(self._start_h)

            if sh < 100.0 and abs(dy) > abs(dx) * 1.5:
                ratio = 1.0 + (dy / 220.0)
            else:
                ratio = (sw * (sw + dx) + sh * (sh + dy)) / (sw * sw + sh * sh)

            new_scale = clamp_ui_scale(self._start_scale * ratio)
            self._overlay.set_scale(new_scale, emit=False)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._dragging:
            self._dragging = False
            if abs(self._overlay.ui_scale - self._start_scale) >= 0.005:
                self._overlay.scale_changed.emit(self._overlay.ui_scale)
            event.accept()
            return
        super().mouseReleaseEvent(event)


class OverlayWindow(QWidget):
    """Frameless, always-on-top, click-through transparent HUD overlay."""

    position_changed = Signal(int, int)
    scale_changed = Signal(float)
    sync_mmr_requested = Signal()
    visibility_toggled = Signal(bool)

    SCALE_STEP = 0.05
    BASE_WIDTH = 372
    HIDDEN_EDIT_OPACITY = 0.45

    def __init__(
        self,
        *,
        x: int = 24,
        y: int = 24,
        ui_scale: float = 1.0,
        locked: bool = True,
        expanded: bool = False,
        user_visible: bool = True,
        auto_hide_in_match: bool = False,
        max_recent_matches: int = 8,
        debug_mode: bool = False,
    ) -> None:
        super().__init__(None)
        self._scale = clamp_ui_scale(ui_scale)
        self._locked = locked
        self._expanded = expanded
        self._user_visible = bool(user_visible)
        self._auto_hide_in_match = auto_hide_in_match
        self._max_recent_matches = max_recent_matches
        self._debug_mode = debug_mode
        self._debug_issues: list[str] = []
        self._game_active = True
        self._game_minimized = False
        self._on_shown_callback: Callable[[], None] | None = None
        self._unlock_dock: str = "bottom"
        self._drag_card_offset: QPoint | None = None
        self._preferred_pos = QPoint(x, y)
        self._last_snapshot: SessionSnapshot | None = None
        self._sync_state: str = "idle"

        self._sync_reset_timer = QTimer(self)
        self._sync_reset_timer.setSingleShot(True)
        self._sync_reset_timer.setInterval(2500)
        self._sync_reset_timer.timeout.connect(lambda: self.set_sync_state("idle"))

        self._wheel_save_timer = QTimer(self)
        self._wheel_save_timer.setSingleShot(True)
        self._wheel_save_timer.setInterval(250)
        self._wheel_save_timer.timeout.connect(lambda: self.scale_changed.emit(self._scale))

        self._setup_window_flags()
        self._build_ui()
        self.move(x, y)
        self._refresh_visual_mode()

    def _effective_click_through(self) -> bool:
        """Stay click-through while compact & locked; allow clicking F8 Sync MMR when expanded."""
        return self._locked and not self._expanded

    def _setup_window_flags(self) -> None:
        flags = (
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        if self._effective_click_through():
            flags |= Qt.WindowType.WindowTransparentForInput
        self.setWindowFlags(flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)

    def _build_ui(self) -> None:
        self._root_layout = QVBoxLayout(self)
        self._root_layout.setContentsMargins(0, 0, 0, 0)
        self._root_layout.setSpacing(0)
        self._root_layout.setSizeConstraint(QLayout.SizeConstraint.SetFixedSize)

        self._card = QFrame(self)
        self._card.setObjectName("hudCard")
        self._card_layout = QVBoxLayout(self._card)
        self._card_layout.setContentsMargins(12, 9, 12, 9)
        self._card_layout.setSpacing(8)
        self._root_layout.addWidget(self._card)

        # ---- Compact Pill Header ----
        self._pill_row = QHBoxLayout()
        self._pill_row.setContentsMargins(0, 0, 0, 0)
        self._pill_row.setSpacing(6)

        self._pill_label = QLabel(self._card)
        self._pill_label.setTextFormat(Qt.TextFormat.RichText)
        self._pill_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._pill_label.setWordWrap(True)
        self._pill_label.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Preferred,
        )
        self._pill_row.addWidget(self._pill_label)

        self._card_layout.addLayout(self._pill_row)

        # ---- Expanded Panel ----
        self._expanded_panel = QWidget(self._card)
        self._exp_layout = QVBoxLayout(self._expanded_panel)
        self._exp_layout.setContentsMargins(0, 4, 0, 2)
        self._exp_layout.setSpacing(8)

        # Thin horizontal divider
        divider = QFrame(self._expanded_panel)
        divider.setFrameShape(QFrame.Shape.HLine)
        divider.setStyleSheet("background-color: rgba(255, 255, 255, 24); max-height: 1px;")
        self._exp_layout.addWidget(divider)

        # Summary meta row + playlist pills (summary wraps downward inside fixed width)
        self._meta_row = QHBoxLayout()
        self._meta_row.setContentsMargins(0, 0, 0, 0)
        self._meta_row.setSpacing(8)

        self._summary_label = QLabel(self._expanded_panel)
        self._summary_label.setTextFormat(Qt.TextFormat.RichText)
        self._summary_label.setWordWrap(True)
        self._summary_label.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Preferred,
        )
        self._meta_row.addWidget(self._summary_label, 1)

        self._sync_mmr_btn = QPushButton("↻ Sincronizar MMR", self._expanded_panel)
        self._sync_mmr_btn.setObjectName("syncMmrBtn")
        self._sync_mmr_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._sync_mmr_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._sync_mmr_btn.setToolTip("Consultar y sincronizar tu MMR manualmente desde PsyNet")
        self._sync_mmr_btn.clicked.connect(self._on_sync_mmr_clicked)
        self._meta_row.addWidget(
            self._sync_mmr_btn,
            0,
            Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignRight,
        )

        self._exp_layout.addLayout(self._meta_row)

        # Compact desktop-style rank & division progress card (icon + rank + horizontal bar)
        self._division_card = _DivisionProgressCard(self._expanded_panel)
        self._division_card.setVisible(False)
        self._exp_layout.addWidget(self._division_card)

        # QPainter Sparkline
        self._sparkline = MmrSparklineWidget(self._expanded_panel)
        self._exp_layout.addWidget(self._sparkline)

        # Recent matches container
        self._matches_header = QLabel("ÚLTIMOS PARTIDOS", self._expanded_panel)
        self._exp_layout.addWidget(self._matches_header)

        self._matches_list_label = QLabel(self._expanded_panel)
        self._matches_list_label.setTextFormat(Qt.TextFormat.RichText)
        self._matches_list_label.setWordWrap(True)
        self._matches_list_label.setStyleSheet("line-height: 135%;")
        self._exp_layout.addWidget(self._matches_list_label)

        # Optional debug footer inside F8 expanded panel (grows strictly downward, never widens HUD)
        self._debug_container = QFrame(self._expanded_panel)
        self._debug_container.setObjectName("debugBox")
        self._debug_layout = QVBoxLayout(self._debug_container)
        self._debug_layout.setContentsMargins(8, 5, 8, 5)
        self._debug_layout.setSpacing(2)

        self._debug_label = QLabel(self._debug_container)
        self._debug_label.setTextFormat(Qt.TextFormat.RichText)
        self._debug_label.setWordWrap(True)
        self._debug_label.setSizePolicy(
            QSizePolicy.Policy.Ignored,
            QSizePolicy.Policy.Preferred,
        )
        self._debug_layout.addWidget(self._debug_label)
        self._debug_container.setVisible(self._debug_mode)
        self._exp_layout.addWidget(self._debug_container)

        self._card_layout.addWidget(self._expanded_panel)

        # ---- F10 Restore Badge (runtime badge inside real card) ----
        self._footer_bar = QWidget(self._card)
        self._footer_layout = QHBoxLayout(self._footer_bar)
        self._footer_layout.setContentsMargins(0, 2, 0, 0)
        self._footer_layout.setSpacing(6)
        self._footer_layout.addStretch(1)

        self._restore_badge = QLabel("F10: restaurar", self._footer_bar)
        self._restore_badge.setObjectName("restoreBadge")
        self._restore_badge.setVisible(False)
        self._footer_layout.addWidget(self._restore_badge)
        self._footer_layout.addStretch(1)
        self._footer_bar.setVisible(False)
        self._card_layout.addWidget(self._footer_bar)

        # ---- External Darker F9 Edit Drawer (sibling of `_card`, auto-flips bottom/top) ----
        self._unlock_bar = QFrame(self)
        self._unlock_bar.setObjectName("hudUnlockFrame")
        self._unlock_bar_layout = QHBoxLayout(self._unlock_bar)
        self._unlock_bar_layout.setContentsMargins(8, 5, 8, 5)
        self._unlock_bar_layout.setSpacing(4)
        self._unlock_bar_layout.addStretch(1)

        self._scale_down_btn = QPushButton("−", self._unlock_bar)
        self._scale_down_btn.setObjectName("scaleBtn")
        self._scale_down_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._scale_down_btn.setToolTip("Reducir tamaño (rueda abajo)")
        self._scale_down_btn.clicked.connect(lambda _c=False: self.adjust_scale(-self.SCALE_STEP))
        self._unlock_bar_layout.addWidget(self._scale_down_btn)

        self._scale_reset_btn = QPushButton("100%", self._unlock_bar)
        self._scale_reset_btn.setObjectName("scaleValueBtn")
        self._scale_reset_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._scale_reset_btn.setToolTip("Clic para restablecer 100%")
        self._scale_reset_btn.clicked.connect(lambda _c=False: self.set_scale(1.0, emit=True))
        self._unlock_bar_layout.addWidget(self._scale_reset_btn)

        self._scale_up_btn = QPushButton("+", self._unlock_bar)
        self._scale_up_btn.setObjectName("scaleBtn")
        self._scale_up_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._scale_up_btn.setToolTip("Aumentar tamaño (rueda arriba)")
        self._scale_up_btn.clicked.connect(lambda _c=False: self.adjust_scale(self.SCALE_STEP))
        self._unlock_bar_layout.addWidget(self._scale_up_btn)

        self._eye_btn = OverlayEyeButton(visible=self._user_visible, parent=self._unlock_bar)
        self._eye_btn.clicked.connect(self._on_eye_clicked)
        self._unlock_bar_layout.addWidget(self._eye_btn)

        self._unlock_badge = QLabel("F9: fijar", self._unlock_bar)
        self._unlock_badge.setObjectName("unlockBadge")
        self._unlock_badge.setToolTip(
            "Arrastra para mover • Rueda o esquina para escalar • Pulsa F9 para bloquear"
        )
        self._unlock_bar_layout.addWidget(self._unlock_badge)
        self._unlock_bar_layout.addStretch(1)

        self._unlock_bar.setVisible(not self._locked)
        self._root_layout.addWidget(self._unlock_bar)

        # Floating bottom-right corner resize grip (only visible when unlocked)
        self._resize_grip = _ResizeGripWidget(self, self._card)
        self._resize_grip.setVisible(not self._locked)
        self._resize_grip.raise_()

    def _mono_font(self, base_size: float, *, bold: bool = False) -> QFont:
        font = QFont("Cascadia Mono")
        font.setStyleHint(QFont.StyleHint.Monospace)
        font.setPointSizeF(max(5.5, base_size * self._scale))
        font.setBold(bold)
        return font

    def _ui_font(
        self,
        base_size: float,
        *,
        weight: QFont.Weight = QFont.Weight.Normal,
    ) -> QFont:
        font = QFont("Segoe UI")
        font.setPointSizeF(max(5.5, base_size * self._scale))
        font.setWeight(weight)
        return font

    def _px(self, base_px: float, *, minimum: int = 1) -> int:
        return max(minimum, round(base_px * self._scale))

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        _apply_win32_click_through(int(self.winId()), self._effective_click_through())
        self._position_resize_grip()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._position_resize_grip()

    def _position_resize_grip(self) -> None:
        grip_size = max(16, min(28, round(18 * self._scale)))
        self._resize_grip.setFixedSize(grip_size, grip_size)
        pad = max(2, round(3 * self._scale))
        self._resize_grip.move(
            max(0, self._card.width() - grip_size - pad),
            max(0, self._card.height() - grip_size - pad),
        )
        self._resize_grip.raise_()

    @property
    def is_locked(self) -> bool:
        return self._locked

    @property
    def is_expanded(self) -> bool:
        return self._expanded

    @property
    def ui_scale(self) -> float:
        return self._scale

    @property
    def is_user_visible(self) -> bool:
        return self._user_visible

    @property
    def unlock_dock(self) -> str:
        return self._unlock_dock

    def set_user_visible(self, visible: bool, *, emit: bool = False) -> None:
        new_state = bool(visible)
        if self._user_visible == new_state:
            return
        self._user_visible = new_state
        self._eye_btn.set_overlay_visible(new_state)
        self._refresh_visual_mode()
        self._apply_visibility()
        if emit:
            self.visibility_toggled.emit(new_state)

    def _on_eye_clicked(self) -> None:
        self.set_user_visible(not self._user_visible, emit=True)

    def set_scale(self, scale: float, *, emit: bool = False) -> None:
        new_scale = clamp_ui_scale(scale)
        if abs(new_scale - self._scale) < 0.005:
            return
        self._scale = new_scale
        self._refresh_visual_mode()
        if emit:
            self.scale_changed.emit(self._scale)

    def adjust_scale(self, delta: float, *, emit: bool = True) -> None:
        self.set_scale(self._scale + delta, emit=emit)

    def _on_sync_mmr_clicked(self) -> None:
        if self._sync_state == "syncing":
            return
        self.sync_mmr_requested.emit()

    def set_sync_state(self, state: str) -> None:
        """Update visual feedback on the F8 manual MMR sync button ('idle'|'syncing'|'ok'|'error')."""
        self._sync_reset_timer.stop()
        self._sync_state = state
        if state == "syncing":
            self._sync_mmr_btn.setText("↻ Sincronizando...")
            self._sync_mmr_btn.setEnabled(False)
        elif state == "ok":
            self._sync_mmr_btn.setText("✓ MMR sincronizado")
            self._sync_mmr_btn.setEnabled(True)
            self._sync_reset_timer.start()
        elif state == "error":
            self._sync_mmr_btn.setText("! Error de sync")
            self._sync_mmr_btn.setEnabled(True)
            self._sync_reset_timer.start()
        else:
            self._sync_state = "idle"
            self._sync_mmr_btn.setText("↻ Sincronizar MMR")
            self._sync_mmr_btn.setEnabled(True)
        self._sync_mmr_btn.setProperty("syncState", self._sync_state)
        self._sync_mmr_btn.style().unpolish(self._sync_mmr_btn)
        self._sync_mmr_btn.style().polish(self._sync_mmr_btn)

    def set_locked(self, locked: bool) -> None:
        if self._locked == locked:
            return
        self._locked = locked
        ct = self._effective_click_through()
        self.setWindowFlag(Qt.WindowType.WindowTransparentForInput, ct)
        self._refresh_visual_mode()
        self._apply_visibility()
        if self.isVisible():
            _apply_win32_click_through(int(self.winId()), ct)

    def set_expanded(self, expanded: bool) -> None:
        if self._expanded == expanded:
            return
        self._expanded = expanded
        ct = self._effective_click_through()
        self.setWindowFlag(Qt.WindowType.WindowTransparentForInput, ct)
        self._refresh_visual_mode()
        self._apply_visibility()
        if self.isVisible():
            _apply_win32_click_through(int(self.winId()), ct)

    def set_auto_hide(self, enabled: bool) -> None:
        self._auto_hide_in_match = enabled
        self._apply_visibility()

    def set_debug_mode(self, enabled: bool) -> None:
        self._debug_mode = bool(enabled)
        self._render_debug_box()
        self._refresh_visual_mode()

    def set_debug_issues(self, issues: list[str]) -> None:
        self._debug_issues = [item.strip() for item in issues if item and item.strip()][-3:]
        self._render_debug_box()
        if self._debug_mode and self._expanded:
            self._card.updateGeometry()
            self._root_layout.activate()
            self.adjustSize()
            self._ensure_within_screen_bounds()
            self._position_resize_grip()

    def _render_debug_box(self) -> None:
        self._debug_container.setVisible(self._debug_mode)
        if not self._debug_mode:
            return
        if not self._debug_issues:
            self._debug_label.setText(
                f"<span style='color:{COLOR_TEXT_MUTED};'>DEBUG · Sin fallos activos</span>"
            )
            return
        lines_html = "<br/>".join(
            f"<span style='color:{COLOR_NEGATIVE};'>•</span> "
            f"<span style='color:#FCA5A5;'>{self._escape_html(self._soft_wrap_tokens(msg))}</span>"
            for msg in self._debug_issues
        )
        self._debug_label.setText(
            f"<b style='color:{COLOR_PENDING};'>DEBUG · FALLOS</b><br/>{lines_html}"
        )

    @staticmethod
    def _escape_html(text: str) -> str:
        return (
            text.replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
            .replace('"', "&quot;")
        )

    @staticmethod
    def _soft_wrap_tokens(text: str, max_chunk: int = 28) -> str:
        """Insert zero-width break opportunities into long unbroken tokens so width never grows."""
        parts: list[str] = []
        for token in text.split(" "):
            if len(token) > max_chunk:
                chunks = [token[i : i + max_chunk] for i in range(0, len(token), max_chunk)]
                parts.append("\u200b".join(chunks))
            else:
                parts.append(token)
        return " ".join(parts)

    def set_game_active(self, active: bool) -> None:
        """Show/hide overlay based on Rocket League sleep vs active state."""
        self._game_active = active
        self._apply_visibility()

    def set_game_minimized(self, minimized: bool) -> None:
        """Temporarily hide locked overlay while Rocket League is minimized/hidden."""
        new_val = bool(minimized)
        if self._game_minimized == new_val:
            return
        self._game_minimized = new_val
        self._apply_visibility()

    def set_on_shown_callback(self, callback: Callable[[], None] | None) -> None:
        """Optional hook invoked right after `show()` to sync Z-order immediately."""
        self._on_shown_callback = callback

    def _refresh_visual_mode(self) -> None:
        s = self._scale
        card_border_css = f9_card_border_css(
            locked=self._locked, user_visible=self._user_visible
        )
        card_radius = self._px(12, minimum=6)
        badge_radius = self._px(4, minimum=3)
        pad_v = self._px(1, minimum=1)
        pad_h = self._px(6, minimum=3)

        # Fixed horizontal width locked strictly to the user's F9 scale:
        # all extra content (F8 panel, F9/F10 footer, MVP/pending text) grows vertically downward.
        fixed_w = self._px(self.BASE_WIDTH, minimum=230)
        self._card.setFixedWidth(fixed_w)
        self._unlock_bar.setFixedWidth(fixed_w)

        # Scaled layouts
        self._card_layout.setContentsMargins(
            self._px(12, minimum=6),
            self._px(9, minimum=5),
            self._px(12, minimum=6),
            self._px(9, minimum=5),
        )
        self._card_layout.setSpacing(self._px(8, minimum=4))
        self._pill_row.setSpacing(self._px(6, minimum=3))
        self._footer_layout.setContentsMargins(
            0,
            self._px(2, minimum=1),
            0,
            0,
        )
        self._footer_layout.setSpacing(self._px(6, minimum=3))
        self._unlock_bar_layout.setContentsMargins(
            self._px(8, minimum=5),
            self._px(5, minimum=3),
            self._px(8, minimum=5),
            self._px(5, minimum=3),
        )
        self._unlock_bar_layout.setSpacing(self._px(4, minimum=2))
        self._exp_layout.setContentsMargins(0, self._px(4, minimum=2), 0, self._px(2, minimum=1))
        self._exp_layout.setSpacing(self._px(8, minimum=4))
        self._meta_row.setSpacing(self._px(8, minimum=4))

        # Scaled fonts
        self._pill_label.setFont(self._mono_font(10.0, bold=True))
        self._restore_badge.setFont(self._ui_font(7.0, weight=QFont.Weight.DemiBold))
        self._unlock_badge.setFont(self._ui_font(7.0, weight=QFont.Weight.Bold))
        self._scale_down_btn.setFont(self._ui_font(8.0, weight=QFont.Weight.Bold))
        self._scale_up_btn.setFont(self._ui_font(8.0, weight=QFont.Weight.Bold))
        self._scale_reset_btn.setFont(self._mono_font(7.5, bold=True))
        self._summary_label.setFont(self._ui_font(8.0))
        self._division_card.set_scale(s)
        self._matches_header.setFont(self._ui_font(7.0, weight=QFont.Weight.Bold))
        self._matches_header.setStyleSheet(
            f"color: {COLOR_TEXT_MUTED}; letter-spacing: {0.8 * s:.2f}px;"
        )
        self._matches_list_label.setFont(self._mono_font(9.0))
        self._debug_label.setFont(self._mono_font(7.5))
        self._debug_layout.setContentsMargins(
            self._px(8, minimum=4),
            self._px(5, minimum=3),
            self._px(8, minimum=4),
            self._px(5, minimum=3),
        )
        self._render_debug_box()

        # Scaled button sizes & labels
        scale_btn_h = self._px(18, minimum=14)
        scale_btn_w = self._px(18, minimum=14)
        self._scale_down_btn.setFixedSize(scale_btn_w, scale_btn_h)
        self._scale_up_btn.setFixedSize(scale_btn_w, scale_btn_h)
        self._eye_btn.set_scaled_size(scale_btn_h)
        self._eye_btn.set_overlay_visible(self._user_visible)
        self._scale_reset_btn.setFixedHeight(scale_btn_h)
        self._unlock_badge.setFixedHeight(scale_btn_h)
        self._scale_reset_btn.setText(f"{round(s * 100)}%")
        self._scale_down_btn.setEnabled(s > MIN_UI_SCALE + 0.005)
        self._scale_up_btn.setEnabled(s < MAX_UI_SCALE - 0.005)

        sync_btn_h = self._px(21, minimum=15)
        sync_btn_font = self._ui_font(7.2, weight=QFont.Weight.DemiBold)
        self._sync_mmr_btn.setFixedHeight(sync_btn_h)
        self._sync_mmr_btn.setFont(sync_btn_font)

        self._sparkline.set_scale(s)

        drawer_qss = f9_drawer_stylesheet(
            "hudUnlockFrame",
            user_visible=self._user_visible,
            drawer_radius=self._px(8, minimum=5),
            badge_radius=badge_radius,
            badge_pad_x=pad_h,
            scale_val_pad_x=self._px(5, minimum=3),
        )
        self.setStyleSheet(
            f"""
            QFrame#hudCard {{
                background-color: {COLOR_BG};
                border: {card_border_css};
                border-radius: {card_radius}px;
            }}
            QLabel#restoreBadge {{
                color: {COLOR_MVP};
                background-color: rgba(251, 191, 36, 26);
                border: 1px solid rgba(251, 191, 36, 100);
                border-radius: {badge_radius}px;
                padding: {pad_v}px {pad_h}px;
            }}
            QPushButton#syncMmrBtn {{
                background-color: rgba(56, 189, 248, 28);
                color: {COLOR_ACCENT};
                border: 1px solid rgba(56, 189, 248, 120);
                border-radius: {self._px(5, minimum=3)}px;
                padding: 0px {self._px(8, minimum=5)}px;
            }}
            QPushButton#syncMmrBtn:hover {{
                background-color: rgba(56, 189, 248, 55);
                color: {COLOR_TEXT_PRIMARY};
                border-color: rgba(56, 189, 248, 185);
            }}
            QPushButton#syncMmrBtn:disabled {{
                background-color: rgba(255, 255, 255, 12);
                color: {COLOR_TEXT_MUTED};
                border-color: rgba(255, 255, 255, 24);
            }}
            QPushButton#syncMmrBtn[syncState="ok"] {{
                background-color: rgba(16, 185, 129, 34);
                color: {COLOR_POSITIVE};
                border-color: rgba(16, 185, 129, 140);
            }}
            QPushButton#syncMmrBtn[syncState="error"] {{
                background-color: rgba(244, 63, 94, 34);
                color: {COLOR_NEGATIVE};
                border-color: rgba(244, 63, 94, 140);
            }}
            QFrame#debugBox {{
                background-color: rgba(15, 23, 42, 185);
                border: 1px solid rgba(244, 63, 94, 95);
                border-radius: {self._px(6, minimum=4)}px;
            }}
            QFrame#divisionProgressCard {{
                background-color: rgba(20, 25, 33, 185);
                border: 1px solid rgba(255, 255, 255, 22);
                border-radius: {self._px(8, minimum=5)}px;
            }}
            QLabel#divCardRank {{
                color: {COLOR_TEXT_PRIMARY};
            }}
            QLabel#divCardMmr {{
                color: {COLOR_TEXT_SECONDARY};
            }}
            QLabel#divCardDelta {{
                color: {COLOR_TEXT_SECONDARY};
            }}
            {drawer_qss}
            """
        )

        self._unlock_bar.setVisible(not self._locked)
        self._root_layout.setSpacing(0 if self._locked else self._px(4, minimum=3))
        self._resize_grip.setVisible(not self._locked)
        self._sync_footer_visibility()
        self._expanded_panel.setVisible(self._expanded)
        self.setWindowOpacity(
            self.HIDDEN_EDIT_OPACITY if (not self._locked and not self._user_visible) else 1.0
        )
        self.setCursor(
            Qt.CursorShape.ArrowCursor if self._locked else Qt.CursorShape.OpenHandCursor
        )

        self._card.updateGeometry()
        self._sync_window_geometry()
        self._position_resize_grip()

    def _current_card_global_top_left(self) -> QPoint:
        return self.frameGeometry().topLeft() + self._card.pos()

    def _sync_window_geometry(self, *, update_preferred: bool = False) -> None:
        """Keep `_card` flush within screen edges and auto-flip the F9 drawer bottom/top."""
        self._card.updateGeometry()
        self._root_layout.activate()
        card_w = max(self._px(self.BASE_WIDTH, minimum=230), self._card.minimumWidth())
        if self._card.hasHeightForWidth():
            card_h = max(1, self._card.heightForWidth(card_w))
        else:
            card_h = max(1, self._card.sizeHint().height())
        menu_h = self._unlock_bar.sizeHint().height() if not self._locked else 0
        gap = self._root_layout.spacing() if not self._locked else 0

        screen = self.screen()
        if screen is None:
            self._unlock_dock = sync_f9_drawer_dock(
                self._root_layout, self._card, self._unlock_bar, self._unlock_dock, "bottom"
            )
            self._root_layout.activate()
            self.adjustSize()
            if self.pos() != self._preferred_pos:
                self.move(self._preferred_pos)
            return

        clamped_x, clamped_y, dock, win_x, win_y = compute_overlay_f9_placement(
            card_x=self._preferred_pos.x(),
            card_y=self._preferred_pos.y(),
            card_w=card_w,
            card_h=card_h,
            menu_h=menu_h,
            gap=gap,
            screen_geo=screen.geometry(),
            locked=self._locked,
        )
        if update_preferred:
            self._preferred_pos = QPoint(clamped_x, clamped_y)
        self._unlock_dock = sync_f9_drawer_dock(
            self._root_layout, self._card, self._unlock_bar, self._unlock_dock, dock
        )
        self._root_layout.activate()
        self.adjustSize()
        if self.x() != win_x or self.y() != win_y:
            self.move(win_x, win_y)

    def _ensure_within_screen_bounds(self) -> None:
        self._sync_window_geometry(update_preferred=False)

    def _sync_footer_visibility(self) -> None:
        show_restore = bool(
            self._last_snapshot is not None
            and self._last_snapshot.can_restore_previous
            and self._last_snapshot.total_matches == 0
        )
        self._restore_badge.setVisible(show_restore)
        self._footer_bar.setVisible(show_restore)

    def _apply_visibility(self) -> None:
        if (not self._game_active or self._game_minimized) and self._locked:
            if self.isVisible():
                self.hide()
            return

        if not self._user_visible and self._locked:
            if self.isVisible():
                self.hide()
            return

        if (
            self._last_snapshot is not None
            and self._auto_hide_in_match
            and self._last_snapshot.in_match
            and self._locked
        ):
            if self.isVisible():
                self.hide()
            return

        if self._game_active or not self._locked:
            was_visible = self.isVisible()
            if not was_visible:
                self.show()
            _apply_win32_click_through(int(self.winId()), self._effective_click_through())
            if not was_visible and self._on_shown_callback is not None:
                self._on_shown_callback()

    def update_snapshot(self, snapshot: SessionSnapshot) -> None:
        """Re-render HUD text, sparkline, and recent matches from a session snapshot."""
        self._last_snapshot = snapshot
        pl = snapshot.active_playlist

        self._pill_label.setText(self._render_compact_html(pl))
        self._sync_footer_visibility()
        self._summary_label.setText(self._render_summary_html(pl, snapshot.total_matches))
        self._update_division_card(pl)
        self._sparkline.set_data(
            pl.mmr_history,
            pl.start_mmr,
            pl.estimated_mmr,
            playlist_id=snapshot.active_playlist_id,
        )
        self._matches_list_label.setText(
            self._render_recent_matches_html(snapshot.recent_matches(self._max_recent_matches))
        )

        self._sync_window_geometry()
        self._apply_visibility()

    def _render_compact_html(self, pl: PlaylistSessionStats) -> str:
        is_estimated = pl.pending_matches > 0 and (
            pl.estimated_mmr is not None or pl.estimated_net_delta is not None
        )
        if is_estimated and pl.estimated_mmr is not None:
            mmr_str = f"≈{pl.estimated_mmr}"
        elif pl.current_mmr is not None:
            mmr_str = str(pl.current_mmr)
        else:
            mmr_str = "----"

        net = pl.estimated_net_delta if is_estimated else pl.net_mmr_delta
        if net is None or net == 0:
            delta_color = COLOR_TEXT_SECONDARY
        elif is_estimated:
            delta_color = COLOR_PENDING
        elif net > 0:
            delta_color = COLOR_POSITIVE
        else:
            delta_color = COLOR_NEGATIVE
        raw_delta = format_mmr_delta(net if net is not None else 0)
        delta_str = f"≈{raw_delta}" if is_estimated else raw_delta

        if pl.streak_type == "W" and pl.streak_count > 0:
            streak_color = COLOR_POSITIVE
        elif pl.streak_type == "L" and pl.streak_count > 0:
            streak_color = COLOR_NEGATIVE
        else:
            streak_color = COLOR_TEXT_SECONDARY

        pending_dot = (
            f" <span style='color:{COLOR_PENDING};'>●</span>"
            if pl.pending_matches > 0
            else ""
        )

        return (
            f"<span style='color:{COLOR_ACCENT};'>[{pl.short_name}]</span> "
            f"<span style='color:{COLOR_TEXT_PRIMARY};'>{mmr_str}</span> "
            f"<span style='color:{delta_color};'>({delta_str})</span>"
            f"{pending_dot}"
            f"<span style='color:{COLOR_TEXT_MUTED};'>  •  </span>"
            f"<span style='color:{COLOR_POSITIVE};'>{pl.wins}W</span>"
            f"<span style='color:{COLOR_TEXT_MUTED};'> - </span>"
            f"<span style='color:{COLOR_NEGATIVE};'>{pl.losses}L</span>"
            f"<span style='color:{COLOR_TEXT_MUTED};'>  •  </span>"
            f"<span style='color:{COLOR_TEXT_SECONDARY};'>Racha: </span>"
            f"<span style='color:{streak_color};'>{pl.streak_text}</span>"
        )

    def _render_summary_html(self, pl: PlaylistSessionStats, total_matches: int) -> str:
        start_str = str(pl.start_mmr) if pl.start_mmr is not None else "—"
        if pl.pending_matches > 0 and pl.estimated_mmr is not None:
            curr_str = f"≈{pl.estimated_mmr}"
        elif pl.current_mmr is not None:
            curr_str = str(pl.current_mmr)
        else:
            curr_str = "—"
        wr_str = f"{pl.win_rate:.0f}%" if pl.matches_played > 0 else "—"
        extra_badges: list[str] = []
        if pl.mvps > 0:
            extra_badges.append(
                f"<span style='color:{COLOR_MVP};'>★&nbsp;{pl.mvps}&nbsp;MVP</span>"
            )
        if pl.pending_matches > 0:
            extra_badges.append(
                f"<span style='color:{COLOR_PENDING};'>{pl.pending_matches}&nbsp;pend.</span>"
            )
        extra_line = f"<br/>{' • '.join(extra_badges)}" if extra_badges else ""
        return (
            f"<span style='color:{COLOR_TEXT_SECONDARY};'>"
            f"Inicio&nbsp;<b style='color:{COLOR_TEXT_PRIMARY};'>{start_str}</b>&nbsp;→&nbsp;"
            f"<b style='color:{COLOR_TEXT_PRIMARY};'>{curr_str}</b>"
            f" • WR&nbsp;<b style='color:{COLOR_TEXT_PRIMARY};'>{wr_str}</b>"
            f" • Sesión:&nbsp;<b style='color:{COLOR_TEXT_PRIMARY};'>{total_matches}</b>"
            f"{extra_line}</span>"
        )

    def _update_division_card(self, pl: PlaylistSessionStats) -> None:
        """Update compact F8 division progress card (icon, rank, -down / bar / +up)."""
        is_estimated = pl.pending_matches > 0 and pl.estimated_mmr is not None
        ref_mmr = pl.estimated_mmr if is_estimated else pl.current_mmr
        if ref_mmr is None:
            self._division_card.set_progress(None)
            return
        prog = compute_rank_progress(
            pl.playlist_id,
            ref_mmr,
            tier=pl.current_tier,
            division=pl.current_division,
        )
        self._division_card.set_progress(prog, is_estimated=is_estimated)

    def _render_recent_matches_html(self, matches: list[MatchRecord]) -> str:
        if not matches:
            return (
                f"<span style='color:{COLOR_TEXT_MUTED};'>"
                "Sin partidos registrados en esta sesión."
                "</span>"
            )

        rows: list[str] = []
        for match in matches:
            res_color = COLOR_POSITIVE if match.result == "W" else COLOR_NEGATIVE
            if match.is_pending or match.mmr_delta is None:
                delta_color = COLOR_PENDING if match.is_pending else COLOR_TEXT_MUTED
                if match.is_pending and match.estimated_mmr_delta is not None:
                    delta_txt = f"≈{format_mmr_delta(match.estimated_mmr_delta)}"
                else:
                    delta_txt = "…"
            elif match.mmr_delta > 0:
                delta_color = COLOR_POSITIVE
                delta_txt = f"+{match.mmr_delta}"
            elif match.mmr_delta < 0:
                delta_color = COLOR_NEGATIVE
                delta_txt = f"{match.mmr_delta}"
            else:
                delta_color = COLOR_TEXT_SECONDARY
                delta_txt = "+0"

            sep = f"<span style='color:{COLOR_TEXT_MUTED};'> | </span>"
            mvp_badge = (
                f" <span style='color:{COLOR_MVP}; font-weight:bold;'>★ MVP</span>"
                if match.is_mvp
                else ""
            )
            row = (
                f"<span style='color:{COLOR_TEXT_MUTED};'>#{match.sequence_number:<2}</span>"
                f"{sep}"
                f"<span style='color:{COLOR_ACCENT};'>{match.playlist_label}</span>"
                f"{sep}"
                f"<span style='color:{res_color}; font-weight:bold;'>{match.result}</span>"
                f"{sep}"
                f"<span style='color:{COLOR_TEXT_PRIMARY};'>{match.score_text:<3}</span>"
                f"{sep}"
                f"<span style='color:{delta_color}; font-weight:bold;'>{delta_txt}</span>"
                f"{mvp_badge}"
            )
            rows.append(row)

        return "<br/>".join(rows)

    # ---- Mouse dragging & wheel scaling when unlocked (F9) ----
    def wheelEvent(self, event: QWheelEvent) -> None:
        if not self._locked:
            delta_y = event.angleDelta().y()
            if delta_y != 0:
                step = self.SCALE_STEP if delta_y > 0 else -self.SCALE_STEP
                before = self._scale
                self.set_scale(self._scale + step, emit=False)
                if abs(self._scale - before) >= 0.005:
                    self._wheel_save_timer.start()
                event.accept()
                return
        super().wheelEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if not self._locked and event.button() == Qt.MouseButton.LeftButton:
            self._drag_card_offset = (
                event.globalPosition().toPoint() - self._current_card_global_top_left()
            )
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if not self._locked and self._drag_card_offset is not None:
            self._preferred_pos = event.globalPosition().toPoint() - self._drag_card_offset
            self._sync_window_geometry(update_preferred=True)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if not self._locked and self._drag_card_offset is not None:
            self._drag_card_offset = None
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            self._sync_window_geometry(update_preferred=True)
            self.position_changed.emit(self._preferred_pos.x(), self._preferred_pos.y())
            event.accept()
            return
        super().mouseReleaseEvent(event)
