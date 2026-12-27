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

from PySide6.QtCore import QEvent, QObject, QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QAction,
    QCloseEvent,
    QColor,
    QFont,
    QIcon,
    QKeyEvent,
    QLinearGradient,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from src.club_analytics import ClubConfig
from src.dashboard_analytics import (
    DashboardDataset,
    DayActivity,
    MmrHistoryPoint,
    PeriodSummary,
    RankBand,
    build_dashboard_dataset,
)
from src.database import TrackerDatabase
from src.models import (
    CORE_PLAYLIST_IDS,
    EXTRA_PLAYLIST_IDS,
    PLAYLISTS,
    MatchRecord,
    PlayerEncounterRecord,
    PlayerHistorySummary,
    PlayerRelation,
    format_mmr_delta,
    playlist_short_name,
)
from src.rank_thresholds import (
    DIV_ROMAN,
    division_label,
    infer_tier_division,
    rank_tint_rgb,
    resolve_rank_icon_path,
    tier_name,
)
from src.system.input_binding import (
    detect_pressed_gamepad_binding,
    format_binding_label,
    qt_key_to_vk,
)
from src.system.update_checker import get_installed_version
from src.telemetry_database import MatchTelemetryDatabase
from src.ui.club_page import ClubPageWidget
from src.ui.smooth_scroll import (
    configure_fast_table_headers,
    install_smooth_scroll,
    resize_table_columns_once,
)
from src.ui.stats_page import StatsPageWidget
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


def _format_h2h_cell(wins: int, losses: int) -> tuple[str, str]:
    total = wins + losses
    if total <= 0:
        return "—", TEXT_MUTED
    pct = round((wins / total) * 100)
    if wins > losses:
        color = COLOR_POS
    elif losses > wins:
        color = COLOR_NEG
    else:
        color = TEXT_PRIMARY
    return f"{wins}-{losses} · {pct}%", color


