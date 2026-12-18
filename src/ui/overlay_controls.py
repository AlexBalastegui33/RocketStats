"""Reusable F9 edit-mode controls shared across RocketStats overlays."""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QPushButton, QWidget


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
