"""Minimalist dark HUD overlay window with QPainter sparkline and Win32 click-through."""

from __future__ import annotations

import ctypes
import sys

from PySide6.QtCore import QPoint, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QLinearGradient,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPen,
    QShowEvent,
)
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from src.models import (
    PLAYLISTS,
    MatchRecord,
    PlaylistSessionStats,
    SessionSnapshot,
    format_mmr_delta,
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


class MmrSparklineWidget(QWidget):
    """Lightweight QPainter sparkline displaying session MMR evolution."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._history: list[int] = []
        self._start_mmr: int | None = None
        self.setMinimumHeight(86)
        self.setMaximumHeight(96)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_data(self, history: list[int], start_mmr: int | None) -> None:
        self._history = list(history)
        self._start_mmr = start_mmr
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)

        # Subtle chart container background
        bg_path = QPainterPath()
        bg_path.addRoundedRect(rect, 8.0, 8.0)
        painter.fillPath(bg_path, QColor(20, 25, 33, 185))
        painter.setPen(QPen(QColor(255, 255, 255, 22), 1.0))
        painter.drawPath(bg_path)

        if len(self._history) < 2:
            painter.setPen(QColor(COLOR_TEXT_MUTED))
            font = QFont("Segoe UI", 8)
            painter.setFont(font)
            msg = (
                f"MMR base: {self._history[0]}  •  Esperando partidos..."
                if len(self._history) == 1
                else "Esperando actualización de MMR..."
            )
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, msg)
            return

        pad_left = 44.0
        pad_right = 14.0
        pad_top = 14.0
        pad_bottom = 14.0
        plot = QRectF(
            rect.left() + pad_left,
            rect.top() + pad_top,
            max(10.0, rect.width() - pad_left - pad_right),
            max(10.0, rect.height() - pad_top - pad_bottom),
        )

        values = self._history
        baseline = self._start_mmr if self._start_mmr is not None else values[0]
        min_v = min(min(values), baseline)
        max_v = max(max(values), baseline)
        if max_v == min_v:
            min_v_plot = float(min_v - 5)
            max_v_plot = float(max_v + 5)
        else:
            margin = max(2.0, (max_v - min_v) * 0.14)
            min_v_plot = float(min_v) - margin
            max_v_plot = float(max_v) + margin

        span = max(1.0, max_v_plot - min_v_plot)

        def to_y(val: float) -> float:
            ratio = (val - min_v_plot) / span
            return plot.bottom() - ratio * plot.height()

        step_x = plot.width() / max(1, len(values) - 1)
        points = [QPointF(plot.left() + i * step_x, to_y(float(v))) for i, v in enumerate(values)]

        # Dashed baseline at session start MMR
        base_y = to_y(float(baseline))
        dash_pen = QPen(QColor(148, 163, 184, 95), 1.0, Qt.PenStyle.DashLine)
        painter.setPen(dash_pen)
        painter.drawLine(QPointF(plot.left(), base_y), QPointF(plot.right(), base_y))

        # Determine overall trend color
        net = values[-1] - baseline
        line_color = QColor(COLOR_POSITIVE if net >= 0 else COLOR_NEGATIVE)

        # Area fill under sparkline
        area_path = QPainterPath()
        area_path.moveTo(points[0].x(), plot.bottom())
        for pt in points:
            area_path.lineTo(pt)
        area_path.lineTo(points[-1].x(), plot.bottom())
        area_path.closeSubpath()

        grad = QLinearGradient(0.0, plot.top(), 0.0, plot.bottom())
        top_fill = QColor(line_color)
        top_fill.setAlpha(68)
        bot_fill = QColor(line_color)
        bot_fill.setAlpha(4)
        grad.setColorAt(0.0, top_fill)
        grad.setColorAt(1.0, bot_fill)
        painter.fillPath(area_path, grad)

        # Sparkline stroke
        line_path = QPainterPath()
        line_path.moveTo(points[0])
        for pt in points[1:]:
            line_path.lineTo(pt)
        stroke_pen = QPen(line_color, 2.0)
        stroke_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        stroke_pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(stroke_pen)
        painter.drawPath(line_path)

        # Data points
        for idx, pt in enumerate(points):
            if idx == 0:
                dot_color = QColor(COLOR_ACCENT)
            elif values[idx] > values[idx - 1]:
                dot_color = QColor(COLOR_POSITIVE)
            elif values[idx] < values[idx - 1]:
                dot_color = QColor(COLOR_NEGATIVE)
            else:
                dot_color = QColor(COLOR_TEXT_SECONDARY)

            radius = 3.2 if idx == len(points) - 1 else 2.3
            painter.setPen(QPen(QColor(13, 17, 23), 1.0))
            painter.setBrush(dot_color)
            painter.drawEllipse(pt, radius, radius)

        # Left-axis Min/Max numeric labels (tabular font)
        axis_font = QFont("Consolas", 8)
        painter.setFont(axis_font)
        painter.setPen(QColor(COLOR_TEXT_MUTED))
        painter.drawText(
            QRectF(rect.left() + 4, plot.top() - 6, pad_left - 8, 14),
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            str(max(values)),
        )
        painter.drawText(
            QRectF(rect.left() + 4, plot.bottom() - 8, pad_left - 8, 14),
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            str(min(values)),
        )


class OverlayWindow(QWidget):
    """Frameless, always-on-top, click-through transparent HUD overlay."""

    position_changed = Signal(int, int)
    playlist_selected = Signal(int)

    def __init__(
        self,
        *,
        x: int = 24,
        y: int = 24,
        locked: bool = True,
        expanded: bool = False,
        auto_hide_in_match: bool = False,
        max_recent_matches: int = 8,
    ) -> None:
        super().__init__(None)
        self._locked = locked
        self._expanded = expanded
        self._auto_hide_in_match = auto_hide_in_match
        self._max_recent_matches = max_recent_matches
        self._game_active = True
        self._drag_offset: QPoint | None = None
        self._last_snapshot: SessionSnapshot | None = None
        self._playlist_buttons: dict[int, QPushButton] = {}

        self._setup_window_flags()
        self._build_ui()
        self.move(x, y)
        self._refresh_visual_mode()

    def _setup_window_flags(self) -> None:
        flags = (
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        if self._locked:
            flags |= Qt.WindowType.WindowTransparentForInput
        self.setWindowFlags(flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)

    def _build_ui(self) -> None:
        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        self._card = QFrame(self)
        self._card.setObjectName("hudCard")
        card_layout = QVBoxLayout(self._card)
        card_layout.setContentsMargins(14, 9, 14, 9)
        card_layout.setSpacing(8)
        root_layout.addWidget(self._card)

        # ---- Compact Pill Header ----
        pill_row = QHBoxLayout()
        pill_row.setContentsMargins(0, 0, 0, 0)
        pill_row.setSpacing(6)

        self._pill_label = QLabel(self._card)
        self._pill_label.setTextFormat(Qt.TextFormat.RichText)
        self._pill_label.setFont(self._mono_font(10, bold=True))
        pill_row.addWidget(self._pill_label)

        self._restore_badge = QLabel("F10: restaurar", self._card)
        self._restore_badge.setObjectName("restoreBadge")
        self._restore_badge.setFont(QFont("Segoe UI", 7, QFont.Weight.DemiBold))
        self._restore_badge.setVisible(False)
        pill_row.addWidget(self._restore_badge)

        self._unlock_badge = QLabel("MOVER (F9)", self._card)
        self._unlock_badge.setObjectName("unlockBadge")
        self._unlock_badge.setFont(QFont("Segoe UI", 7, QFont.Weight.Bold))
        pill_row.addWidget(self._unlock_badge)
        pill_row.addStretch(1)

        card_layout.addLayout(pill_row)

        # ---- Expanded Panel ----
        self._expanded_panel = QWidget(self._card)
        exp_layout = QVBoxLayout(self._expanded_panel)
        exp_layout.setContentsMargins(0, 4, 0, 2)
        exp_layout.setSpacing(8)

        # Thin horizontal divider
        divider = QFrame(self._expanded_panel)
        divider.setFrameShape(QFrame.Shape.HLine)
        divider.setStyleSheet("background-color: rgba(255, 255, 255, 24); max-height: 1px;")
        exp_layout.addWidget(divider)

        # Summary meta row + playlist pills
        meta_row = QHBoxLayout()
        meta_row.setContentsMargins(0, 0, 0, 0)
        meta_row.setSpacing(8)

        self._summary_label = QLabel(self._expanded_panel)
        self._summary_label.setTextFormat(Qt.TextFormat.RichText)
        self._summary_label.setFont(QFont("Segoe UI", 8))
        meta_row.addWidget(self._summary_label)
        meta_row.addStretch(1)

        for pid in (11, 13, 10):
            info = PLAYLISTS[pid]
            btn = QPushButton(info.short_name, self._expanded_panel)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setFixedHeight(20)
            btn.setFont(QFont("Segoe UI", 7, QFont.Weight.DemiBold))
            btn.clicked.connect(lambda _checked=False, p=pid: self.playlist_selected.emit(p))
            self._playlist_buttons[pid] = btn
            meta_row.addWidget(btn)

        exp_layout.addLayout(meta_row)

        # QPainter Sparkline
        self._sparkline = MmrSparklineWidget(self._expanded_panel)
        exp_layout.addWidget(self._sparkline)

        # Recent matches container
        self._matches_header = QLabel("ÚLTIMOS PARTIDOS", self._expanded_panel)
        self._matches_header.setFont(QFont("Segoe UI", 7, QFont.Weight.Bold))
        self._matches_header.setStyleSheet(f"color: {COLOR_TEXT_MUTED}; letter-spacing: 0.8px;")
        exp_layout.addWidget(self._matches_header)

        self._matches_list_label = QLabel(self._expanded_panel)
        self._matches_list_label.setTextFormat(Qt.TextFormat.RichText)
        self._matches_list_label.setFont(self._mono_font(9))
        self._matches_list_label.setStyleSheet("line-height: 135%;")
        exp_layout.addWidget(self._matches_list_label)

        card_layout.addWidget(self._expanded_panel)

    def _mono_font(self, size: int, *, bold: bool = False) -> QFont:
        font = QFont("Cascadia Mono", size)
        font.setStyleHint(QFont.StyleHint.Monospace)
        font.setBold(bold)
        return font

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        _apply_win32_click_through(int(self.winId()), self._locked)

    @property
    def is_locked(self) -> bool:
        return self._locked

    @property
    def is_expanded(self) -> bool:
        return self._expanded

    def set_locked(self, locked: bool) -> None:
        if self._locked == locked:
            return
        self._locked = locked
        was_visible = self.isVisible()
        self.setWindowFlag(Qt.WindowType.WindowTransparentForInput, locked)
        self._refresh_visual_mode()
        if was_visible:
            self.show()
        _apply_win32_click_through(int(self.winId()), locked)

    def set_expanded(self, expanded: bool) -> None:
        if self._expanded == expanded:
            return
        self._expanded = expanded
        self._refresh_visual_mode()

    def set_auto_hide(self, enabled: bool) -> None:
        self._auto_hide_in_match = enabled
        self._apply_visibility()

    def set_game_active(self, active: bool) -> None:
        """Show/hide overlay based on Rocket League sleep vs active state."""
        self._game_active = active
        self._apply_visibility()

    def _refresh_visual_mode(self) -> None:
        border = COLOR_BORDER_LOCKED if self._locked else COLOR_BORDER_UNLOCKED
        self._card.setStyleSheet(
            f"""
            QFrame#hudCard {{
                background-color: {COLOR_BG};
                border: 1px solid {border};
                border-radius: 12px;
            }}
            QLabel#unlockBadge {{
                color: #0B1220;
                background-color: {COLOR_ACCENT};
                border-radius: 4px;
                padding: 1px 6px;
            }}
            QLabel#restoreBadge {{
                color: {COLOR_MVP};
                background-color: rgba(251, 191, 36, 26);
                border: 1px solid rgba(251, 191, 36, 100);
                border-radius: 4px;
                padding: 1px 6px;
            }}
            """
        )
        self._unlock_badge.setVisible(not self._locked)
        self._expanded_panel.setVisible(self._expanded)
        self.setCursor(
            Qt.CursorShape.ArrowCursor if self._locked else Qt.CursorShape.OpenHandCursor
        )
        self.adjustSize()

    def _apply_visibility(self) -> None:
        if not self._game_active and self._locked:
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
            if not self.isVisible():
                self.show()

    def update_snapshot(self, snapshot: SessionSnapshot) -> None:
        """Re-render HUD text, sparkline, and recent matches from a session snapshot."""
        self._last_snapshot = snapshot
        pl = snapshot.active_playlist

        self._pill_label.setText(self._render_compact_html(pl))
        self._restore_badge.setVisible(
            snapshot.can_restore_previous and snapshot.total_matches == 0
        )
        self._summary_label.setText(self._render_summary_html(pl, snapshot.total_matches))
        self._update_playlist_buttons(snapshot.active_playlist_id)
        self._sparkline.set_data(pl.mmr_history, pl.start_mmr)
        self._matches_list_label.setText(
            self._render_recent_matches_html(snapshot.recent_matches(self._max_recent_matches))
        )

        self.adjustSize()
        self._apply_visibility()

    def _render_compact_html(self, pl: PlaylistSessionStats) -> str:
        mmr_str = str(pl.current_mmr) if pl.current_mmr is not None else "----"
        net = pl.net_mmr_delta
        if net is None or net == 0:
            delta_color = COLOR_TEXT_SECONDARY
        elif net > 0:
            delta_color = COLOR_POSITIVE
        else:
            delta_color = COLOR_NEGATIVE
        delta_str = format_mmr_delta(net if net is not None else 0)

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
        curr_str = str(pl.current_mmr) if pl.current_mmr is not None else "—"
        wr_str = f"{pl.win_rate:.0f}%" if pl.matches_played > 0 else "—"
        mvp_str = (
            f"  •  <span style='color:{COLOR_MVP};'>★ {pl.mvps} MVP</span>"
            if pl.mvps > 0
            else ""
        )
        pending_str = (
            f"  •  <span style='color:{COLOR_PENDING};'>{pl.pending_matches} pend.</span>"
            if pl.pending_matches > 0
            else ""
        )
        return (
            f"<span style='color:{COLOR_TEXT_SECONDARY};'>"
            f"Inicio <b style='color:{COLOR_TEXT_PRIMARY};'>{start_str}</b> → "
            f"<b style='color:{COLOR_TEXT_PRIMARY};'>{curr_str}</b>"
            f"  •  WR <b style='color:{COLOR_TEXT_PRIMARY};'>{wr_str}</b>"
            f"  •  Sesión: <b style='color:{COLOR_TEXT_PRIMARY};'>{total_matches}</b>"
            f"{mvp_str}{pending_str}</span>"
        )

    def _update_playlist_buttons(self, active_playlist_id: int) -> None:
        for pid, btn in self._playlist_buttons.items():
            if pid == active_playlist_id:
                btn.setStyleSheet(
                    f"""
                    QPushButton {{
                        background-color: rgba(56, 189, 248, 45);
                        color: {COLOR_ACCENT};
                        border: 1px solid rgba(56, 189, 248, 160);
                        border-radius: 5px;
                        padding: 0px 7px;
                    }}
                    """
                )
            else:
                btn.setStyleSheet(
                    f"""
                    QPushButton {{
                        background-color: rgba(255, 255, 255, 10);
                        color: {COLOR_TEXT_SECONDARY};
                        border: 1px solid rgba(255, 255, 255, 20);
                        border-radius: 5px;
                        padding: 0px 7px;
                    }}
                    QPushButton:hover {{
                        background-color: rgba(255, 255, 255, 24);
                        color: {COLOR_TEXT_PRIMARY};
                    }}
                    """
                )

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

    # ---- Mouse dragging when unlocked (F9) ----
    def mousePressEvent(self, event: QMouseEvent) -> None:
        if not self._locked and event.button() == Qt.MouseButton.LeftButton:
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if not self._locked and self._drag_offset is not None:
            new_pos = event.globalPosition().toPoint() - self._drag_offset
            self.move(new_pos)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if not self._locked and self._drag_offset is not None:
            self._drag_offset = None
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            pos = self.pos()
            self.position_changed.emit(pos.x(), pos.y())
            event.accept()
            return
        super().mouseReleaseEvent(event)