class _PlayerKpiCard(QFrame):
    """Compact summary card for the Rivales y Compañeros overview row."""

    def __init__(self, eyebrow: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("dashCard")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(4)

        self._eyebrow = QLabel(eyebrow, self)
        self._eyebrow.setObjectName("cardEyebrow")
        layout.addWidget(self._eyebrow)

        self._value = QLabel("—", self)
        self._value.setObjectName("h2hKpiValue")
        layout.addWidget(self._value)

        self._meta = QLabel("Sin datos", self)
        self._meta.setObjectName("kpiMeta")
        layout.addWidget(self._meta)

    def set_content(self, value: str, meta: str, *, value_color: str = TEXT_PRIMARY) -> None:
        self._value.setText(value)
        self._value.setStyleSheet(f"color: {value_color};")
        self._meta.setText(meta)


class _RoleH2HBox(QFrame):
    """Compact H2H summary block for a single role (Rival or Compañero)."""

    def __init__(self, title: str, accent_color: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("dashSubCard")
        self._accent_color = accent_color
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(3)

        hdr = QLabel(title, self)
        hdr.setObjectName("cardEyebrow")
        hdr.setStyleSheet(f"color: {accent_color};")
        layout.addWidget(hdr)

        self._record_lbl = QLabel("—", self)
        self._record_lbl.setObjectName("h2hDetailRecord")
        layout.addWidget(self._record_lbl)

        self._meta_lbl = QLabel("Sin enfrentamientos", self)
        self._meta_lbl.setObjectName("mutedCaption")
        layout.addWidget(self._meta_lbl)

    def set_record(self, wins: int, losses: int) -> None:
        total = wins + losses
        if total <= 0:
            self._record_lbl.setText("—")
            self._record_lbl.setStyleSheet(f"color: {TEXT_MUTED};")
            self._meta_lbl.setText("0 partidos")
            return
        pct = round((wins / total) * 100)
        color = COLOR_POS if wins > losses else (COLOR_NEG if losses > wins else TEXT_PRIMARY)
        self._record_lbl.setText(f"{wins}W - {losses}L  ({pct}%)")
        self._record_lbl.setStyleSheet(f"color: {color};")
        unit = "partido" if total == 1 else "partidos"
        self._meta_lbl.setText(f"{total} {unit}")


class PlayersH2HWidget(QWidget):
    """Desktop analytics page for Rivales y Compañeros (most seen players & H2H)."""

    def __init__(self, db: TrackerDatabase, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._db = db
        self._relation_filter: PlayerRelation | None = None
        self._playlist_filter: int | None = None
        self._summaries: list[PlayerHistorySummary] = []
        self._selected_player_id: str | None = None
        self._rel_buttons: dict[PlayerRelation | None, QPushButton] = {}
        self._pl_buttons: dict[int | None, QPushButton] = {}
        self._extra_pl_filter_actions: dict[int, QAction] = {}
        self._search_debounce = QTimer(self)
        self._search_debounce.setSingleShot(True)
        self._search_debounce.setInterval(130)
        self._search_debounce.timeout.connect(self.refresh_data)

        self._build_ui()
        self._sync_filter_checks()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(12)

        # Row 1: 4 compact KPI summary cards
        kpi_row = QHBoxLayout()
        kpi_row.setSpacing(12)
        self._kpi_total = _PlayerKpiCard("JUGADORES REGISTRADOS", self)
        self._kpi_top = _PlayerKpiCard("MÁS FRECUENTE", self)
        self._kpi_rival = _PlayerKpiCard("RIVAL MÁS REPETIDO", self)
        self._kpi_mate = _PlayerKpiCard("COMPAÑERO MÁS REPETIDO", self)
        kpi_row.addWidget(self._kpi_total, 1)
        kpi_row.addWidget(self._kpi_top, 1)
        kpi_row.addWidget(self._kpi_rival, 1)
        kpi_row.addWidget(self._kpi_mate, 1)
        root.addLayout(kpi_row)

        # Row 2: Search + Relation + Playlist filter bar
        filter_card = QFrame(self)
        filter_card.setObjectName("dashCard")
        f_layout = QHBoxLayout(filter_card)
        f_layout.setContentsMargins(14, 10, 14, 10)
        f_layout.setSpacing(10)

        self._search_edit = QLineEdit(filter_card)
        self._search_edit.setObjectName("searchInput")
        self._search_edit.setPlaceholderText("Buscar por nickname o ID...")
        self._search_edit.setClearButtonEnabled(True)
        self._search_edit.setMinimumWidth(220)
        self._search_edit.textChanged.connect(lambda _t: self._search_debounce.start())
        f_layout.addWidget(self._search_edit, 1)

        rel_bar = QFrame(filter_card)
        rel_bar.setObjectName("segmentedBar")
        rel_lay = QHBoxLayout(rel_bar)
        rel_lay.setContentsMargins(3, 3, 3, 3)
        rel_lay.setSpacing(3)
        for rel_val, label in (
            (None, "Todos"),
            ("opponent", "Rivales"),
            ("teammate", "Compañeros"),
        ):
            btn = QPushButton(label, rel_bar)
            btn.setObjectName("rangeBtn")
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _c=False, r=rel_val: self.set_relation_filter(r))
            rel_lay.addWidget(btn)
            self._rel_buttons[rel_val] = btn
        f_layout.addWidget(rel_bar)

        pl_bar = QFrame(filter_card)
        pl_bar.setObjectName("segmentedBar")
        pl_lay = QHBoxLayout(pl_bar)
        pl_lay.setContentsMargins(3, 3, 3, 3)
        pl_lay.setSpacing(3)
        for pl_val, label in (
            (None, "Todas"),
            *((pid, PLAYLISTS[pid].short_name) for pid in CORE_PLAYLIST_IDS),
        ):
            btn = QPushButton(label, pl_bar)
            btn.setObjectName("rangeBtn")
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _c=False, p=pl_val: self.set_playlist_filter(p))
            pl_lay.addWidget(btn)
            self._pl_buttons[pl_val] = btn

        self._extra_pl_filter_btn = QPushButton("Extras ▾", pl_bar)
        self._extra_pl_filter_btn.setObjectName("rangeBtn")
        self._extra_pl_filter_btn.setCheckable(True)
        self._extra_pl_filter_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._extra_pl_filter_menu = QMenu(self._extra_pl_filter_btn)
        self._extra_pl_filter_menu.setObjectName("dashMenu")
        for pid in EXTRA_PLAYLIST_IDS:
            act = QAction(PLAYLISTS[pid].display_name, self._extra_pl_filter_menu)
            act.setCheckable(True)
            act.triggered.connect(lambda _c=False, p=pid: self.set_playlist_filter(p))
            self._extra_pl_filter_menu.addAction(act)
            self._extra_pl_filter_actions[pid] = act
        self._extra_pl_filter_btn.setMenu(self._extra_pl_filter_menu)
        pl_lay.addWidget(self._extra_pl_filter_btn)
        f_layout.addWidget(pl_bar)

        root.addWidget(filter_card)

        # Row 3: Split Players List (left) + Selected Player H2H Detail (right)
        body = QHBoxLayout()
        body.setSpacing(12)

        # Left card: Players table
        list_card = QFrame(self)
        list_card.setObjectName("dashCard")
        list_v = QVBoxLayout(list_card)
        list_v.setContentsMargins(16, 14, 16, 14)
        list_v.setSpacing(8)

        list_hdr = QHBoxLayout()
        self._list_title = QLabel("Jugadores más frecuentes", list_card)
        self._list_title.setObjectName("sectionTitle")
        list_hdr.addWidget(self._list_title)
        list_hdr.addStretch(1)
        list_hint = QLabel("Ordenado por veces cruzado", list_card)
        list_hint.setObjectName("mutedCaption")
        list_hdr.addWidget(list_hint)
        list_v.addLayout(list_hdr)

        self._players_table = QTableWidget(0, 5, list_card)
        self._players_table.setObjectName("playersTable")
        self._players_table.setHorizontalHeaderLabels(
            ["Jugador", "Veces", "H2H Rival", "H2H Comp.", "Última vez"]
        )
        self._players_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._players_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._players_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._players_table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._players_table.setShowGrid(False)
        self._players_table.setAlternatingRowColors(False)
        self._players_table.setWordWrap(False)
        self._players_table.setTextElideMode(Qt.TextElideMode.ElideRight)
        self._players_table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._players_table.verticalHeader().setVisible(False)
        self._players_table.verticalHeader().setDefaultSectionSize(34)
        self._players_table.currentCellChanged.connect(self._on_player_row_changed)

        configure_fast_table_headers(
            self._players_table,
            stretch_cols=(0,),
            stretch_last=False,
        )
        install_smooth_scroll(self._players_table, rows_per_notch=1.25, duration_ms=200)
        list_v.addWidget(self._players_table, 1)

        self._empty_players_lbl = QLabel(
            "Todavía no hay rivales ni compañeros registrados.\n"
            "Juega un partido con RocketStats activo para empezar a guardar el historial H2H.",
            list_card,
        )
        self._empty_players_lbl.setObjectName("mutedCaption")
        self._empty_players_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty_players_lbl.setWordWrap(True)
        self._empty_players_lbl.setVisible(False)
        list_v.addWidget(self._empty_players_lbl)

        body.addWidget(list_card, 12)

        # Right card: Selected player H2H detail
        detail_card = QFrame(self)
        detail_card.setObjectName("dashCard")
        detail_card.setMinimumWidth(376)
        det_v = QVBoxLayout(detail_card)
        det_v.setContentsMargins(16, 14, 16, 14)
        det_v.setSpacing(10)

        det_top = QHBoxLayout()
        det_top.setSpacing(8)
        self._det_name_lbl = QLabel("Selecciona un jugador", detail_card)
        self._det_name_lbl.setObjectName("h2hDetailName")
        det_top.addWidget(self._det_name_lbl, 1)

        self._det_platform_lbl = QLabel("", detail_card)
        self._det_platform_lbl.setObjectName("versionBadge")
        self._det_platform_lbl.setVisible(False)
        det_top.addWidget(self._det_platform_lbl)
        det_v.addLayout(det_top)

        self._det_prev_lbl = QLabel("", detail_card)
        self._det_prev_lbl.setObjectName("mutedCaption")
        self._det_prev_lbl.setWordWrap(True)
        self._det_prev_lbl.setVisible(False)
        det_v.addWidget(self._det_prev_lbl)

        roles_row = QHBoxLayout()
        roles_row.setSpacing(8)
        self._box_rival = _RoleH2HBox("COMO RIVAL", "#F87171", detail_card)
        self._box_mate = _RoleH2HBox("COMO COMPAÑERO", ACCENT_BLUE, detail_card)
        roles_row.addWidget(self._box_rival, 1)
        roles_row.addWidget(self._box_mate, 1)
        det_v.addLayout(roles_row)

        enc_hdr = QLabel("Historial de partidos", detail_card)
        enc_hdr.setObjectName("sectionTitle")
        det_v.addWidget(enc_hdr)

        self._enc_table = QTableWidget(0, 5, detail_card)
        self._enc_table.setObjectName("matchesTable")
        self._enc_table.setHorizontalHeaderLabels(["Fecha", "Modo", "Rol", "Res.", "Marcador"])
        self._enc_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._enc_table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self._enc_table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._enc_table.setShowGrid(False)
        self._enc_table.setAlternatingRowColors(False)
        self._enc_table.setWordWrap(False)
        self._enc_table.setTextElideMode(Qt.TextElideMode.ElideRight)
        self._enc_table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._enc_table.verticalHeader().setVisible(False)
        self._enc_table.verticalHeader().setDefaultSectionSize(30)

        configure_fast_table_headers(
            self._enc_table,
            stretch_cols=(4,),
            stretch_last=True,
        )
        install_smooth_scroll(self._enc_table, rows_per_notch=1.25, duration_ms=200)
        det_v.addWidget(self._enc_table, 1)

        self._empty_det_lbl = QLabel("Elige un jugador de la lista para ver su historial H2H.", detail_card)
        self._empty_det_lbl.setObjectName("mutedCaption")
        self._empty_det_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty_det_lbl.setWordWrap(True)
        det_v.addWidget(self._empty_det_lbl)

        body.addWidget(detail_card, 10)
        root.addLayout(body, 1)

    def set_relation_filter(self, relation: PlayerRelation | None) -> None:
        self._relation_filter = relation
        self._sync_filter_checks()
        self.refresh_data()

    def set_playlist_filter(self, playlist_id: int | None) -> None:
        self._playlist_filter = playlist_id
        self._sync_filter_checks()
        self.refresh_data()

    def _sync_filter_checks(self) -> None:
        for rel_val, btn in self._rel_buttons.items():
            btn.setChecked(rel_val == self._relation_filter)
        for pl_val, btn in self._pl_buttons.items():
            btn.setChecked(pl_val == self._playlist_filter)
        in_extra = self._playlist_filter in self._extra_pl_filter_actions
        self._extra_pl_filter_btn.setChecked(in_extra)
        if in_extra and self._playlist_filter is not None:
            self._extra_pl_filter_btn.setText(f"{playlist_short_name(self._playlist_filter)} ▾")
        else:
            self._extra_pl_filter_btn.setText("Extras ▾")
        for pid, act in self._extra_pl_filter_actions.items():
            act.setChecked(pid == self._playlist_filter)

    def refresh_data(self) -> None:
        self._search_debounce.stop()
        search = self._search_edit.text().strip()
        # Global KPIs for current playlist filter (reuse directly when relation & search are empty!)
        all_for_kpi = self._db.get_all_players_h2h_summary(playlist_id=self._playlist_filter)
        self._render_kpis(all_for_kpi)

        if self._relation_filter is None and not search:
            self._summaries = all_for_kpi
        else:
            self._summaries = self._db.get_all_players_h2h_summary(
                playlist_id=self._playlist_filter,
                relation=self._relation_filter,
                search=search,
            )
        self._render_players_table()

    def _render_kpis(self, summaries: list[PlayerHistorySummary]) -> None:
        if not summaries:
            self._kpi_total.set_content("0", "Sin cruces registrados", value_color=TEXT_MUTED)
            self._kpi_top.set_content("—", "Sin datos", value_color=TEXT_MUTED)
            self._kpi_rival.set_content("—", "Sin datos", value_color=TEXT_MUTED)
            self._kpi_mate.set_content("—", "Sin datos", value_color=TEXT_MUTED)
            return

        total_enc = sum(s.total_encounters for s in summaries)
        self._kpi_total.set_content(
            str(len(summaries)),
            f"{total_enc} cruces registrados",
            value_color=TEXT_PRIMARY,
        )

        top = summaries[0]
        self._kpi_top.set_content(
            top.last_nickname,
            f"{top.total_encounters} veces cruzado",
            value_color=ACCENT_BLUE,
        )

        rivals = [s for s in summaries if s.opp_total > 0]
        if rivals:
            top_r = max(rivals, key=lambda s: (s.opp_total, s.last_seen_at))
            r_txt, r_col = _format_h2h_cell(top_r.opp_wins, top_r.opp_losses)
            self._kpi_rival.set_content(
                top_r.last_nickname,
                f"{top_r.opp_total}x  ·  {r_txt}",
                value_color=r_col,
            )
        else:
            self._kpi_rival.set_content("—", "Sin rivales registrados", value_color=TEXT_MUTED)

        mates = [s for s in summaries if s.mate_total > 0]
        if mates:
            top_m = max(mates, key=lambda s: (s.mate_total, s.last_seen_at))
            m_txt, m_col = _format_h2h_cell(top_m.mate_wins, top_m.mate_losses)
            self._kpi_mate.set_content(
                top_m.last_nickname,
                f"{top_m.mate_total}x  ·  {m_txt}",
                value_color=m_col,
            )
        else:
            self._kpi_mate.set_content("—", "Sin compañeros registrados", value_color=TEXT_MUTED)

    def _render_players_table(self) -> None:
        self._players_table.blockSignals(True)
        self._players_table.setUpdatesEnabled(False)
        try:
            self._list_title.setText(f"Jugadores más frecuentes ({len(self._summaries)})")
            has_rows = len(self._summaries) > 0
            self._players_table.setVisible(has_rows)
            self._empty_players_lbl.setVisible(not has_rows)
            self._players_table.setRowCount(len(self._summaries))

            mono = QFont("Cascadia Mono", 8.6)
            mono_bold = QFont("Cascadia Mono", 8.6, QFont.Weight.Bold)
            name_font = QFont("Segoe UI", 9, QFont.Weight.DemiBold)

            selected_row = -1
            for r_idx, s in enumerate(self._summaries):
                if self._selected_player_id == s.player_id:
                    selected_row = r_idx

                name_item = QTableWidgetItem(s.last_nickname)
                name_item.setFont(name_font)
                name_item.setForeground(QColor(TEXT_PRIMARY))
                tip_parts = [s.last_nickname]
                if s.platform:
                    tip_parts.append(f"Plataforma: {s.platform}")
                if s.previous_nicknames:
                    tip_parts.append(f"Nombres previos: {', '.join(s.previous_nicknames)}")
                name_item.setToolTip("\n".join(tip_parts))
                self._players_table.setItem(r_idx, 0, name_item)

                cnt_item = QTableWidgetItem(f"{s.total_encounters}x")
                cnt_item.setFont(mono_bold)
                cnt_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                cnt_item.setForeground(QColor(ACCENT_BLUE if s.total_encounters >= 2 else TEXT_SECONDARY))
                self._players_table.setItem(r_idx, 1, cnt_item)

                opp_txt, opp_col = _format_h2h_cell(s.opp_wins, s.opp_losses)
                opp_item = QTableWidgetItem(opp_txt)
                opp_item.setFont(mono)
                opp_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                opp_item.setForeground(QColor(opp_col))
                self._players_table.setItem(r_idx, 2, opp_item)

                mate_txt, mate_col = _format_h2h_cell(s.mate_wins, s.mate_losses)
                mate_item = QTableWidgetItem(mate_txt)
                mate_item.setFont(mono)
                mate_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                mate_item.setForeground(QColor(mate_col))
                self._players_table.setItem(r_idx, 3, mate_item)

                last_item = QTableWidgetItem(_format_local_datetime(s.last_seen_at))
                last_item.setForeground(QColor(TEXT_SECONDARY))
                self._players_table.setItem(r_idx, 4, last_item)

            if has_rows:
                resize_table_columns_once(self._players_table, stretch_cols=(0,))
                if selected_row < 0:
                    selected_row = 0
                self._players_table.selectRow(selected_row)
                self._selected_player_id = self._summaries[selected_row].player_id
            else:
                self._selected_player_id = None
        finally:
            self._players_table.setUpdatesEnabled(True)
            self._players_table.blockSignals(False)

        self._render_selected_detail()

    def _on_player_row_changed(self, current_row: int, _c: int, _pr: int, _pc: int) -> None:
        if 0 <= current_row < len(self._summaries):
            self._selected_player_id = self._summaries[current_row].player_id
        else:
            self._selected_player_id = None
        self._render_selected_detail()

    def _render_selected_detail(self) -> None:
        summary = next(
            (s for s in self._summaries if s.player_id == self._selected_player_id),
            None,
        )
        if summary is None:
            self._det_name_lbl.setText("Selecciona un jugador")
            self._det_platform_lbl.setVisible(False)
            self._det_prev_lbl.setVisible(False)
            self._box_rival.set_record(0, 0)
            self._box_mate.set_record(0, 0)
            self._enc_table.setRowCount(0)
            self._enc_table.setVisible(False)
            self._empty_det_lbl.setVisible(True)
            return

        self._det_name_lbl.setText(summary.last_nickname)
        if summary.platform:
            self._det_platform_lbl.setText(summary.platform)
            self._det_platform_lbl.setVisible(True)
        else:
            self._det_platform_lbl.setVisible(False)

        if summary.previous_nicknames:
            self._det_prev_lbl.setText(
                f"Antes conocido como: {', '.join(summary.previous_nicknames)}"
            )
            self._det_prev_lbl.setVisible(True)
        else:
            self._det_prev_lbl.setVisible(False)

        # Fetch full player summary for current playlist (so both Rival & Teammate H2H show
        # accurately even when relation filter is active)
        encounters = self._db.get_player_encounters(
            summary.player_id,
            playlist_id=self._playlist_filter,
        )
        opp_w = sum(1 for e in encounters if e.relation == "opponent" and e.result == "W")
        opp_l = sum(1 for e in encounters if e.relation == "opponent" and e.result == "L")
        mate_w = sum(1 for e in encounters if e.relation == "teammate" and e.result == "W")
        mate_l = sum(1 for e in encounters if e.relation == "teammate" and e.result == "L")
        self._box_rival.set_record(opp_w, opp_l)
        self._box_mate.set_record(mate_w, mate_l)

        if self._relation_filter is not None:
            shown = [e for e in encounters if e.relation == self._relation_filter]
        else:
            shown = encounters

        self._enc_table.setUpdatesEnabled(False)
        try:
            self._enc_table.setRowCount(len(shown))
            has_enc = len(shown) > 0
            self._enc_table.setVisible(has_enc)
            self._empty_det_lbl.setVisible(not has_enc)

            mono = QFont("Cascadia Mono", 8.2)
            mono_bold = QFont("Cascadia Mono", 8.2, QFont.Weight.Bold)
            for idx, enc in enumerate(shown):
                self._populate_encounter_row(idx, enc, mono, mono_bold)
            if has_enc:
                resize_table_columns_once(self._enc_table, stretch_cols=(4,))
        finally:
            self._enc_table.setUpdatesEnabled(True)

    def _populate_encounter_row(
        self,
        row_idx: int,
        enc: PlayerEncounterRecord,
        mono: QFont,
        mono_bold: QFont,
    ) -> None:
        date_item = QTableWidgetItem(_format_local_datetime(enc.played_at))
        date_item.setForeground(QColor(TEXT_SECONDARY))
        self._enc_table.setItem(row_idx, 0, date_item)

        pl_txt = playlist_short_name(enc.playlist_id)
        pl_item = QTableWidgetItem(pl_txt)
        pl_item.setFont(mono)
        pl_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        pl_item.setForeground(QColor(TEXT_SECONDARY))
        self._enc_table.setItem(row_idx, 1, pl_item)

        role_txt = "Compañero" if enc.relation == "teammate" else "Rival"
        role_item = QTableWidgetItem(role_txt)
        role_item.setForeground(QColor(ACCENT_BLUE if enc.relation == "teammate" else "#FCA5A5"))
        role_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        self._enc_table.setItem(row_idx, 2, role_item)

        res_item = QTableWidgetItem("WIN" if enc.result == "W" else "LOSS")
        res_item.setFont(mono_bold)
        res_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        res_item.setForeground(QColor(COLOR_POS if enc.result == "W" else COLOR_NEG))
        self._enc_table.setItem(row_idx, 3, res_item)

        score_item = QTableWidgetItem(f"{enc.score_for} - {enc.score_against}")
        score_item.setFont(mono)
        score_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        score_item.setForeground(QColor(TEXT_PRIMARY))
        self._enc_table.setItem(row_idx, 4, score_item)


class SettingsPageWidget(QWidget):
    """Dense 2x2 desktop Configuración page mirroring every System Tray & overlay setting."""

    lobby_hold_binding_changed = Signal(str)
    scoreboard_ocr_changed = Signal(bool)
    toggle_expand_requested = Signal()
    toggle_lock_requested = Signal()
    auto_hide_changed = Signal(bool)
    autostart_changed = Signal(bool)
    debug_mode_changed = Signal(bool)
    playlist_auto_requested = Signal()
    playlist_selected_requested = Signal(int)
    restore_session_requested = Signal()
    new_session_requested = Signal()
    configure_bridge_requested = Signal()
    setup_stats_api_requested = Signal()
    check_updates_requested = Signal()
    open_data_folder_requested = Signal()
    open_logs_requested = Signal()

    def __init__(
        self,
        *,
        lobby_hold_binding: str = "",
        scoreboard_ocr_enabled: bool = False,
        expand_hotkey: str = "F8",
        lock_hotkey: str = "F9",
        restore_hotkey: str = "F10",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._binding: str = lobby_hold_binding.strip()
        self._scoreboard_ocr_enabled: bool = bool(scoreboard_ocr_enabled)
        self._expanded: bool = False
        self._locked: bool = True
        self._auto_hide: bool = False
        self._autostart_enabled: bool = False
        self._debug_mode: bool = False
        self._auto_detect_playlist: bool = True
        self._active_playlist_id: int = 11
        self._can_restore_previous: bool = False
        self._expand_hotkey = expand_hotkey
        self._lock_hotkey = lock_hotkey
        self._restore_hotkey = restore_hotkey
        self._capturing: bool = False
        self._installed_filter_target: QObject | None = None

        self._gamepad_poll_timer = QTimer(self)
        self._gamepad_poll_timer.setInterval(35)
        self._gamepad_poll_timer.timeout.connect(self._poll_gamepad_capture)

        self._build_ui()
        self._refresh_binding_display()
        self._refresh_all_toggles()

    @staticmethod
    def _make_section_card(title: str, parent: QWidget) -> tuple[QFrame, QVBoxLayout]:
        card = QFrame(parent)
        card.setObjectName("dashCard")
        v = QVBoxLayout(card)
        v.setContentsMargins(14, 12, 14, 12)
        v.setSpacing(6)
        eyebrow = QLabel(title, card)
        eyebrow.setObjectName("cardEyebrow")
        v.addWidget(eyebrow)
        return card, v

    @staticmethod
    def _add_divider(layout: QVBoxLayout, parent: QWidget) -> None:
        line = QFrame(parent)
        line.setFixedHeight(1)
        line.setStyleSheet(f"background-color: {BORDER_SUBTLE}; border: none;")
        layout.addWidget(line)

    @staticmethod
    def _make_setting_row(
        parent: QWidget,
        label: str,
        control: QWidget,
        *,
        hint: str = "",
        tooltip: str = "",
    ) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setContentsMargins(0, 2, 0, 2)
        row.setSpacing(10)
        left = QVBoxLayout()
        left.setContentsMargins(0, 0, 0, 0)
        left.setSpacing(1)
        lbl = QLabel(label, parent)
        lbl.setStyleSheet(f"color: {TEXT_PRIMARY}; font-size: 8.8pt; font-weight: 600;")
        if tooltip:
            lbl.setToolTip(tooltip)
        left.addWidget(lbl)
        if hint:
            sub = QLabel(hint, parent)
            sub.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 7.5pt;")
            if tooltip:
                sub.setToolTip(tooltip)
            left.addWidget(sub)
        row.addLayout(left, 1)
        row.addWidget(control, 0, Qt.AlignmentFlag.AlignVCenter)
        return row

    @staticmethod
    def _style_toggle_pill(
        btn: QPushButton,
        active: bool,
        *,
        on_text: str = "Activado",
        off_text: str = "Desactivado",
        accent_on: str = COLOR_POS,
    ) -> None:
        btn.blockSignals(True)
        btn.setChecked(active)
        btn.setText(on_text if active else off_text)
        qc = QColor(accent_on)
        if active:
            btn.setStyleSheet(
                f"""
                QPushButton {{
                    background-color: rgba({qc.red()}, {qc.green()}, {qc.blue()}, 44);
                    color: {accent_on};
                    border: 1px solid rgba({qc.red()}, {qc.green()}, {qc.blue()}, 145);
                    border-radius: 6px;
                    padding: 0px 10px;
                    font-size: 8.1pt;
                    font-weight: 700;
                }}
                QPushButton:hover {{
                    background-color: rgba({qc.red()}, {qc.green()}, {qc.blue()}, 68);
                }}
                """
            )
        else:
            btn.setStyleSheet(
                f"""
                QPushButton {{
                    background-color: {BG_ELEVATED};
                    color: {TEXT_SECONDARY};
                    border: 1px solid {BORDER_STRONG};
                    border-radius: 6px;
                    padding: 0px 10px;
                    font-size: 8.1pt;
                    font-weight: 600;
                }}
                QPushButton:hover {{
                    background-color: {BG_HOVER};
                    color: {TEXT_PRIMARY};
                }}
                """
            )
        btn.blockSignals(False)

    def _make_toggle_btn(self, parent: QWidget, tooltip: str = "") -> QPushButton:
        btn = QPushButton("Desactivado", parent)
        btn.setCheckable(True)
        btn.setFixedHeight(26)
        btn.setMinimumWidth(104)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        if tooltip:
            btn.setToolTip(tooltip)
        return btn

    def _make_action_btn(
        self, text: str, parent: QWidget, *, primary: bool = False, tooltip: str = ""
    ) -> QPushButton:
        btn = QPushButton(text, parent)
        btn.setObjectName("primaryActionBtn" if primary else "ghostBtn")
        btn.setFixedHeight(26)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        if tooltip:
            btn.setToolTip(tooltip)
        return btn

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)

        # Compact page header
        hdr = QHBoxLayout()
        hdr.setSpacing(10)
        title = QLabel("Configuración", self)
        title.setObjectName("settingsPageTitle")
        hdr.addWidget(title)
        sub = QLabel(
            "Todos los ajustes de overlays, sesión, conexión y sistema · sincronizados con la bandeja",
            self,
        )
        sub.setObjectName("mutedCaption")
        hdr.addWidget(sub, 1, Qt.AlignmentFlag.AlignVCenter)
        root.addLayout(hdr)

        # Dense 2x2 Grid of grouped setting cards
        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(10)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)

        # ---- Card 1 (0,0): OVERLAYS Y CONTROLES ----
        ov_card, ov_v = self._make_section_card("OVERLAYS Y CONTROLES", self)

        self._expand_btn = self._make_toggle_btn(
            ov_card, f"Alterna vista compacta o expandida con gráfica ({self._expand_hotkey})"
        )
        self._expand_btn.clicked.connect(lambda _c=False: self.toggle_expand_requested.emit())
        ov_v.addLayout(
            self._make_setting_row(
                ov_card,
                f"Expandir / Contraer ({self._expand_hotkey})",
                self._expand_btn,
                hint="Muestra gráfica de sesión y últimos partidos",
            )
        )
        self._add_divider(ov_v, ov_card)

        self._lock_btn = self._make_toggle_btn(
            ov_card, f"Bloquea o desbloquea posición y tamaño de todos los overlays ({self._lock_hotkey})"
        )
        self._lock_btn.clicked.connect(lambda _c=False: self.toggle_lock_requested.emit())
        ov_v.addLayout(
            self._make_setting_row(
                ov_card,
                f"Posición y tamaño ({self._lock_hotkey})",
                self._lock_btn,
                hint="Desbloquea para mover, escalar u ocultar overlays",
            )
        )
        self._add_divider(ov_v, ov_card)

        self._auto_hide_btn = self._make_toggle_btn(
            ov_card, "Oculta el overlay mientras estás dentro de un partido"
        )
        self._auto_hide_btn.clicked.connect(self._on_auto_hide_toggled)
        ov_v.addLayout(
            self._make_setting_row(
                ov_card,
                "Auto-ocultar en partido",
                self._auto_hide_btn,
                hint="Esconde los overlays durante la jugada activa",
            )
        )
        self._add_divider(ov_v, ov_card)

        # Compact inline Hold-to-Show Recent Players binding
        hold_box = QVBoxLayout()
        hold_box.setContentsMargins(0, 2, 0, 2)
        hold_box.setSpacing(5)
        hold_top = QHBoxLayout()
        hold_top.setSpacing(6)
        hold_lbl = QLabel("Mantener para ver Recent Players", ov_card)
        hold_lbl.setStyleSheet(f"color: {TEXT_PRIMARY}; font-size: 8.8pt; font-weight: 600;")
        hold_lbl.setToolTip(
            "Recomendación: asigna el mismo botón del marcador (teclado o mando)."
        )
        hold_top.addWidget(hold_lbl, 1)
        hold_box.addLayout(hold_top)

        hold_ctrls = QHBoxLayout()
        hold_ctrls.setSpacing(6)
        self._binding_pill = QLabel("Sin asignar", ov_card)
        self._binding_pill.setObjectName("bindingPill")
        self._binding_pill.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._binding_pill.setFixedHeight(26)
        hold_ctrls.addWidget(self._binding_pill, 1)

        self._assign_btn = QPushButton("Asignar", ov_card)
        self._assign_btn.setObjectName("primaryActionBtn")
        self._assign_btn.setFixedHeight(26)
        self._assign_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._assign_btn.clicked.connect(self._toggle_capture)
        hold_ctrls.addWidget(self._assign_btn)

        self._clear_btn = QPushButton("Quitar", ov_card)
        self._clear_btn.setObjectName("ghostBtn")
        self._clear_btn.setFixedHeight(26)
        self._clear_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._clear_btn.clicked.connect(self._clear_binding)
        hold_ctrls.addWidget(self._clear_btn)
        hold_box.addLayout(hold_ctrls)

        hold_hint = QLabel("Tip: asigna tu botón de marcador (teclado o mando)", ov_card)
        hold_hint.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 7.4pt;")
        hold_box.addWidget(hold_hint)
        ov_v.addLayout(hold_box)
        ov_v.addStretch(1)
        grid.addWidget(ov_card, 0, 0)

        # ---- Card 2 (0,1): SESIÓN Y PLAYLIST ACTIVA ----
        ses_card, ses_v = self._make_section_card("SESIÓN Y PLAYLIST ACTIVA", self)

        self._playlist_combo = QComboBox(ses_card)
        self._playlist_combo.setObjectName("settingsCombo")
        self._playlist_combo.setFixedHeight(28)
        self._playlist_combo.setMinimumWidth(185)
        self._playlist_combo.setCursor(Qt.CursorShape.PointingHandCursor)
        self._playlist_combo.addItem("Auto (última jugada)", None)
        for pid in CORE_PLAYLIST_IDS:
            self._playlist_combo.addItem(PLAYLISTS[pid].display_name, pid)
        for pid in EXTRA_PLAYLIST_IDS:
            self._playlist_combo.addItem(PLAYLISTS[pid].display_name, pid)
        self._playlist_combo.currentIndexChanged.connect(self._on_playlist_combo_changed)
        ses_v.addLayout(
            self._make_setting_row(
                ses_card,
                "Playlist activa del overlay",
                self._playlist_combo,
                hint="Detecta automáticamente o fija un modo",
            )
        )
        self._add_divider(ses_v, ses_card)

        self._restore_session_btn = self._make_action_btn(
            f"Restaurar ({self._restore_hotkey})",
            ses_card,
            tooltip="Restaura la sesión anterior si acabas de reiniciar Rocket League",
        )
        self._restore_session_btn.clicked.connect(
            lambda _c=False: self.restore_session_requested.emit()
        )
        ses_v.addLayout(
            self._make_setting_row(
                ses_card,
                "Restaurar última sesión",
                self._restore_session_btn,
                hint="Disponible al abrir una sesión vacía tras reiniciar RL",
            )
        )
        self._add_divider(ses_v, ses_card)

        self._new_session_btn = self._make_action_btn(
            "Nueva sesión",
            ses_card,
            tooltip="Cierra la sesión actual y empieza un contador limpio",
        )
        self._new_session_btn.clicked.connect(
            lambda _c=False: self.new_session_requested.emit()
        )
        ses_v.addLayout(
            self._make_setting_row(
                ses_card,
                "Reiniciar contador de sesión",
                self._new_session_btn,
                hint="Empieza una nueva sesión manteniendo el historial",
            )
        )
        ses_v.addStretch(1)
        grid.addWidget(ses_card, 0, 1)

        # ---- Card 3 (1,0): CONEXIÓN Y DETECCIÓN ----
        con_card, con_v = self._make_section_card("CONEXIÓN Y DETECCIÓN", self)

        self._bridge_btn = self._make_action_btn(
            "Configurar...",
            con_card,
            primary=True,
            tooltip="Configura tu servidor MMR privado (PsyNet Bridge) e ID de jugador",
        )
        self._bridge_btn.clicked.connect(
            lambda _c=False: self.configure_bridge_requested.emit()
        )
        con_v.addLayout(
            self._make_setting_row(
                con_card,
                "Servidor MMR privado (PsyNet)",
                self._bridge_btn,
                hint="Fuente principal de MMR en solo y en party",
            )
        )
        self._add_divider(con_v, con_card)

        self._stats_api_btn = self._make_action_btn(
            "Activar / Verificar",
            con_card,
            tooltip="Verifica o habilita TAStatsAPI.ini para telemetría oficial de Rocket League",
        )
        self._stats_api_btn.clicked.connect(
            lambda _c=False: self.setup_stats_api_requested.emit()
        )
        con_v.addLayout(
            self._make_setting_row(
                con_card,
                "Stats API de Rocket League",
                self._stats_api_btn,
                hint="Habilita TAStatsAPI.ini (EAC-safe, sin inyección)",
            )
        )
        self._add_divider(con_v, con_card)

        self._ocr_toggle_btn = self._make_toggle_btn(
            con_card,
            "Desactivado por defecto. Lee el MMR del marcador post-partido como respaldo.",
        )
        self._ocr_toggle_btn.setObjectName("ocrToggleBtn")
        self._ocr_toggle_btn.clicked.connect(self._on_ocr_toggled)
        con_v.addLayout(
            self._make_setting_row(
                con_card,
                "Confirmar MMR en marcador (OCR)",
                self._ocr_toggle_btn,
                hint="Desactivado por defecto · respaldo visual opcional",
            )
        )
        self._add_divider(con_v, con_card)

        self._debug_btn = self._make_toggle_btn(
            con_card, "Muestra mensajes de diagnóstico en el panel F8 expandido"
        )
        self._debug_btn.clicked.connect(self._on_debug_toggled)
        con_v.addLayout(
            self._make_setting_row(
                con_card,
                "Modo debug (fallos en F8)",
                self._debug_btn,
                hint="Muestra avisos técnicos dentro del overlay expandido",
            )
        )
        con_v.addStretch(1)
        grid.addWidget(con_card, 1, 0)

        # ---- Card 4 (1,1): SISTEMA Y MANTENIMIENTO ----
        sys_card, sys_v = self._make_section_card("SISTEMA Y MANTENIMIENTO", self)

        self._autostart_btn = self._make_toggle_btn(
            sys_card, "Inicia RocketStats automáticamente en reposo al arrancar Windows"
        )
        self._autostart_btn.clicked.connect(self._on_autostart_toggled)
        sys_v.addLayout(
            self._make_setting_row(
                sys_card,
                "Iniciar con Windows",
                self._autostart_btn,
                hint="Arranca en bandeja con ~0% CPU hasta abrir RL",
            )
        )
        self._add_divider(sys_v, sys_card)

        self._updates_btn = self._make_action_btn(
            "Comprobar...",
            sys_card,
            primary=True,
            tooltip="Busca nuevas versiones en GitHub Releases",
        )
        self._updates_btn.clicked.connect(
            lambda _c=False: self.check_updates_requested.emit()
        )
        sys_v.addLayout(
            self._make_setting_row(
                sys_card,
                "Actualizaciones",
                self._updates_btn,
                hint="Comprueba si existe una versión más reciente",
            )
        )
        self._add_divider(sys_v, sys_card)

        self._data_folder_btn = self._make_action_btn(
            "Abrir carpeta",
            sys_card,
            tooltip="Abre la carpeta donde se guardan config.json y las bases de datos SQLite",
        )
        self._data_folder_btn.clicked.connect(
            lambda _c=False: self.open_data_folder_requested.emit()
        )
        sys_v.addLayout(
            self._make_setting_row(
                sys_card,
                "Carpeta de datos (BD / config)",
                self._data_folder_btn,
                hint="Acceso directo a tracker.db, telemetría y config.json",
            )
        )
        self._add_divider(sys_v, sys_card)

        self._logs_btn = self._make_action_btn(
            "Abrir logs",
            sys_card,
            tooltip="Abre rocketstats.log para revisar incidencias",
        )
        self._logs_btn.clicked.connect(
            lambda _c=False: self.open_logs_requested.emit()
        )
        sys_v.addLayout(
            self._make_setting_row(
                sys_card,
                "Archivo de logs (diagnóstico)",
                self._logs_btn,
                hint="Registro detallado de eventos y sesiones",
            )
        )
        sys_v.addStretch(1)
        grid.addWidget(sys_card, 1, 1)

        root.addLayout(grid)
        root.addStretch(1)

    @property
    def binding(self) -> str:
        return self._binding

    @property
    def scoreboard_ocr_enabled(self) -> bool:
        return self._scoreboard_ocr_enabled

    def set_scoreboard_ocr_enabled(self, enabled: bool, *, emit: bool = False) -> None:
        new_val = bool(enabled)
        changed = new_val != self._scoreboard_ocr_enabled
        self._scoreboard_ocr_enabled = new_val
        self._refresh_ocr_display()
        if emit and changed:
            self.scoreboard_ocr_changed.emit(self._scoreboard_ocr_enabled)

    def sync_state(
        self,
        *,
        expanded: bool,
        locked: bool,
        auto_hide: bool,
        autostart_enabled: bool,
        scoreboard_ocr_enabled: bool,
        debug_mode: bool,
        auto_detect_playlist: bool,
        active_playlist_id: int,
        can_restore_previous: bool,
    ) -> None:
        self._expanded = bool(expanded)
        self._locked = bool(locked)
        self._auto_hide = bool(auto_hide)
        self._autostart_enabled = bool(autostart_enabled)
        self._scoreboard_ocr_enabled = bool(scoreboard_ocr_enabled)
        self._debug_mode = bool(debug_mode)
        self._auto_detect_playlist = bool(auto_detect_playlist)
        self._active_playlist_id = int(active_playlist_id)
        self._can_restore_previous = bool(can_restore_previous)
        self._refresh_all_toggles()

    def _refresh_all_toggles(self) -> None:
        self._style_toggle_pill(
            self._expand_btn,
            self._expanded,
            on_text="Expandido",
            off_text="Compacto",
            accent_on=ACCENT_BLUE,
        )
        self._style_toggle_pill(
            self._lock_btn,
            not self._locked,
            on_text="Editando",
            off_text="Bloqueado",
            accent_on=COLOR_MVP,
        )
        self._style_toggle_pill(self._auto_hide_btn, self._auto_hide)
        self._style_toggle_pill(self._autostart_btn, self._autostart_enabled)
        self._style_toggle_pill(self._debug_btn, self._debug_mode, accent_on=ACCENT_BLUE)
        self._refresh_ocr_display()

        self._restore_session_btn.setEnabled(self._can_restore_previous)

        target_data = None if self._auto_detect_playlist else self._active_playlist_id
        self._playlist_combo.blockSignals(True)
        idx = self._playlist_combo.findData(target_data)
        self._playlist_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self._playlist_combo.blockSignals(False)

    def _on_ocr_toggled(self, checked: bool) -> None:
        self.set_scoreboard_ocr_enabled(checked, emit=True)

    def _on_auto_hide_toggled(self, checked: bool) -> None:
        self._auto_hide = bool(checked)
        self._style_toggle_pill(self._auto_hide_btn, self._auto_hide)
        self.auto_hide_changed.emit(self._auto_hide)

    def _on_autostart_toggled(self, checked: bool) -> None:
        self._autostart_enabled = bool(checked)
        self._style_toggle_pill(self._autostart_btn, self._autostart_enabled)
        self.autostart_changed.emit(self._autostart_enabled)

    def _on_debug_toggled(self, checked: bool) -> None:
        self._debug_mode = bool(checked)
        self._style_toggle_pill(self._debug_btn, self._debug_mode, accent_on=ACCENT_BLUE)
        self.debug_mode_changed.emit(self._debug_mode)

    def _on_playlist_combo_changed(self, idx: int) -> None:
        data = self._playlist_combo.itemData(idx)
        if data is None:
            self._auto_detect_playlist = True
            self.playlist_auto_requested.emit()
        elif isinstance(data, int):
            self._auto_detect_playlist = False
            self._active_playlist_id = data
            self.playlist_selected_requested.emit(data)

    def _refresh_ocr_display(self) -> None:
        self._style_toggle_pill(self._ocr_toggle_btn, self._scoreboard_ocr_enabled)

    @property
    def is_capturing(self) -> bool:
        return self._capturing

    def set_binding(self, binding: str, *, emit: bool = False) -> None:
        cleaned = binding.strip()
        changed = cleaned != self._binding
        self._binding = cleaned
        self._refresh_binding_display()
        if emit and changed:
            self.lobby_hold_binding_changed.emit(self._binding)

    def _refresh_binding_display(self) -> None:
        if self._capturing:
            self._binding_pill.setText("Pulsa tecla o mando...")
            self._binding_pill.setProperty("capturing", True)
            self._assign_btn.setText("Cancelar (Esc)")
            self._clear_btn.setEnabled(False)
        else:
            self._binding_pill.setText(format_binding_label(self._binding))
            self._binding_pill.setProperty("capturing", False)
            self._assign_btn.setText("Asignar botón")
            self._clear_btn.setEnabled(bool(self._binding))
        self._binding_pill.style().unpolish(self._binding_pill)
        self._binding_pill.style().polish(self._binding_pill)

    def _toggle_capture(self) -> None:
        if self._capturing:
            self.cancel_capture()
        else:
            self.start_capture()

    def start_capture(self) -> None:
        if self._capturing:
            return
        self._capturing = True
        target = self.window()
        if target is not None:
            target.installEventFilter(self)
            self._installed_filter_target = target
        self.setFocus(Qt.FocusReason.OtherFocusReason)
        self._gamepad_poll_timer.start()
        self._refresh_binding_display()

    def cancel_capture(self) -> None:
        if not self._capturing:
            return
        self._capturing = False
        self._gamepad_poll_timer.stop()
        if self._installed_filter_target is not None:
            self._installed_filter_target.removeEventFilter(self._installed_filter_target and self)
            self._installed_filter_target = None
        self._refresh_binding_display()

    def _finish_capture(self, binding: str) -> None:
        self.cancel_capture()
        self.set_binding(binding, emit=True)

    def _clear_binding(self) -> None:
        self.cancel_capture()
        self.set_binding("", emit=True)

    def _poll_gamepad_capture(self) -> None:
        if not self._capturing:
            self._gamepad_poll_timer.stop()
            return
        detected = detect_pressed_gamepad_binding()
        if detected is not None:
            self._finish_capture(detected)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if not self._capturing:
            return super().eventFilter(watched, event)

        if event.type() == QEvent.Type.KeyPress:
            key_evt = event
            assert isinstance(key_evt, QKeyEvent)
            if key_evt.isAutoRepeat():
                return True
            if key_evt.key() == Qt.Key.Key_Escape:
                self.cancel_capture()
                return True
            vk = qt_key_to_vk(int(key_evt.key()), int(key_evt.nativeVirtualKey()))
            if vk is not None:
                self._finish_capture(f"key:{vk}")
                return True
            return True

        if event.type() == QEvent.Type.MouseButtonPress:
            mouse_evt = event
            assert isinstance(mouse_evt, QMouseEvent)
            btn = mouse_evt.button()
            mouse_vk_map = {
                Qt.MouseButton.MiddleButton: 0x04,
                Qt.MouseButton.XButton1: 0x05,
                Qt.MouseButton.XButton2: 0x06,
            }
            if btn in mouse_vk_map:
                self._finish_capture(f"key:{mouse_vk_map[btn]}")
                return True

        return super().eventFilter(watched, event)


