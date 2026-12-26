"""RankViewer-inspired vertical MMR division progression HUD overlay (EAC-safe).

Supports Word-style independent resizing in F9 edit mode:
- Horizontal handles (left/right): scale icons, fonts, and ribbon width (`ui_scale`)
- Vertical handles (top/bottom): stretch or shorten the progress bar length (`height_scale`)
- Corner handles: adjust both axes simultaneously
"""

from __future__ import annotations

from collections.abc import Callable
from functools import lru_cache

from PySide6.QtCore import QEasingCurve, QPoint, QPointF, QPropertyAnimation, QRectF, Qt, QTimer, Signal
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
    QPolygonF,
    QResizeEvent,
    QShowEvent,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from src.config import (
    MAX_UI_SCALE,
    MIN_UI_SCALE,
    clamp_rank_height_scale,
    clamp_ui_scale,
)
from src.models import SessionSnapshot
from src.rank_thresholds import (
    RankProgress,
    compute_rank_progress,
    resolve_rank_icon_path,
)
from src.ui.overlay_controls import OverlayEyeButton
from src.ui.overlay_window import (
    COLOR_ACCENT,
    COLOR_TEXT_MUTED,
    COLOR_TEXT_PRIMARY,
    _apply_win32_click_through,
)

# Signature RankViewer palette
RV_SIDEBAR_BG = QColor(6, 9, 15, 236)
RV_BOX_DARK = QColor(7, 11, 18, 240)
RV_ACTIVE_TOP = QColor(232, 250, 255, 252)
RV_ACTIVE_BOT = QColor(196, 238, 255, 252)
RV_ACTIVE_TEXT = QColor(3, 97, 144)  # Deep cyan-navy (#036190)
RV_ACTIVE_TEXT_EST = QColor(146, 64, 14)  # Warm amber when MMR is estimated
RV_WHITE = QColor(248, 250, 252)
RV_MUTED_WHITE = QColor(203, 213, 225)
RV_DELTA_UP = QColor(52, 211, 153)  # Emerald green
RV_DELTA_DOWN = QColor(251, 113, 133)  # Soft coral red
RV_TRACK_BG = QColor(15, 23, 42, 230)
RV_TRACK_BORDER = QColor(148, 163, 184, 75)
RV_FILL_BOT = QColor(14, 165, 233, 235)  # Vivid sky blue
RV_FILL_TOP = QColor(186, 230, 253, 255)  # Bright icy cyan
RV_UNLOCK_BORDER = QColor(56, 189, 248, 200)
RV_HIDDEN_BORDER = QColor(244, 63, 94, 200)


@lru_cache(maxsize=32)
def _load_rank_pixmap(tier: int) -> QPixmap:
    path = resolve_rank_icon_path(tier)
    if path.is_file():
        pm = QPixmap(str(path))
        if not pm.isNull():
            return pm
    return QPixmap()


