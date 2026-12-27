"""Smooth, slower pixel-based wheel scrolling controller for RocketStats desktop lists & tables.

Replaces Qt's default instant 3-row item snap (`ScrollPerItem`) with:
- Pixel-level vertical scrolling (`ScrollPerPixel`)
- Fewer rows per mouse wheel notch (~1.25 rows/notch instead of 3)
- Smooth `OutCubic` animation (`~200 ms`) with seamless multi-notch momentum accumulation
- Clean boundary pass-through when a table sits inside an outer `QScrollArea`
"""

from __future__ import annotations

from PySide6.QtCore import QEasingCurve, QEvent, QObject, QVariantAnimation
from PySide6.QtGui import QWheelEvent
from PySide6.QtWidgets import QAbstractItemView, QAbstractScrollArea, QHeaderView, QTableView


class SmoothScrollController(QObject):
    """Intercepts wheel events on a scroll area viewport to animate smooth vertical scrolling."""

    def __init__(
        self,
        area: QAbstractScrollArea,
        *,
        rows_per_notch: float = 1.25,
        duration_ms: int = 200,
        fallback_row_height: int = 34,
        enable_alternating_rows: bool = True,
    ) -> None:
        super().__init__(area)
        self._area = area
        self._rows_per_notch = max(0.35, float(rows_per_notch))
        self._duration_ms = max(60, int(duration_ms))
        self._fallback_row_height = max(16, int(fallback_row_height))
        self._applying_anim = False
        self._target_value: float = float(area.verticalScrollBar().value())

        if isinstance(area, QAbstractItemView):
            area.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
            if enable_alternating_rows:
                area.setAlternatingRowColors(True)

        vbar = area.verticalScrollBar()
        vbar.setSingleStep(max(10, round(self._row_height_px() * 0.5)))
        vbar.sliderPressed.connect(self._on_user_drag_start)
        vbar.rangeChanged.connect(self._on_range_changed)

        self._anim = QVariantAnimation(self)
        self._anim.setDuration(self._duration_ms)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._on_anim_value_changed)

        area.viewport().installEventFilter(self)

    @property
    def rows_per_notch(self) -> float:
        return self._rows_per_notch

    @property
    def duration_ms(self) -> int:
        return self._duration_ms

    @property
    def target_value(self) -> float:
        return self._target_value

    @property
    def is_animating(self) -> bool:
        return self._anim.state() == QVariantAnimation.State.Running

    def _row_height_px(self) -> float:
        if isinstance(self._area, QTableView):
            vh = self._area.verticalHeader()
            if vh is not None and vh.defaultSectionSize() > 0:
                return float(vh.defaultSectionSize())
        return float(self._fallback_row_height)

    def _on_user_drag_start(self) -> None:
        if self.is_animating:
            self._anim.stop()
        self._target_value = float(self._area.verticalScrollBar().value())

    def _on_range_changed(self, min_val: int, max_val: int) -> None:
        if self._target_value < min_val:
            self._target_value = float(min_val)
        elif self._target_value > max_val:
            self._target_value = float(max_val)
        if max_val <= min_val and self.is_animating:
            self._anim.stop()

    def _on_anim_value_changed(self, value: object) -> None:
        try:
            numeric = round(float(value))  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return
        self._applying_anim = True
        try:
            self._area.verticalScrollBar().setValue(numeric)
        finally:
            self._applying_anim = False

    def _handle_wheel(self, event: QWheelEvent) -> bool:
        vbar = self._area.verticalScrollBar()
        min_v = vbar.minimum()
        max_v = vbar.maximum()
        if max_v <= min_v:
            return False

        pixel_dy = event.pixelDelta().y()
        angle_dy = event.angleDelta().y()
        if pixel_dy == 0 and angle_dy == 0:
            return False

        if pixel_dy != 0:
            delta_px = float(pixel_dy) * 0.65
        else:
            notches = float(angle_dy) / 120.0
            delta_px = notches * self._row_height_px() * self._rows_per_notch

        anchor = self._target_value if self.is_animating else float(vbar.value())

        # At the very top scrolling up or very bottom scrolling down -> let parent scroll area handle it
        if delta_px > 0 and anchor <= min_v + 0.5:
            return False
        if delta_px < 0 and anchor >= max_v - 0.5:
            return False

        new_target = max(float(min_v), min(float(max_v), anchor - delta_px))
        if abs(new_target - float(vbar.value())) < 0.5 and not self.is_animating:
            return False

        self._target_value = new_target
        self._anim.stop()
        self._anim.setDuration(self._duration_ms)
        self._anim.setStartValue(float(vbar.value()))
        self._anim.setEndValue(float(new_target))
        self._anim.start()
        event.accept()
        return True

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.Wheel:
            area = getattr(self, "_area", None)
            if area is not None:
                try:
                    if watched is area.viewport():
                        assert isinstance(event, QWheelEvent)
                        if self._handle_wheel(event):
                            return True
                except RuntimeError:
                    return False
        return False


def install_smooth_scroll(
    area: QAbstractScrollArea,
    *,
    rows_per_notch: float = 1.25,
    duration_ms: int = 200,
    fallback_row_height: int = 34,
    enable_alternating_rows: bool = True,
) -> SmoothScrollController:
    """Attach a `SmoothScrollController` to any `QTableWidget` or `QScrollArea`."""
    controller = SmoothScrollController(
        area,
        rows_per_notch=rows_per_notch,
        duration_ms=duration_ms,
        fallback_row_height=fallback_row_height,
        enable_alternating_rows=enable_alternating_rows,
    )
    # Keep a direct Python reference on the widget for convenience & introspection
    setattr(area, "_smooth_scroll_controller", controller)
    return controller


def configure_fast_table_headers(
    table: QTableView,
    *,
    stretch_cols: tuple[int, ...] = (),
    stretch_last: bool = False,
) -> None:
    """Configure table header without continuous `ResizeToContents` (avoids O(N^2) setItem lag)."""
    hdr = table.horizontalHeader()
    if hdr is None:
        return
    hdr.setHighlightSections(False)
    hdr.setStretchLastSection(stretch_last)
    col_count = table.model().columnCount() if table.model() is not None else 0
    stretch_set = set(stretch_cols)
    for col in range(col_count):
        mode = (
            QHeaderView.ResizeMode.Stretch
            if col in stretch_set
            else QHeaderView.ResizeMode.Interactive
        )
        hdr.setSectionResizeMode(col, mode)


def resize_table_columns_once(
    table: QTableView,
    *,
    stretch_cols: tuple[int, ...] = (),
) -> None:
    """Fit non-stretch columns in a single O(N) pass after populating rows."""
    hdr = table.horizontalHeader()
    if hdr is None:
        return
    col_count = table.model().columnCount() if table.model() is not None else 0
    stretch_set = set(stretch_cols)
    for col in range(col_count):
        if col not in stretch_set:
            table.resizeColumnToContents(col)
