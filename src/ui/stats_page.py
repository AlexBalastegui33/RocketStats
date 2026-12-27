"""Personal Statistics page & Match Detail Inspector for the RocketStats Desktop App.

Pure PySide6 + QPainter (zero external plotting libraries):
- 2x4 KPI summary cards (% Victorias, Goles, Asistencias, Salvadas / % MVP, Tiros, Participación, Demos)
- Personal Records (Hall of Fame) grouped by category & clickable to open the Match Inspector
- Clutch Statistics (Overtime, 1-goal games, Scoring first, Comebacks)
- Trend Evolution chart with 10-match moving average and clickable points
- Dense list-style Special Medals showcase & clickable telemetry match table
- Full Match Detail Inspector dialog (goal timeline, personal stats, medals, lobby players)
"""

from __future__ import annotations

from datetime import datetime, timezone

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (
    QAction,
    QColor,
    QFont,
    QLinearGradient,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPen,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLayout,
    QMenu,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from src.database import TrackerDatabase
from src.models import (
    CORE_PLAYLIST_IDS,
    EXTRA_PLAYLIST_IDS,
    PLAYLISTS,
    MatchGoalTelemetry,
    MatchRecord,
    MatchTelemetryEvent,
    format_mmr_delta,
    playlist_short_name,
)
from src.stats_analytics import (
    TREND_METRICS,
    ClutchMetric,
    LobbyPlayerBadge,
    MatchInspectorData,
    MedalCount,
    PersonalRecord,
    StatsDataset,
    TrendPoint,
    build_match_inspector_data,
    build_stats_dataset,
    compute_rolling_average,
    format_arena_name,
    format_clock_label,
    format_duration_mmss,
)
from src.telemetry_database import MatchTelemetryDatabase
from src.ui.smooth_scroll import (
    configure_fast_table_headers,
    install_smooth_scroll,
    resize_table_columns_once,
)

BG_WINDOW = "#0B0F14"
BG_CARD = "#121720"
BG_ELEVATED = "#18202B"
BG_HOVER = "#1F2A38"
BORDER_SUBTLE = "rgba(255, 255, 255, 0.06)"
BORDER_STRONG = "rgba(255, 255, 255, 0.13)"

TEXT_PRIMARY = "#E6EDF3"
TEXT_SECONDARY = "#94A3B8"
TEXT_MUTED = "#64748B"

ACCENT_BLUE = "#60A5FA"
COLOR_POS = "#34D399"
COLOR_NEG = "#F87171"
COLOR_MVP = "#FBBF24"
COLOR_ALLY = "#38BDF8"
COLOR_OPP = "#FB7185"

_MONTH_SHORT_ES: tuple[str, ...] = (
    "", "ene", "feb", "mar", "abr", "may", "jun",
    "jul", "ago", "sep", "oct", "nov", "dic",
)


def _fmt_local_dt(dt: datetime, *, include_year: bool = False) -> str:
    local_dt = (
        dt.replace(tzinfo=timezone.utc).astimezone() if dt.tzinfo is None else dt.astimezone()
    )
    mon = _MONTH_SHORT_ES[local_dt.month]
    if include_year:
        return f"{local_dt.day} {mon} {local_dt.year} · {local_dt.strftime('%H:%M')}"
    return f"{local_dt.day} {mon} · {local_dt.strftime('%H:%M')}"


def _clear_layout(layout: QLayout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        if widget is not None:
            widget.deleteLater()
        sub = item.layout()
        if sub is not None:
            _clear_layout(sub)


# ---- 1. Interactive Trend Chart (Raw Points + 10-Match Rolling Average) ----
class _TrendLineChart(QWidget):
    """QPainter chart plotting per-match values alongside a 10-match moving average."""

    match_clicked = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._points: tuple[TrendPoint, ...] = ()
        self._metric_key: str = "score"
        self._metric_label: str = "Score"
        self._metric_unit: str = "pts"
        self._metric_color: str = ACCENT_BLUE
        self._hover_idx: int | None = None
        self._screen_pts: list[QPointF] = []
        self.setMinimumHeight(220)
        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def set_data(
        self,
        points: tuple[TrendPoint, ...],
        *,
        metric_key: str,
        metric_label: str,
        metric_unit: str,
        metric_color: str,
    ) -> None:
        self._points = points
        self._metric_key = metric_key
        self._metric_label = metric_label
        self._metric_unit = metric_unit
        self._metric_color = metric_color
        self._hover_idx = None
        self.update()

    def _fmt_val(self, val: float) -> str:
        if self._metric_unit == "%":
            return f"{val:.0f}%"
        if self._metric_key == "score":
            return f"{val:.0f}"
        if abs(val - round(val)) < 0.05:
            return f"{val:.0f}"
        return f"{val:.2f}"

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if not self._screen_pts:
            return
        mx = event.position().x()
        best_i: int | None = None
        best_d = 28.0
        for i, pt in enumerate(self._screen_pts):
            d = abs(pt.x() - mx)
            if d < best_d:
                best_d = d
                best_i = i
        if best_i != self._hover_idx:
            self._hover_idx = best_i
            self.setCursor(
                Qt.CursorShape.PointingHandCursor
                if best_i is not None
                else Qt.CursorShape.ArrowCursor
            )
            self.update()

    def leaveEvent(self, event: object) -> None:
        del event
        if self._hover_idx is not None:
            self._hover_idx = None
            self.setCursor(Qt.CursorShape.ArrowCursor)
            self.update()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if (
            event.button() == Qt.MouseButton.LeftButton
            and self._hover_idx is not None
            and 0 <= self._hover_idx < len(self._points)
        ):
            self.match_clicked.emit(self._points[self._hover_idx].match_guid)
            event.accept()
            return
        super().mousePressEvent(event)

    def paintEvent(self, event: QPaintEvent) -> None:
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        w = float(self.width())
        h = float(self.height())
        self._screen_pts = []

        if not self._points:
            painter.setPen(QColor(TEXT_MUTED))
            painter.setFont(QFont("Segoe UI", 9))
            painter.drawText(
                QRectF(0, 0, w, h),
                Qt.AlignmentFlag.AlignCenter,
                "Juega partidos con RocketStats activo para ver tu evolución de tendencias.",
            )
            return

        raw_vals = [p.values.get(self._metric_key, 0.0) for p in self._points]
        ma_vals = compute_rolling_average(raw_vals, window=10)

        left = 48.0
        right = 16.0
        top = 18.0
        bottom = 26.0
        plot_w = max(40.0, w - left - right)
        plot_h = max(40.0, h - top - bottom)

        y_min = 0.0
        max_raw = max(raw_vals) if raw_vals else 1.0
        if self._metric_unit == "%":
            y_max = max(100.0, max_raw)
        else:
            y_max = max(1.0, max_raw * 1.15)
        span = max(0.01, y_max - y_min)

        def to_xy(idx: int, val: float) -> QPointF:
            if len(raw_vals) == 1:
                x = left + plot_w * 0.5
            else:
                x = left + (idx / (len(raw_vals) - 1)) * plot_w
            y = top + plot_h - ((val - y_min) / span) * plot_h
            return QPointF(x, y)

        # Horizontal grid lines (4 steps)
        grid_font = QFont("Cascadia Mono", 7.5)
        painter.setFont(grid_font)
        for step in range(5):
            frac = step / 4.0
            yv = y_min + span * frac
            yy = top + plot_h - frac * plot_h
            painter.setPen(QPen(QColor(255, 255, 255, 16), 1.0))
            painter.drawLine(QPointF(left, yy), QPointF(left + plot_w, yy))
            painter.setPen(QColor(TEXT_MUTED))
            painter.drawText(
                QRectF(2.0, yy - 8.0, left - 8.0, 16.0),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                self._fmt_val(yv),
            )

        # Overall mean reference line
        mean_val = sum(raw_vals) / len(raw_vals)
        mean_y = to_xy(0, mean_val).y()
        mean_pen = QPen(QColor(148, 163, 184, 80), 1.0, Qt.PenStyle.DashLine)
        painter.setPen(mean_pen)
        painter.drawLine(QPointF(left, mean_y), QPointF(left + plot_w, mean_y))

        raw_pts = [to_xy(i, v) for i, v in enumerate(raw_vals)]
        ma_pts = [to_xy(i, v) for i, v in enumerate(ma_vals)]
        self._screen_pts = raw_pts

        # Subtle raw connecting line
        if len(raw_pts) >= 2:
            raw_path = QPainterPath()
            raw_path.moveTo(raw_pts[0])
            for pt in raw_pts[1:]:
                raw_path.lineTo(pt)
            painter.setPen(QPen(QColor(148, 163, 184, 58), 1.1))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(raw_path)

        # Moving average gradient area + bold curve
        accent = QColor(self._metric_color)
        if len(ma_pts) >= 2:
            area = QPainterPath()
            area.moveTo(QPointF(ma_pts[0].x(), top + plot_h))
            for pt in ma_pts:
                area.lineTo(pt)
            area.lineTo(QPointF(ma_pts[-1].x(), top + plot_h))
            area.closeSubpath()

            fill_grad = QLinearGradient(0.0, top, 0.0, top + plot_h)
            c_top = QColor(accent)
            c_top.setAlpha(62)
            c_bot = QColor(accent)
            c_bot.setAlpha(4)
            fill_grad.setColorAt(0.0, c_top)
            fill_grad.setColorAt(1.0, c_bot)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(fill_grad)
            painter.drawPath(area)

            ma_path = QPainterPath()
            ma_path.moveTo(ma_pts[0])
            for pt in ma_pts[1:]:
                ma_path.lineTo(pt)
            painter.setPen(QPen(accent, 2.3))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(ma_path)

        # Raw match dots (emerald for Win, coral for Loss)
        dot_r = 3.2 if len(raw_pts) <= 35 else 2.3
        for i, pt in enumerate(raw_pts):
            is_win = self._points[i].result == "W"
            dot_c = QColor(COLOR_POS if is_win else COLOR_NEG)
            if self._hover_idx == i:
                painter.setPen(QPen(QColor(TEXT_PRIMARY), 1.6))
                painter.setBrush(dot_c)
                painter.drawEllipse(pt, 5.2, 5.2)
            else:
                painter.setPen(Qt.PenStyle.NoPen)
                dot_c.setAlpha(200)
                painter.setBrush(dot_c)
                painter.drawEllipse(pt, dot_r, dot_r)

        # X-axis start/mid/end dates
        painter.setPen(QColor(TEXT_MUTED))
        painter.setFont(QFont("Segoe UI", 7.5))
        sample_indices = sorted({0, len(self._points) // 2, len(self._points) - 1})
        for si in sample_indices:
            sx = raw_pts[si].x()
            lbl = _fmt_local_dt(self._points[si].played_at).split(" · ")[0]
            painter.drawText(
                QRectF(max(left, sx - 32.0), top + plot_h + 6.0, 64.0, 16.0),
                Qt.AlignmentFlag.AlignCenter,
                lbl,
            )

        # Hover vertical guide + tooltip box
        if self._hover_idx is not None and 0 <= self._hover_idx < len(self._points):
            hi = self._hover_idx
            hpt = raw_pts[hi]
            tp = self._points[hi]
            painter.setPen(QPen(QColor(255, 255, 255, 45), 1.0, Qt.PenStyle.DashLine))
            painter.drawLine(QPointF(hpt.x(), top), QPointF(hpt.x(), top + plot_h))

            unit_sfx = f" {self._metric_unit}" if self._metric_unit and self._metric_unit != "%" else ""
            line1 = f"{_fmt_local_dt(tp.played_at)}  ·  {tp.result} {tp.score_text}"
            line2 = f"{self._metric_label}: {self._fmt_val(raw_vals[hi])}{unit_sfx}   |   Media 10p: {self._fmt_val(ma_vals[hi])}{unit_sfx}"
            line3 = "Clic para abrir inspector del partido"

            tip_w = 248.0
            tip_h = 56.0
            tx = hpt.x() + 12.0
            if tx + tip_w > w - 8.0:
                tx = hpt.x() - tip_w - 12.0
            tx = max(left + 4.0, tx)
            ty = max(top + 2.0, min(top + plot_h - tip_h - 4.0, hpt.y() - tip_h * 0.5))

            tip_rect = QRectF(tx, ty, tip_w, tip_h)
            painter.setPen(QPen(QColor(96, 165, 250, 120), 1.0))
            painter.setBrush(QColor(11, 15, 20, 238))
            painter.drawRoundedRect(tip_rect, 7.0, 7.0)

            painter.setFont(QFont("Segoe UI", 7.8, QFont.Weight.DemiBold))
            painter.setPen(QColor(COLOR_POS if tp.result == "W" else COLOR_NEG))
            painter.drawText(QRectF(tx + 9.0, ty + 6.0, tip_w - 18.0, 15.0), Qt.AlignmentFlag.AlignLeft, line1)

            painter.setFont(QFont("Cascadia Mono", 7.5))
            painter.setPen(QColor(TEXT_PRIMARY))
            painter.drawText(QRectF(tx + 9.0, ty + 23.0, tip_w - 18.0, 15.0), Qt.AlignmentFlag.AlignLeft, line2)

            painter.setFont(QFont("Segoe UI", 7.0))
            painter.setPen(QColor(TEXT_MUTED))
            painter.drawText(QRectF(tx + 9.0, ty + 39.0, tip_w - 18.0, 13.0), Qt.AlignmentFlag.AlignLeft, line3)


# ---- 3. Visual Goal Timeline Widget (for Match Detail Inspector) ----
class _GoalTimelineWidget(QWidget):
    """Horizontal match timeline plotting every goal from 5:00 -> 0:00 (+ OT)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._goals: tuple[MatchGoalTelemetry, ...] = ()
        self._went_ot: bool = False
        self._ot_seconds: int = 0
        self.setFixedHeight(96)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_timeline(
        self,
        goals: tuple[MatchGoalTelemetry, ...],
        *,
        went_overtime: bool,
        overtime_seconds: int,
    ) -> None:
        self._goals = goals
        self._went_ot = went_overtime
        self._ot_seconds = max(1, overtime_seconds)
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        w = float(self.width())
        h = float(self.height())
        left = 34.0
        right = w - 34.0
        mid_y = h * 0.52
        span_w = max(60.0, right - left)

        has_ot = self._went_ot or any(g.is_overtime for g in self._goals)
        reg_end_x = left + (span_w * 0.80 if has_ot else span_w)

        # Regulation track
        painter.setPen(QPen(QColor(148, 163, 184, 90), 2.5))
        painter.drawLine(QPointF(left, mid_y), QPointF(reg_end_x, mid_y))

        # Overtime track
        if has_ot:
            painter.setPen(QPen(QColor(251, 191, 36, 150), 2.5))
            painter.drawLine(QPointF(reg_end_x, mid_y), QPointF(right, mid_y))

        # Tick labels: 5:00, 2:30, 0:00, +OT
        painter.setFont(QFont("Cascadia Mono", 7.2))
        painter.setPen(QColor(TEXT_MUTED))
        ticks = [(left, "5:00"), ((left + reg_end_x) * 0.5, "2:30"), (reg_end_x, "0:00")]
        if has_ot:
            ticks.append((right, "OT"))
        for tx, tlbl in ticks:
            painter.setPen(QPen(QColor(148, 163, 184, 70), 1.0))
            painter.drawLine(QPointF(tx, mid_y - 4.0), QPointF(tx, mid_y + 4.0))
            painter.setPen(QColor(COLOR_MVP if tlbl == "OT" else TEXT_MUTED))
            painter.drawText(
                QRectF(tx - 20.0, mid_y + 22.0, 40.0, 14.0),
                Qt.AlignmentFlag.AlignCenter,
                tlbl,
            )

        if not self._goals:
            painter.setPen(QColor(TEXT_MUTED))
            painter.setFont(QFont("Segoe UI", 8))
            painter.drawText(
                QRectF(left, 6.0, span_w, 20.0),
                Qt.AlignmentFlag.AlignCenter,
                "Sin goles registrados en la línea temporal",
            )
            return

        ot_max = max(
            float(self._ot_seconds),
            max((g.clock_seconds or 0.0 for g in self._goals if g.is_overtime), default=1.0),
            1.0,
        )

        # Plot goals
        for idx, g in enumerate(self._goals):
            if g.is_overtime and has_ot:
                frac = min(1.0, max(0.1, (g.clock_seconds or ot_max) / ot_max))
                gx = reg_end_x + frac * (right - reg_end_x)
            elif g.clock_seconds is not None:
                elapsed = max(0.0, min(300.0, 300.0 - g.clock_seconds))
                gx = left + (elapsed / 300.0) * (reg_end_x - left)
            else:
                gx = left + ((idx + 1) / (len(self._goals) + 1)) * (reg_end_x - left)

            gy = mid_y - 17.0 if g.is_for_us else mid_y + 15.0
            dot_c = QColor(COLOR_POS if g.is_for_us else COLOR_NEG)

            # Stem line
            painter.setPen(QPen(dot_c, 1.3))
            painter.drawLine(QPointF(gx, mid_y), QPointF(gx, gy))

            # Dot (gold outline if local player scored or assisted!)
            if g.scored_by_local:
                painter.setPen(QPen(QColor(COLOR_MVP), 2.2))
                painter.setBrush(dot_c)
                painter.drawEllipse(QPointF(gx, gy), 5.8, 5.8)
            elif g.assisted_by_local:
                painter.setPen(QPen(QColor(ACCENT_BLUE), 2.0))
                painter.setBrush(dot_c)
                painter.drawEllipse(QPointF(gx, gy), 5.0, 5.0)
            else:
                painter.setPen(QPen(QColor(BG_CARD), 1.2))
                painter.setBrush(dot_c)
                painter.drawEllipse(QPointF(gx, gy), 4.6, 4.6)

            # Clock label above top markers
            if g.is_for_us:
                painter.setFont(QFont("Cascadia Mono", 6.8))
                painter.setPen(QColor(COLOR_MVP if g.scored_by_local else TEXT_SECONDARY))
                painter.drawText(
                    QRectF(gx - 22.0, gy - 19.0, 44.0, 12.0),
                    Qt.AlignmentFlag.AlignCenter,
                    format_clock_label(g.clock_seconds, g.is_overtime),
                )


# ---- 4. Match Detail Inspector Modal Dialog ----
class MatchDetailDialog(QDialog):
    """Detailed drill-down inspector for a single match (stats, goal timeline, medals, lobby)."""

    def __init__(self, data: MatchInspectorData, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._data = data
        pl_txt = playlist_short_name(data.playlist_id) if data.playlist_id is not None else "Partido"
        self.setWindowTitle(f"Inspector de partido — {pl_txt} ({data.score_for}-{data.score_against})")
        self.resize(700, 640)
        self.setMinimumSize(620, 520)
        self._build_ui()
        self._apply_styles()

    def _build_ui(self) -> None:
        d = self._data
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        outer.addWidget(scroll, 1)

        body = QWidget(scroll)
        body.setObjectName("inspectorRoot")
        scroll.setWidget(body)

        root = QVBoxLayout(body)
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(14)

        # ---- Header Hero Card ----
        hero = QFrame(body)
        hero.setObjectName("dashCard")
        hero_l = QVBoxLayout(hero)
        hero_l.setContentsMargins(18, 14, 18, 14)
        hero_l.setSpacing(8)

        top_row = QHBoxLayout()
        top_row.setSpacing(10)

        res_txt = "VICTORIA ★ MVP" if (d.result == "W" and d.is_mvp) else (
            "VICTORIA" if d.result == "W" else "DERROTA"
        )
        res_pill = QLabel(res_txt, hero)
        res_pill.setObjectName("resPillWin" if d.result == "W" else "resPillLoss")
        top_row.addWidget(res_pill)

        score_lbl = QLabel(f"{d.score_for}  -  {d.score_against}", hero)
        score_lbl.setObjectName("inspectorScore")
        top_row.addWidget(score_lbl)

        if d.went_overtime:
            ot_lbl = QLabel(
                f"OT +{format_duration_mmss(d.overtime_seconds)}" if d.overtime_seconds > 0 else "OT",
                hero,
            )
            ot_lbl.setObjectName("otPill")
            top_row.addWidget(ot_lbl)

        top_row.addStretch(1)

        if d.mmr_before is not None and d.mmr_after is not None:
            mmr_str = f"{d.mmr_before} → {d.mmr_after} ({format_mmr_delta(d.mmr_delta)})"
        elif d.mmr_delta is not None:
            mmr_str = format_mmr_delta(d.mmr_delta)
        elif d.mmr_before is not None:
            mmr_str = f"{d.mmr_before} (pend.)"
        else:
            mmr_str = ""
        if mmr_str:
            mmr_lbl = QLabel(mmr_str, hero)
            mmr_lbl.setObjectName("inspectorMmr")
            mmr_c = (
                COLOR_POS
                if (d.mmr_delta is not None and d.mmr_delta > 0)
                else (COLOR_NEG if (d.mmr_delta is not None and d.mmr_delta < 0) else TEXT_SECONDARY)
            )
            mmr_lbl.setStyleSheet(f"color: {mmr_c};")
            top_row.addWidget(mmr_lbl)

        hero_l.addLayout(top_row)

        meta_parts: list[str] = []
        if d.playlist_id is not None:
            meta_parts.append(playlist_short_name(d.playlist_id))
        if d.arena_name:
            meta_parts.append(d.arena_name)
        meta_parts.append(_fmt_local_dt(d.played_at, include_year=True))
        if d.duration_seconds > 0:
            meta_parts.append(f"Duración {format_duration_mmss(d.duration_seconds)}")
        if d.ended_early:
            meta_parts.append("Salida anticipada")

        meta_lbl = QLabel("  ·  ".join(meta_parts), hero)
        meta_lbl.setObjectName("mutedCaption")
        hero_l.addWidget(meta_lbl)
        root.addWidget(hero)

        # ---- Personal Stats Grid ----
        if d.has_telemetry:
            stats_card = QFrame(body)
            stats_card.setObjectName("dashCard")
            sc_v = QVBoxLayout(stats_card)
            sc_v.setContentsMargins(16, 12, 16, 14)
            sc_v.setSpacing(10)

            sc_hdr = QLabel("TUS ESTADÍSTICAS EN ESTE PARTIDO", stats_card)
            sc_hdr.setObjectName("cardEyebrow")
            sc_v.addWidget(sc_hdr)

            grid = QGridLayout()
            grid.setSpacing(8)
            sh_txt = f"{d.shooting_pct:.0f}%" if d.shooting_pct is not None else "—"
            part_txt = f"{d.goal_participation_pct:.0f}%" if d.goal_participation_pct is not None else "—"
            items = (
                ("Score", str(d.score), ACCENT_BLUE),
                ("Goles", str(d.goals), COLOR_POS),
                ("Asistencias", str(d.assists), "#A78BFA"),
                ("Paradas", str(d.saves), COLOR_ALLY),
                ("Tiros", str(d.shots), COLOR_MVP),
                ("Precisión", sh_txt, COLOR_POS),
                ("Participación", part_txt, "#F472B6"),
                ("Demos", str(d.demos), COLOR_OPP),
                ("Toques balón", str(d.touches), TEXT_PRIMARY),
                ("Choques coche", str(d.car_touches), TEXT_SECONDARY),
            )
            for idx, (lbl, val, col) in enumerate(items):
                cell = QFrame(stats_card)
                cell.setObjectName("miniStatBox")
                cv = QVBoxLayout(cell)
                cv.setContentsMargins(10, 8, 10, 8)
                cv.setSpacing(2)
                v_lbl = QLabel(val, cell)
                v_lbl.setObjectName("miniStatVal")
                v_lbl.setStyleSheet(f"color: {col};")
                cv.addWidget(v_lbl)
                t_lbl = QLabel(lbl, cell)
                t_lbl.setObjectName("mutedCaption")
                cv.addWidget(t_lbl)
                grid.addWidget(cell, idx // 5, idx % 5)
            sc_v.addLayout(grid)
            root.addWidget(stats_card)

            # ---- Goal Timeline ----
            goals_card = QFrame(body)
            goals_card.setObjectName("dashCard")
            gc_v = QVBoxLayout(goals_card)
            gc_v.setContentsMargins(16, 12, 16, 14)
            gc_v.setSpacing(8)

            g_hdr = QHBoxLayout()
            g_title = QLabel("LÍNEA TEMPORAL DE GOLES", goals_card)
            g_title.setObjectName("cardEyebrow")
            g_hdr.addWidget(g_title)
            g_hdr.addStretch(1)
            legend = QLabel("● A favor   ● En contra   ○ Borde dorado = tu gol", goals_card)
            legend.setObjectName("mutedCaption")
            g_hdr.addWidget(legend)
            gc_v.addLayout(g_hdr)

            tl_widget = _GoalTimelineWidget(goals_card)
            tl_widget.set_timeline(
                d.goals_timeline,
                went_overtime=d.went_overtime,
                overtime_seconds=d.overtime_seconds,
            )
            gc_v.addWidget(tl_widget)

            if d.goals_timeline:
                for g in d.goals_timeline:
                    row = QHBoxLayout()
                    row.setSpacing(10)
                    clk = QLabel(format_clock_label(g.clock_seconds, g.is_overtime), goals_card)
                    clk.setObjectName("monoMuted")
                    clk.setFixedWidth(58)
                    row.addWidget(clk)

                    if g.is_for_us:
                        if g.scored_by_local:
                            who = "★ Gol tuyo"
                            who_col = COLOR_MVP
                        elif g.assisted_by_local:
                            who = "Gol a favor (tu asistencia)"
                            who_col = ACCENT_BLUE
                        else:
                            who = "Gol a favor"
                            who_col = COLOR_POS
                    else:
                        who = "Gol en contra"
                        who_col = COLOR_NEG
                    who_lbl = QLabel(who, goals_card)
                    who_lbl.setStyleSheet(f"color: {who_col}; font-weight: 600; font-size: 8.6pt;")
                    row.addWidget(who_lbl, 1)

                    if g.goal_speed is not None and g.goal_speed > 0.0:
                        spd_lbl = QLabel(f"{g.goal_speed:.1f} km/h", goals_card)
                        spd_lbl.setObjectName("monoMuted")
                        row.addWidget(spd_lbl)

                    sc_lbl = QLabel(f"{g.score_for_after} - {g.score_against_after}", goals_card)
                    sc_lbl.setObjectName("monoBold")
                    sc_lbl.setFixedWidth(44)
                    sc_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                    row.addWidget(sc_lbl)
                    gc_v.addLayout(row)

            root.addWidget(goals_card)

            # ---- Medals earned in this match ----
            if d.medals:
                med_card = QFrame(body)
                med_card.setObjectName("dashCard")
                mc_v = QVBoxLayout(med_card)
                mc_v.setContentsMargins(16, 12, 16, 14)
                mc_v.setSpacing(8)

                mc_hdr = QLabel("MEDALLAS Y JUGADAS ESPECIALES", med_card)
                mc_hdr.setObjectName("cardEyebrow")
                mc_v.addWidget(mc_hdr)

                med_grid = QGridLayout()
                med_grid.setSpacing(8)
                for idx, (_ev_type, label, color, cnt) in enumerate(d.medals):
                    pill = QFrame(med_card)
                    pill.setObjectName("medalPill")
                    pill.setStyleSheet(
                        f"QFrame#medalPill {{ background-color: {BG_ELEVATED}; "
                        f"border: 1px solid {BORDER_SUBTLE}; border-left: 3px solid {color}; border-radius: 7px; }}"
                    )
                    pl = QHBoxLayout(pill)
                    pl.setContentsMargins(10, 6, 10, 6)
                    pl.setSpacing(8)
                    l_name = QLabel(label, pill)
                    l_name.setStyleSheet(f"color: {TEXT_PRIMARY}; font-size: 8.5pt; font-weight: 600;")
                    pl.addWidget(l_name, 1)
                    l_cnt = QLabel(f"x{cnt}", pill)
                    l_cnt.setStyleSheet(f"color: {color}; font-family: 'Cascadia Mono'; font-weight: 700; font-size: 8.8pt;")
                    pl.addWidget(l_cnt)
                    med_grid.addWidget(pill, idx // 3, idx % 3)
                mc_v.addLayout(med_grid)
                root.addWidget(med_card)
        else:
            no_tel = QFrame(body)
            no_tel.setObjectName("dashCard")
            nt_v = QVBoxLayout(no_tel)
            nt_v.setContentsMargins(16, 14, 16, 14)
            nt_lbl = QLabel(
                "Sin telemetría detallada (Score/Goles/Eventos) para este partido — "
                "fue registrado antes de activar match_telemetry.db o sin StatsAPI.",
                no_tel,
            )
            nt_lbl.setObjectName("mutedCaption")
            nt_lbl.setWordWrap(True)
            nt_v.addWidget(nt_lbl)
            root.addWidget(no_tel)

        # ---- Lobby Players (Teammates & Opponents) ----
        if d.teammates or d.opponents:
            lobby_card = QFrame(body)
            lobby_card.setObjectName("dashCard")
            lc_v = QVBoxLayout(lobby_card)
            lc_v.setContentsMargins(16, 12, 16, 14)
            lc_v.setSpacing(10)

            lc_hdr = QLabel("JUGADORES DEL LOBBY", lobby_card)
            lc_hdr.setObjectName("cardEyebrow")
            lc_v.addWidget(lc_hdr)

            cols = QHBoxLayout()
            cols.setSpacing(12)
            if d.teammates:
                cols.addWidget(self._build_lobby_team_box("TU EQUIPO", d.teammates, COLOR_ALLY, lobby_card), 1)
            if d.opponents:
                cols.addWidget(self._build_lobby_team_box("RIVALES", d.opponents, COLOR_OPP, lobby_card), 1)
            lc_v.addLayout(cols)
            root.addWidget(lobby_card)

        root.addStretch(1)

        # Footer Close button
        footer = QFrame(self)
        footer.setObjectName("inspectorFooter")
        fl = QHBoxLayout(footer)
        fl.setContentsMargins(18, 10, 18, 10)
        fl.addStretch(1)
        close_btn = QPushButton("Cerrar", footer)
        close_btn.setObjectName("ghostBtn")
        close_btn.setFixedHeight(30)
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.clicked.connect(self.accept)
        fl.addWidget(close_btn)
        outer.addWidget(footer)

    @staticmethod
    def _build_lobby_team_box(
        title: str,
        players: tuple[LobbyPlayerBadge, ...],
        accent: str,
        parent: QWidget,
    ) -> QFrame:
        box = QFrame(parent)
        box.setObjectName("lobbySubCard")
        box.setStyleSheet(
            f"QFrame#lobbySubCard {{ background-color: {BG_ELEVATED}; "
            f"border: 1px solid {BORDER_SUBTLE}; border-left: 3px solid {accent}; border-radius: 7px; }}"
        )
        v = QVBoxLayout(box)
        v.setContentsMargins(10, 8, 10, 8)
        v.setSpacing(5)
        t = QLabel(title, box)
        t.setStyleSheet(f"color: {accent}; font-size: 7.4pt; font-weight: 700; letter-spacing: 0.7px;")
        v.addWidget(t)

        for p in players:
            row = QHBoxLayout()
            row.setSpacing(6)
            n = QLabel(p.nickname, box)
            n.setStyleSheet(f"color: {TEXT_PRIMARY}; font-size: 8.7pt; font-weight: 600;")
            row.addWidget(n, 1)
            if p.role_stats is not None and p.role_stats.encounters > 0:
                rs = p.role_stats
                wr = f" ({rs.win_rate:.0f}%)" if rs.win_rate is not None else ""
                h2h = QLabel(f"{rs.encounters}x · {rs.wins}W-{rs.losses}L{wr}", box)
                h2h_c = (
                    COLOR_POS
                    if (rs.win_rate is not None and rs.win_rate > 50.0)
                    else (COLOR_NEG if (rs.win_rate is not None and rs.win_rate < 50.0) else TEXT_SECONDARY)
                )
                h2h.setStyleSheet(f"color: {h2h_c}; font-family: 'Cascadia Mono'; font-size: 8pt;")
                row.addWidget(h2h)
            v.addLayout(row)
        return box

    def _apply_styles(self) -> None:
        self.setStyleSheet(
            f"""
            QDialog, QWidget#inspectorRoot, QScrollArea {{
                background-color: {BG_WINDOW};
                color: {TEXT_PRIMARY};
                font-family: "Segoe UI";
            }}
            QFrame#dashCard {{
                background-color: {BG_CARD};
                border: 1px solid {BORDER_SUBTLE};
                border-radius: 10px;
            }}
            QFrame#miniStatBox {{
                background-color: {BG_ELEVATED};
                border: 1px solid {BORDER_SUBTLE};
                border-radius: 7px;
            }}
            QFrame#inspectorFooter {{
                background-color: #0E131B;
                border-top: 1px solid {BORDER_SUBTLE};
            }}
            QLabel#cardEyebrow {{
                color: {TEXT_MUTED};
                font-size: 7.4pt;
                font-weight: 700;
                letter-spacing: 0.9px;
            }}
            QLabel#mutedCaption {{
                color: {TEXT_SECONDARY};
                font-size: 8.1pt;
            }}
            QLabel#monoMuted {{
                color: {TEXT_SECONDARY};
                font-family: "Cascadia Mono";
                font-size: 8.2pt;
            }}
            QLabel#monoBold {{
                color: {TEXT_PRIMARY};
                font-family: "Cascadia Mono";
                font-size: 8.6pt;
                font-weight: 700;
            }}
            QLabel#miniStatVal {{
                font-family: "Cascadia Mono";
                font-size: 13pt;
                font-weight: 700;
            }}
            QLabel#inspectorScore {{
                font-family: "Cascadia Mono";
                font-size: 18pt;
                font-weight: 700;
                color: {TEXT_PRIMARY};
            }}
            QLabel#inspectorMmr {{
                font-family: "Cascadia Mono";
                font-size: 10pt;
                font-weight: 700;
            }}
            QLabel#resPillWin {{
                background-color: rgba(52, 211, 153, 0.16);
                color: {COLOR_POS};
                border: 1px solid rgba(52, 211, 153, 0.45);
                border-radius: 6px;
                padding: 3px 10px;
                font-size: 8.2pt;
                font-weight: 700;
            }}
            QLabel#resPillLoss {{
                background-color: rgba(248, 113, 113, 0.16);
                color: {COLOR_NEG};
                border: 1px solid rgba(248, 113, 113, 0.45);
                border-radius: 6px;
                padding: 3px 10px;
                font-size: 8.2pt;
                font-weight: 700;
            }}
            QLabel#otPill {{
                background-color: rgba(251, 191, 36, 0.14);
                color: {COLOR_MVP};
                border: 1px solid rgba(251, 191, 36, 0.4);
                border-radius: 6px;
                padding: 2px 8px;
                font-family: "Cascadia Mono";
                font-size: 8pt;
                font-weight: 700;
            }}
            QPushButton#ghostBtn {{
                background-color: {BG_ELEVATED};
                color: {TEXT_PRIMARY};
                border: 1px solid {BORDER_STRONG};
                border-radius: 7px;
                padding: 0px 14px;
                font-size: 8.6pt;
                font-weight: 600;
            }}
            QPushButton#ghostBtn:hover {{
                background-color: {BG_HOVER};
            }}
            """
        )


# ---- 5. Main Personal Statistics Page ----
class StatsPageWidget(QWidget):
    """Desktop analytics page for personal match telemetry, radar, clutch, medals, records & trends."""

    def __init__(
        self,
        tracker_db: TrackerDatabase,
        telemetry_db: MatchTelemetryDatabase | None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._tracker_db = tracker_db
        self._telemetry_db = telemetry_db
        self._playlist_filter: int | None = None
        self._range_mode: str = "all"
        self._trend_metric: str = "score"
        self._dataset: StatsDataset | None = None
        self._pl_buttons: dict[int | None, QPushButton] = {}
        self._extra_pl_actions: dict[int, QAction] = {}
        self._range_buttons: dict[str, QPushButton] = {}
        self._metric_buttons: dict[str, QPushButton] = {}
        self._build_ui()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(12)

        # ---- Top Filter Bar ----
        fbar = QHBoxLayout()
        fbar.setSpacing(10)

        title_col = QVBoxLayout()
        title_col.setSpacing(1)
        t_lbl = QLabel("Estadísticas personales", self)
        t_lbl.setObjectName("settingsPageTitle")
        title_col.addWidget(t_lbl)
        self._meta_lbl = QLabel("Sin partidos con telemetría", self)
        self._meta_lbl.setObjectName("mutedCaption")
        title_col.addWidget(self._meta_lbl)
        fbar.addLayout(title_col)

        fbar.addStretch(1)

        # Playlist segmented filter
        pl_bar = QFrame(self)
        pl_bar.setObjectName("segmentedBar")
        pl_l = QHBoxLayout(pl_bar)
        pl_l.setContentsMargins(3, 3, 3, 3)
        pl_l.setSpacing(3)
        for pid, lbl in (
            (None, "Todas"),
            *((p, PLAYLISTS[p].short_name) for p in CORE_PLAYLIST_IDS),
        ):
            btn = QPushButton(lbl, pl_bar)
            btn.setObjectName("rangeBtn")
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _c=False, p=pid: self.set_playlist_filter(p))
            pl_l.addWidget(btn)
            self._pl_buttons[pid] = btn

        self._extra_pl_btn = QPushButton("Extras ▾", pl_bar)
        self._extra_pl_btn.setObjectName("rangeBtn")
        self._extra_pl_btn.setCheckable(True)
        self._extra_pl_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._extra_menu = QMenu(self._extra_pl_btn)
        self._extra_menu.setObjectName("dashMenu")
        for pid in EXTRA_PLAYLIST_IDS:
            act = QAction(PLAYLISTS[pid].short_name, self._extra_menu)
            act.setCheckable(True)
            act.triggered.connect(lambda _c=False, p=pid: self.set_playlist_filter(p))
            self._extra_menu.addAction(act)
            self._extra_pl_actions[pid] = act
        self._extra_pl_btn.setMenu(self._extra_menu)
        pl_l.addWidget(self._extra_pl_btn)
        fbar.addWidget(pl_bar)

        # Range segmented filter
        r_bar = QFrame(self)
        r_bar.setObjectName("segmentedBar")
        r_l = QHBoxLayout(r_bar)
        r_l.setContentsMargins(3, 3, 3, 3)
        r_l.setSpacing(3)
        for rkey, rlbl in (
            ("last_10", "Últ. 10"),
            ("last_25", "Últ. 25"),
            ("last_50", "Últ. 50"),
            ("7d", "7D"),
            ("30d", "30D"),
            ("all", "Todo"),
        ):
            rbtn = QPushButton(rlbl, r_bar)
            rbtn.setObjectName("rangeBtn")
            rbtn.setCheckable(True)
            rbtn.setCursor(Qt.CursorShape.PointingHandCursor)
            rbtn.clicked.connect(lambda _c=False, rk=rkey: self.set_range_mode(rk))
            r_l.addWidget(rbtn)
            self._range_buttons[rkey] = rbtn
        fbar.addWidget(r_bar)

        outer.addLayout(fbar)

        # ---- Scrollable Body ----
        self._scroll = QScrollArea(self)
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        install_smooth_scroll(
            self._scroll,
            rows_per_notch=2.0,
            duration_ms=190,
            fallback_row_height=34,
            enable_alternating_rows=False,
        )
        outer.addWidget(self._scroll, 1)

        self._body = QWidget(self._scroll)
        self._body.setObjectName("dashContent")
        self._scroll.setWidget(self._body)

        self._content_v = QVBoxLayout(self._body)
        self._content_v.setContentsMargins(0, 2, 6, 12)
        self._content_v.setSpacing(14)

        # Empty state banner
        self._empty_card = QFrame(self._body)
        self._empty_card.setObjectName("dashCard")
        ec_v = QVBoxLayout(self._empty_card)
        ec_v.setContentsMargins(24, 34, 24, 34)
        self._empty_lbl = QLabel(
            "Todavía no hay partidos con telemetría en este filtro.\n"
            "Juega un partido competitivo con RocketStats activo para empezar a recopilar tus estadísticas.",
            self._empty_card,
        )
        self._empty_lbl.setObjectName("mutedCaption")
        self._empty_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        ec_v.addWidget(self._empty_lbl)
        self._empty_card.setVisible(False)
        self._content_v.addWidget(self._empty_card)

        # Main data container (hidden when empty)
        self._data_wrap = QWidget(self._body)
        dw = QVBoxLayout(self._data_wrap)
        dw.setContentsMargins(0, 0, 0, 0)
        dw.setSpacing(14)

        # ---- Row 1: KPIs Grid (2x4) ----
        self._kpi_grid = QGridLayout()
        self._kpi_grid.setSpacing(10)
        dw.addLayout(self._kpi_grid)

        # ---- Row 2: Personal Records Hall of Fame (left, grouped) + Clutch Stats (right) ----
        row2 = QHBoxLayout()
        row2.setSpacing(12)

        records_card = QFrame(self._data_wrap)
        records_card.setObjectName("dashCard")
        rec_v = QVBoxLayout(records_card)
        rec_v.setContentsMargins(16, 14, 16, 14)
        rec_v.setSpacing(10)
        rec_hdr = QHBoxLayout()
        rec_title = QLabel("RÉCORDS PERSONALES (HALL OF FAME)", records_card)
        rec_title.setObjectName("cardEyebrow")
        rec_hdr.addWidget(rec_title)
        rec_hdr.addStretch(1)
        rec_hint = QLabel("Clic en un récord para abrir el partido", records_card)
        rec_hint.setObjectName("mutedCaption")
        rec_hdr.addWidget(rec_hint)
        rec_v.addLayout(rec_hdr)

        self._records_box = QVBoxLayout()
        self._records_box.setContentsMargins(0, 0, 0, 0)
        self._records_box.setSpacing(10)
        rec_v.addLayout(self._records_box)
        rec_v.addStretch(1)
        row2.addWidget(records_card, 12)

        clutch_card = QFrame(self._data_wrap)
        clutch_card.setObjectName("dashCard")
        cc_v = QVBoxLayout(clutch_card)
        cc_v.setContentsMargins(16, 14, 16, 14)
        cc_v.setSpacing(10)
        cc_hdr = QLabel("ESTADÍSTICAS CLUTCH", clutch_card)
        cc_hdr.setObjectName("cardEyebrow")
        cc_v.addWidget(cc_hdr)

        self._clutch_box = QVBoxLayout()
        self._clutch_box.setSpacing(10)
        cc_v.addLayout(self._clutch_box)
        cc_v.addStretch(1)
        row2.addWidget(clutch_card, 8)

        dw.addLayout(row2)

        # ---- Row 3: Trend Evolution Chart (10-match moving average) ----
        trend_card = QFrame(self._data_wrap)
        trend_card.setObjectName("dashCard")
        tc_v = QVBoxLayout(trend_card)
        tc_v.setContentsMargins(16, 14, 16, 12)
        tc_v.setSpacing(10)

        tc_hdr = QHBoxLayout()
        tc_hdr.setSpacing(8)
        tc_title = QLabel("Evolución de tendencias", trend_card)
        tc_title.setObjectName("sectionTitle")
        tc_hdr.addWidget(tc_title)
        tc_sub = QLabel("Media móvil últimos 10 partidos · clic en un punto para inspeccionar", trend_card)
        tc_sub.setObjectName("mutedCaption")
        tc_hdr.addWidget(tc_sub)
        tc_hdr.addStretch(1)
        tc_v.addLayout(tc_hdr)

        mbar = QFrame(trend_card)
        mbar.setObjectName("segmentedBar")
        ml = QHBoxLayout(mbar)
        ml.setContentsMargins(3, 3, 3, 3)
        ml.setSpacing(3)
        for mkey, mlabel, _munit, _mcol in TREND_METRICS:
            mbtn = QPushButton(mlabel, mbar)
            mbtn.setObjectName("rangeBtn")
            mbtn.setCheckable(True)
            mbtn.setCursor(Qt.CursorShape.PointingHandCursor)
            mbtn.clicked.connect(lambda _c=False, mk=mkey: self.set_trend_metric(mk))
            ml.addWidget(mbtn)
            self._metric_buttons[mkey] = mbtn
        tc_v.addWidget(mbar, 0, Qt.AlignmentFlag.AlignLeft)

        self._trend_chart = _TrendLineChart(trend_card)
        self._trend_chart.match_clicked.connect(self.open_match_inspector)
        tc_v.addWidget(self._trend_chart)
        dw.addWidget(trend_card)

        # ---- Row 4: Dense Medals List (left) + Clickable Match History Table (right) ----
        row4 = QHBoxLayout()
        row4.setSpacing(12)

        medals_card = QFrame(self._data_wrap)
        medals_card.setObjectName("dashCard")
        medals_card.setFixedWidth(340)
        mc_v = QVBoxLayout(medals_card)
        mc_v.setContentsMargins(16, 14, 16, 14)
        mc_v.setSpacing(8)

        mc_hdr = QHBoxLayout()
        mc_title = QLabel("MEDALLAS Y OTRAS ESTADÍSTICAS", medals_card)
        mc_title.setObjectName("cardEyebrow")
        mc_hdr.addWidget(mc_title)
        mc_hdr.addStretch(1)
        self._medals_total_lbl = QLabel("", medals_card)
        self._medals_total_lbl.setObjectName("mutedCaption")
        mc_hdr.addWidget(self._medals_total_lbl)
        mc_v.addLayout(mc_hdr)

        self._medals_list_box = QVBoxLayout()
        self._medals_list_box.setContentsMargins(0, 0, 0, 0)
        self._medals_list_box.setSpacing(0)
        mc_v.addLayout(self._medals_list_box)
        mc_v.addStretch(1)
        row4.addWidget(medals_card, 0)

        hist_card = QFrame(self._data_wrap)
        hist_card.setObjectName("dashCard")
        hc_v = QVBoxLayout(hist_card)
        hc_v.setContentsMargins(16, 14, 16, 14)
        hc_v.setSpacing(10)

        hc_hdr = QHBoxLayout()
        self._hist_title = QLabel("Partidos analizados", hist_card)
        self._hist_title.setObjectName("sectionTitle")
        hc_hdr.addWidget(self._hist_title)
        hc_hdr.addStretch(1)
        hc_hint = QLabel("Clic en un partido para abrir el inspector", hist_card)
        hc_hint.setObjectName("mutedCaption")
        hc_hdr.addWidget(hc_hint)
        hc_v.addLayout(hc_hdr)

        self._matches_table = QTableWidget(0, 9, hist_card)
        self._matches_table.setObjectName("matchesTable")
        self._matches_table.setHorizontalHeaderLabels(
            ["Fecha", "Modo", "Res.", "Marcador", "Score", "G / A / S", "Tiros", "Demos", "Estadio"]
        )
        self._matches_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._matches_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._matches_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._matches_table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._matches_table.setShowGrid(False)
        self._matches_table.setWordWrap(False)
        self._matches_table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._matches_table.verticalHeader().setVisible(False)
        self._matches_table.verticalHeader().setDefaultSectionSize(33)
        self._matches_table.setMinimumHeight(300)
        self._matches_table.setCursor(Qt.CursorShape.PointingHandCursor)
        self._matches_table.cellClicked.connect(self._on_match_row_clicked)

        configure_fast_table_headers(
            self._matches_table,
            stretch_cols=(8,),
            stretch_last=True,
        )
        install_smooth_scroll(self._matches_table, rows_per_notch=1.25, duration_ms=200)
        hc_v.addWidget(self._matches_table, 1)

        row4.addWidget(hist_card, 1)
        dw.addLayout(row4)

        self._content_v.addWidget(self._data_wrap)
        self._content_v.addStretch(1)

    def set_playlist_filter(self, playlist_id: int | None) -> None:
        self._playlist_filter = playlist_id
        self.refresh_data()

    def set_range_mode(self, range_mode: str) -> None:
        self._range_mode = range_mode
        self.refresh_data()

    def set_trend_metric(self, metric_key: str) -> None:
        self._trend_metric = metric_key
        self._sync_filter_checks()
        self._render_trend()

    def _sync_filter_checks(self) -> None:
        for pid, btn in self._pl_buttons.items():
            btn.setChecked(pid == self._playlist_filter)
        in_extra = self._playlist_filter in self._extra_pl_actions
        self._extra_pl_btn.setChecked(in_extra)
        if in_extra and self._playlist_filter is not None:
            self._extra_pl_btn.setText(f"{PLAYLISTS[self._playlist_filter].short_name} ▾")
        else:
            self._extra_pl_btn.setText("Extras ▾")
        for pid, act in self._extra_pl_actions.items():
            act.setChecked(pid == self._playlist_filter)
        for rk, btn in self._range_buttons.items():
            btn.setChecked(rk == self._range_mode)
        for mk, btn in self._metric_buttons.items():
            btn.setChecked(mk == self._trend_metric)

    def refresh_data(self) -> None:
        self._sync_filter_checks()
        ds = build_stats_dataset(
            self._telemetry_db,
            playlist_id=self._playlist_filter,
            range_mode=self._range_mode,
        )
        self._dataset = ds

        if ds.kpis.matches == 0:
            self._meta_lbl.setText("Sin partidos con telemetría en este filtro")
            self._empty_card.setVisible(True)
            self._data_wrap.setVisible(False)
            return

        self._empty_card.setVisible(False)
        self._data_wrap.setVisible(True)
        k = ds.kpis
        self._meta_lbl.setText(
            f"{k.matches} partidos analizados  ·  {k.wins}W - {k.losses}L ({k.winrate:.0f}%)  ·  {k.mvps} MVPs"
        )

        self._render_kpis(ds)
        self._render_records(ds)
        self._render_clutch(ds)
        self._render_trend()
        self._render_medals(ds)
        self._render_matches_table(ds)

    def _render_kpis(self, ds: StatsDataset) -> None:
        _clear_layout(self._kpi_grid)
        k = ds.kpis
        # Exact 2x4 user-requested order & color coding:
        # Row 0: % Victorias (Amarillo), Goles (Verde), Asistencias (Morado), Salvadas (Azul)
        # Row 1: % MVP (Amarillo), Tiros (Verde), Participación (Morado), Demos (Rojo)
        mvp_val = f"{k.mvp_rate:.0f}%" if k.wins > 0 else "—"
        mvp_sub = f"{k.mvps} de {k.wins} victorias"
        cards = (
            ("% DE VICTORIAS", f"{k.winrate:.0f}%", f"{k.wins}W - {k.losses}L", COLOR_MVP),
            ("GOLES / PARTIDO", f"{k.avg_goals:.2f}", f"{k.total_goals} totales", COLOR_POS),
            ("ASISTENCIAS / P", f"{k.avg_assists:.2f}", f"{k.total_assists} totales", "#A78BFA"),
            ("SALVADAS / PARTIDO", f"{k.avg_saves:.2f}", f"{k.total_saves} totales", COLOR_ALLY),
            ("% MVP", mvp_val, mvp_sub, COLOR_MVP),
            ("TIROS / PARTIDO", f"{k.avg_shots:.2f}", f"{k.shooting_pct:.1f}% precisión", COLOR_POS),
            ("PARTICIPACIÓN", f"{k.goal_participation_pct:.0f}%", "en goles del equipo", "#A78BFA"),
            ("DEMOS / PARTIDO", f"{k.avg_demos:.2f}", f"{k.total_demos} totales", COLOR_OPP),
        )
        for idx, (eyebrow, val, sub, col) in enumerate(cards):
            card = QFrame(self._data_wrap)
            card.setObjectName("dashCard")
            v = QVBoxLayout(card)
            v.setContentsMargins(14, 11, 14, 11)
            v.setSpacing(3)
            e_lbl = QLabel(eyebrow, card)
            e_lbl.setObjectName("cardEyebrow")
            v.addWidget(e_lbl)
            v_lbl = QLabel(val, card)
            v_lbl.setStyleSheet(
                f"color: {col}; font-family: 'Cascadia Mono'; font-size: 16pt; font-weight: 700;"
            )
            v.addWidget(v_lbl)
            s_lbl = QLabel(sub, card)
            s_lbl.setObjectName("mutedCaption")
            v.addWidget(s_lbl)
            self._kpi_grid.addWidget(card, idx // 4, idx % 4)

    def _render_clutch(self, ds: StatsDataset) -> None:
        _clear_layout(self._clutch_box)
        for cm in ds.clutch:
            box = QFrame(self._data_wrap)
            box.setStyleSheet(
                f"background-color: {BG_ELEVATED}; border: 1px solid {BORDER_SUBTLE}; border-radius: 8px;"
            )
            bv = QVBoxLayout(box)
            bv.setContentsMargins(12, 9, 12, 9)
            bv.setSpacing(5)

            top = QHBoxLayout()
            t_col = QVBoxLayout()
            t_col.setSpacing(1)
            tl = QLabel(cm.title, box)
            tl.setStyleSheet(f"color: {TEXT_PRIMARY}; font-size: 8.8pt; font-weight: 600; border: none;")
            t_col.addWidget(tl)
            sl = QLabel(cm.subtitle, box)
            sl.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 7.6pt; border: none;")
            t_col.addWidget(sl)
            top.addLayout(t_col, 1)

            if cm.winrate is not None:
                wr = cm.winrate
                wr_col = COLOR_POS if wr > 50.0 else (COLOR_NEG if wr < 50.0 else TEXT_PRIMARY)
                val_txt = f"{wr:.0f}%"
                wl_txt = f"{cm.wins}W - {cm.losses}L"
            else:
                wr = 0.0
                wr_col = TEXT_MUTED
                val_txt = "—"
                wl_txt = "0 partidos"

            r_col = QVBoxLayout()
            r_col.setSpacing(1)
            vl = QLabel(val_txt, box)
            vl.setAlignment(Qt.AlignmentFlag.AlignRight)
            vl.setStyleSheet(
                f"color: {wr_col}; font-family: 'Cascadia Mono'; font-size: 12pt; font-weight: 700; border: none;"
            )
            r_col.addWidget(vl)
            wl = QLabel(wl_txt, box)
            wl.setAlignment(Qt.AlignmentFlag.AlignRight)
            wl.setStyleSheet(
                f"color: {TEXT_SECONDARY}; font-family: 'Cascadia Mono'; font-size: 7.6pt; border: none;"
            )
            r_col.addWidget(wl)
            top.addLayout(r_col)
            bv.addLayout(top)

            # Winrate bar
            track = QFrame(box)
            track.setFixedHeight(5)
            track.setStyleSheet("background-color: rgba(255, 255, 255, 0.06); border-radius: 2px; border: none;")
            tl_bar = QHBoxLayout(track)
            tl_bar.setContentsMargins(0, 0, 0, 0)
            tl_bar.setSpacing(0)
            if cm.total > 0:
                fill = QFrame(track)
                fill.setFixedHeight(5)
                fill.setStyleSheet(f"background-color: {wr_col}; border-radius: 2px; border: none;")
                pct = max(2, round(wr))
                tl_bar.addWidget(fill, pct)
                tl_bar.addStretch(max(0, 100 - pct))
            bv.addWidget(track)

            self._clutch_box.addWidget(box)

    def _render_trend(self) -> None:
        if self._dataset is None:
            return
        meta = next((m for m in TREND_METRICS if m[0] == self._trend_metric), TREND_METRICS[0])
        self._trend_chart.set_data(
            self._dataset.trend_points,
            metric_key=meta[0],
            metric_label=meta[1],
            metric_unit=meta[2],
            metric_color=meta[3],
        )

    def _render_medals(self, ds: StatsDataset) -> None:
        _clear_layout(self._medals_list_box)
        total_medals = sum(m.count for m in ds.medals)
        self._medals_total_lbl.setText(f"{total_medals} medallas" if total_medals > 0 else "")

        def _add_mono_row(left_text: str, mid_text: str, right_text: str, *, show_border: bool) -> None:
            row_frame = QFrame(self._data_wrap)
            border_bot = (
                f"border-bottom: 1px solid {BORDER_SUBTLE};"
                if show_border
                else "border-bottom: none;"
            )
            row_frame.setStyleSheet(f"background: transparent; border: none; {border_bot}")
            rl = QHBoxLayout(row_frame)
            rl.setContentsMargins(2, 5, 2, 5)
            rl.setSpacing(8)

            name_lbl = QLabel(left_text, row_frame)
            name_lbl.setStyleSheet(
                f"color: {TEXT_PRIMARY}; font-size: 8.4pt; font-weight: 500; border: none;"
            )
            rl.addWidget(name_lbl, 1)

            if mid_text:
                mid_lbl = QLabel(mid_text, row_frame)
                mid_lbl.setStyleSheet(
                    f"color: {TEXT_MUTED}; font-family: 'Cascadia Mono'; font-size: 7.5pt; border: none;"
                )
                rl.addWidget(mid_lbl)

            val_lbl = QLabel(right_text, row_frame)
            val_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            val_lbl.setStyleSheet(
                f"color: {TEXT_PRIMARY}; font-family: 'Cascadia Mono'; font-size: 9.0pt; font-weight: 700; border: none;"
            )
            rl.addWidget(val_lbl)
            self._medals_list_box.addWidget(row_frame)

        if ds.medals:
            for idx, med in enumerate(ds.medals):
                _add_mono_row(
                    med.label,
                    f"{med.per_match:.2f}/p",
                    str(med.count),
                    show_border=(idx < len(ds.medals) - 1 or bool(ds.extra_stats)),
                )
        elif not ds.extra_stats:
            lbl = QLabel("Aún no se han registrado medallas en este filtro.", self._data_wrap)
            lbl.setObjectName("mutedCaption")
            self._medals_list_box.addWidget(lbl)
            return

        if ds.extra_stats:
            for idx, ex in enumerate(ds.extra_stats):
                _add_mono_row(
                    ex.label,
                    ex.detail_text,
                    ex.value_text,
                    show_border=(idx < len(ds.extra_stats) - 1),
                )

    def _make_record_button(self, rec: PersonalRecord, parent: QWidget) -> QPushButton:
        btn = QPushButton(parent)
        btn.setObjectName("recordBtn")
        clickable = bool(rec.match_guid)
        btn.setEnabled(clickable)
        btn.setCursor(
            Qt.CursorShape.PointingHandCursor if clickable else Qt.CursorShape.ArrowCursor
        )
        if clickable:
            btn.setToolTip(f"Abrir partido del récord: {rec.title}")
            btn.clicked.connect(lambda _c=False, g=rec.match_guid: self.open_match_inspector(g))

        border_top = rec.accent if clickable else TEXT_MUTED
        val_color = rec.accent if clickable else TEXT_MUTED
        btn.setStyleSheet(
            f"""
            QPushButton#recordBtn {{
                background-color: {BG_ELEVATED};
                border: 1px solid {BORDER_SUBTLE};
                border-top: 2px solid {border_top};
                border-radius: 8px;
                text-align: left;
                padding: 0px;
            }}
            QPushButton#recordBtn:hover {{
                background-color: {BG_HOVER};
                border-color: {BORDER_STRONG};
                border-top: 2px solid {border_top};
            }}
            QPushButton#recordBtn:disabled {{
                background-color: {BG_ELEVATED};
                border: 1px solid {BORDER_SUBTLE};
                border-top: 2px solid rgba(148, 163, 184, 0.25);
            }}
            """
        )

        bv = QVBoxLayout(btn)
        bv.setContentsMargins(11, 8, 11, 8)
        bv.setSpacing(2)
        t_lbl = QLabel(rec.title.upper(), btn)
        t_lbl.setStyleSheet(
            f"color: {TEXT_MUTED}; font-size: 7.0pt; font-weight: 700; letter-spacing: 0.6px; background: transparent; border: none;"
        )
        t_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        bv.addWidget(t_lbl)

        v_lbl = QLabel(rec.value_text, btn)
        v_lbl.setStyleSheet(
            f"color: {val_color}; font-family: 'Cascadia Mono'; font-size: 13pt; font-weight: 700; background: transparent; border: none;"
        )
        v_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        bv.addWidget(v_lbl)

        s_lbl = QLabel(rec.subtitle, btn)
        s_lbl.setStyleSheet(
            f"color: {TEXT_SECONDARY}; font-size: 7.4pt; background: transparent; border: none;"
        )
        s_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        bv.addWidget(s_lbl)

        btn.setMinimumHeight(70)
        return btn

    def _render_records(self, ds: StatsDataset) -> None:
        _clear_layout(self._records_box)
        if not ds.records:
            lbl = QLabel("Sin récords todavía.", self._data_wrap)
            lbl.setObjectName("mutedCaption")
            self._records_box.addWidget(lbl)
            return

        top_recs = [r for r in ds.records if r.group == "top"]
        bot_recs = [r for r in ds.records if r.group == "bottom"]

        # Top matrix: 3 columns x 2 rows (6 records)
        if top_recs:
            top_grid = QGridLayout()
            top_grid.setContentsMargins(0, 0, 0, 0)
            top_grid.setSpacing(8)
            for idx, rec in enumerate(top_recs):
                top_grid.addWidget(self._make_record_button(rec, self._data_wrap), idx // 3, idx % 3)
            self._records_box.addLayout(top_grid)

        # Bottom matrix: 2 columns x 2 rows (4 records)
        if bot_recs:
            bot_grid = QGridLayout()
            bot_grid.setContentsMargins(0, 0, 0, 0)
            bot_grid.setSpacing(8)
            for idx, rec in enumerate(bot_recs):
                bot_grid.addWidget(self._make_record_button(rec, self._data_wrap), idx // 2, idx % 2)
            self._records_box.addLayout(bot_grid)

    def _render_matches_table(self, ds: StatsDataset) -> None:
        rows = ds.matches_newest_first
        self._hist_title.setText(f"Partidos analizados ({len(rows)})")
        self._matches_table.setUpdatesEnabled(False)
        try:
            self._matches_table.setRowCount(len(rows))
            mono = QFont("Cascadia Mono", 8.6)
            mono_bold = QFont("Cascadia Mono", 8.6, QFont.Weight.Bold)

            for idx, m in enumerate(rows):
                dt_item = QTableWidgetItem(_fmt_local_dt(m.played_at))
                dt_item.setForeground(QColor(TEXT_SECONDARY))
                dt_item.setData(Qt.ItemDataRole.UserRole, m.match_guid)
                self._matches_table.setItem(idx, 0, dt_item)

                pl_txt = playlist_short_name(m.playlist_id) if m.playlist_id is not None else "—"
                pl_item = QTableWidgetItem(pl_txt)
                pl_item.setFont(mono)
                pl_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                pl_item.setForeground(QColor(TEXT_SECONDARY))
                self._matches_table.setItem(idx, 1, pl_item)

                res_txt = "WIN ★" if (m.result == "W" and m.is_mvp) else ("WIN" if m.result == "W" else "LOSS")
                res_item = QTableWidgetItem(res_txt)
                res_item.setFont(mono_bold)
                res_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                res_item.setForeground(QColor(COLOR_POS if m.result == "W" else COLOR_NEG))
                self._matches_table.setItem(idx, 2, res_item)

                ot_sfx = " OT" if m.went_overtime else ""
                sc_item = QTableWidgetItem(f"{m.score_for}-{m.score_against}{ot_sfx}")
                sc_item.setFont(mono)
                sc_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                sc_item.setForeground(QColor(TEXT_PRIMARY))
                self._matches_table.setItem(idx, 3, sc_item)

                pts_item = QTableWidgetItem(str(m.score))
                pts_item.setFont(mono_bold)
                pts_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                pts_item.setForeground(QColor(ACCENT_BLUE))
                self._matches_table.setItem(idx, 4, pts_item)

                gap_item = QTableWidgetItem(f"{m.goals} / {m.assists} / {m.saves}")
                gap_item.setFont(mono)
                gap_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                gap_item.setForeground(QColor(TEXT_PRIMARY))
                self._matches_table.setItem(idx, 5, gap_item)

                sh_item = QTableWidgetItem(str(m.shots))
                sh_item.setFont(mono)
                sh_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                sh_item.setForeground(QColor(TEXT_SECONDARY))
                self._matches_table.setItem(idx, 6, sh_item)

                dm_item = QTableWidgetItem(str(m.demos))
                dm_item.setFont(mono)
                dm_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                dm_item.setForeground(QColor(COLOR_OPP if m.demos >= 2 else TEXT_SECONDARY))
                self._matches_table.setItem(idx, 7, dm_item)

                ar_item = QTableWidgetItem(format_arena_name(m.arena))
                ar_item.setForeground(QColor(TEXT_SECONDARY))
                self._matches_table.setItem(idx, 8, ar_item)

            if rows:
                resize_table_columns_once(self._matches_table, stretch_cols=(8,))
        finally:
            self._matches_table.setUpdatesEnabled(True)

    def _on_match_row_clicked(self, row: int, _col: int) -> None:
        item = self._matches_table.item(row, 0)
        if item is None:
            return
        guid = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(guid, str) and guid:
            self.open_match_inspector(guid)

    def open_match_inspector(
        self,
        match_guid: str | None,
        *,
        fallback_match: MatchRecord | None = None,
    ) -> MatchDetailDialog | None:
        """Build and show the Match Detail Inspector modal for `match_guid`."""
        data = build_match_inspector_data(
            self._tracker_db,
            self._telemetry_db,
            match_guid,
            fallback_match=fallback_match,
        )
        if data is None:
            return None
        dlg = MatchDetailDialog(data, self.window())
        dlg.exec()
        return dlg