class _RankViewerCanvas(QWidget):
    """QPainter canvas for the flush-capped angled RankViewer ribbon and Word-style F9 handles."""

    BASE_WIDTH = 232
    BASE_HEIGHT = 436
    HANDLE_MARGIN = 5

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._scale: float = 1.0
        self._height_scale: float = 1.0
        self._progress: RankProgress | None = None
        self._is_estimated: bool = False
        self._playlist_label: str = "2v2"
        self._locked: bool = True
        self._user_visible: bool = True
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setMouseTracking(True)
        self.set_dimensions(1.0, 1.0)

    def min_safe_height(self, scale: float) -> int:
        """Minimum canvas height so Top, Middle, and Bottom caps never overlap."""
        return max(175, round(244.0 * scale))

    def set_dimensions(self, scale: float, height_scale: float) -> None:
        self._scale = clamp_ui_scale(scale)
        self._height_scale = clamp_rank_height_scale(height_scale)
        w = max(152, round(self.BASE_WIDTH * self._scale))
        h = max(self.min_safe_height(self._scale), round(self.BASE_HEIGHT * self._height_scale))
        self.setFixedSize(w, h)
        self.update()

    def set_edit_state(self, *, locked: bool, user_visible: bool) -> None:
        self._locked = locked
        self._user_visible = user_visible
        self.update()

    def set_progress(
        self,
        progress: RankProgress | None,
        *,
        is_estimated: bool = False,
        playlist_label: str = "2v2",
    ) -> None:
        self._progress = progress
        self._is_estimated = is_estimated
        self._playlist_label = playlist_label
        self.update()

    def _font(self, pt: float, *, bold: bool = False, mono: bool = False) -> QFont:
        font = QFont("Cascadia Mono" if mono else "Segoe UI")
        font.setPointSizeF(max(5.5, pt * self._scale))
        font.setBold(bold)
        return font

    def _draw_rank_icon(
        self,
        painter: QPainter,
        tier: int,
        center_x: float,
        center_y: float,
        icon_size: float,
    ) -> None:
        pm = _load_rank_pixmap(tier)
        if pm.isNull():
            return
        half = icon_size * 0.5
        target = QRectF(center_x - half, center_y - half, icon_size, icon_size)
        painter.drawPixmap(target, pm, QRectF(pm.rect()))

    def hit_test_edge(self, pos: QPoint) -> str | None:
        """Return Word-style handle code ('n','s','e','w','nw','ne','sw','se') or None."""
        if self._locked:
            return None
        w = self.width()
        h = self.height()
        x = pos.x()
        y = pos.y()
        edge = 11

        on_left = x <= edge
        on_right = x >= w - edge
        on_top = y <= edge
        on_bottom = y >= h - edge

        if on_top and on_left:
            return "nw"
        if on_top and on_right:
            return "ne"
        if on_bottom and on_left:
            return "sw"
        if on_bottom and on_right:
            return "se"
        if on_top:
            return "n"
        if on_bottom:
            return "s"
        if on_left:
            return "w"
        if on_right:
            return "e"
        return None

    def paintEvent(self, event: QPaintEvent) -> None:
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        s = self._scale
        # Keep geometry 100% identical in locked and F9 unlocked modes (zero shrink/shift on F9).
        left_edge = 0.0
        right_edge = float(self.width())
        top_edge = 0.0
        bot_edge = float(self.height())

        sidebar_w = 54.0 * s
        track_w = 7.0 * s
        sx = right_edge - sidebar_w  # Left edge of the vertical rank sidebar
        track_x = sx - track_w  # Dedicated progress bar column right beside the sidebar

        box_h = 38.0 * s
        slant = 20.0 * s
        notch = 22.0 * s

        # 1. Vertical right sidebar (flush from top_edge to bot_edge!)
        painter.fillRect(QRectF(sx, top_edge, sidebar_w, bot_edge - top_edge), RV_SIDEBAR_BG)

        # 2. Dedicated vertical progress bar track strictly BETWEEN top cap and bottom cap
        #    (never extends underneath the top or bottom rank cards, and no tick marks).
        top_cap_bot = top_edge + box_h + notch
        bot_cap_top = bot_edge - box_h - notch
        track_top = top_cap_bot
        track_bot = bot_cap_top
        track_h = max(0.0, track_bot - track_top)

        if track_h > 2.0:
            track_rect = QRectF(track_x, track_top, track_w, track_h)
            painter.fillRect(track_rect, RV_TRACK_BG)
            painter.setPen(QPen(RV_TRACK_BORDER, max(0.8, 1.0 * s)))
            painter.drawRect(track_rect)

        # 3. TOP CAP — flush with top_edge (no black stub sticking above!)
        top_y0 = top_edge
        top_y1 = top_y0 + box_h
        box_left = left_edge + 6.0 * s
        top_poly = QPolygonF(
            [
                QPointF(box_left, top_y0),
                QPointF(sx, top_y0),
                QPointF(sx, top_y1 + notch),
                QPointF(sx - notch, top_y1),
                QPointF(box_left + slant, top_y1),
            ]
        )
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(RV_BOX_DARK)
        painter.drawPolygon(top_poly)

        # Crisp continuous top border across both top box and sidebar
        painter.setPen(QPen(QColor(255, 255, 255, 36), max(1.0, 1.0 * s)))
        painter.drawLine(QPointF(box_left, top_y0 + 0.5), QPointF(right_edge, top_y0 + 0.5))

        # 4. BOTTOM CAP — flush with bot_edge (no black stub sticking below!)
        bot_y1 = bot_edge
        bot_y0 = bot_y1 - box_h
        bot_poly = QPolygonF(
            [
                QPointF(box_left + slant, bot_y1),
                QPointF(sx, bot_y1),
                QPointF(sx, bot_y0 - notch),
                QPointF(sx - notch, bot_y0),
                QPointF(box_left, bot_y0),
            ]
        )
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(RV_BOX_DARK)
        painter.drawPolygon(bot_poly)

        # Crisp continuous bottom border across both bottom box and sidebar
        painter.setPen(QPen(QColor(255, 255, 255, 36), max(1.0, 1.0 * s)))
        painter.drawLine(QPointF(box_left + slant, bot_y1 - 0.5), QPointF(right_edge, bot_y1 - 0.5))

        prog = self._progress

        # Compute vertical center of active middle card
        ratio = prog.progress_ratio if prog is not None else 0.5
        mid_half_h = 20.0 * s
        mid_tab_half = 42.0 * s
        min_cy = top_cap_bot + mid_tab_half + 4.0 * s
        max_cy = bot_cap_top - mid_tab_half - 4.0 * s
        if max_cy <= min_cy:
            cy = (top_edge + bot_edge) * 0.5
        else:
            cy = max_cy - ratio * (max_cy - min_cy)

        # 5. Vibrant glowing progress fill strictly inside [track_top, track_bot]
        #    (clipped below top cap and above bottom cap so nothing bleeds under either cap).
        if track_h > 2.0:
            fill_top = max(track_top, min(track_bot, cy))
            fill_h = max(0.0, track_bot - fill_top)
            if fill_h > 1.0:
                painter.save()
                painter.setClipRect(QRectF(left_edge, track_top, right_edge - left_edge, track_h))
                fill_rect = QRectF(track_x + 0.8, fill_top, max(1.0, track_w - 1.6), fill_h)
                fill_grad = QLinearGradient(0.0, track_bot, 0.0, fill_top)
                fill_grad.setColorAt(0.0, RV_FILL_BOT)
                fill_grad.setColorAt(1.0, RV_FILL_TOP)
                painter.fillRect(
                    QRectF(track_x - 1.5 * s, fill_top, track_w + 3.0 * s, fill_h),
                    QColor(56, 189, 248, 48),
                )
                painter.fillRect(fill_rect, fill_grad)
                painter.restore()

        # Top cap text & icon (aligned cleanly inside the flush top block)
        next_mmr_txt = str(prog.next_mmr) if prog is not None else "----"
        next_delta_txt = f"+{prog.delta_up}" if prog is not None else ""
        next_div_txt = prog.next_div_label if prog is not None else ""
        next_tier = prog.next_tier if prog is not None else 0

        self._draw_side_box_text(
            painter,
            y0=top_y0,
            box_h=box_h,
            left_x=box_left + 18.0 * s,
            right_x=sx - 8.0 * s,
            mmr_text=next_mmr_txt,
            delta_text=next_delta_txt,
            delta_color=RV_DELTA_UP,
        )
        painter.setFont(self._font(7.2, bold=True))
        painter.setPen(RV_MUTED_WHITE)
        painter.drawText(
            QRectF(sx, top_y0 + 3.0 * s, sidebar_w, 13.0 * s),
            Qt.AlignmentFlag.AlignCenter,
            next_div_txt,
        )
        self._draw_rank_icon(painter, next_tier, sx + sidebar_w * 0.5, top_y0 + 36.0 * s, 35.0 * s)

        # Bottom cap text & icon (aligned cleanly inside the flush bottom block)
        prev_mmr_txt = str(prog.prev_mmr) if prog is not None else "----"
        prev_delta_txt = f"-{prog.delta_down}" if prog is not None else ""
        prev_div_txt = prog.prev_div_label if prog is not None else ""
        prev_tier = prog.prev_tier if prog is not None else 0

        self._draw_side_box_text(
            painter,
            y0=bot_y0,
            box_h=box_h,
            left_x=box_left + 18.0 * s,
            right_x=sx - 8.0 * s,
            mmr_text=prev_mmr_txt,
            delta_text=prev_delta_txt,
            delta_color=RV_DELTA_DOWN,
        )
        painter.setFont(self._font(7.2, bold=True))
        painter.setPen(RV_MUTED_WHITE)
        painter.drawText(
            QRectF(sx, bot_y1 - 56.0 * s, sidebar_w, 13.0 * s),
            Qt.AlignmentFlag.AlignCenter,
            prev_div_txt,
        )
        self._draw_rank_icon(painter, prev_tier, sx + sidebar_w * 0.5, bot_y1 - 23.0 * s, 35.0 * s)

        # 6. MIDDLE ACTIVE SLIDING CARD (icy light-blue glow)
        active_left = left_edge
        active_poly = QPolygonF(
            [
                QPointF(active_left, cy - mid_half_h),
                QPointF(sx - 24.0 * s, cy - mid_half_h),
                QPointF(sx, cy - mid_tab_half),
                QPointF(right_edge, cy - mid_tab_half),
                QPointF(right_edge, cy + mid_tab_half),
                QPointF(sx, cy + mid_tab_half),
                QPointF(sx - 24.0 * s, cy + mid_half_h),
                QPointF(active_left + slant, cy + mid_half_h),
            ]
        )

        glow_path = QPainterPath()
        glow_path.addPolygon(active_poly)
        glow_path.closeSubpath()
        painter.setPen(QPen(QColor(56, 189, 248, 80), max(2.0, 3.5 * s)))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(glow_path)

        grad = QLinearGradient(0.0, cy - mid_tab_half, 0.0, cy + mid_tab_half)
        grad.setColorAt(0.0, RV_ACTIVE_TOP)
        grad.setColorAt(1.0, RV_ACTIVE_BOT)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(grad)
        painter.drawPolygon(active_poly)

        if prog is not None:
            cur_mmr_txt = f"≈{prog.current_mmr}" if self._is_estimated else str(prog.current_mmr)
        else:
            cur_mmr_txt = "----"
        active_text_color = RV_ACTIVE_TEXT_EST if self._is_estimated else RV_ACTIVE_TEXT

        painter.setPen(active_text_color)
        painter.setFont(self._font(14.5, bold=True))
        painter.drawText(
            QRectF(active_left + 18.0 * s, cy - mid_half_h, sx - active_left - 58.0 * s, mid_half_h * 2.0),
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            cur_mmr_txt,
        )
        painter.setFont(self._font(8.2, bold=True))
        painter.drawText(
            QRectF(sx - 38.0 * s, cy - mid_half_h + 2.0 * s, 32.0 * s, mid_half_h * 2.0),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            "MMR",
        )

        # Subtle playlist tag (2v2 / 3v3 / 1v1 / Hoops / Heatseeker / etc.) at top-left of active card
        painter.setFont(self._font(6.2, bold=True))
        painter.setPen(QColor(3, 97, 144, 175))
        tag_w = max(30.0 * s, sx - active_left - 14.0 * s)
        painter.drawText(
            QRectF(active_left + 10.0 * s, cy - mid_half_h + 2.0 * s, tag_w, 12.0 * s),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop,
            self._playlist_label,
        )

        # Active sidebar DIV + icon
        cur_div_txt = prog.current_div_label if prog is not None else "—"
        cur_tier = prog.current_tier if prog is not None else 0
        painter.setFont(self._font(7.5, bold=True))
        painter.setPen(RV_ACTIVE_TEXT)
        painter.drawText(
            QRectF(sx, cy - mid_tab_half + 6.0 * s, sidebar_w, 15.0 * s),
            Qt.AlignmentFlag.AlignCenter,
            cur_div_txt,
        )
        self._draw_rank_icon(painter, cur_tier, sx + sidebar_w * 0.5, cy + 8.0 * s, 40.0 * s)

        # 7. Word-style edit box + 8 flush interior handles when F9 unlocked (zero resize jump)
        if not self._locked:
            outline_color = RV_UNLOCK_BORDER if self._user_visible else RV_HIDDEN_BORDER
            frame_rect = QRectF(0.75, 0.75, right_edge - 1.5, bot_edge - 1.5)
            pen = QPen(outline_color, 1.4, Qt.PenStyle.DashLine)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(frame_rect)

            hs = 7.0
            half_hs = hs * 0.5
            mid_x = right_edge * 0.5
            mid_y = bot_edge * 0.5
            handle_rects = (
                QRectF(0.5, 0.5, hs, hs),
                QRectF(mid_x - half_hs, 0.5, hs, hs),
                QRectF(right_edge - hs - 0.5, 0.5, hs, hs),
                QRectF(right_edge - hs - 0.5, mid_y - half_hs, hs, hs),
                QRectF(right_edge - hs - 0.5, bot_edge - hs - 0.5, hs, hs),
                QRectF(mid_x - half_hs, bot_edge - hs - 0.5, hs, hs),
                QRectF(0.5, bot_edge - hs - 0.5, hs, hs),
                QRectF(0.5, mid_y - half_hs, hs, hs),
            )
            painter.setPen(QPen(QColor(13, 17, 23), 1.1))
            painter.setBrush(QColor(248, 250, 252) if self._user_visible else QColor(253, 164, 175))
            for hrect in handle_rects:
                painter.drawRect(hrect)

    def _draw_side_box_text(
        self,
        painter: QPainter,
        *,
        y0: float,
        box_h: float,
        left_x: float,
        right_x: float,
        mmr_text: str,
        delta_text: str,
        delta_color: QColor,
    ) -> None:
        s = self._scale
        if delta_text:
            painter.setFont(self._font(8.0, bold=True, mono=True))
            painter.setPen(delta_color)
            painter.drawText(
                QRectF(left_x, y0, 40.0 * s, box_h),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                delta_text,
            )

        painter.setFont(self._font(12.2, bold=True))
        painter.setPen(RV_WHITE)
        painter.drawText(
            QRectF(left_x + 30.0 * s, y0, right_x - left_x - 62.0 * s, box_h),
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            mmr_text,
        )
        painter.setFont(self._font(7.5, bold=False))
        painter.setPen(RV_MUTED_WHITE)
        painter.drawText(
            QRectF(right_x - 30.0 * s, y0 + 2.0 * s, 30.0 * s, box_h),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            "MMR",
        )


