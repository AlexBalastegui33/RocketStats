"""Minimalist dark desktop dashboard for RocketStats historical MMR & match analytics.

Pure PySide6 + QPainter (zero external plotting libraries, 100% compatible with
the frozen `launcher.py` runtime). Displays:
- Latest recorded MMR with rank badge & division progression bar
- Rolling 1-day, 7-day, and 30-day MMR delta & W/L summary cards
- Interactive historical MMR chart overlaid with rank tier bands & rank logos
- Monthly activity calendar (Monday-first) with click-to-filter day selection
- Scrollable match history with scores, MMR transitions, rank badges & MVPs
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from functools import lru_cache

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (
    QCloseEvent,
    QColor,
    QFont,
    QIcon,
    QLinearGradient,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMainWindow,
    QPushButton,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from src.dashboard_analytics import (
    DashboardDataset,
    DayActivity,
    MmrHistoryPoint,
    PeriodSummary,
    RankBand,
    build_dashboard_dataset,
)
from src.database import TrackerDatabase
from src.models import MatchRecord, format_mmr_delta
from src.rank_thresholds import (
    DIV_ROMAN,
    division_label,
    infer_tier_division,
    rank_tint_rgb,
    resolve_rank_icon_path,
    tier_name,
)
from src.system.update_checker import get_installed_version
from src.ui.tray import create_tray_icon

# Restrained minimalist dark palette
BG_WINDOW = "#0B0F14"
BG_CARD = "#121720"
BG_ELEVATED = "#18202B"
BG_HOVER = "#1F2A38"
BORDER_SUBTLE = "rgba(255, 255, 255, 0.06)"
BORDER_STRONG = "rgba(255, 255, 255, 0.12)"

TEXT_PRIMARY = "#E6EDF3"
TEXT_SECONDARY = "#94A3B8"
TEXT_MUTED = "#64748B"

ACCENT_BLUE = "#60A5FA"
COLOR_POS = "#34D399"
COLOR_NEG = "#F87171"
COLOR_MVP = "#FBBF24"

_MONTH_NAMES_ES: tuple[str, ...] = (
    "",
    "Enero",
    "Febrero",
    "Marzo",
    "Abril",
    "Mayo",
    "Junio",
    "Julio",
    "Agosto",
    "Septiembre",
    "Octubre",
    "Noviembre",
    "Diciembre",
)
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
_WEEKDAYS_ES: tuple[str, ...] = ("L", "M", "X", "J", "V", "S", "D")


@lru_cache(maxsize=32)
def _load_rank_pixmap(tier: int) -> QPixmap:
    path = resolve_rank_icon_path(tier)
    if path.is_file():
        pm = QPixmap(str(path))
        if not pm.isNull():
            return pm
    return QPixmap()


@lru_cache(maxsize=64)
def _load_rank_icon(tier: int, size_px: int = 18) -> QIcon:
    pm = _load_rank_pixmap(tier)
    if pm.isNull():
        return QIcon()
    scaled = pm.scaled(
        size_px,
        size_px,
        Qt.AspectRatioMode.KeepAspectRatio,
        Qt.TransformationMode.SmoothTransformation,
    )
    return QIcon(scaled)


def _format_local_datetime(dt: datetime, *, include_year: bool = False) -> str:
    local_dt = (
        dt.replace(tzinfo=timezone.utc).astimezone() if dt.tzinfo is None else dt.astimezone()
    )
    mon = _MONTH_SHORT_ES[local_dt.month]
    if include_year:
        return f"{local_dt.day} {mon} {local_dt.year}, {local_dt.strftime('%H:%M')}"
    return f"{local_dt.day} {mon} · {local_dt.strftime('%H:%M')}"


def _format_short_date(d: date) -> str:
    return f"{d.day} {_MONTH_SHORT_ES[d.month]}"


def _days_in_month(year: int, month: int) -> int:
    first_next = date(year + 1, 1, 1) if month == 12 else date(year, month + 1, 1)
    return (first_next - date(year, month, 1)).days


def _delta_color_hex(delta: int) -> str:
    if delta > 0:
        return COLOR_POS
    if delta < 0:
        return COLOR_NEG
    return TEXT_SECONDARY


class MmrHistoryChartWidget(QWidget):
    """Interactive historical MMR line chart with horizontal rank-tier reference bands & logos."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._points: list[MmrHistoryPoint] = []
        self._rank_bands: list[RankBand] = []
        self._playlist_id: int = 11
        self._hover_idx: int | None = None
        self._plotted_coords: list[QPointF] = []
        self.setMinimumHeight(195)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMouseTracking(True)

    def set_data(
        self,
        points: list[MmrHistoryPoint],
        rank_bands: list[RankBand],
        playlist_id: int,
    ) -> None:
        self._points = list(points)
        self._rank_bands = list(rank_bands)
        self._playlist_id = playlist_id
        self._hover_idx = None
        self._plotted_coords = []
        self.update()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if not self._plotted_coords:
            super().mouseMoveEvent(event)
            return
        mx = event.position().x()
        best_idx = 0
        best_dist = abs(self._plotted_coords[0].x() - mx)
        for idx, pt in enumerate(self._plotted_coords[1:], start=1):
            dist = abs(pt.x() - mx)
            if dist < best_dist:
                best_dist = dist
                best_idx = idx
        new_hover = best_idx if best_dist <= 42.0 else None
        if new_hover != self._hover_idx:
            self._hover_idx = new_hover
            self.update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event: object) -> None:
        if self._hover_idx is not None:
            self._hover_idx = None
            self.update()
        super().leaveEvent(event)  # type: ignore[arg-type]

    def paintEvent(self, _event: object) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        w = float(self.width())
        h = float(self.height())
        if w < 120.0 or h < 80.0:
            return

        if not self._points:
            painter.setPen(QColor(TEXT_MUTED))
            font = QFont("Segoe UI", 10)
            painter.setFont(font)
            painter.drawText(
                QRectF(0.0, 0.0, w, h),
                Qt.AlignmentFlag.AlignCenter,
                "Aún no hay suficientes registros de MMR en este periodo.",
            )
            return

        left_pad = 86.0
        right_pad = 18.0
        top_pad = 16.0
        bottom_pad = 28.0
        plot_w = max(40.0, w - left_pad - right_pad)
        plot_h = max(40.0, h - top_pad - bottom_pad)
        plot_rect = QRectF(left_pad, top_pad, plot_w, plot_h)

        mmrs = [p.mmr for p in self._points]
        raw_lo = min(mmrs)
        raw_hi = max(mmrs)
        span = max(raw_hi - raw_lo, 40)
        pad_y = max(25, round(span * 0.22))
        y_min = float(raw_lo - pad_y)
        y_max = float(raw_hi + pad_y)
        y_span = max(1.0, y_max - y_min)

        def map_y(mmr_val: float) -> float:
            ratio = (mmr_val - y_min) / y_span
            return top_pad + plot_h * (1.0 - ratio)

        # 1. Rank-tier horizontal bands (subtle rank-matched tint) & division hairlines
        visible_bands = [
            b
            for b in self._rank_bands
            if b.max_mmr >= y_min - 40 and b.min_mmr <= y_max + 40
        ]

        div_font = QFont("Cascadia Mono", 7)
        painter.save()
        painter.setClipRect(plot_rect)
        for band in visible_bands:
            r, g, b_col = rank_tint_rgb(band.tier)
            # Extend upper boundary to next tier's min_mmr so bands meet seamlessly
            next_band = next((nb for nb in self._rank_bands if nb.tier == band.tier + 1), None)
            if next_band is not None:
                band_top_mmr = next_band.min_mmr
            else:
                band_top_mmr = max(band.max_mmr, int(y_max) + 50)

            y_top = max(top_pad, min(top_pad + plot_h, map_y(float(band_top_mmr))))
            y_bot = max(top_pad, min(top_pad + plot_h, map_y(float(band.min_mmr))))
            if y_bot > y_top:
                # Subtle tint matched to rank family; slight alpha step differentiates I/II/III
                sub_alpha = 18 if (band.tier % 2 == 0) else 12
                painter.fillRect(
                    QRectF(left_pad, y_top, plot_w, y_bot - y_top),
                    QColor(r, g, b_col, sub_alpha),
                )
                # Whisper-thin left edge accent strip anchoring the rank section
                painter.fillRect(
                    QRectF(left_pad, y_top, 2.5, y_bot - y_top),
                    QColor(r, g, b_col, 95),
                )

            # Subtle dashed division lines (Div II / III / IV) when enough vertical room
            if band.division_thresholds:
                full_band_h_px = abs(map_y(float(band_top_mmr)) - map_y(float(band.min_mmr)))
                per_div_px = full_band_h_px / 4.0
                if per_div_px >= 14.0:
                    div_pen = QPen(QColor(r, g, b_col, 48), 1.0, Qt.PenStyle.CustomDashLine)
                    div_pen.setDashPattern([3.0, 5.0])
                    for div_idx, div_mmr in band.division_thresholds:
                        y_div = map_y(float(div_mmr))
                        if top_pad + 3.0 <= y_div <= top_pad + plot_h - 3.0:
                            painter.setPen(div_pen)
                            painter.drawLine(
                                QPointF(left_pad + 3.0, y_div),
                                QPointF(left_pad + plot_w, y_div),
                            )
                            if per_div_px >= 22.0 and 0 <= div_idx < len(DIV_ROMAN):
                                painter.setFont(div_font)
                                painter.setPen(QColor(r, g, b_col, 125))
                                painter.drawText(
                                    QRectF(left_pad + plot_w - 72.0, y_div - 13.0, 68.0, 12.0),
                                    Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignBottom,
                                    f"Div {DIV_ROMAN[div_idx]}",
                                )

            # Horizontal tier threshold separator (slightly clearer than division dashes)
            y_line = map_y(float(band.min_mmr))
            if top_pad <= y_line <= top_pad + plot_h:
                tier_pen = QPen(QColor(r, g, b_col, 56), 1.0, Qt.PenStyle.SolidLine)
                painter.setPen(tier_pen)
                painter.drawLine(QPointF(left_pad, y_line), QPointF(left_pad + plot_w, y_line))
        painter.restore()

        # Left Y-axis: rank icon + MMR threshold for each visible tier (avoiding overlaps)
        axis_font = QFont("Cascadia Mono", 8)
        painter.setFont(axis_font)
        last_label_y = -100.0
        for band in reversed(visible_bands):
            next_band = next((b for b in self._rank_bands if b.tier == band.tier + 1), None)
            band_top_mmr = next_band.min_mmr if next_band is not None else int(y_max)
            y_top = max(top_pad, map_y(float(band_top_mmr)))
            y_bot = min(top_pad + plot_h, map_y(float(band.min_mmr)))
            mid_y = (y_top + y_bot) * 0.5
            if abs(mid_y - last_label_y) < 24.0:
                continue
            if mid_y < top_pad + 6.0 or mid_y > top_pad + plot_h - 6.0:
                continue
            last_label_y = mid_y

            pm = _load_rank_pixmap(band.tier)
            if not pm.isNull():
                icon_sz = 20.0
                painter.drawPixmap(
                    QRectF(10.0, mid_y - icon_sz * 0.5, icon_sz, icon_sz),
                    pm,
                    QRectF(pm.rect()),
                )
            painter.setPen(QColor(TEXT_MUTED))
            painter.drawText(
                QRectF(34.0, mid_y - 9.0, left_pad - 42.0, 18.0),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                str(band.min_mmr),
            )

        # If all points sit within a single narrow band, also draw min/max MMR ticks subtly
        if len(visible_bands) <= 1:
            painter.setPen(QColor(TEXT_MUTED))
            for val in (raw_hi, raw_lo):
                yy = map_y(float(val))
                painter.drawLine(
                    QPointF(left_pad, yy),
                    QPointF(left_pad + plot_w, yy),
                )
                painter.drawText(
                    QRectF(34.0, yy - 9.0, left_pad - 42.0, 18.0),
                    Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                    str(val),
                )

        # 2. Compute X positions (evenly spaced chronologically for crisp match readability)
        n = len(self._points)
        coords: list[QPointF] = []
        if n == 1:
            coords.append(QPointF(left_pad + plot_w * 0.5, map_y(float(self._points[0].mmr))))
        else:
            step = plot_w / float(n - 1)
            for idx, pt in enumerate(self._points):
                coords.append(QPointF(left_pad + idx * step, map_y(float(pt.mmr))))
        self._plotted_coords = coords

        # 3. Subtle area fill + crisp cool-blue curve
        if n >= 2:
            line_path = QPainterPath()
            line_path.moveTo(coords[0])
            for pt in coords[1:]:
                line_path.lineTo(pt)

            area_path = QPainterPath(line_path)
            area_path.lineTo(QPointF(coords[-1].x(), top_pad + plot_h))
            area_path.lineTo(QPointF(coords[0].x(), top_pad + plot_h))
            area_path.closeSubpath()

            area_grad = QLinearGradient(0.0, top_pad, 0.0, top_pad + plot_h)
            area_grad.setColorAt(0.0, QColor(96, 165, 250, 42))
            area_grad.setColorAt(1.0, QColor(96, 165, 250, 2))
            painter.fillPath(area_path, area_grad)

            line_pen = QPen(QColor(ACCENT_BLUE), 2.1)
            line_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            line_pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            painter.setPen(line_pen)
            painter.drawPath(line_path)

        # 4. Data point markers (clean minimal dots when <= 45 points)
        show_dots = n <= 45
        for idx, (pt, coord) in enumerate(zip(self._points, coords)):
            is_hovered = idx == self._hover_idx
            is_last = idx == n - 1
            if not (show_dots or is_hovered or is_last):
                continue
            dot_color = QColor(ACCENT_BLUE)
            if pt.delta is not None:
                if pt.delta > 0:
                    dot_color = QColor(COLOR_POS)
                elif pt.delta < 0:
                    dot_color = QColor(COLOR_NEG)
            radius = 4.6 if is_hovered else (3.6 if is_last else 2.6)
            painter.setPen(QPen(QColor(BG_CARD), 1.4))
            painter.setBrush(dot_color)
            painter.drawEllipse(coord, radius, radius)

        # 5. X-axis date ticks (up to 6 clean labels along the bottom)
        painter.setPen(QColor(TEXT_MUTED))
        x_font = QFont("Segoe UI", 8)
        painter.setFont(x_font)
        tick_indices = (
            [0]
            if n == 1
            else sorted({round(i * (n - 1) / min(5, n - 1)) for i in range(min(6, n))})
        )
        span_days = (
            (self._points[-1].timestamp - self._points[0].timestamp).total_seconds() / 86400.0
            if n >= 2
            else 0.0
        )
        show_time = span_days <= 3.0
        for ti in tick_indices:
            local_ts = self._points[ti].timestamp.astimezone()
            if show_time:
                label = f"{local_ts.day} {_MONTH_SHORT_ES[local_ts.month]} {local_ts:%H:%M}"
                lbl_w = 82.0
            else:
                label = f"{local_ts.day} {_MONTH_SHORT_ES[local_ts.month]}"
                lbl_w = 64.0
            cx = coords[ti].x()
            rx = max(left_pad - 10.0, min(cx - lbl_w * 0.5, w - right_pad - lbl_w + 4.0))
            rect = QRectF(rx, top_pad + plot_h + 6.0, lbl_w, 18.0)
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, label)

        # 6. Interactive hover crosshair + floating minimalist tooltip
        if self._hover_idx is not None and 0 <= self._hover_idx < n:
            hp = self._points[self._hover_idx]
            hc = coords[self._hover_idx]

            cross_pen = QPen(QColor(255, 255, 255, 36), 1.0, Qt.PenStyle.DashLine)
            painter.setPen(cross_pen)
            painter.drawLine(QPointF(hc.x(), top_pad), QPointF(hc.x(), top_pad + plot_h))

            tip_w = 186.0
            tip_h = 62.0
            tip_x = hc.x() + 12.0
            if tip_x + tip_w > w - 10.0:
                tip_x = hc.x() - tip_w - 12.0
            tip_x = max(left_pad + 4.0, tip_x)
            tip_y = max(top_pad + 4.0, min(hc.y() - tip_h * 0.5, top_pad + plot_h - tip_h - 4.0))

            tip_rect = QRectF(tip_x, tip_y, tip_w, tip_h)
            tip_path = QPainterPath()
            tip_path.addRoundedRect(tip_rect, 8.0, 8.0)

            # Soft outer shadow so the dark card cleanly separates from the chart behind it
            shadow_path = QPainterPath()
            shadow_path.addRoundedRect(tip_rect.adjusted(-1.0, 2.0, 1.0, 4.0), 9.0, 9.0)
            painter.fillPath(shadow_path, QColor(0, 0, 0, 120))

            # Dark card fill + subtle neutral border (explicit NoBrush so stroke doesn't refill!)
            tr, tg, tb = rank_tint_rgb(hp.tier)
            painter.fillPath(tip_path, QColor(13, 18, 26, 248))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(tr, tg, tb, 85), 1.0))
            painter.drawPath(tip_path)

            pm = _load_rank_pixmap(hp.tier)
            if not pm.isNull():
                painter.drawPixmap(
                    QRectF(tip_x + 10.0, tip_y + 13.0, 34.0, 34.0),
                    pm,
                    QRectF(pm.rect()),
                )

            text_x = tip_x + 52.0
            text_w = tip_w - 60.0

            # Line 1: MMR + delta
            mmr_font = QFont("Cascadia Mono", 10, QFont.Weight.Bold)
            painter.setFont(mmr_font)
            painter.setPen(QColor("#F1F5F9"))
            painter.drawText(
                QRectF(text_x, tip_y + 7.0, text_w, 16.0),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                f"{hp.mmr} MMR",
            )
            if hp.delta is not None:
                painter.setPen(QColor(_delta_color_hex(hp.delta)))
                painter.drawText(
                    QRectF(text_x, tip_y + 7.0, text_w, 16.0),
                    Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                    format_mmr_delta(hp.delta),
                )

            # Line 2: Rank & Division
            rank_font = QFont("Segoe UI", 8, QFont.Weight.DemiBold)
            painter.setFont(rank_font)
            painter.setPen(QColor("#CBD5E1"))
            div_txt = division_label(hp.tier, hp.division)
            rank_line = f"{tier_name(hp.tier)} · {div_txt}" if div_txt else tier_name(hp.tier)
            painter.drawText(
                QRectF(text_x, tip_y + 24.0, text_w, 15.0),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                rank_line,
            )

            # Line 3: Timestamp
            ts_font = QFont("Segoe UI", 7.5)
            painter.setFont(ts_font)
            painter.setPen(QColor(TEXT_SECONDARY))
            painter.drawText(
                QRectF(text_x, tip_y + 40.0, text_w, 14.0),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                _format_local_datetime(hp.timestamp),
            )


