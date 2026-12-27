"""Reusable F9 edit-mode controls shared across RocketStats overlays."""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRect, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QPushButton, QVBoxLayout, QWidget

# Shared F9 Edit-Mode Palette & Layout Constants (used across ALL current & future overlays)
F9_DRAWER_BG = "rgba(6, 9, 15, 245)"
F9_DRAWER_BORDER_VISIBLE = "rgba(56, 189, 248, 130)"
F9_DRAWER_BORDER_HIDDEN = "rgba(244, 63, 94, 155)"
F9_CARD_BORDER_LOCKED = "1px solid rgba(255, 255, 255, 28)"
F9_CARD_BORDER_UNLOCKED_VISIBLE = "1px dashed rgba(56, 189, 248, 225)"
F9_CARD_BORDER_UNLOCKED_HIDDEN = "1px dashed rgba(244, 63, 94, 225)"


def f9_card_border_css(*, locked: bool, user_visible: bool) -> str:
    """Return the standardized border CSS for an overlay's real card."""
    if locked:
        return F9_CARD_BORDER_LOCKED
    return F9_CARD_BORDER_UNLOCKED_VISIBLE if user_visible else F9_CARD_BORDER_UNLOCKED_HIDDEN


def f9_drawer_stylesheet(
    frame_object_name: str,
    *,
    user_visible: bool,
    drawer_radius: int,
    badge_radius: int,
    badge_pad_x: int,
    scale_val_pad_x: int,
    checkbox_object_name: str | None = None,
    checkbox_size: int = 11,
    checkbox_spacing: int = 4,
) -> str:
    """Return unified darker QSS for any overlay's external F9 edit drawer."""
    border_col = F9_DRAWER_BORDER_VISIBLE if user_visible else F9_DRAWER_BORDER_HIDDEN
    checkbox_css = ""
    if checkbox_object_name:
        checkbox_css = f"""
            QCheckBox#{checkbox_object_name} {{
                color: #F8FAFC;
                spacing: {checkbox_spacing}px;
            }}
            QCheckBox#{checkbox_object_name}::indicator {{
                width: {checkbox_size}px;
                height: {checkbox_size}px;
                border-radius: 3px;
                border: 1px solid rgba(148, 163, 184, 150);
                background-color: rgba(15, 23, 42, 200);
            }}
            QCheckBox#{checkbox_object_name}::indicator:checked {{
                border-color: #38BDF8;
                background-color: #38BDF8;
            }}
        """
    return f"""
        QFrame#{frame_object_name} {{
            background-color: {F9_DRAWER_BG};
            border: 1px solid {border_col};
            border-radius: {drawer_radius}px;
        }}
        QLabel#unlockBadge {{
            color: #0B1220;
            background-color: #38BDF8;
            border-radius: {badge_radius}px;
            padding: 1px {badge_pad_x}px;
        }}
        QPushButton#scaleBtn {{
            color: #F8FAFC;
            background-color: rgba(56, 189, 248, 35);
            border: 1px solid rgba(56, 189, 248, 130);
            border-radius: {badge_radius}px;
            padding: 0px;
        }}
        QPushButton#scaleBtn:hover {{
            background-color: rgba(56, 189, 248, 75);
        }}
        QPushButton#scaleBtn:disabled {{
            color: #64748B;
            background-color: rgba(255, 255, 255, 10);
            border-color: rgba(255, 255, 255, 20);
        }}
        QPushButton#scaleValueBtn {{
            color: #38BDF8;
            background-color: rgba(15, 23, 42, 180);
            border: 1px solid rgba(56, 189, 248, 110);
            border-radius: {badge_radius}px;
            padding: 0px {scale_val_pad_x}px;
        }}
        QPushButton#scaleValueBtn:hover {{
            background-color: rgba(56, 189, 248, 45);
            color: #F8FAFC;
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
        {checkbox_css}
    """