class RankViewerWindow(QWidget):
    """Independent frameless click-through RankViewer overlay with Word-style F9 resizing."""

    position_changed = Signal(int, int)
    scale_changed = Signal(float)
    height_scale_changed = Signal(float)
    visibility_toggled = Signal(bool)
    visibility_rules_changed = Signal(bool, bool, bool)  # (searching, post_match, always)

    SCALE_STEP = 0.05
    HIDDEN_EDIT_OPACITY = 0.45
    FADE_IN_DURATION_MS = 160
    FADE_OUT_DURATION_MS = 200

    def __init__(
        self,
        *,
        x: int = -1,
        y: int = 160,
        ui_scale: float = 1.0,
        height_scale: float = 1.0,
        locked: bool = True,
        user_visible: bool = True,
        show_on_searching: bool = True,
        show_on_post_match: bool = True,
        show_always: bool = False,
        auto_hide_in_match: bool = False,
        simulate_mode: bool = False,
    ) -> None:
        super().__init__(None)
        self._scale = clamp_ui_scale(ui_scale)
        self._height_scale = clamp_rank_height_scale(height_scale)
        self._locked = locked
        self._user_visible = bool(user_visible)
        self._show_on_searching = bool(show_on_searching)
        self._show_on_post_match = bool(show_on_post_match)
        self._show_always = bool(show_always)
        self._auto_hide_in_match = auto_hide_in_match
        self._simulate_mode = bool(simulate_mode)
        self._game_active = True
        self._game_minimized = False
        self._on_shown_callback: Callable[[], None] | None = None
        self._is_searching = False
        self._is_post_match = False
        self._drag_offset: QPoint | None = None
        self._resize_edge: str | None = None
        self._resize_start_global = QPoint()
        self._resize_start_pos = QPoint()
        self._resize_start_w = 1
        self._resize_start_h = 1
        self._resize_start_scale = 1.0
        self._resize_start_hscale = 1.0
        self._last_snapshot: SessionSnapshot | None = None

        self._wheel_save_timer = QTimer(self)
        self._wheel_save_timer.setSingleShot(True)
        self._wheel_save_timer.setInterval(250)
        self._wheel_save_timer.timeout.connect(lambda: self.scale_changed.emit(self._scale))

        self._fade_anim = QPropertyAnimation(self, b"windowOpacity", self)
        self._fade_anim.setDuration(self.FADE_OUT_DURATION_MS)
        self._fade_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._fade_anim.finished.connect(self._on_fade_finished)
        self._fading_out = False

        self._setup_window_flags()
        self._build_ui()
        self.setMouseTracking(True)

        if x < 0:
            screen = self.screen()
            if screen is not None:
                geo = screen.geometry()
                x = max(geo.left(), geo.left() + geo.width() - self._canvas.width())
            else:
                x = 1688
        self._preferred_pos = QPoint(x, y)
        self.move(self._preferred_pos)
        self._refresh_visual_mode()

    def _setup_window_flags(self) -> None:
        flags = (
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        if self._locked:
            flags |= Qt.WindowType.WindowTransparentForInput
        self.setWindowFlags(flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)

    def _build_ui(self) -> None:
        self._root_layout = QVBoxLayout(self)
        self._root_layout.setContentsMargins(0, 0, 0, 0)
        self._root_layout.setSpacing(4)
        self._root_layout.setSizeConstraint(QLayout.SizeConstraint.SetFixedSize)

        self._canvas = _RankViewerCanvas(self)
        self._root_layout.addWidget(self._canvas)

        # Compact F9 edit control panel placed strictly BELOW the ribbon
        self._unlock_frame = QFrame(self)
        self._unlock_frame.setObjectName("rvUnlockFrame")
        self._unlock_vbox = QVBoxLayout(self._unlock_frame)
        self._unlock_vbox.setContentsMargins(6, 5, 6, 5)
        self._unlock_vbox.setSpacing(5)

        self._unlock_layout = QHBoxLayout()
        self._unlock_layout.setContentsMargins(0, 0, 0, 0)
        self._unlock_layout.setSpacing(4)
        self._unlock_layout.addStretch(1)

        self._scale_down_btn = QPushButton("−", self._unlock_frame)
        self._scale_down_btn.setObjectName("scaleBtn")
        self._scale_down_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._scale_down_btn.setToolTip("Reducir tamaño de iconos/fuente")
        self._scale_down_btn.clicked.connect(lambda _c=False: self.adjust_scale(-self.SCALE_STEP))
        self._unlock_layout.addWidget(self._scale_down_btn)

        self._scale_reset_btn = QPushButton("100%", self._unlock_frame)
        self._scale_reset_btn.setObjectName("scaleValueBtn")
        self._scale_reset_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._scale_reset_btn.setToolTip("Clic para restablecer ancho y alto al 100%")
        self._scale_reset_btn.clicked.connect(self._reset_dimensions)
        self._unlock_layout.addWidget(self._scale_reset_btn)

        self._scale_up_btn = QPushButton("+", self._unlock_frame)
        self._scale_up_btn.setObjectName("scaleBtn")
        self._scale_up_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._scale_up_btn.setToolTip("Aumentar tamaño de iconos/fuente")
        self._scale_up_btn.clicked.connect(lambda _c=False: self.adjust_scale(self.SCALE_STEP))
        self._unlock_layout.addWidget(self._scale_up_btn)

        self._eye_btn = OverlayEyeButton(visible=self._user_visible, parent=self._unlock_frame)
        self._eye_btn.clicked.connect(self._on_eye_clicked)
        self._unlock_layout.addWidget(self._eye_btn)

        self._unlock_badge = QLabel("Rank", self._unlock_frame)
        self._unlock_badge.setObjectName("unlockBadge")
        self._unlock_badge.setToolTip(
            "Arrastra bordes izq/der para iconos/fuente • bordes sup/inf para longitud de barra • esquinas para ambos"
        )
        self._unlock_layout.addWidget(self._unlock_badge)
        self._unlock_layout.addStretch(1)
        self._unlock_vbox.addLayout(self._unlock_layout)

        # Row 2: Visibility condition checkboxes inside F9 edit menu
        self._rules_row = QHBoxLayout()
        self._rules_row.setContentsMargins(0, 0, 0, 0)
        self._rules_row.setSpacing(6)
        self._rules_row.addStretch(1)

        self._cb_searching = QCheckBox("Buscando", self._unlock_frame)
        self._cb_searching.setObjectName("rvRuleCheck")
        self._cb_searching.setChecked(self._show_on_searching)
        self._cb_searching.setToolTip("Mostrar mientras buscas partida (Matchmaking)")
        self._cb_searching.toggled.connect(self._on_rules_checkbox_toggled)
        self._rules_row.addWidget(self._cb_searching)

        self._cb_post_match = QCheckBox("Fin", self._unlock_frame)
        self._cb_post_match.setObjectName("rvRuleCheck")
        self._cb_post_match.setChecked(self._show_on_post_match)
        self._cb_post_match.setToolTip("Mostrar al acabar una partida (pantalla final)")
        self._cb_post_match.toggled.connect(self._on_rules_checkbox_toggled)
        self._rules_row.addWidget(self._cb_post_match)

        self._cb_always = QCheckBox("Siempre", self._unlock_frame)
        self._cb_always.setObjectName("rvRuleCheck")
        self._cb_always.setChecked(self._show_always)
        self._cb_always.setToolTip("Mostrar siempre que Rocket League esté abierto")
        self._cb_always.toggled.connect(self._on_rules_checkbox_toggled)
        self._rules_row.addWidget(self._cb_always)

        self._rules_row.addStretch(1)
        self._unlock_vbox.addLayout(self._rules_row)

        self._unlock_frame.setVisible(not self._locked)
        self._root_layout.addWidget(self._unlock_frame)

    def _px(self, base_px: float, *, minimum: int = 1) -> int:
        return max(minimum, round(base_px * self._scale))

    def _ui_font(self, pt: float, *, bold: bool = False) -> QFont:
        font = QFont("Segoe UI")
        font.setPointSizeF(max(5.5, pt * self._scale))
        font.setBold(bold)
        return font

    def _mono_font(self, pt: float, *, bold: bool = False) -> QFont:
        font = QFont("Cascadia Mono")
        font.setPointSizeF(max(5.5, pt * self._scale))
        font.setBold(bold)
        return font

    @property
    def is_locked(self) -> bool:
        return self._locked

    @property
    def ui_scale(self) -> float:
        return self._scale

    @property
    def height_scale(self) -> float:
        return self._height_scale

    @property
    def is_user_visible(self) -> bool:
        return self._user_visible

    @property
    def is_post_match(self) -> bool:
        return self._is_post_match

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

    def _on_rules_checkbox_toggled(self, _checked: bool) -> None:
        self._show_on_searching = self._cb_searching.isChecked()
        self._show_on_post_match = self._cb_post_match.isChecked()
        self._show_always = self._cb_always.isChecked()
        self.visibility_rules_changed.emit(
            self._show_on_searching,
            self._show_on_post_match,
            self._show_always,
        )
        self._apply_visibility()

    def set_searching(self, searching: bool) -> None:
        new_val = bool(searching)
        if self._is_searching == new_val:
            return
        self._is_searching = new_val
        self._apply_visibility(animate=True)

    def set_post_match(self, post_match: bool) -> None:
        new_val = bool(post_match)
        if self._is_post_match == new_val:
            return
        self._is_post_match = new_val
        self._apply_visibility(animate=True)

    def set_simulate_mode(self, enabled: bool) -> None:
        self._simulate_mode = bool(enabled)
        self._apply_visibility()

    def _reset_dimensions(self) -> None:
        self.set_dimensions(1.0, 1.0, emit=True)

    def set_scale(self, scale: float, *, emit: bool = False) -> None:
        self.set_dimensions(scale, self._height_scale, emit=emit)

    def set_height_scale(self, height_scale: float, *, emit: bool = False) -> None:
        self.set_dimensions(self._scale, height_scale, emit=emit)

    def set_dimensions(
        self,
        scale: float,
        height_scale: float,
        *,
        emit: bool = False,
        clamp_screen: bool = True,
    ) -> None:
        new_scale = clamp_ui_scale(scale)
        new_hscale = clamp_rank_height_scale(height_scale)
        scale_changed = abs(new_scale - self._scale) >= 0.005
        hscale_changed = abs(new_hscale - self._height_scale) >= 0.005
        if not scale_changed and not hscale_changed:
            return
        self._scale = new_scale
        self._height_scale = new_hscale
        self._refresh_visual_mode(clamp_screen=clamp_screen)
        if emit:
            if scale_changed:
                self.scale_changed.emit(self._scale)
            if hscale_changed:
                self.height_scale_changed.emit(self._height_scale)

    def adjust_scale(self, delta: float, *, emit: bool = True) -> None:
        self.set_scale(self._scale + delta, emit=emit)

    def set_locked(self, locked: bool) -> None:
        if self._locked == locked:
            return
        self._locked = locked
        self._resize_edge = None
        self._drag_offset = None
        self.setWindowFlag(Qt.WindowType.WindowTransparentForInput, locked)
        self._refresh_visual_mode()
        self._apply_visibility()
        if self.isVisible():
            _apply_win32_click_through(int(self.winId()), locked)

    def set_auto_hide(self, enabled: bool) -> None:
        self._auto_hide_in_match = enabled
        self._apply_visibility()

    def set_game_active(self, active: bool) -> None:
        self._game_active = active
        self._apply_visibility()

    def set_game_minimized(self, minimized: bool) -> None:
        new_val = bool(minimized)
        if self._game_minimized == new_val:
            return
        self._game_minimized = new_val
        self._apply_visibility()

    def set_on_shown_callback(self, callback: Callable[[], None] | None) -> None:
        self._on_shown_callback = callback

    def update_snapshot(self, snapshot: SessionSnapshot) -> None:
        """Update division ladder from the active playlist's current/estimated MMR."""
        self._last_snapshot = snapshot
        pl = snapshot.active_playlist
        is_estimated = pl.pending_matches > 0 and pl.estimated_mmr is not None
        mmr = pl.estimated_mmr if is_estimated else pl.current_mmr

        if mmr is not None:
            progress = compute_rank_progress(
                pl.playlist_id,
                mmr,
                tier=pl.current_tier,
                division=pl.current_division,
            )
        else:
            progress = None

        self._canvas.set_progress(
            progress,
            is_estimated=is_estimated,
            playlist_label=pl.short_name,
        )
        self._apply_visibility(animate=True)

    def _refresh_visual_mode(self, *, clamp_screen: bool = True) -> None:
        s = self._scale
        self._canvas.set_edit_state(locked=self._locked, user_visible=self._user_visible)
        self._canvas.set_dimensions(s, self._height_scale)

        badge_radius = self._px(4, minimum=3)
        btn_sz = self._px(18, minimum=14)
        self._scale_down_btn.setFixedSize(btn_sz, btn_sz)
        self._scale_up_btn.setFixedSize(btn_sz, btn_sz)
        self._eye_btn.set_scaled_size(btn_sz)
        self._eye_btn.set_overlay_visible(self._user_visible)
        self._scale_reset_btn.setFixedHeight(btn_sz)
        self._unlock_badge.setFixedHeight(btn_sz)
        self._scale_reset_btn.setText(f"{round(s * 100)}%")
        self._scale_down_btn.setEnabled(s > MIN_UI_SCALE + 0.005)
        self._scale_up_btn.setEnabled(s < MAX_UI_SCALE - 0.005)

        self._scale_down_btn.setFont(self._ui_font(8.0, bold=True))
        self._scale_up_btn.setFont(self._ui_font(8.0, bold=True))
        self._scale_reset_btn.setFont(self._mono_font(7.5, bold=True))
        self._unlock_badge.setFont(self._ui_font(7.0, bold=True))
        cb_font = self._ui_font(6.8)
        for cb in (self._cb_searching, self._cb_post_match, self._cb_always):
            cb.setFont(cb_font)

        self._unlock_frame.setFixedWidth(self._canvas.width())
        border_css = (
            "rgba(56, 189, 248, 170)"
            if self._user_visible
            else "rgba(244, 63, 94, 185)"
        )
        self._unlock_frame.setStyleSheet(
            f"""
            QFrame#rvUnlockFrame {{
                background-color: rgba(13, 17, 23, 228);
                border: 1px solid {border_css};
                border-radius: {self._px(8, minimum=5)}px;
            }}
            QLabel#unlockBadge {{
                color: #0B1220;
                background-color: {COLOR_ACCENT};
                border-radius: {badge_radius}px;
                padding: 1px {self._px(5, minimum=3)}px;
            }}
            QPushButton#scaleBtn {{
                color: {COLOR_TEXT_PRIMARY};
                background-color: rgba(56, 189, 248, 35);
                border: 1px solid rgba(56, 189, 248, 130);
                border-radius: {badge_radius}px;
                padding: 0px;
            }}
            QPushButton#scaleBtn:hover {{
                background-color: rgba(56, 189, 248, 75);
            }}
            QPushButton#scaleBtn:disabled {{
                color: {COLOR_TEXT_MUTED};
                background-color: rgba(255, 255, 255, 10);
                border-color: rgba(255, 255, 255, 20);
            }}
            QPushButton#scaleValueBtn {{
                color: {COLOR_ACCENT};
                background-color: rgba(15, 23, 42, 180);
                border: 1px solid rgba(56, 189, 248, 110);
                border-radius: {badge_radius}px;
                padding: 0px {self._px(4, minimum=3)}px;
            }}
            QPushButton#eyeToggleBtn {{
                background-color: rgba(56, 189, 248, 30);
                border: 1px solid rgba(56, 189, 248, 130);
                border-radius: {badge_radius}px;
                padding: 0px;
            }}
            QPushButton#eyeToggleBtn:hover {{
                background-color: rgba(56, 189, 248, 70);
            }}
            QPushButton#eyeToggleBtn[overlayHidden="true"] {{
                background-color: rgba(244, 63, 94, 42);
                border: 1px solid rgba(244, 63, 94, 175);
            }}
            QPushButton#eyeToggleBtn[overlayHidden="true"]:hover {{
                background-color: rgba(244, 63, 94, 82);
            }}
            QCheckBox#rvRuleCheck {{
                color: {COLOR_TEXT_PRIMARY};
                spacing: {self._px(3, minimum=2)}px;
            }}
            QCheckBox#rvRuleCheck::indicator {{
                width: {self._px(11, minimum=9)}px;
                height: {self._px(11, minimum=9)}px;
                border-radius: 3px;
                border: 1px solid rgba(148, 163, 184, 150);
                background-color: rgba(15, 23, 42, 200);
            }}
            QCheckBox#rvRuleCheck::indicator:checked {{
                border-color: {COLOR_ACCENT};
                background-color: {COLOR_ACCENT};
            }}
            """
        )

        self._unlock_frame.setVisible(not self._locked)
        if not self._fading_out and self._fade_anim.state() != QPropertyAnimation.State.Running:
            self.setWindowOpacity(
                self.HIDDEN_EDIT_OPACITY if (not self._locked and not self._user_visible) else 1.0
            )
        if self._locked:
            self.setCursor(Qt.CursorShape.ArrowCursor)
        self._root_layout.activate()
        self.adjustSize()
        if clamp_screen:
            self._ensure_within_screen_bounds()

    def _should_show_when_locked(self) -> bool:
        if not self._game_active or self._game_minimized or not self._user_visible:
            return False
        if self._simulate_mode:
            return True
        if self._show_always:
            if (
                self._last_snapshot is not None
                and self._auto_hide_in_match
                and self._last_snapshot.in_match
            ):
                return False
            return True
        if self._show_on_searching and self._is_searching:
            return True
        if self._show_on_post_match and self._is_post_match:
            return True
        return False

    def _start_fade_in(self) -> None:
        self._fading_out = False
        self._fade_anim.stop()
        was_visible = self.isVisible()
        if not was_visible:
            self.setWindowOpacity(0.0)
            self.show()
            _apply_win32_click_through(int(self.winId()), True)
            if self._on_shown_callback is not None:
                self._on_shown_callback()
        else:
            _apply_win32_click_through(int(self.winId()), True)
        cur_op = self.windowOpacity()
        if cur_op >= 0.99:
            self.setWindowOpacity(1.0)
            return
        self._fade_anim.setDuration(self.FADE_IN_DURATION_MS)
        self._fade_anim.setStartValue(cur_op)
        self._fade_anim.setEndValue(1.0)
        self._fade_anim.start()

    def _start_fade_out(self) -> None:
        if not self.isVisible() or self._fading_out:
            return
        self._fading_out = True
        self._fade_anim.stop()
        self._fade_anim.setDuration(self.FADE_OUT_DURATION_MS)
        self._fade_anim.setStartValue(self.windowOpacity())
        self._fade_anim.setEndValue(0.0)
        self._fade_anim.start()

    def _cancel_fade(self) -> None:
        if self._fading_out or self._fade_anim.state() == QPropertyAnimation.State.Running:
            self._fade_anim.stop()
        self._fading_out = False
        self.setWindowOpacity(
            self.HIDDEN_EDIT_OPACITY if (not self._locked and not self._user_visible) else 1.0
        )

    def _on_fade_finished(self) -> None:
        was_fading = self._fading_out
        self._fading_out = False
        if was_fading and self._locked and not self._should_show_when_locked():
            self.hide()
            self.setWindowOpacity(1.0)

    def _apply_visibility(self, *, animate: bool = False) -> None:
        if not self._locked:
            # Always visible in F9 edit mode so the user can reposition/resize/toggle rules.
            self._cancel_fade()
            if not self.isVisible():
                self.show()
            _apply_win32_click_through(int(self.winId()), False)
            return

        if not self._should_show_when_locked():
            if animate and self.isVisible() and self._game_active and not self._game_minimized:
                self._start_fade_out()
            else:
                self._cancel_fade()
                if self.isVisible():
                    self.hide()
            return

        if animate:
            self._start_fade_in()
            return

        self._cancel_fade()
        was_visible = self.isVisible()
        if not was_visible:
            self.show()
        _apply_win32_click_through(int(self.winId()), True)
        if not was_visible and self._on_shown_callback is not None:
            self._on_shown_callback()

    def _ensure_within_screen_bounds(self) -> None:
        screen = self.screen()
        if screen is None:
            return
        # Use full monitor geometry and (left + width - w) because Qt's QRect.right()
        # is inclusive (left + width - 1), which previously left a 1px gap on the right edge!
        geo = screen.geometry()
        w = max(self._canvas.width(), self.width(), self.sizeHint().width())
        h = max(self.height(), self.sizeHint().height())
        max_x = max(geo.left(), geo.left() + geo.width() - w)
        max_y = max(geo.top(), geo.top() + geo.height() - h)
        clamped_x = max(geo.left(), min(self._preferred_pos.x(), max_x))
        clamped_y = max(geo.top(), min(self._preferred_pos.y(), max_y))
        if self.x() != clamped_x or self.y() != clamped_y:
            self.move(clamped_x, clamped_y)

    def _snap_to_screen_edges(self, pos: QPoint, *, snap_px: int = 8) -> QPoint:
        screen = self.screen()
        if screen is None:
            return pos
        geo = screen.geometry()
        w = max(self._canvas.width(), self.width())
        h = max(self.height(), self.sizeHint().height())
        max_x = max(geo.left(), geo.left() + geo.width() - w)
        max_y = max(geo.top(), geo.top() + geo.height() - h)
        x = max(geo.left(), min(pos.x(), max_x))
        y = max(geo.top(), min(pos.y(), max_y))
        if abs(x - max_x) <= snap_px:
            x = max_x
        elif abs(x - geo.left()) <= snap_px:
            x = geo.left()
        return QPoint(x, y)

    @staticmethod
    def _cursor_for_edge(edge: str | None) -> Qt.CursorShape:
        if edge in ("e", "w"):
            return Qt.CursorShape.SizeHorCursor
        if edge in ("n", "s"):
            return Qt.CursorShape.SizeVerCursor
        if edge in ("nw", "se"):
            return Qt.CursorShape.SizeFDiagCursor
        if edge in ("ne", "sw"):
            return Qt.CursorShape.SizeBDiagCursor
        return Qt.CursorShape.OpenHandCursor

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        _apply_win32_click_through(int(self.winId()), self._locked)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)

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
            canvas_pos = self._canvas.mapFrom(self, event.position().toPoint())
            if self._canvas.rect().contains(canvas_pos):
                edge = self._canvas.hit_test_edge(canvas_pos)
                if edge is not None:
                    self._resize_edge = edge
                    self._resize_start_global = event.globalPosition().toPoint()
                    self._resize_start_pos = self.pos()
                    self._resize_start_w = self._canvas.width()
                    self._resize_start_h = self._canvas.height()
                    self._resize_start_scale = self._scale
                    self._resize_start_hscale = self._height_scale
                    self.setCursor(self._cursor_for_edge(edge))
                    event.accept()
                    return
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._locked:
            super().mouseMoveEvent(event)
            return

        if self._resize_edge is not None:
            cur = event.globalPosition().toPoint()
            dx = float(cur.x() - self._resize_start_global.x())
            dy = float(cur.y() - self._resize_start_global.y())

            new_scale = self._resize_start_scale
            new_hscale = self._resize_start_hscale

            if "e" in self._resize_edge:
                target_w = self._resize_start_w + dx
                new_scale = clamp_ui_scale(target_w / float(_RankViewerCanvas.BASE_WIDTH))
            elif "w" in self._resize_edge:
                target_w = self._resize_start_w - dx
                new_scale = clamp_ui_scale(target_w / float(_RankViewerCanvas.BASE_WIDTH))

            if "s" in self._resize_edge:
                target_h = self._resize_start_h + dy
                new_hscale = clamp_rank_height_scale(target_h / float(_RankViewerCanvas.BASE_HEIGHT))
            elif "n" in self._resize_edge:
                target_h = self._resize_start_h - dy
                new_hscale = clamp_rank_height_scale(target_h / float(_RankViewerCanvas.BASE_HEIGHT))

            self.set_dimensions(new_scale, new_hscale, emit=False, clamp_screen=False)

            # Anchor opposite edge when dragging left ('w') or top ('n') handles, just like Word.
            new_x = self._resize_start_pos.x()
            new_y = self._resize_start_pos.y()
            if "w" in self._resize_edge:
                new_x = self._resize_start_pos.x() + (self._resize_start_w - self._canvas.width())
            if "n" in self._resize_edge:
                new_y = self._resize_start_pos.y() + (self._resize_start_h - self._canvas.height())
            if new_x != self.x() or new_y != self.y():
                self.move(new_x, new_y)

            event.accept()
            return

        if self._drag_offset is not None:
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()
            return

        # Hover cursor feedback for Word-style edges & corners
        canvas_pos = self._canvas.mapFrom(self, event.position().toPoint())
        if self._canvas.rect().contains(canvas_pos):
            self.setCursor(self._cursor_for_edge(self._canvas.hit_test_edge(canvas_pos)))
        else:
            self.setCursor(Qt.CursorShape.OpenHandCursor)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._resize_edge is not None:
            self._resize_edge = None
            snapped = self._snap_to_screen_edges(self.pos())
            if snapped != self.pos():
                self.move(snapped)
            self._preferred_pos = snapped
            if abs(self._scale - self._resize_start_scale) >= 0.005:
                self.scale_changed.emit(self._scale)
            if abs(self._height_scale - self._resize_start_hscale) >= 0.005:
                self.height_scale_changed.emit(self._height_scale)
            if snapped != self._resize_start_pos:
                self.position_changed.emit(snapped.x(), snapped.y())
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            event.accept()
            return

        if self._drag_offset is not None:
            self._drag_offset = None
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            snapped = self._snap_to_screen_edges(self.pos())
            if snapped != self.pos():
                self.move(snapped)
            self._preferred_pos = snapped
            self.position_changed.emit(snapped.x(), snapped.y())
            event.accept()
            return
        super().mouseReleaseEvent(event)