class DashboardWindow(QMainWindow):
    """Minimalist dark desktop analytics window for RocketStats."""

    lobby_hold_binding_changed = Signal(str)
    scoreboard_ocr_changed = Signal(bool)
    club_config_changed = Signal(object)  # emits ClubConfig
    toggle_expand_requested = Signal()
    toggle_lock_requested = Signal()
    auto_hide_changed = Signal(bool)
    autostart_changed = Signal(bool)
    debug_mode_changed = Signal(bool)
    playlist_auto_requested = Signal()
    playlist_selected_requested = Signal(int)
    restore_session_requested = Signal()
    new_session_requested = Signal()
    configure_bridge_requested = Signal()
    setup_stats_api_requested = Signal()
    check_updates_requested = Signal()
    open_data_folder_requested = Signal()
    open_logs_requested = Signal()

    def __init__(
        self,
        db: TrackerDatabase,
        *,
        telemetry_db: MatchTelemetryDatabase | None = None,
        initial_playlist_id: int = 11,
        player_name: str = "",
        lobby_hold_binding: str = "",
        scoreboard_ocr_enabled: bool = False,
        club_config: ClubConfig | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._db = db
        self._telemetry_db = telemetry_db
        self._playlist_id = initial_playlist_id
        self._player_name = player_name.strip()
        self._lobby_hold_binding = lobby_hold_binding.strip()
        self._scoreboard_ocr_enabled = bool(scoreboard_ocr_enabled)
        self._club_config: ClubConfig = club_config if club_config is not None else ClubConfig()
        self._range_days: int | None = 30
        self._selected_day: date | None = None
        self._dataset: DashboardDataset | None = None
        self._playlist_buttons: dict[int, QPushButton] = {}
        self._extra_playlist_actions: dict[int, QAction] = {}
        self._range_buttons: dict[int | None, QPushButton] = {}
        self._nav_buttons: dict[int, QPushButton] = {}
        self._active_page: int = 0
        self._sidebar_open: bool = False
        self._dirty_pages: dict[int, bool] = {0: True, 1: True, 3: True, 4: True}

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

        shell = QHBoxLayout(central)
        shell.setContentsMargins(0, 0, 0, 0)
        shell.setSpacing(0)

        # ---- Collapsible Left Sidebar (extensible tools menu) ----
        self._sidebar = QFrame(central)
        self._sidebar.setObjectName("dashSidebar")
        self._sidebar.setFixedWidth(218)
        self._sidebar.setVisible(False)

        side_v = QVBoxLayout(self._sidebar)
        side_v.setContentsMargins(14, 18, 14, 16)
        side_v.setSpacing(6)

        side_hdr = QHBoxLayout()
        side_hdr.setSpacing(6)
        side_title = QLabel("HERRAMIENTAS", self._sidebar)
        side_title.setObjectName("cardEyebrow")
        side_hdr.addWidget(side_title)
        side_hdr.addStretch(1)

        close_side_btn = QPushButton("✕", self._sidebar)
        close_side_btn.setObjectName("sideCloseBtn")
        close_side_btn.setFixedSize(24, 24)
        close_side_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_side_btn.setToolTip("Cerrar menú lateral")
        close_side_btn.clicked.connect(lambda _c=False: self.set_sidebar_open(False))
        side_hdr.addWidget(close_side_btn)
        side_v.addLayout(side_hdr)
        side_v.addSpacing(8)

        for page_idx, label in (
            (0, "Resumen y MMR"),
            (3, "Estadísticas"),
            (4, "Club"),
            (1, "Rivales y Compañeros"),
        ):
            nbtn = QPushButton(label, self._sidebar)
            nbtn.setObjectName("sideNavBtn")
            nbtn.setCheckable(True)
            nbtn.setCursor(Qt.CursorShape.PointingHandCursor)
            nbtn.clicked.connect(lambda _c=False, p=page_idx: self.select_page(p))
            side_v.addWidget(nbtn)
            self._nav_buttons[page_idx] = nbtn

        side_v.addStretch(1)

        side_div = QFrame(self._sidebar)
        side_div.setObjectName("sideDivider")
        side_div.setFixedHeight(1)
        side_v.addWidget(side_div)
        side_v.addSpacing(4)

        cfg_btn = QPushButton("Configuración", self._sidebar)
        cfg_btn.setObjectName("sideNavBtn")
        cfg_btn.setCheckable(True)
        cfg_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        cfg_btn.clicked.connect(lambda _c=False: self.select_page(2))
        side_v.addWidget(cfg_btn)
        self._nav_buttons[2] = cfg_btn

        side_v.addSpacing(4)
        side_foot = QLabel("Más herramientas\npróximamente", self._sidebar)
        side_foot.setObjectName("mutedCaption")
        side_foot.setWordWrap(True)
        side_v.addWidget(side_foot)

        shell.addWidget(self._sidebar)

        # ---- Main Content Wrapper ----
        content_wrap = QWidget(central)
        content_wrap.setObjectName("dashContent")
        shell.addWidget(content_wrap, 1)

        root = QVBoxLayout(content_wrap)
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(14)

        # ---- Top Bar ----
        topbar = QHBoxLayout()
        topbar.setSpacing(12)

        self._menu_btn = QPushButton("☰", content_wrap)
        self._menu_btn.setObjectName("menuToggleBtn")
        self._menu_btn.setFixedSize(34, 34)
        self._menu_btn.setCheckable(True)
        self._menu_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._menu_btn.setToolTip("Abrir / cerrar menú de herramientas")
        self._menu_btn.clicked.connect(self.toggle_sidebar)
        topbar.addWidget(self._menu_btn, 0, Qt.AlignmentFlag.AlignVCenter)

        brand_box = QVBoxLayout()
        brand_box.setSpacing(1)
        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.setSpacing(8)

        self._title_lbl = QLabel("RocketStats", content_wrap)
        self._title_lbl.setObjectName("appTitle")
        title_row.addWidget(self._title_lbl)

        ver_tag = get_installed_version()
        if not ver_tag.lower().startswith("v"):
            ver_tag = f"v{ver_tag}"
        self._version_lbl = QLabel(ver_tag, content_wrap)
        self._version_lbl.setObjectName("versionBadge")
        title_row.addWidget(self._version_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
        title_row.addStretch(1)
        brand_box.addLayout(title_row)

        subtitle_txt = (
            f"Historial de {self._player_name}"
            if self._player_name
            else "Historial competitivo"
        )
        self._subtitle_lbl = QLabel(subtitle_txt, content_wrap)
        self._subtitle_lbl.setObjectName("mutedCaption")
        brand_box.addWidget(self._subtitle_lbl)
        topbar.addLayout(brand_box)

        topbar.addStretch(1)

        # Playlist segmented selector (visible on Resumen y MMR page)
        self._pl_bar = QFrame(content_wrap)
        self._pl_bar.setObjectName("segmentedBar")
        pl_layout = QHBoxLayout(self._pl_bar)
        pl_layout.setContentsMargins(4, 4, 4, 4)
        pl_layout.setSpacing(4)
        for pid in CORE_PLAYLIST_IDS:
            btn = QPushButton(PLAYLISTS[pid].short_name, self._pl_bar)
            btn.setObjectName("plTabBtn")
            btn.setCheckable(True)
            btn.setIconSize(QSize(18, 18))
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _c=False, p=pid: self.select_playlist(p))
            pl_layout.addWidget(btn)
            self._playlist_buttons[pid] = btn

        self._extra_pl_btn = QPushButton("Extras ▾", self._pl_bar)
        self._extra_pl_btn.setObjectName("plTabBtn")
        self._extra_pl_btn.setCheckable(True)
        self._extra_pl_btn.setIconSize(QSize(18, 18))
        self._extra_pl_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._extra_pl_menu = QMenu(self._extra_pl_btn)
        self._extra_pl_menu.setObjectName("dashMenu")
        for pid in EXTRA_PLAYLIST_IDS:
            act = QAction(PLAYLISTS[pid].short_name, self._extra_pl_menu)
            act.setCheckable(True)
            act.triggered.connect(lambda _c=False, p=pid: self.select_playlist(p))
            self._extra_pl_menu.addAction(act)
            self._extra_playlist_actions[pid] = act
        self._extra_pl_btn.setMenu(self._extra_pl_menu)
        pl_layout.addWidget(self._extra_pl_btn)
        topbar.addWidget(self._pl_bar)

        topbar.addStretch(1)

        self._refresh_btn = QPushButton("Actualizar", content_wrap)
        self._refresh_btn.setObjectName("ghostBtn")
        self._refresh_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._refresh_btn.clicked.connect(lambda _c=False: self.refresh_data())
        topbar.addWidget(self._refresh_btn)

        root.addLayout(topbar)

        # ---- Stacked Tool Pages ----
        self._pages = QStackedWidget(content_wrap)
        root.addWidget(self._pages, 1)

        # Page 0: Resumen y MMR (existing overview)
        overview_page = QWidget(self._pages)
        ov_root = QVBoxLayout(overview_page)
        ov_root.setContentsMargins(0, 0, 0, 0)
        ov_root.setSpacing(14)

        # ---- Row 1: Hero Latest MMR + 3 Rolling Period Cards ----
        kpi_row = QHBoxLayout()
        kpi_row.setSpacing(12)

        # Hero Card: Último MMR registrado
        hero = QFrame(overview_page)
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

        self._card_day = _PeriodStatCard("ÚLTIMO DÍA", "24h", overview_page)
        self._card_week = _PeriodStatCard("ÚLTIMA SEMANA", "7 días", overview_page)
        self._card_month = _PeriodStatCard("ÚLTIMO MES", "30 días", overview_page)
        kpi_row.addWidget(self._card_day, 9)
        kpi_row.addWidget(self._card_week, 9)
        kpi_row.addWidget(self._card_month, 9)

        ov_root.addLayout(kpi_row)

        # ---- Row 2: Historical MMR Chart by Rank ----
        chart_card = QFrame(overview_page)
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

        ov_root.addWidget(chart_card, 11)

        # ---- Row 3: Calendar (left) + Match History Table (right) ----
        bottom_row = QHBoxLayout()
        bottom_row.setSpacing(12)

        self._calendar = ActivityCalendarWidget(overview_page)
        self._calendar.day_selected.connect(self._on_calendar_day_selected)
        bottom_row.addWidget(self._calendar, 0)

        matches_card = QFrame(overview_page)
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
        self._table.setCursor(Qt.CursorShape.PointingHandCursor)
        self._table.setToolTip("Haz clic en un partido para abrir el inspector detallado")
        self._table.cellClicked.connect(self._on_overview_match_clicked)

        configure_fast_table_headers(
            self._table,
            stretch_cols=(5,),
            stretch_last=True,
        )
        install_smooth_scroll(self._table, rows_per_notch=1.25, duration_ms=200)
        matches_vbox.addWidget(self._table, 1)

        self._empty_matches_lbl = QLabel("Todavía no hay partidos guardados en esta vista.", matches_card)
        self._empty_matches_lbl.setObjectName("mutedCaption")
        self._empty_matches_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty_matches_lbl.setVisible(False)
        matches_vbox.addWidget(self._empty_matches_lbl)

        bottom_row.addWidget(matches_card, 1)
        ov_root.addLayout(bottom_row, 10)

        self._pages.addWidget(overview_page)

        # Page 1: Rivales y Compañeros (H2H analytics)
        self._players_page = PlayersH2HWidget(self._db, self._pages)
        self._pages.addWidget(self._players_page)

        # Page 2: Configuración
        self._settings_page = SettingsPageWidget(
            lobby_hold_binding=self._lobby_hold_binding,
            scoreboard_ocr_enabled=self._scoreboard_ocr_enabled,
            parent=self._pages,
        )
        self._settings_page.lobby_hold_binding_changed.connect(
            self._on_lobby_hold_binding_changed
        )
        self._settings_page.scoreboard_ocr_changed.connect(
            self._on_scoreboard_ocr_changed
        )
        self._settings_page.toggle_expand_requested.connect(self.toggle_expand_requested.emit)
        self._settings_page.toggle_lock_requested.connect(self.toggle_lock_requested.emit)
        self._settings_page.auto_hide_changed.connect(self.auto_hide_changed.emit)
        self._settings_page.autostart_changed.connect(self.autostart_changed.emit)
        self._settings_page.debug_mode_changed.connect(self.debug_mode_changed.emit)
        self._settings_page.playlist_auto_requested.connect(self.playlist_auto_requested.emit)
        self._settings_page.playlist_selected_requested.connect(
            self.playlist_selected_requested.emit
        )
        self._settings_page.restore_session_requested.connect(
            self.restore_session_requested.emit
        )
        self._settings_page.new_session_requested.connect(self.new_session_requested.emit)
        self._settings_page.configure_bridge_requested.connect(
            self.configure_bridge_requested.emit
        )
        self._settings_page.setup_stats_api_requested.connect(
            self.setup_stats_api_requested.emit
        )
        self._settings_page.check_updates_requested.connect(
            self.check_updates_requested.emit
        )
        self._settings_page.open_data_folder_requested.connect(
            self.open_data_folder_requested.emit
        )
        self._settings_page.open_logs_requested.connect(self.open_logs_requested.emit)
        self._pages.addWidget(self._settings_page)

        # Page 3: Estadísticas personales (telemetría, radar, clutch, medallas, récords, tendencias)
        self._stats_page = StatsPageWidget(self._db, self._telemetry_db, self._pages)
        self._pages.addWidget(self._stats_page)

        # Page 4: Club (configuración única, selector de alineación, KPIs, récords colectivos e historial)
        self._club_page = ClubPageWidget(
            self._db, self._telemetry_db, self._club_config, self._pages
        )
        self._club_page.club_config_changed.connect(self._on_club_config_changed)
        self._pages.addWidget(self._club_page)
        self._pages.setCurrentIndex(0)

    def _apply_styles(self) -> None:
        self.setStyleSheet(
            f"""
            QWidget#dashRoot, QWidget#dashContent {{
                background-color: {BG_WINDOW};
                color: {TEXT_PRIMARY};
                font-family: "Segoe UI";
            }}
            QFrame#dashSidebar {{
                background-color: #0E131B;
                border-right: 1px solid {BORDER_SUBTLE};
            }}
            QFrame#sideDivider {{
                background-color: {BORDER_SUBTLE};
                border: none;
            }}
            QLabel#settingsPageTitle {{
                font-size: 13pt;
                font-weight: 700;
                color: {TEXT_PRIMARY};
            }}
            QLabel#bindingPill {{
                background-color: {BG_ELEVATED};
                color: {TEXT_PRIMARY};
                border: 1px solid {BORDER_STRONG};
                border-radius: 7px;
                padding: 0px 12px;
                font-family: "Cascadia Mono";
                font-size: 8.6pt;
                font-weight: 600;
            }}
            QLabel#bindingPill[capturing="true"] {{
                background-color: rgba(96, 165, 250, 0.16);
                color: {ACCENT_BLUE};
                border: 1px solid rgba(96, 165, 250, 0.65);
            }}
            QPushButton#primaryActionBtn {{
                background-color: rgba(96, 165, 250, 0.16);
                color: {ACCENT_BLUE};
                border: 1px solid rgba(96, 165, 250, 0.45);
                border-radius: 7px;
                padding: 0px 14px;
                font-size: 8.6pt;
                font-weight: 600;
            }}
            QPushButton#primaryActionBtn:hover {{
                background-color: rgba(96, 165, 250, 0.26);
                color: {TEXT_PRIMARY};
                border-color: rgba(96, 165, 250, 0.75);
            }}
            QFrame#settingsHintBox {{
                background-color: rgba(96, 165, 250, 0.06);
                border: 1px solid rgba(96, 165, 250, 0.18);
                border-left: 3px solid {ACCENT_BLUE};
                border-radius: 7px;
            }}
            QLabel#settingsHintText {{
                font-size: 8.5pt;
                color: {TEXT_SECONDARY};
            }}
            QComboBox#settingsCombo {{
                background-color: {BG_ELEVATED};
                color: {TEXT_PRIMARY};
                border: 1px solid {BORDER_STRONG};
                border-radius: 6px;
                padding: 2px 10px;
                font-size: 8.3pt;
                font-weight: 600;
            }}
            QComboBox#settingsCombo:hover {{
                background-color: {BG_HOVER};
                border-color: rgba(96, 165, 250, 0.55);
            }}
            QComboBox#settingsCombo::drop-down {{
                border: none;
                width: 22px;
            }}
            QComboBox#settingsCombo QAbstractItemView {{
                background-color: {BG_CARD};
                color: {TEXT_PRIMARY};
                border: 1px solid {BORDER_STRONG};
                selection-background-color: {BG_HOVER};
                selection-color: {ACCENT_BLUE};
                outline: none;
            }}
            QPushButton#menuToggleBtn {{
                background-color: {BG_CARD};
                color: {TEXT_SECONDARY};
                border: 1px solid {BORDER_SUBTLE};
                border-radius: 8px;
                font-size: 12pt;
                font-weight: 600;
            }}
            QPushButton#menuToggleBtn:hover {{
                background-color: {BG_ELEVATED};
                color: {TEXT_PRIMARY};
                border-color: {BORDER_STRONG};
            }}
            QPushButton#menuToggleBtn:checked {{
                background-color: {BG_ELEVATED};
                color: {ACCENT_BLUE};
                border-color: rgba(96, 165, 250, 0.45);
            }}
            QPushButton#sideCloseBtn {{
                background-color: transparent;
                color: {TEXT_MUTED};
                border: none;
                border-radius: 5px;
                font-size: 9pt;
                font-weight: 700;
            }}
            QPushButton#sideCloseBtn:hover {{
                background-color: rgba(255, 255, 255, 0.06);
                color: {TEXT_PRIMARY};
            }}
            QPushButton#sideNavBtn {{
                background-color: transparent;
                color: {TEXT_SECONDARY};
                border: 1px solid transparent;
                border-radius: 8px;
                padding: 9px 12px;
                font-size: 9.2pt;
                font-weight: 600;
                text-align: left;
            }}
            QPushButton#sideNavBtn:hover {{
                background-color: rgba(255, 255, 255, 0.04);
                color: {TEXT_PRIMARY};
            }}
            QPushButton#sideNavBtn:checked {{
                background-color: {BG_ELEVATED};
                color: {TEXT_PRIMARY};
                border: 1px solid rgba(96, 165, 250, 0.40);
            }}
            QFrame#dashCard {{
                background-color: {BG_CARD};
                border: 1px solid {BORDER_SUBTLE};
                border-radius: 12px;
            }}
            QFrame#dashSubCard {{
                background-color: {BG_ELEVATED};
                border: 1px solid {BORDER_SUBTLE};
                border-radius: 9px;
            }}
            QLineEdit#searchInput {{
                background-color: {BG_ELEVATED};
                color: {TEXT_PRIMARY};
                border: 1px solid {BORDER_SUBTLE};
                border-radius: 7px;
                padding: 5px 10px;
                font-size: 8.8pt;
            }}
            QLineEdit#searchInput:focus {{
                border-color: rgba(96, 165, 250, 0.50);
            }}
            QLabel#h2hKpiValue {{
                font-size: 13pt;
                font-weight: 700;
                color: {TEXT_PRIMARY};
            }}
            QLabel#h2hDetailName {{
                font-size: 13pt;
                font-weight: 700;
                color: {TEXT_PRIMARY};
            }}
            QLabel#h2hDetailRecord {{
                font-family: "Cascadia Mono";
                font-size: 11.5pt;
                font-weight: 700;
                color: {TEXT_PRIMARY};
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
            QPushButton#plTabBtn::menu-indicator, QPushButton#rangeBtn::menu-indicator {{
                image: none;
                width: 0px;
            }}
            QMenu#dashMenu {{
                background-color: {BG_CARD};
                color: {TEXT_PRIMARY};
                border: 1px solid {BORDER_STRONG};
                border-radius: 8px;
                padding: 5px;
                font-size: 8.8pt;
            }}
            QMenu#dashMenu::item {{
                padding: 6px 14px 6px 10px;
                border-radius: 5px;
                color: {TEXT_SECONDARY};
            }}
            QMenu#dashMenu::item:selected {{
                background-color: {BG_HOVER};
                color: {TEXT_PRIMARY};
            }}
            QMenu#dashMenu::item:checked {{
                background-color: {BG_ELEVATED};
                color: {ACCENT_BLUE};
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
            QTableWidget#matchesTable, QTableWidget#playersTable {{
                background-color: {BG_CARD};
                alternate-background-color: #161D28;
                selection-background-color: rgba(96, 165, 250, 0.14);
                selection-color: {TEXT_PRIMARY};
                border: none;
                color: {TEXT_PRIMARY};
                font-size: 8.8pt;
                outline: none;
            }}
            QTableWidget#matchesTable::item, QTableWidget#playersTable::item {{
                border-bottom: 1px solid rgba(255, 255, 255, 0.045);
                padding: 4px 5px;
            }}
            QTableWidget#matchesTable::item:alternate, QTableWidget#playersTable::item:alternate {{
                background-color: #161D28;
            }}
            QTableWidget#matchesTable::item:hover, QTableWidget#playersTable::item:hover {{
                background-color: rgba(96, 165, 250, 0.07);
            }}
            QTableWidget#playersTable::item:selected {{
                background-color: rgba(96, 165, 250, 0.16);
                color: {TEXT_PRIMARY};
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

    def toggle_sidebar(self) -> None:
        self.set_sidebar_open(not self._sidebar_open)

    def set_sidebar_open(self, opened: bool) -> None:
        self._sidebar_open = bool(opened)
        self._sidebar.setVisible(self._sidebar_open)
        self._menu_btn.setChecked(self._sidebar_open)

    def select_page(self, page_index: int) -> None:
        if page_index not in self._nav_buttons:
            return
        if self._active_page == 2 and page_index != 2:
            self._settings_page.cancel_capture()
        self._active_page = page_index
        self._pages.setCurrentIndex(page_index)
        self._pl_bar.setVisible(page_index == 0)
        self._refresh_btn.setVisible(page_index in (0, 1, 3, 4))
        self._sync_tab_checks()
        if self._dirty_pages.get(page_index, False):
            self._refresh_page_if_needed(page_index, jump_calendar=False)

    def _refresh_page_if_needed(
        self, page_index: int, *, jump_calendar: bool = False
    ) -> None:
        if page_index == 0:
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
        elif page_index == 1:
            self._players_page.refresh_data()
        elif page_index == 3:
            self._stats_page.refresh_data()
        elif page_index == 4:
            self._club_page.refresh_data()
        if page_index in self._dirty_pages:
            self._dirty_pages[page_index] = False

    def set_lobby_hold_binding(self, binding: str) -> None:
        self._lobby_hold_binding = binding.strip()
        self._settings_page.set_binding(self._lobby_hold_binding, emit=False)

    def _on_lobby_hold_binding_changed(self, binding: str) -> None:
        self._lobby_hold_binding = binding.strip()
        self.lobby_hold_binding_changed.emit(self._lobby_hold_binding)

    def set_scoreboard_ocr_enabled(self, enabled: bool) -> None:
        self._scoreboard_ocr_enabled = bool(enabled)
        self._settings_page.set_scoreboard_ocr_enabled(self._scoreboard_ocr_enabled, emit=False)

    def _on_scoreboard_ocr_changed(self, enabled: bool) -> None:
        self._scoreboard_ocr_enabled = bool(enabled)
        self.scoreboard_ocr_changed.emit(self._scoreboard_ocr_enabled)

    def sync_settings_state(
        self,
        *,
        expanded: bool,
        locked: bool,
        auto_hide: bool,
        autostart_enabled: bool,
        scoreboard_ocr_enabled: bool,
        debug_mode: bool,
        auto_detect_playlist: bool,
        active_playlist_id: int,
        can_restore_previous: bool,
    ) -> None:
        self._scoreboard_ocr_enabled = bool(scoreboard_ocr_enabled)
        self._settings_page.sync_state(
            expanded=expanded,
            locked=locked,
            auto_hide=auto_hide,
            autostart_enabled=autostart_enabled,
            scoreboard_ocr_enabled=scoreboard_ocr_enabled,
            debug_mode=debug_mode,
            auto_detect_playlist=auto_detect_playlist,
            active_playlist_id=active_playlist_id,
            can_restore_previous=can_restore_previous,
        )

    def set_club_config(self, club_config: ClubConfig) -> None:
        self._club_config = club_config
        self._club_page.set_club_config(club_config, emit=False)

    def _on_club_config_changed(self, club_config: object) -> None:
        if isinstance(club_config, ClubConfig):
            self._club_config = club_config
            self.club_config_changed.emit(club_config)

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
        """Mark all tabs dirty and reload only the currently visible page immediately."""
        for pid in self._dirty_pages:
            self._dirty_pages[pid] = True
        self._refresh_page_if_needed(self._active_page, jump_calendar=jump_calendar)

    def _sync_tab_checks(self) -> None:
        for pid, btn in self._playlist_buttons.items():
            btn.setChecked(pid == self._playlist_id)
        in_extra = self._playlist_id in self._extra_playlist_actions
        self._extra_pl_btn.setChecked(in_extra)
        for pid, act in self._extra_playlist_actions.items():
            act.setChecked(pid == self._playlist_id)
        for days_val, btn in self._range_buttons.items():
            btn.setChecked(days_val == self._range_days)
        for p_idx, btn in self._nav_buttons.items():
            btn.setChecked(p_idx == self._active_page)

    def _render_playlist_badges(self) -> None:
        assert self._dataset is not None
        active_extra_badge = None
        for badge in self._dataset.playlist_badges:
            mmr_part = f" · {badge.latest_mmr}" if badge.latest_mmr is not None else ""
            icon = _load_rank_icon(badge.tier, 18) if badge.tier is not None else QIcon()
            btn = self._playlist_buttons.get(badge.playlist_id)
            if btn is not None:
                btn.setText(f"{badge.short_name}{mmr_part}")
                btn.setIcon(icon)
                continue
            act = self._extra_playlist_actions.get(badge.playlist_id)
            if act is not None:
                act.setText(f"{badge.short_name}{mmr_part}")
                act.setIcon(icon)
                if badge.playlist_id == self._playlist_id:
                    active_extra_badge = (badge, mmr_part, icon)

        if active_extra_badge is not None:
            badge, mmr_part, icon = active_extra_badge
            self._extra_pl_btn.setText(f"{badge.short_name}{mmr_part} ▾")
            self._extra_pl_btn.setIcon(icon)
        else:
            self._extra_pl_btn.setText("Extras ▾")
            self._extra_pl_btn.setIcon(QIcon())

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

    def _on_overview_match_clicked(self, row: int, _col: int) -> None:
        item = self._table.item(row, 0)
        if item is None:
            return
        match = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(match, MatchRecord):
            self._stats_page.open_match_inspector(match.match_guid, fallback_match=match)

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

        self._table.setUpdatesEnabled(False)
        try:
            self._table.setRowCount(len(rows))
            has_rows = len(rows) > 0
            self._table.setVisible(has_rows)
            self._empty_matches_lbl.setVisible(not has_rows)

            mono = QFont("Cascadia Mono", 8.8)
            mono_bold = QFont("Cascadia Mono", 8.8, QFont.Weight.Bold)

            for r_idx, match in enumerate(rows):
                self._populate_match_row(r_idx, match, ds.playlist_id, mono, mono_bold)
            if has_rows:
                resize_table_columns_once(self._table, stretch_cols=(5,))
        finally:
            self._table.setUpdatesEnabled(True)

    def _populate_match_row(
        self,
        row_idx: int,
        match: MatchRecord,
        playlist_id: int,
        mono: QFont,
        mono_bold: QFont,
    ) -> None:
        # 0: Date/time (stores MatchRecord for click-to-inspect drill-down)
        date_item = QTableWidgetItem(_format_local_datetime(match.played_at))
        date_item.setForeground(QColor(TEXT_SECONDARY))
        date_item.setData(Qt.ItemDataRole.UserRole, match)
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
        self._settings_page.cancel_capture()
        event.ignore()
        self.hide()