class ActivityCalendarWidget(QFrame):
    """Minimalist dark monthly calendar highlighting played days and net MMR deltas."""

    day_selected = Signal(object)  # date | None

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("dashCard")
        today = date.today()
        self._year = today.year
        self._month = today.month
        self._activities: dict[date, DayActivity] = {}
        self._selected_day: date | None = None
        self._day_buttons: list[QPushButton] = []
        self._cell_dates: list[date | None] = [None] * 42

        # Keep calendar at a fixed default width & minimum height so cells/fonts never squash.
        self.setFixedWidth(400)
        self.setMinimumHeight(324)

        self._build_ui()
        self._render_month()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(8)

        # Header row: Title + month navigation
        top = QHBoxLayout()
        top.setSpacing(6)

        title = QLabel("Calendario", self)
        title.setObjectName("sectionTitle")
        top.addWidget(title)
        top.addStretch(1)

        self._prev_btn = QPushButton("‹", self)
        self._prev_btn.setObjectName("calNavBtn")
        self._prev_btn.setFixedSize(26, 24)
        self._prev_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._prev_btn.clicked.connect(self._go_prev_month)
        top.addWidget(self._prev_btn)

        self._month_label = QLabel(self)
        self._month_label.setObjectName("calMonthLabel")
        self._month_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._month_label.setMinimumWidth(116)
        top.addWidget(self._month_label)

        self._next_btn = QPushButton("›", self)
        self._next_btn.setObjectName("calNavBtn")
        self._next_btn.setFixedSize(26, 24)
        self._next_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._next_btn.clicked.connect(self._go_next_month)
        top.addWidget(self._next_btn)

        self._today_btn = QPushButton("Hoy", self)
        self._today_btn.setObjectName("calTodayBtn")
        self._today_btn.setFixedHeight(24)
        self._today_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._today_btn.clicked.connect(self._go_today)
        top.addWidget(self._today_btn)

        root.addLayout(top)

        # Grid: 1 header row + 6 week rows x 7 columns
        self._grid = QGridLayout()
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setHorizontalSpacing(5)
        self._grid.setVerticalSpacing(4)

        for col, wd in enumerate(_WEEKDAYS_ES):
            lbl = QLabel(wd, self)
            lbl.setObjectName("calWeekday")
            lbl.setFixedWidth(48)
            lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self._grid.addWidget(lbl, 0, col)

        for row in range(6):
            for col in range(7):
                idx = row * 7 + col
                btn = QPushButton(self)
                btn.setObjectName("calCell")
                btn.setFixedSize(48, 34)
                btn.setCursor(Qt.CursorShape.PointingHandCursor)
                btn.clicked.connect(lambda _c=False, i=idx: self._on_cell_clicked(i))
                self._grid.addWidget(btn, row + 1, col)
                self._day_buttons.append(btn)

        root.addLayout(self._grid)
        root.addStretch(1)

        # Subtle legend footer
        footer = QHBoxLayout()
        footer.setSpacing(12)
        self._summary_lbl = QLabel("", self)
        self._summary_lbl.setObjectName("mutedCaption")
        footer.addWidget(self._summary_lbl)
        footer.addStretch(1)
        hint = QLabel("Clic en un día para filtrar", self)
        hint.setObjectName("mutedCaption")
        footer.addWidget(hint)
        root.addLayout(footer)

    def set_activities(
        self,
        activities: dict[date, DayActivity],
        *,
        selected_day: date | None = None,
        jump_to_latest: bool = False,
    ) -> None:
        self._activities = dict(activities)
        self._selected_day = selected_day
        if jump_to_latest and self._activities:
            latest = max(self._activities.keys())
            self._year = latest.year
            self._month = latest.month
        self._render_month()

    def clear_selection(self) -> None:
        if self._selected_day is not None:
            self._selected_day = None
            self._render_month()

    def _go_prev_month(self) -> None:
        if self._month == 1:
            self._year -= 1
            self._month = 12
        else:
            self._month -= 1
        self._render_month()

    def _go_next_month(self) -> None:
        if self._month == 12:
            self._year += 1
            self._month = 1
        else:
            self._month += 1
        self._render_month()

    def _go_today(self) -> None:
        today = date.today()
        self._year = today.year
        self._month = today.month
        self._render_month()

    def _on_cell_clicked(self, idx: int) -> None:
        if 0 <= idx < len(self._cell_dates):
            clicked_day = self._cell_dates[idx]
            if clicked_day is not None:
                self._on_day_clicked(clicked_day)

    def _on_day_clicked(self, clicked_day: date) -> None:
        if self._selected_day == clicked_day:
            self._selected_day = None
        else:
            self._selected_day = clicked_day
        self._render_month()
        self.day_selected.emit(self._selected_day)

    def _render_month(self) -> None:
        self._month_label.setText(f"{_MONTH_NAMES_ES[self._month]} {self._year}")
        first_day = date(self._year, self._month, 1)
        start_col = first_day.weekday()  # 0 = Monday .. 6 = Sunday
        total_days = _days_in_month(self._year, self._month)
        today = date.today()

        played_days_in_month = 0
        played_matches_in_month = 0

        for idx, btn in enumerate(self._day_buttons):
            day_num = idx - start_col + 1
            if day_num < 1 or day_num > total_days:
                self._cell_dates[idx] = None
                btn.setText("")
                btn.setEnabled(False)
                btn.setToolTip("")
                btn.setProperty("calState", "empty")
                btn.setProperty("calSelected", False)
                btn.setProperty("calToday", False)
                btn.style().unpolish(btn)
                btn.style().polish(btn)
                continue

            cur_date = date(self._year, self._month, day_num)
            self._cell_dates[idx] = cur_date
            act = self._activities.get(cur_date)
            is_selected = self._selected_day == cur_date
            is_today = cur_date == today

            if act is not None:
                played_days_in_month += 1
                played_matches_in_month += act.matches
                delta_str = format_mmr_delta(act.net_delta)
                btn.setText(f"{day_num}\n{delta_str}")
                state = "pos" if act.net_delta > 0 else ("neg" if act.net_delta < 0 else "flat")
                btn.setToolTip(
                    f"{_format_short_date(cur_date)} {cur_date.year}\n"
                    f"{act.matches} partidos ({act.wins}W - {act.losses}L) · {delta_str} MMR"
                    + (f" · ★ {act.mvps} MVP" if act.mvps > 0 else "")
                )
            else:
                btn.setText(str(day_num))
                state = "idle"
                btn.setToolTip(f"{_format_short_date(cur_date)} — Sin partidos")

            btn.setEnabled(True)
            btn.setProperty("calState", state)
            btn.setProperty("calSelected", is_selected)
            btn.setProperty("calToday", is_today)
            btn.style().unpolish(btn)
            btn.style().polish(btn)

        if played_days_in_month > 0:
            self._summary_lbl.setText(
                f"{played_days_in_month} día(s) · {played_matches_in_month} partidos este mes"
            )
        else:
            self._summary_lbl.setText("Sin actividad en este mes")