def compute_overlay_f9_placement(
    *,
    card_x: int,
    card_y: int,
    card_w: int,
    card_h: int,
    menu_h: int,
    gap: int,
    screen_geo: QRect,
    locked: bool,
    snap_px: int = 0,
) -> tuple[int, int, str, int, int]:
    """Compute `(clamped_card_x, clamped_card_y, dock, win_x, win_y)` for any overlay.

    - `(card_x, card_y)` ALWAYS refers to the real overlay surface (never the F9 menu),
      so overlays can snap 0px flush to ALL four screen edges and never shift on F9 toggle.
    - When `not locked`, places the external F9 drawer below (`dock="bottom"`) by default,
      and automatically flips it above (`dock="top"`) whenever placing it below would
      overflow past the bottom of the screen (while keeping the real card anchored in place).
    """
    max_card_x = max(screen_geo.left(), screen_geo.left() + screen_geo.width() - card_w)
    max_card_y = max(screen_geo.top(), screen_geo.top() + screen_geo.height() - card_h)
    clamped_x = max(screen_geo.left(), min(card_x, max_card_x))
    clamped_y = max(screen_geo.top(), min(card_y, max_card_y))

    if snap_px > 0:
        if abs(clamped_x - max_card_x) <= snap_px:
            clamped_x = max_card_x
        elif abs(clamped_x - screen_geo.left()) <= snap_px:
            clamped_x = screen_geo.left()
        if abs(clamped_y - max_card_y) <= snap_px:
            clamped_y = max_card_y
        elif abs(clamped_y - screen_geo.top()) <= snap_px:
            clamped_y = screen_geo.top()

    if locked or menu_h <= 0:
        return clamped_x, clamped_y, "bottom", clamped_x, clamped_y

    extra_h = menu_h + max(0, gap)
    bottom_limit = screen_geo.top() + screen_geo.height()
    bottom_fits = (clamped_y + card_h + extra_h) <= bottom_limit
    top_fits = (clamped_y - extra_h) >= screen_geo.top()

    if bottom_fits or not top_fits:
        return clamped_x, clamped_y, "bottom", clamped_x, clamped_y
    return clamped_x, clamped_y, "top", clamped_x, clamped_y - extra_h


def sync_f9_drawer_dock(
    outer_layout: QVBoxLayout,
    main_widget: QWidget,
    drawer_widget: QWidget,
    current_dock: str,
    target_dock: str,
) -> str:
    """Place `drawer_widget` above (`'top'`) or below (`'bottom'`) `main_widget` in `outer_layout`."""
    normalized = "top" if target_dock == "top" else "bottom"
    if normalized == current_dock:
        return current_dock
    outer_layout.removeWidget(main_widget)
    outer_layout.removeWidget(drawer_widget)
    if normalized == "top":
        outer_layout.addWidget(drawer_widget)
        outer_layout.addWidget(main_widget)
    else:
        outer_layout.addWidget(main_widget)
        outer_layout.addWidget(drawer_widget)
    outer_layout.activate()
    return normalized


def create_eye_icon(*, visible: bool, size: int = 16) -> QIcon:
    """Render a crisp minimalist eye / crossed-eye vector icon via QPainter."""
    px = max(12, size)
    pixmap = QPixmap(px, px)
    pixmap.fill(Qt.GlobalColor.transparent)

    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    scale = px / 20.0
    painter.scale(scale, scale)

    outline_color = QColor("#38BDF8") if visible else QColor("#F43F5E")
    pupil_color = QColor("#F8FAFC") if visible else QColor("#FDA4AF")

    # Almond eye contour
    eye = QPainterPath()
    eye.moveTo(2.0, 10.0)
    eye.quadTo(10.0, 3.2, 18.0, 10.0)
    eye.quadTo(10.0, 16.8, 2.0, 10.0)

    pen = QPen(outline_color, 1.7)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawPath(eye)

    # Pupil circle
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(pupil_color)
    painter.drawEllipse(QRectF(7.6, 7.6, 4.8, 4.8))

    if not visible:
        # Crisp diagonal slash indicating overlay is hidden when locked
        slash_pen = QPen(QColor("#F43F5E"), 2.1)
        slash_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(slash_pen)
        painter.drawLine(QPointF(3.2, 16.8), QPointF(16.8, 3.2))

    painter.end()
    return QIcon(pixmap)


class OverlayEyeButton(QPushButton):
    """Compact F9 visibility toggle button reusable on every RocketStats overlay."""

    def __init__(
        self,
        *,
        visible: bool = True,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._overlay_visible = bool(visible)
        self._icon_px = 14
        self.setObjectName("eyeToggleBtn")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._refresh()

    @property
    def overlay_visible(self) -> bool:
        return self._overlay_visible

    def set_overlay_visible(self, visible: bool) -> None:
        self._overlay_visible = bool(visible)
        self._refresh()

    def set_scaled_size(self, button_size: int) -> None:
        sz = max(14, button_size)
        self.setFixedSize(sz, sz)
        self._icon_px = max(11, sz - 4)
        self.setIconSize(QSize(self._icon_px, self._icon_px))
        self._refresh()

    def _refresh(self) -> None:
        self.setIcon(create_eye_icon(visible=self._overlay_visible, size=self._icon_px))
        self.setProperty("overlayHidden", not self._overlay_visible)
        if self._overlay_visible:
            self.setToolTip("Visible en partida — clic para ocultar este overlay al fijar (F9)")
        else:
            self.setToolTip("Oculto al fijar (F9) — clic para volver a mostrar este overlay")
        style = self.style()
        if style is not None:
            style.unpolish(self)
            style.polish(self)