class _MiniProgressBar(QWidget):
    """Smooth resolution-independent division progress bar."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._ratio = 0.0
        self.setFixedHeight(5)

    def set_ratio(self, ratio: float) -> None:
        self._ratio = max(0.0, min(1.0, float(ratio)))
        self.update()

    def paintEvent(self, event: object) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w = float(self.width())
        h = float(self.height())
        r = h * 0.5
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(255, 255, 255, 22))
        painter.drawRoundedRect(QRectF(0.0, 0.0, w, h), r, r)
        fill_w = max(h, w * self._ratio) if self._ratio > 0.0 else 0.0
        if fill_w > 0.0:
            painter.setBrush(QColor(ACCENT_BLUE))
            painter.drawRoundedRect(QRectF(0.0, 0.0, min(w, fill_w), h), r, r)


class _PeriodStatCard(QFrame):
    """Minimalist dark KPI card for Último día / Última semana / Último mes."""

    def __init__(self, title: str, subtitle: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("dashCard")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(6)

        header = QHBoxLayout()
        self._title_lbl = QLabel(title, self)
        self._title_lbl.setObjectName("cardEyebrow")
        header.addWidget(self._title_lbl)
        header.addStretch(1)
        sub_lbl = QLabel(subtitle, self)
        sub_lbl.setObjectName("mutedCaption")
        header.addWidget(sub_lbl)
        layout.addLayout(header)

        self._delta_lbl = QLabel("—", self)
        self._delta_lbl.setObjectName("kpiDelta")
        layout.addWidget(self._delta_lbl)

        self._meta_lbl = QLabel("Sin partidos", self)
        self._meta_lbl.setObjectName("kpiMeta")
        layout.addWidget(self._meta_lbl)

    def set_summary(self, summary: PeriodSummary) -> None:
        if not summary.has_data and summary.total_matches == 0:
            self._delta_lbl.setText("—")
            self._delta_lbl.setStyleSheet(f"color: {TEXT_MUTED};")
            self._meta_lbl.setText("Sin partidos registrados")
            return

        delta_txt = format_mmr_delta(summary.net_delta)
        self._delta_lbl.setText(f"{delta_txt} MMR")
        self._delta_lbl.setStyleSheet(f"color: {_delta_color_hex(summary.net_delta)};")

        if summary.total_matches > 0:
            wr = summary.winrate
            wr_txt = f"{wr:.0f}%" if wr is not None else "—"
            mvp_txt = f"  ·  ★ {summary.mvps}" if summary.mvps > 0 else ""
            self._meta_lbl.setText(
                f"{summary.wins}W - {summary.losses}L  ·  {wr_txt}{mvp_txt}"
            )
        else:
            self._meta_lbl.setText("Solo lecturas de MMR")


class DashboardWindow(QMainWindow):
    """Minimalist dark desktop analytics window for RocketStats."""

    def __init__(
        self,
        db: TrackerDatabase,
        *,
        initial_playlist_id: int = 11,
        player_name: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._db = db
        self._playlist_id = initial_playlist_id
        self._player_name = player_name.strip()
        self._range_days: int | None = 30
        self._selected_day: date | None = None
        self._dataset: DashboardDataset | None = None
        self._playlist_buttons: dict[int, QPushButton] = {}
        self._range_buttons: dict[int | None, QPushButton] = {}

        self.setWindowTitle("RocketStats — Panel de Estadísticas")
        self.setWindowIcon(create_tray_icon(active=True))
        self.resize(1160, 840)
        self.setMinimumSize(1020, 780)

        self._build_ui()
        self._apply_styles()
        self.refresh_data(jump_calendar=True)

    def _build_ui(self) -> None:
        central = QWidget(self)
        central.setObjectName("dashRoot")
        self.setCentralWidget(central)

        root = QVBoxLayout(central)
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(14)

        # ---- Top Bar ----
        topbar = QHBoxLayout()
        topbar.setSpacing(12)

        brand_box = QVBoxLayout()
        brand_box.setSpacing(1)
        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.setSpacing(8)

        self._title_lbl = QLabel("RocketStats", central)
        self._title_lbl.setObjectName("appTitle")
        title_row.addWidget(self._title_lbl)

        ver_tag = get_installed_version()
        if not ver_tag.lower().startswith("v"):
            ver_tag = f"v{ver_tag}"
        self._version_lbl = QLabel(ver_tag, central)
        self._version_lbl.setObjectName("versionBadge")
        title_row.addWidget(self._version_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
        title_row.addStretch(1)
        brand_box.addLayout(title_row)

        subtitle_txt = (
            f"Historial de {self._player_name}"
            if self._player_name
            else "Historial competitivo"
        )
        self._subtitle_lbl = QLabel(subtitle_txt, central)
        self._subtitle_lbl.setObjectName("mutedCaption")
        brand_box.addWidget(self._subtitle_lbl)
        topbar.addLayout(brand_box)

        topbar.addStretch(1)

        # Playlist segmented selector
        pl_bar = QFrame(central)
        pl_bar.setObjectName("segmentedBar")
        pl_layout = QHBoxLayout(pl_bar)
        pl_layout.setContentsMargins(4, 4, 4, 4)
        pl_layout.setSpacing(4)
        for pid, short in ((11, "2v2"), (13, "3v3"), (10, "1v1")):
            btn = QPushButton(short, pl_bar)
            btn.setObjectName("plTabBtn")
            btn.setCheckable(True)
            btn.setIconSize(QSize(18, 18))
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _c=False, p=pid: self.select_playlist(p))
            pl_layout.addWidget(btn)
            self._playlist_buttons[pid] = btn
        topbar.addWidget(pl_bar)

        topbar.addStretch(1)

        self._refresh_btn = QPushButton("Actualizar", central)
        self._refresh_btn.setObjectName("ghostBtn")
        self._refresh_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._refresh_btn.clicked.connect(lambda _c=False: self.refresh_data())
        topbar.addWidget(self._refresh_btn)

        root.addLayout(topbar)

        # ---- Row 1: Hero Latest MMR + 3 Rolling Period Cards ----
        kpi_row = QHBoxLayout()
        kpi_row.setSpacing(12)

        # Hero Card: Último MMR registrado
        hero = QFrame(central)
        hero.setObjectName("dashCard")
        hero_layout = QHBoxLayout(hero)
        hero_layout.setContentsMargins(18, 14, 18, 14)
        hero_layout.setSpacing(14)

        self._hero_icon_lbl = QLabel(hero)
        self._hero_icon_lbl.setFixedSize(56, 56)
        self._hero_icon_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hero_layout.addWidget(self._hero_icon_lbl)

        hero_info = QVBoxLayout()
        hero_info.setSpacing(3)

        hero_top = QHBoxLayout()
        eyebrow = QLabel("ÚLTIMO MMR REGISTRADO", hero)
        eyebrow.setObjectName("cardEyebrow")
        hero_top.addWidget(eyebrow)
        hero_top.addStretch(1)
        self._hero_peak_lbl = QLabel("", hero)
        self._hero_peak_lbl.setObjectName("mutedCaption")
        hero_top.addWidget(self._hero_peak_lbl)
        hero_info.addLayout(hero_top)

        hero_mid = QHBoxLayout()
        hero_mid.setSpacing(10)
        self._hero_mmr_lbl = QLabel("----", hero)
        self._hero_mmr_lbl.setObjectName("heroMmr")
        hero_mid.addWidget(self._hero_mmr_lbl)

        self._hero_rank_lbl = QLabel("Sin datos", hero)
        self._hero_rank_lbl.setObjectName("heroRank")
        hero_mid.addWidget(self._hero_rank_lbl)
        hero_mid.addStretch(1)
        hero_info.addLayout(hero_mid)

        # Subtle division progress strip
        prog_row = QHBoxLayout()
        prog_row.setSpacing(8)
        self._hero_down_lbl = QLabel("", hero)
        self._hero_down_lbl.setObjectName("mutedMono")
        prog_row.addWidget(self._hero_down_lbl)

        self._hero_bar = _MiniProgressBar(hero)
        prog_row.addWidget(self._hero_bar, 1)

        self._hero_up_lbl = QLabel("", hero)
        self._hero_up_lbl.setObjectName("mutedMono")
        prog_row.addWidget(self._hero_up_lbl)
        hero_info.addLayout(prog_row)

        self._hero_updated_lbl = QLabel("", hero)
        self._hero_updated_lbl.setObjectName("mutedCaption")
        hero_info.addWidget(self._hero_updated_lbl)

        hero_layout.addLayout(hero_info, 1)
        kpi_row.addWidget(hero, 21)

        self._card_day = _PeriodStatCard("ÚLTIMO DÍA", "24h", central)
        self._card_week = _PeriodStatCard("ÚLTIMA SEMANA", "7 días", central)
        self._card_month = _PeriodStatCard("ÚLTIMO MES", "30 días", central)
        kpi_row.addWidget(self._card_day, 9)
        kpi_row.addWidget(self._card_week, 9)
        kpi_row.addWidget(self._card_month, 9)

        root.addLayout(kpi_row)

        # ---- Row 2: Historical MMR Chart by Rank ----
        chart_card = QFrame(central)
        chart_card.setObjectName("dashCard")
        chart_vbox = QVBoxLayout(chart_card)
        chart_vbox.setContentsMargins(16, 14, 16, 12)
        chart_vbox.setSpacing(8)

        chart_hdr = QHBoxLayout()
        chart_title = QLabel("Evolución histórica de MMR por rango", chart_card)
        chart_title.setObjectName("sectionTitle")
        chart_hdr.addWidget(chart_title)

        self._chart_meta_lbl = QLabel("", chart_card)
        self._chart_meta_lbl.setObjectName("mutedCaption")
        chart_hdr.addWidget(self._chart_meta_lbl)
        chart_hdr.addStretch(1)

        range_bar = QFrame(chart_card)
        range_bar.setObjectName("segmentedBar")
        range_layout = QHBoxLayout(range_bar)
        range_layout.setContentsMargins(3, 3, 3, 3)
        range_layout.setSpacing(3)
        for days_val, label in ((7, "7D"), (30, "30D"), (90, "90D"), (None, "Todo")):
            rbtn = QPushButton(label, range_bar)
            rbtn.setObjectName("rangeBtn")
            rbtn.setCheckable(True)
            rbtn.setCursor(Qt.CursorShape.PointingHandCursor)
            rbtn.clicked.connect(lambda _c=False, d=days_val: self.select_range_days(d))
            range_layout.addWidget(rbtn)
            self._range_buttons[days_val] = rbtn
        chart_hdr.addWidget(range_bar)
        chart_vbox.addLayout(chart_hdr)

        self._chart = MmrHistoryChartWidget(chart_card)
        chart_vbox.addWidget(self._chart, 1)

        root.addWidget(chart_card, 11)

        # ---- Row 3: Calendar (left) + Match History Table (right) ----
        bottom_row = QHBoxLayout()
        bottom_row.setSpacing(12)

        self._calendar = ActivityCalendarWidget(central)
        self._calendar.day_selected.connect(self._on_calendar_day_selected)
        bottom_row.addWidget(self._calendar, 0)

        matches_card = QFrame(central)
        matches_card.setObjectName("dashCard")
        matches_card.setMinimumHeight(324)
        matches_vbox = QVBoxLayout(matches_card)
        matches_vbox.setContentsMargins(16, 14, 16, 14)
        matches_vbox.setSpacing(10)

        m_hdr = QHBoxLayout()
        self._matches_title_lbl = QLabel("Historial de partidos", matches_card)
        self._matches_title_lbl.setObjectName("sectionTitle")
        m_hdr.addWidget(self._matches_title_lbl)
        m_hdr.addStretch(1)

        self._clear_day_btn = QPushButton("Ver todos", matches_card)
        self._clear_day_btn.setObjectName("ghostBtn")
        self._clear_day_btn.setFixedHeight(24)
        self._clear_day_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._clear_day_btn.clicked.connect(self._clear_day_filter)
        self._clear_day_btn.setVisible(False)
        m_hdr.addWidget(self._clear_day_btn)
        matches_vbox.addLayout(m_hdr)

        self._table = QTableWidget(0, 6, matches_card)
        self._table.setObjectName("matchesTable")
        self._table.setHorizontalHeaderLabels(
            ["Fecha", "Resultado", "Marcador", "MMR", "Cambio", "Rango"]
        )
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self._table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._table.setShowGrid(False)
        self._table.setAlternatingRowColors(False)
        self._table.setWordWrap(False)
        self._table.setTextElideMode(Qt.TextElideMode.ElideRight)
        self._table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._table.verticalHeader().setVisible(False)
        self._table.verticalHeader().setDefaultSectionSize(34)
        self._table.setIconSize(QSize(18, 18))

        hdr = self._table.horizontalHeader()
        hdr.setHighlightSections(False)
        hdr.setStretchLastSection(True)
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        matches_vbox.addWidget(self._table, 1)

        self._empty_matches_lbl = QLabel("Todavía no hay partidos guardados en esta vista.", matches_card)
        self._empty_matches_lbl.setObjectName("mutedCaption")
        self._empty_matches_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty_matches_lbl.setVisible(False)
        matches_vbox.addWidget(self._empty_matches_lbl)

        bottom_row.addWidget(matches_card, 1)
        root.addLayout(bottom_row, 10)

    def _apply_styles(self) -> None:
        self.setStyleSheet(
            f"""
            QWidget#dashRoot {{
                background-color: {BG_WINDOW};
                color: {TEXT_PRIMARY};
                font-family: "Segoe UI";
            }}
            QFrame#dashCard {{
                background-color: {BG_CARD};
                border: 1px solid {BORDER_SUBTLE};
                border-radius: 12px;
            }}
            QFrame#segmentedBar {{
                background-color: {BG_CARD};
                border: 1px solid {BORDER_SUBTLE};
                border-radius: 9px;
            }}
            QLabel#appTitle {{
                font-size: 16pt;
                font-weight: 700;
                color: {TEXT_PRIMARY};
            }}
            QLabel#versionBadge {{
                font-family: "Cascadia Mono";
                font-size: 7.8pt;
                font-weight: 600;
                color: {TEXT_MUTED};
                background-color: rgba(255, 255, 255, 0.035);
                border: 1px solid {BORDER_SUBTLE};
                border-radius: 5px;
                padding: 1px 6px;
                margin-top: 3px;
            }}
            QLabel#sectionTitle {{
                font-size: 10.5pt;
                font-weight: 600;
                color: {TEXT_PRIMARY};
            }}
            QLabel#cardEyebrow {{
                font-size: 7.5pt;
                font-weight: 700;
                letter-spacing: 0.8px;
                color: {TEXT_MUTED};
            }}
            QLabel#mutedCaption {{
                font-size: 8.5pt;
                color: {TEXT_MUTED};
            }}
            QLabel#mutedMono {{
                font-family: "Cascadia Mono";
                font-size: 8pt;
                color: {TEXT_SECONDARY};
            }}
            QLabel#heroMmr {{
                font-family: "Cascadia Mono";
                font-size: 22pt;
                font-weight: 700;
                color: {TEXT_PRIMARY};
            }}
            QLabel#heroRank {{
                font-size: 10pt;
                font-weight: 600;
                color: {TEXT_SECONDARY};
            }}
            QLabel#kpiDelta {{
                font-family: "Cascadia Mono";
                font-size: 16pt;
                font-weight: 700;
                color: {TEXT_PRIMARY};
            }}
            QLabel#kpiMeta {{
                font-size: 8.5pt;
                color: {TEXT_SECONDARY};
            }}
            QFrame#miniBarTrack {{
                background-color: rgba(255, 255, 255, 0.08);
                border-radius: 2px;
            }}
            QFrame#miniBarFill {{
                background-color: {ACCENT_BLUE};
                border-radius: 2px;
            }}
            QPushButton#plTabBtn {{
                background-color: transparent;
                color: {TEXT_SECONDARY};
                border: none;
                border-radius: 6px;
                padding: 6px 14px;
                font-size: 9pt;
                font-weight: 600;
            }}
            QPushButton#plTabBtn:hover {{
                background-color: rgba(255, 255, 255, 0.04);
                color: {TEXT_PRIMARY};
            }}
            QPushButton#plTabBtn:checked {{
                background-color: {BG_ELEVATED};
                color: {TEXT_PRIMARY};
                border: 1px solid rgba(96, 165, 250, 0.45);
            }}
            QPushButton#rangeBtn {{
                background-color: transparent;
                color: {TEXT_MUTED};
                border: none;
                border-radius: 5px;
                padding: 3px 9px;
                font-size: 8pt;
                font-weight: 600;
            }}
            QPushButton#rangeBtn:hover {{
                color: {TEXT_PRIMARY};
            }}
            QPushButton#rangeBtn:checked {{
                background-color: {BG_ELEVATED};
                color: {ACCENT_BLUE};
            }}
            QPushButton#ghostBtn, QPushButton#calNavBtn, QPushButton#calTodayBtn {{
                background-color: {BG_ELEVATED};
                color: {TEXT_SECONDARY};
                border: 1px solid {BORDER_SUBTLE};
                border-radius: 6px;
                padding: 4px 10px;
                font-size: 8.5pt;
                font-weight: 600;
            }}
            QPushButton#ghostBtn:hover, QPushButton#calNavBtn:hover, QPushButton#calTodayBtn:hover {{
                background-color: {BG_HOVER};
                color: {TEXT_PRIMARY};
                border-color: {BORDER_STRONG};
            }}
            QLabel#calMonthLabel {{
                font-size: 9pt;
                font-weight: 600;
                color: {TEXT_PRIMARY};
            }}
            QLabel#calWeekday {{
                font-size: 7.5pt;
                font-weight: 700;
                color: {TEXT_MUTED};
                padding-bottom: 2px;
            }}
            QPushButton#calCell {{
                background-color: rgba(255, 255, 255, 0.02);
                color: {TEXT_MUTED};
                border: 1px solid transparent;
                border-radius: 7px;
                font-family: "Cascadia Mono";
                font-size: 7.8pt;
                padding: 2px;
            }}
            QPushButton#calCell[calState="empty"] {{
                background-color: transparent;
                border: none;
            }}
            QPushButton#calCell[calState="idle"]:hover {{
                background-color: rgba(255, 255, 255, 0.04);
                color: {TEXT_SECONDARY};
            }}
            QPushButton#calCell[calState="pos"] {{
                background-color: rgba(52, 211, 153, 0.12);
                color: {COLOR_POS};
                border: 1px solid rgba(52, 211, 153, 0.25);
                font-weight: 600;
            }}
            QPushButton#calCell[calState="neg"] {{
                background-color: rgba(248, 113, 113, 0.12);
                color: {COLOR_NEG};
                border: 1px solid rgba(248, 113, 113, 0.25);
                font-weight: 600;
            }}
            QPushButton#calCell[calState="flat"] {{
                background-color: rgba(148, 163, 184, 0.12);
                color: {TEXT_PRIMARY};
                border: 1px solid rgba(148, 163, 184, 0.25);
                font-weight: 600;
            }}
            QPushButton#calCell[calToday="true"] {{
                border: 1px solid rgba(255, 255, 255, 0.24);
            }}
            QPushButton#calCell[calSelected="true"] {{
                border: 1.5px solid {ACCENT_BLUE};
                background-color: rgba(96, 165, 250, 0.18);
                color: {TEXT_PRIMARY};
            }}
            QTableWidget#matchesTable {{
                background-color: {BG_CARD};
                alternate-background-color: {BG_CARD};
                border: none;
                color: {TEXT_PRIMARY};
                font-size: 8.8pt;
                outline: none;
            }}
            QTableWidget#matchesTable::item {{
                background-color: transparent;
                border-bottom: 1px solid rgba(255, 255, 255, 0.045);
                padding: 4px 6px;
            }}
            QHeaderView {{
                background-color: {BG_CARD};
                border: none;
            }}
            QHeaderView::section {{
                background-color: {BG_CARD};
                color: {TEXT_MUTED};
                border: none;
                border-bottom: 1px solid {BORDER_SUBTLE};
                font-size: 7.8pt;
                font-weight: 700;
                padding: 5px 6px;
                text-align: left;
            }}
            QTableCornerButton::section {{
                background-color: {BG_CARD};
                border: none;
            }}
            QScrollBar:vertical {{
                background: transparent;
                width: 6px;
                margin: 0px;
            }}
            QScrollBar::handle:vertical {{
                background: rgba(148, 163, 184, 0.28);
                border-radius: 3px;
                min-height: 24px;
            }}
            QScrollBar::handle:vertical:hover {{
                background: rgba(148, 163, 184, 0.45);
            }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
            QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
                background: transparent;
                height: 0px;
            }}
            QScrollBar:horizontal {{
                background: transparent;
                height: 6px;
                margin: 0px;
            }}
            QScrollBar::handle:horizontal {{
                background: rgba(148, 163, 184, 0.28);
                border-radius: 3px;
                min-width: 24px;
            }}
            QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal,
            QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{
                background: transparent;
                width: 0px;
            }}
            """
        )

    def set_player_name(self, name: str) -> None:
        cleaned = name.strip()
        if cleaned == self._player_name:
            return
        self._player_name = cleaned
        self._subtitle_lbl.setText(
            f"Historial de {cleaned}" if cleaned else "Historial competitivo"
        )

    def select_playlist(self, playlist_id: int) -> None:
        if playlist_id == self._playlist_id and self._dataset is not None:
            self._sync_tab_checks()
            return
        self._playlist_id = playlist_id
        self._selected_day = None
        self.refresh_data(jump_calendar=True)

    def select_range_days(self, days: int | None) -> None:
        self._range_days = days
        self._sync_tab_checks()
        self._render_chart()

    def refresh_data(self, *, jump_calendar: bool = False) -> None:
        """Reload all analytics from SQLite and repaint widgets."""
        self._dataset = build_dashboard_dataset(self._db, self._playlist_id)
        self._sync_tab_checks()
        self._render_playlist_badges()
        self._render_hero_and_kpis()
        self._render_chart()
        self._calendar.set_activities(
            self._dataset.day_activities,
            selected_day=self._selected_day,
            jump_to_latest=jump_calendar,
        )
        self._render_matches_table()

    def _sync_tab_checks(self) -> None:
        for pid, btn in self._playlist_buttons.items():
            btn.setChecked(pid == self._playlist_id)
        for days_val, btn in self._range_buttons.items():
            btn.setChecked(days_val == self._range_days)

    def _render_playlist_badges(self) -> None:
        assert self._dataset is not None
        for badge in self._dataset.playlist_badges:
            btn = self._playlist_buttons.get(badge.playlist_id)
            if btn is None:
                continue
            mmr_part = f" · {badge.latest_mmr}" if badge.latest_mmr is not None else ""
            btn.setText(f"{badge.short_name}{mmr_part}")
            if badge.tier is not None:
                btn.setIcon(_load_rank_icon(badge.tier, 18))
            else:
                btn.setIcon(QIcon())

    def _render_hero_and_kpis(self) -> None:
        ds = self._dataset
        assert ds is not None

        if ds.latest_mmr is not None and ds.rank_progress is not None:
            prog = ds.rank_progress
            pm = _load_rank_pixmap(prog.current_tier)
            if not pm.isNull():
                self._hero_icon_lbl.setPixmap(
                    pm.scaled(
                        54,
                        54,
                        Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                )
            else:
                self._hero_icon_lbl.clear()

            self._hero_mmr_lbl.setText(str(ds.latest_mmr))
            div_txt = prog.current_div_label
            self._hero_rank_lbl.setText(
                f"{tier_name(prog.current_tier)} · {div_txt}"
                if div_txt
                else tier_name(prog.current_tier)
            )
            self._hero_down_lbl.setText(f"-{prog.delta_down}")
            self._hero_up_lbl.setText(f"+{prog.delta_up}")
            self._hero_bar.setVisible(True)
            self._hero_bar.set_ratio(prog.progress_ratio)

            peak_txt = f"Máx. histórico: {ds.peak_mmr}" if ds.peak_mmr is not None else ""
            self._hero_peak_lbl.setText(peak_txt)

            total_m = ds.total_wins + ds.total_losses
            updated_parts: list[str] = []
            if ds.latest_mmr_at is not None:
                updated_parts.append(f"Actualizado {_format_local_datetime(ds.latest_mmr_at)}")
            if total_m > 0:
                wr = (ds.total_wins / total_m) * 100.0
                updated_parts.append(
                    f"Total: {ds.total_wins}W - {ds.total_losses}L ({wr:.0f}%)"
                )
            self._hero_updated_lbl.setText("  ·  ".join(updated_parts))
        else:
            self._hero_icon_lbl.clear()
            self._hero_mmr_lbl.setText("----")
            self._hero_rank_lbl.setText(f"Sin registros en {ds.short_name}")
            self._hero_down_lbl.setText("")
            self._hero_up_lbl.setText("")
            self._hero_bar.setVisible(False)
            self._hero_peak_lbl.setText("")
            self._hero_updated_lbl.setText("Juega una partida con RocketStats activo para registrar tu MMR.")

        self._card_day.set_summary(ds.period_day)
        self._card_week.set_summary(ds.period_week)
        self._card_month.set_summary(ds.period_month)

    def _render_chart(self) -> None:
        ds = self._dataset
        if ds is None:
            return
        pts = ds.history_points
        if self._range_days is not None and pts:
            cutoff = datetime.now(timezone.utc) - timedelta(days=self._range_days)
            filtered = [p for p in pts if p.timestamp >= cutoff]
            pts = filtered
        self._chart.set_data(pts, ds.rank_bands, ds.playlist_id)
        if pts:
            lo = min(p.mmr for p in pts)
            hi = max(p.mmr for p in pts)
            self._chart_meta_lbl.setText(f"  ·  {len(pts)} puntos  ·  Mín {lo} / Máx {hi}")
        else:
            self._chart_meta_lbl.setText("")

    def _on_calendar_day_selected(self, selected: date | None) -> None:
        self._selected_day = selected
        self._render_matches_table()

    def _clear_day_filter(self) -> None:
        self._selected_day = None
        self._calendar.clear_selection()
        self._render_matches_table()

    def _render_matches_table(self) -> None:
        ds = self._dataset
        if ds is None:
            return

        if self._selected_day is not None:
            rows = [
                m
                for m in ds.matches_newest_first
                if m.played_at.astimezone().date() == self._selected_day
            ]
            self._matches_title_lbl.setText(
                f"Partidos del {_format_short_date(self._selected_day)} {self._selected_day.year} ({len(rows)})"
            )
            self._clear_day_btn.setVisible(True)
        else:
            rows = ds.matches_newest_first
            self._matches_title_lbl.setText(f"Historial de partidos ({len(rows)})")
            self._clear_day_btn.setVisible(False)

        self._table.setRowCount(len(rows))
        has_rows = len(rows) > 0
        self._table.setVisible(has_rows)
        self._empty_matches_lbl.setVisible(not has_rows)

        mono = QFont("Cascadia Mono", 8.8)
        mono_bold = QFont("Cascadia Mono", 8.8, QFont.Weight.Bold)

        for r_idx, match in enumerate(rows):
            self._populate_match_row(r_idx, match, ds.playlist_id, mono, mono_bold)

    def _populate_match_row(
        self,
        row_idx: int,
        match: MatchRecord,
        playlist_id: int,
        mono: QFont,
        mono_bold: QFont,
    ) -> None:
        # 0: Date/time
        date_item = QTableWidgetItem(_format_local_datetime(match.played_at))
        date_item.setForeground(QColor(TEXT_SECONDARY))
        self._table.setItem(row_idx, 0, date_item)

        # 1: Result (+ MVP star if won with MVP)
        res_txt = "WIN ★" if (match.result == "W" and match.is_mvp) else (
            "WIN" if match.result == "W" else "LOSS"
        )
        res_item = QTableWidgetItem(res_txt)
        res_item.setFont(mono_bold)
        res_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        res_item.setForeground(QColor(COLOR_POS if match.result == "W" else COLOR_NEG))
        self._table.setItem(row_idx, 1, res_item)

        # 2: Score
        score_item = QTableWidgetItem(f"{match.score_for} - {match.score_against}")
        score_item.setFont(mono)
        score_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        score_item.setForeground(QColor(TEXT_PRIMARY))
        self._table.setItem(row_idx, 2, score_item)

        # 3: MMR transition
        if match.mmr_before is not None and match.mmr_after is not None:
            mmr_txt = f"{match.mmr_before} → {match.mmr_after}"
        elif match.mmr_after is not None:
            mmr_txt = str(match.mmr_after)
        elif match.mmr_before is not None:
            mmr_txt = f"{match.mmr_before} → …"
        else:
            mmr_txt = "—"
        mmr_item = QTableWidgetItem(mmr_txt)
        mmr_item.setFont(mono)
        mmr_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        mmr_item.setForeground(QColor(TEXT_SECONDARY))
        self._table.setItem(row_idx, 3, mmr_item)

        # 4: Delta
        if match.mmr_delta is not None:
            delta_txt = format_mmr_delta(match.mmr_delta)
            delta_color = _delta_color_hex(match.mmr_delta)
        elif match.status == "pending":
            delta_txt = "pend."
            delta_color = TEXT_MUTED
        else:
            delta_txt = "—"
            delta_color = TEXT_MUTED
        delta_item = QTableWidgetItem(delta_txt)
        delta_item.setFont(mono_bold)
        delta_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        delta_item.setForeground(QColor(delta_color))
        self._table.setItem(row_idx, 4, delta_item)

        # 5: Rank icon + compact rank name
        ref_mmr = match.mmr_after if match.mmr_after is not None else match.mmr_before
        if ref_mmr is not None:
            tier, div = infer_tier_division(playlist_id, ref_mmr)
            div_roman = DIV_ROMAN[max(0, min(3, div))] if tier < 22 else "SSL"
            rank_item = QTableWidgetItem(
                _load_rank_icon(tier, 18),
                f"{tier_name(tier)} {div_roman}" if tier < 22 else "Supersonic Legend",
            )
            rank_item.setForeground(QColor(TEXT_SECONDARY))
        else:
            rank_item = QTableWidgetItem("—")
            rank_item.setForeground(QColor(TEXT_MUTED))
        self._table.setItem(row_idx, 5, rank_item)

    def closeEvent(self, event: QCloseEvent) -> None:
        # Closing the desktop dashboard hides it back to the tray instead of killing overlays.
        event.ignore()
        self.hide()
