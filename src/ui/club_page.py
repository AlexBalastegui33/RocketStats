"""Club page, Rocket League-style Club Color Picker, and Club Editor for RocketStats.

Pure PySide6 + QPainter (zero external dependencies):
- Rocket League 15x6 primary/secondary color palette picker with DEFAULT option & checkmark
- First-run inline Club Setup + discreet bottom "Editar club" button opening ClubEditorDialog
- Live searchable member picker over players already encountered in tracker.db + manual nickname entry
- Multi-select Lineup (Alineación) filter + Playlist filter
- 2x3 Club KPI cards, 4x2 color-coded Collective Records, and clickable Club Match History
"""

from __future__ import annotations

from datetime import datetime, timezone

from PySide6.QtCore import QPoint, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QAction,
    QColor,
    QFont,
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
    QLineEdit,
    QMenu,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from src.club_analytics import (
    DEFAULT_CLUB_PRIMARY_HEX,
    DEFAULT_CLUB_SECONDARY_HEX,
    ClubConfig,
    ClubDataset,
    ClubMatchRow,
    ClubMember,
    ClubRecord,
    build_club_dataset,
)
from src.database import TrackerDatabase
from src.models import (
    CORE_PLAYLIST_IDS,
    EXTRA_PLAYLIST_IDS,
    PLAYLISTS,
    PlayerHistorySummary,
    format_mmr_delta,
    playlist_short_name,
)
from src.stats_analytics import build_match_inspector_data, format_arena_name
from src.telemetry_database import MatchTelemetryDatabase
from src.ui.smooth_scroll import (
    configure_fast_table_headers,
    install_smooth_scroll,
    resize_table_columns_once,
)
from src.ui.stats_page import MatchDetailDialog

BG_WINDOW = "#0B0F14"
BG_CARD = "#121720"
BG_ELEVATED = "#18202B"
BG_HOVER = "#1F2A38"
BORDER_SUBTLE = "rgba(255, 255, 255, 0.06)"
BORDER_STRONG = "rgba(255, 255, 255, 0.14)"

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

# Exact 15 columns x 6 rows Rocket League in-game Club Color palette (light -> dark)
RL_CLUB_COLOR_PALETTE: tuple[tuple[str, ...], ...] = (
    (
        "#E5E5E5", "#FF8A8A", "#FFB08A", "#FFD28A", "#F0F08A",
        "#C2F08A", "#8AF08A", "#8AF0B0", "#8AE5F5", "#8AB8FF",
        "#8A90FF", "#B08AFF", "#E58AFF", "#FF8AD2", "#FF8AA8",
    ),
    (
        "#CCCCCC", "#FF6666", "#FF9466", "#FFC266", "#E5E566",
        "#A8E566", "#66E566", "#66E594", "#66D9F0", "#669EFF",
        "#6670FF", "#9466FF", "#D966FF", "#FF66C2", "#FF6688",
    ),
    (
        "#A6A6A6", "#FF3333", "#FF7033", "#FFAD33", "#D9E026",
        "#8AE026", "#33E033", "#33E07A", "#33C9F0", "#3385FF",
        "#3344FF", "#7733FF", "#CC33FF", "#FF33AD", "#FF335C",
    ),
    (
        "#737373", "#F20D0D", "#F24D0D", "#F2990D", "#CCD90D",
        "#66D90D", "#0DD90D", "#0DD966", "#0DB8E6", "#0D66F2",
        "#0D1AF2", "#5C0DF2", "#B80DF2", "#F20D99", "#E60D33",
    ),
    (
        "#4D4D4D", "#B30B0B", "#B33A0B", "#B3700B", "#99A60B",
        "#4DA60B", "#0BA60B", "#0BA64D", "#0B88AD", "#0B4DB3",
        "#0B14B3", "#440BB3", "#880BB3", "#B30B70", "#AD0B26",
    ),
    (
        "#2B2B2B", "#660808", "#662208", "#664008", "#596108",
        "#2E6108", "#086108", "#08612E", "#084F66", "#082E66",
        "#080C66", "#270866", "#4F0866", "#660840", "#660816",
    ),
)


def _fmt_local_dt(dt: datetime) -> str:
    local_dt = (
        dt.replace(tzinfo=timezone.utc).astimezone() if dt.tzinfo is None else dt.astimezone()
    )
    return f"{local_dt.day} {_MONTH_SHORT_ES[local_dt.month]} · {local_dt.strftime('%H:%M')}"


def _clear_layout(layout: QLayout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        if widget is not None:
            widget.deleteLater()
        sub = item.layout()
        if sub is not None:
            _clear_layout(sub)


def readable_accent_hex(color_hex: str, fallback: str = COLOR_ALLY) -> str:
    """Return a legible text color on dark surfaces while preserving hue."""
    qc = QColor(color_hex)
    if not qc.isValid():
        return fallback
    lum = 0.2126 * qc.redF() + 0.7152 * qc.greenF() + 0.0722 * qc.blueF()
    if lum < 0.22:
        # Lift very dark club colors (e.g. dark forest green / dark navy) so label text stays readable
        lifted = qc.lighter(195)
        if lifted.red() == qc.red() and lifted.green() == qc.green() and lifted.blue() == qc.blue():
            return "#CBD5E1"
        return lifted.name().upper()
    return qc.name().upper()


def color_rgba_css(color_hex: str, alpha: float) -> str:
    qc = QColor(color_hex)
    if not qc.isValid():
        qc = QColor(COLOR_ALLY)
    a = max(0, min(255, round(alpha * 255)))
    return f"rgba({qc.red()}, {qc.green()}, {qc.blue()}, {a})"


# ---- 1. Rocket League 15x6 Club Color Picker ----
class _SwatchTile(QWidget):
    """Single color swatch cell inside the Rocket League 15x6 color grid."""

    clicked = Signal(str)

    def __init__(self, color_hex: str, *, selected: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._color_hex = color_hex.upper()
        self._selected = selected
        self._hovered = False
        self.setFixedSize(24, 24)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(self._color_hex)

    def set_selected(self, selected: bool) -> None:
        if self._selected != selected:
            self._selected = selected
            self.update()

    def enterEvent(self, event: object) -> None:
        del event
        self._hovered = True
        self.update()

    def leaveEvent(self, event: object) -> None:
        del event
        self._hovered = False
        self.update()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self._color_hex)
            event.accept()
            return
        super().mousePressEvent(event)

    def paintEvent(self, event: QPaintEvent) -> None:
        del event
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        r = QRectF(1.0, 1.0, self.width() - 2.0, self.height() - 2.0)

        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(self._color_hex))
        if self._selected:
            p.drawRoundedRect(r, 4.0, 4.0)
            # Crisp white selection frame (matching RL screenshot)
            p.setPen(QPen(QColor("#FFFFFF"), 2.2))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(r.adjusted(0.8, 0.8, -0.8, -0.8), 3.5, 3.5)
            # Crisp checkmark centered inside swatch (auto contrast)
            qc = QColor(self._color_hex)
            lum = 0.2126 * qc.redF() + 0.7152 * qc.greenF() + 0.0722 * qc.blueF()
            check_col = QColor("#0B0F14") if lum > 0.62 else QColor("#FFFFFF")
            pen = QPen(check_col, 2.3)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            p.setPen(pen)
            path = QPainterPath()
            path.moveTo(self.width() * 0.28, self.height() * 0.53)
            path.lineTo(self.width() * 0.44, self.height() * 0.69)
            path.lineTo(self.width() * 0.73, self.height() * 0.34)
            p.drawPath(path)
        else:
            p.drawRect(r)
            if self._hovered:
                p.setPen(QPen(QColor("#E6EDF3"), 1.6))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawRect(r.adjusted(0.5, 0.5, -0.5, -0.5))


class _RLColorPalettePopup(QFrame):
    """Popup panel mimicking Rocket League's Club Primary/Accent Color selector."""

    color_selected = Signal(str)

    def __init__(self, current_color: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        self._current = current_color.strip().upper()
        self._tiles: list[_SwatchTile] = []

        self.setObjectName("rlColorPopup")
        self.setStyleSheet(
            """
            QFrame#rlColorPopup {
                background-color: #141922;
                border: 1px solid rgba(255, 255, 255, 0.20);
                border-radius: 8px;
            }
            QPushButton#rlDefaultBtn {
                background-color: transparent;
                color: #CBD5E1;
                border: 1px solid transparent;
                border-radius: 5px;
                padding: 4px 8px;
                font-size: 9pt;
                font-weight: 600;
                letter-spacing: 0.9px;
                text-align: left;
            }
            QPushButton#rlDefaultBtn:hover {
                background-color: rgba(255, 255, 255, 0.08);
                color: #FFFFFF;
            }
            QPushButton#rlDefaultBtn[isDefault="true"] {
                border-color: rgba(96, 165, 250, 0.55);
                background-color: rgba(96, 165, 250, 0.14);
                color: #FFFFFF;
            }
            """
        )

        v = QVBoxLayout(self)
        v.setContentsMargins(8, 8, 8, 8)
        v.setSpacing(6)

        self._default_btn = QPushButton("✕   DEFAULT", self)
        self._default_btn.setObjectName("rlDefaultBtn")
        self._default_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._default_btn.setProperty("isDefault", "true" if not self._current else "false")
        self._default_btn.clicked.connect(lambda _c=False: self._pick(""))
        v.addWidget(self._default_btn)

        grid_frame = QFrame(self)
        grid_frame.setStyleSheet("background-color: #0B0F14; border: 1px solid #0B0F14;")
        grid = QGridLayout(grid_frame)
        grid.setContentsMargins(1, 1, 1, 1)
        grid.setSpacing(1)

        for r_idx, row in enumerate(RL_CLUB_COLOR_PALETTE):
            for c_idx, hex_col in enumerate(row):
                tile = _SwatchTile(hex_col, selected=(hex_col.upper() == self._current), parent=grid_frame)
                tile.clicked.connect(self._pick)
                grid.addWidget(tile, r_idx, c_idx)
                self._tiles.append(tile)
        v.addWidget(grid_frame)

    def _pick(self, color_hex: str) -> None:
        self._current = color_hex.strip().upper()
        self.color_selected.emit(self._current)
        self.close()


class RLColorPickerButton(QWidget):
    """Rocket League-style labeled color bar that opens the 15x6 swatch popup."""

    color_changed = Signal(str)

    def __init__(
        self,
        label: str,
        *,
        initial_color: str = "",
        default_preview_hex: str = DEFAULT_CLUB_PRIMARY_HEX,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._color_hex = initial_color.strip().upper()
        self._default_preview_hex = default_preview_hex
        self._popup: _RLColorPalettePopup | None = None

        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(5)

        lbl = QLabel(label, self)
        lbl.setStyleSheet(
            f"color: {TEXT_SECONDARY}; font-size: 7.8pt; font-weight: 700; letter-spacing: 0.9px;"
        )
        v.addWidget(lbl)

        self._bar_btn = QPushButton(self)
        self._bar_btn.setFixedHeight(34)
        self._bar_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._bar_btn.clicked.connect(self._open_popup)
        v.addWidget(self._bar_btn)

        self._refresh_bar_style()

    @property
    def color_hex(self) -> str:
        return self._color_hex

    def set_color(self, color_hex: str, *, emit: bool = False) -> None:
        cleaned = color_hex.strip().upper()
        if cleaned == self._color_hex:
            return
        self._color_hex = cleaned
        self._refresh_bar_style()
        if emit:
            self.color_changed.emit(self._color_hex)

    def _refresh_bar_style(self) -> None:
        if self._color_hex:
            qc = QColor(self._color_hex)
            lum = 0.2126 * qc.redF() + 0.7152 * qc.greenF() + 0.0722 * qc.blueF()
            txt_col = "#0B0F14" if lum > 0.62 else "#F8FAFC"
            self._bar_btn.setText(self._color_hex)
            self._bar_btn.setStyleSheet(
                f"""
                QPushButton {{
                    background-color: {self._color_hex};
                    color: {txt_col};
                    border: 2px solid rgba(96, 165, 250, 0.55);
                    border-radius: 7px;
                    font-family: "Cascadia Mono";
                    font-size: 8.4pt;
                    font-weight: 700;
                }}
                QPushButton:hover {{
                    border: 2px solid #38BDF8;
                }}
                """
            )
        else:
            self._bar_btn.setText("DEFAULT")
            self._bar_btn.setStyleSheet(
                f"""
                QPushButton {{
                    background-color: {BG_ELEVATED};
                    color: {TEXT_SECONDARY};
                    border: 2px solid rgba(255, 255, 255, 0.14);
                    border-radius: 7px;
                    font-family: "Cascadia Mono";
                    font-size: 8.4pt;
                    font-weight: 700;
                    letter-spacing: 0.7px;
                }}
                QPushButton:hover {{
                    border: 2px solid {self._default_preview_hex};
                    color: {TEXT_PRIMARY};
                }}
                """
            )

    def _open_popup(self) -> None:
        popup = _RLColorPalettePopup(self._color_hex, parent=self)
        popup.color_selected.connect(lambda c: self.set_color(c, emit=True))
        self._popup = popup
        pos = self._bar_btn.mapToGlobal(QPoint(0, self._bar_btn.height() + 4))
        popup.adjustSize()
        screen = self.screen()
        if screen is not None:
            geo = screen.availableGeometry()
            x = min(pos.x(), geo.right() - popup.width() - 8)
            y = pos.y()
            if y + popup.height() > geo.bottom() - 8:
                y = self._bar_btn.mapToGlobal(QPoint(0, -popup.height() - 4)).y()
            pos = QPoint(max(geo.left() + 8, x), max(geo.top() + 8, y))
        popup.move(pos)
        popup.show()


# ---- 2. Club Configuration Form & Edit Dialog ----
class _ClubConfigForm(QWidget):
    """Reusable club configuration form (inline onboarding & modal Edit dialog)."""

    saved = Signal(object)  # emits ClubConfig
    cancelled = Signal()

    def __init__(
        self,
        db: TrackerDatabase,
        initial_club: ClubConfig,
        *,
        show_cancel: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._db = db
        self._members: list[ClubMember] = list(initial_club.members)
        self._all_players: list[PlayerHistorySummary] = []
        self._search_debounce = QTimer(self)
        self._search_debounce.setSingleShot(True)
        self._search_debounce.setInterval(130)
        self._search_debounce.timeout.connect(self._render_candidates)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(12)

        # Live club banner preview
        self._preview_banner = QFrame(self)
        self._preview_banner.setObjectName("clubPreviewBanner")
        pv_lay = QHBoxLayout(self._preview_banner)
        pv_lay.setContentsMargins(16, 12, 16, 12)
        pv_lay.setSpacing(12)

        self._preview_dot = QFrame(self._preview_banner)
        self._preview_dot.setFixedSize(12, 34)
        pv_lay.addWidget(self._preview_dot)

        pv_txt = QVBoxLayout()
        pv_txt.setSpacing(2)
        self._preview_name_lbl = QLabel("", self._preview_banner)
        self._preview_name_lbl.setStyleSheet(
            f"color: {TEXT_PRIMARY}; font-size: 13pt; font-weight: 700; border: none;"
        )
        pv_txt.addWidget(self._preview_name_lbl)
        self._preview_sub_lbl = QLabel("", self._preview_banner)
        self._preview_sub_lbl.setStyleSheet(
            f"color: {TEXT_SECONDARY}; font-size: 8.3pt; border: none;"
        )
        pv_txt.addWidget(self._preview_sub_lbl)
        pv_lay.addLayout(pv_txt, 1)

        self._preview_sec_badge = QLabel("COLOR SECUNDARIO", self._preview_banner)
        pv_lay.addWidget(self._preview_sec_badge)
        root.addWidget(self._preview_banner)

        # Club Name
        name_lbl = QLabel("NOMBRE DEL CLUB", self)
        name_lbl.setObjectName("cardEyebrow")
        root.addWidget(name_lbl)

        self._name_edit = QLineEdit(self)
        self._name_edit.setObjectName("searchInput")
        self._name_edit.setPlaceholderText("Ej: Los Turbofrikis")
        self._name_edit.setMaxLength(36)
        self._name_edit.setText(initial_club.name)
        self._name_edit.textChanged.connect(lambda _t: self._update_preview())
        root.addWidget(self._name_edit)

        # Primary & Secondary RL Color Pickers
        colors_row = QHBoxLayout()
        colors_row.setSpacing(12)
        self._primary_picker = RLColorPickerButton(
            "COLOR PRINCIPAL",
            initial_color=initial_club.primary_color,
            default_preview_hex=DEFAULT_CLUB_PRIMARY_HEX,
            parent=self,
        )
        self._primary_picker.color_changed.connect(lambda _c: self._update_preview())
        self._secondary_picker = RLColorPickerButton(
            "COLOR SECUNDARIO",
            initial_color=initial_club.secondary_color,
            default_preview_hex=DEFAULT_CLUB_SECONDARY_HEX,
            parent=self,
        )
        self._secondary_picker.color_changed.connect(lambda _c: self._update_preview())
        colors_row.addWidget(self._primary_picker, 1)
        colors_row.addWidget(self._secondary_picker, 1)
        root.addLayout(colors_row)

        # Selected Club Members chips
        mem_hdr = QHBoxLayout()
        mem_lbl = QLabel("INTEGRANTES DEL CLUB", self)
        mem_lbl.setObjectName("cardEyebrow")
        mem_hdr.addWidget(mem_lbl)
        mem_hdr.addStretch(1)
        self._mem_count_lbl = QLabel("", self)
        self._mem_count_lbl.setObjectName("mutedCaption")
        mem_hdr.addWidget(self._mem_count_lbl)
        root.addLayout(mem_hdr)

        self._chips_wrap = QFrame(self)
        self._chips_wrap.setStyleSheet(
            f"background-color: {BG_ELEVATED}; border: 1px solid {BORDER_SUBTLE}; border-radius: 8px;"
        )
        self._chips_grid = QGridLayout(self._chips_wrap)
        self._chips_grid.setContentsMargins(10, 8, 10, 8)
        self._chips_grid.setSpacing(6)
        root.addWidget(self._chips_wrap)

        # Searchable Player Picker + Manual Nickname add
        search_row = QHBoxLayout()
        search_row.setSpacing(8)
        self._search_edit = QLineEdit(self)
        self._search_edit.setObjectName("searchInput")
        self._search_edit.setPlaceholderText(
            "Buscar jugador encontrado en partidas o escribir nickname..."
        )
        self._search_edit.setClearButtonEnabled(True)
        self._search_edit.textChanged.connect(lambda _t: self._search_debounce.start())
        self._search_edit.returnPressed.connect(self._on_add_manual_clicked)
        search_row.addWidget(self._search_edit, 1)

        self._add_manual_btn = QPushButton("+ Añadir por nickname", self)
        self._add_manual_btn.setObjectName("ghostBtn")
        self._add_manual_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._add_manual_btn.clicked.connect(self._on_add_manual_clicked)
        search_row.addWidget(self._add_manual_btn)
        root.addLayout(search_row)

        # Candidates table (known players from tracker.db, teammates prioritized)
        self._cand_table = QTableWidget(0, 4, self)
        self._cand_table.setObjectName("matchesTable")
        self._cand_table.setHorizontalHeaderLabels(["Jugador", "Plataforma", "Historial", "Acción"])
        self._cand_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._cand_table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self._cand_table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._cand_table.setShowGrid(False)
        self._cand_table.setWordWrap(False)
        self._cand_table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._cand_table.verticalHeader().setVisible(False)
        self._cand_table.verticalHeader().setDefaultSectionSize(34)
        self._cand_table.setMinimumHeight(180)
        self._cand_table.setMaximumHeight(230)

        configure_fast_table_headers(
            self._cand_table,
            stretch_cols=(0,),
            stretch_last=False,
        )
        install_smooth_scroll(self._cand_table, rows_per_notch=1.25, duration_ms=200)
        root.addWidget(self._cand_table)

        self._cand_empty_lbl = QLabel(
            "No hay jugadores coincidentes en tu historial. Escribe su nickname arriba y pulsa «+ Añadir por nickname».",
            self,
        )
        self._cand_empty_lbl.setObjectName("mutedCaption")
        self._cand_empty_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._cand_empty_lbl.setWordWrap(True)
        self._cand_empty_lbl.setVisible(False)
        root.addWidget(self._cand_empty_lbl)

        # Footer action buttons
        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        rule_hint = QLabel(
            "Cuentan como partidos de club aquellos en los que todos tus compañeros pertenecen al club.",
            self,
        )
        rule_hint.setObjectName("mutedCaption")
        rule_hint.setWordWrap(True)
        btn_row.addWidget(rule_hint, 1)

        if show_cancel:
            cancel_btn = QPushButton("Cancelar", self)
            cancel_btn.setObjectName("ghostBtn")
            cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            cancel_btn.clicked.connect(self.cancelled.emit)
            btn_row.addWidget(cancel_btn)

        self._save_btn = QPushButton("Guardar club", self)
        self._save_btn.setObjectName("primaryActionBtn")
        self._save_btn.setFixedHeight(34)
        self._save_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._save_btn.clicked.connect(self._on_save_clicked)
        btn_row.addWidget(self._save_btn)
        root.addLayout(btn_row)

        self.reload_candidates()
        self._render_chips()
        self._update_preview()

    def reload_candidates(self) -> None:
        all_players = self._db.get_all_players_h2h_summary()
        # Prioritize players you've teamed with before!
        all_players.sort(
            key=lambda p: (-p.mate_total, -p.total_encounters, p.last_nickname.lower())
        )
        self._all_players = all_players
        self._render_candidates()

    def _member_keys(self) -> set[str]:
        return {m.key for m in self._members}

    def _is_summary_in_club(self, summary: PlayerHistorySummary) -> bool:
        keys = self._member_keys()
        if f"id:{summary.player_id.strip().lower()}" in keys:
            return True
        low = summary.last_nickname.strip().lower()
        return any(m.nickname.strip().lower() == low for m in self._members)

    def add_member(self, member: ClubMember) -> None:
        # Avoid duplicates by player_id or nickname
        low_nick = member.nickname.strip().lower()
        for idx, existing in enumerate(self._members):
            if existing.key == member.key or (
                low_nick and existing.nickname.strip().lower() == low_nick
            ):
                # Upgrade manual nickname entry with discovered player_id/platform
                if not existing.player_id and member.player_id:
                    self._members[idx] = member
                    self._render_chips()
                    self._render_candidates()
                    self._update_preview()
                return
        self._members.append(member)
        self._render_chips()
        self._render_candidates()
        self._update_preview()

    def remove_member(self, member_key: str) -> None:
        self._members = [m for m in self._members if m.key != member_key]
        self._render_chips()
        self._render_candidates()
        self._update_preview()

    def _toggle_summary_member(self, summary: PlayerHistorySummary) -> None:
        if self._is_summary_in_club(summary):
            low = summary.last_nickname.strip().lower()
            pid_low = summary.player_id.strip().lower()
            self._members = [
                m
                for m in self._members
                if m.player_id.strip().lower() != pid_low
                and m.nickname.strip().lower() != low
            ]
            self._render_chips()
            self._render_candidates()
            self._update_preview()
            return
        self.add_member(
            ClubMember(
                player_id=summary.player_id,
                nickname=summary.last_nickname,
                platform=summary.platform,
            )
        )

    def _on_add_manual_clicked(self) -> None:
        raw = self._search_edit.text().strip()
        if not raw:
            return
        # If exact nickname exists in known players, link its player_id automatically!
        low = raw.lower()
        for p in self._all_players:
            if p.last_nickname.strip().lower() == low or any(
                prev.lower() == low for prev in p.previous_nicknames
            ):
                self.add_member(
                    ClubMember(
                        player_id=p.player_id,
                        nickname=p.last_nickname,
                        platform=p.platform,
                    )
                )
                self._search_edit.clear()
                return
        self.add_member(ClubMember(player_id="", nickname=raw, platform=""))
        self._search_edit.clear()

    def _render_chips(self) -> None:
        _clear_layout(self._chips_grid)
        count = len(self._members)
        self._mem_count_lbl.setText(
            f"{count} {'miembro' if count == 1 else 'miembros'} (+ tú)"
        )
        if not self._members:
            empty = QLabel(
                "Aún no has añadido integrantes. Selecciona compañeros abajo o escribe su nickname.",
                self._chips_wrap,
            )
            empty.setObjectName("mutedCaption")
            self._chips_grid.addWidget(empty, 0, 0)
            return

        cols = 4
        for idx, member in enumerate(self._members):
            chip = QFrame(self._chips_wrap)
            chip.setStyleSheet(
                f"background-color: {BG_CARD}; border: 1px solid {BORDER_STRONG}; border-radius: 7px;"
            )
            ch = QHBoxLayout(chip)
            ch.setContentsMargins(9, 4, 6, 4)
            ch.setSpacing(6)
            lbl = QLabel(member.display_name, chip)
            lbl.setStyleSheet(
                f"color: {TEXT_PRIMARY}; font-size: 8.5pt; font-weight: 600; border: none;"
            )
            ch.addWidget(lbl)
            if member.platform:
                pl = QLabel(member.platform, chip)
                pl.setStyleSheet(
                    f"color: {TEXT_MUTED}; font-family: 'Cascadia Mono'; font-size: 7.2pt; border: none;"
                )
                ch.addWidget(pl)
            rm_btn = QPushButton("✕", chip)
            rm_btn.setFixedSize(18, 18)
            rm_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            rm_btn.setStyleSheet(
                f"""
                QPushButton {{
                    background-color: transparent;
                    color: {TEXT_MUTED};
                    border: none;
                    border-radius: 4px;
                    font-size: 8pt;
                    font-weight: 700;
                }}
                QPushButton:hover {{
                    background-color: rgba(248, 113, 113, 0.22);
                    color: {COLOR_NEG};
                }}
                """
            )
            rm_btn.clicked.connect(lambda _c=False, k=member.key: self.remove_member(k))
            ch.addWidget(rm_btn)
            self._chips_grid.addWidget(chip, idx // cols, idx % cols)

    def _render_candidates(self) -> None:
        query = self._search_edit.text().strip().lower()
        if query:
            filtered = [
                p
                for p in self._all_players
                if query in p.last_nickname.lower()
                or query in p.player_id.lower()
                or any(query in prev.lower() for prev in p.previous_nicknames)
            ]
        else:
            filtered = self._all_players

        visible = filtered[:40]
        self._cand_table.setUpdatesEnabled(False)
        try:
            self._cand_table.setVisible(bool(visible))
            self._cand_empty_lbl.setVisible(not visible)
            self._cand_table.setRowCount(len(visible))

            name_font = QFont("Segoe UI", 8.8, QFont.Weight.DemiBold)
            mono = QFont("Cascadia Mono", 8.0)

            for r_idx, p in enumerate(visible):
                in_club = self._is_summary_in_club(p)
                n_item = QTableWidgetItem(p.last_nickname)
                n_item.setFont(name_font)
                n_item.setForeground(QColor(TEXT_PRIMARY))
                self._cand_table.setItem(r_idx, 0, n_item)

                pl_item = QTableWidgetItem(p.platform or "—")
                pl_item.setFont(mono)
                pl_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                pl_item.setForeground(QColor(TEXT_MUTED))
                self._cand_table.setItem(r_idx, 1, pl_item)

                if p.mate_total > 0:
                    hist_txt = f"{p.mate_total}x comp. ({p.mate_wins}W-{p.mate_losses}L)"
                    hist_col = COLOR_ALLY
                else:
                    hist_txt = f"{p.opp_total}x rival ({p.opp_wins}W-{p.opp_losses}L)"
                    hist_col = TEXT_SECONDARY
                h_item = QTableWidgetItem(hist_txt)
                h_item.setFont(mono)
                h_item.setForeground(QColor(hist_col))
                self._cand_table.setItem(r_idx, 2, h_item)

                act_btn = QPushButton("✓ En el club" if in_club else "+ Añadir", self._cand_table)
                act_btn.setCursor(Qt.CursorShape.PointingHandCursor)
                act_btn.setFixedHeight(24)
                if in_club:
                    act_btn.setStyleSheet(
                        f"""
                        QPushButton {{
                            background-color: rgba(52, 211, 153, 0.16);
                            color: {COLOR_POS};
                            border: 1px solid rgba(52, 211, 153, 0.45);
                            border-radius: 5px;
                            padding: 0px 10px;
                            font-size: 7.8pt;
                            font-weight: 600;
                        }}
                        QPushButton:hover {{
                            background-color: rgba(248, 113, 113, 0.16);
                            color: {COLOR_NEG};
                            border-color: rgba(248, 113, 113, 0.45);
                        }}
                        """
                    )
                else:
                    act_btn.setStyleSheet(
                        f"""
                        QPushButton {{
                            background-color: {BG_ELEVATED};
                            color: {TEXT_PRIMARY};
                            border: 1px solid {BORDER_STRONG};
                            border-radius: 5px;
                            padding: 0px 10px;
                            font-size: 7.8pt;
                            font-weight: 600;
                        }}
                        QPushButton:hover {{
                            background-color: rgba(96, 165, 250, 0.18);
                            color: {ACCENT_BLUE};
                            border-color: rgba(96, 165, 250, 0.55);
                        }}
                        """
                    )
                act_btn.clicked.connect(lambda _c=False, summary=p: self._toggle_summary_member(summary))
                self._cand_table.setCellWidget(r_idx, 3, act_btn)
            if visible:
                resize_table_columns_once(self._cand_table, stretch_cols=(0,))
        finally:
            self._cand_table.setUpdatesEnabled(True)

    def _update_preview(self) -> None:
        name = self._name_edit.text().strip() or "Nombre de tu Club"
        pri = self._primary_picker.color_hex or DEFAULT_CLUB_PRIMARY_HEX
        sec = self._secondary_picker.color_hex or DEFAULT_CLUB_SECONDARY_HEX
        sec_text = readable_accent_hex(sec, DEFAULT_CLUB_SECONDARY_HEX)

        self._preview_banner.setStyleSheet(
            f"""
            QFrame#clubPreviewBanner {{
                background-color: {color_rgba_css(pri, 0.12)};
                border: 1px solid {color_rgba_css(pri, 0.35)};
                border-left: 4px solid {pri};
                border-radius: 10px;
            }}
            """
        )
        self._preview_dot.setStyleSheet(
            f"background-color: {pri}; border: 2px solid {sec}; border-radius: 4px;"
        )
        self._preview_name_lbl.setText(name)
        m_names = ", ".join(m.display_name for m in self._members[:5])
        if len(self._members) > 5:
            m_names += f" +{len(self._members) - 5}"
        self._preview_sub_lbl.setText(
            f"Integrantes: Tú, {m_names}" if self._members else "Añade los integrantes de tu club"
        )
        self._preview_sec_badge.setText(
            f"SECUNDARIO · {self._secondary_picker.color_hex or 'DEFAULT'}"
        )
        self._preview_sec_badge.setStyleSheet(
            f"""
            color: {sec_text};
            background-color: {color_rgba_css(sec, 0.14)};
            border: 1px solid {color_rgba_css(sec, 0.42)};
            border-radius: 6px;
            padding: 3px 8px;
            font-family: "Cascadia Mono";
            font-size: 7.4pt;
            font-weight: 700;
            """
        )

    def build_club_config(self) -> ClubConfig:
        return ClubConfig(
            name=self._name_edit.text().strip(),
            primary_color=self._primary_picker.color_hex,
            secondary_color=self._secondary_picker.color_hex,
            members=tuple(self._members),
        )

    def _on_save_clicked(self) -> None:
        self.saved.emit(self.build_club_config())


class ClubEditorDialog(QDialog):
    """Modal dialog opened from the discreet 'Editar club' button at the bottom of ClubPage."""

    def __init__(
        self,
        db: TrackerDatabase,
        club: ClubConfig,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Editar configuración del club")
        self.setMinimumSize(680, 580)
        self.resize(720, 620)
        self._result_club: ClubConfig | None = None

        self.setStyleSheet(
            f"""
            QDialog {{
                background-color: {BG_WINDOW};
                color: {TEXT_PRIMARY};
                font-family: "Segoe UI";
            }}
            QLabel#cardEyebrow {{
                font-size: 7.5pt;
                font-weight: 700;
                letter-spacing: 0.8px;
                color: {TEXT_MUTED};
            }}
            QLabel#mutedCaption {{
                font-size: 8.4pt;
                color: {TEXT_MUTED};
            }}
            QLineEdit#searchInput {{
                background-color: {BG_ELEVATED};
                color: {TEXT_PRIMARY};
                border: 1px solid {BORDER_SUBTLE};
                border-radius: 7px;
                padding: 6px 10px;
                font-size: 8.8pt;
            }}
            QLineEdit#searchInput:focus {{
                border-color: rgba(96, 165, 250, 0.55);
            }}
            QPushButton#ghostBtn {{
                background-color: {BG_CARD};
                color: {TEXT_SECONDARY};
                border: 1px solid {BORDER_SUBTLE};
                border-radius: 7px;
                padding: 6px 12px;
                font-size: 8.5pt;
                font-weight: 600;
            }}
            QPushButton#ghostBtn:hover {{
                background-color: {BG_ELEVATED};
                color: {TEXT_PRIMARY};
                border-color: {BORDER_STRONG};
            }}
            QPushButton#primaryActionBtn {{
                background-color: rgba(96, 165, 250, 0.18);
                color: {ACCENT_BLUE};
                border: 1px solid rgba(96, 165, 250, 0.45);
                border-radius: 7px;
                padding: 0px 16px;
                font-size: 8.8pt;
                font-weight: 600;
            }}
            QPushButton#primaryActionBtn:hover {{
                background-color: rgba(96, 165, 250, 0.28);
                color: {TEXT_PRIMARY};
            }}
            QTableWidget#matchesTable {{
                background-color: {BG_CARD};
                color: {TEXT_PRIMARY};
                border: 1px solid {BORDER_SUBTLE};
                border-radius: 8px;
                gridline-color: transparent;
            }}
            QHeaderView::section {{
                background-color: {BG_CARD};
                color: {TEXT_MUTED};
                border: none;
                border-bottom: 1px solid {BORDER_SUBTLE};
                padding: 5px 8px;
                font-size: 7.5pt;
                font-weight: 700;
                text-transform: uppercase;
            }}
            """
        )

        v = QVBoxLayout(self)
        v.setContentsMargins(18, 16, 18, 16)
        v.setSpacing(10)

        self._form = _ClubConfigForm(db, club, show_cancel=True, parent=self)
        self._form.saved.connect(self._on_saved)
        self._form.cancelled.connect(self.reject)
        v.addWidget(self._form, 1)

    @property
    def result_club(self) -> ClubConfig | None:
        return self._result_club

    def _on_saved(self, club_cfg: object) -> None:
        if isinstance(club_cfg, ClubConfig):
            self._result_club = club_cfg
        self.accept()


# ---- 3. Clickable Collective Record Card ----
class _ClickableClubRecordCard(QFrame):
    clicked = Signal(str)

    def __init__(self, record: ClubRecord, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._match_guid = record.match_guid if record.has_telemetry else None
        self.setObjectName("clubRecordCard")
        clickable = bool(self._match_guid)
        if clickable:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            self.setToolTip("Clic para inspeccionar este partido")

        self.setStyleSheet(
            f"""
            QFrame#clubRecordCard {{
                background-color: {BG_ELEVATED};
                border: 1px solid {BORDER_SUBTLE};
                border-top: 2px solid {record.color_hex};
                border-radius: 9px;
            }}
            QFrame#clubRecordCard:hover {{
                background-color: {BG_HOVER if clickable else BG_ELEVATED};
                border-color: {BORDER_STRONG if clickable else BORDER_SUBTLE};
                border-top: 2px solid {record.color_hex};
            }}
            """
        )
        v = QVBoxLayout(self)
        v.setContentsMargins(12, 10, 12, 10)
        v.setSpacing(3)

        t_lbl = QLabel(record.title.upper(), self)
        t_lbl.setStyleSheet(
            f"color: {TEXT_MUTED}; font-size: 7.2pt; font-weight: 700; letter-spacing: 0.7px; border: none;"
        )
        v.addWidget(t_lbl)

        val_lbl = QLabel(record.value_text, self)
        val_lbl.setStyleSheet(
            f"color: {record.color_hex}; font-family: 'Cascadia Mono'; font-size: 13pt; font-weight: 700; border: none;"
        )
        v.addWidget(val_lbl)

        det_lbl = QLabel(record.detail_text, self)
        det_lbl.setStyleSheet(
            f"color: {TEXT_SECONDARY}; font-size: 7.7pt; border: none;"
        )
        v.addWidget(det_lbl)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._match_guid:
            self.clicked.emit(self._match_guid)
            event.accept()
            return
        super().mousePressEvent(event)


# ---- 4. Main Club Page Widget ----
class ClubPageWidget(QWidget):
    """Scrollable Club analytics page for DashboardWindow (page index 4)."""

    club_config_changed = Signal(object)  # emits ClubConfig

    def __init__(
        self,
        db: TrackerDatabase,
        telemetry_db: MatchTelemetryDatabase | None,
        club_config: ClubConfig | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._db = db
        self._telemetry_db = telemetry_db
        self._club: ClubConfig = club_config if club_config is not None else ClubConfig()
        self._playlist_filter: int | None = None
        self._selected_member_keys: set[str] = set()
        self._exact_lineup: bool = False
        self._dataset: ClubDataset | None = None
        self._pl_buttons: dict[int | None, QPushButton] = {}
        self._extra_pl_actions: dict[int, QAction] = {}
        self._setup_form: _ClubConfigForm | None = None

        self._build_ui()
        self.refresh_data()

    @property
    def club_config(self) -> ClubConfig:
        return self._club

    def set_club_config(self, club: ClubConfig, *, emit: bool = False) -> None:
        self._club = club
        # Drop selected lineup keys that no longer belong to the club
        valid_keys = {m.key for m in self._club.members}
        self._selected_member_keys &= valid_keys
        self.refresh_data()
        if emit:
            self.club_config_changed.emit(self._club)

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        install_smooth_scroll(
            scroll,
            rows_per_notch=2.0,
            duration_ms=190,
            fallback_row_height=34,
            enable_alternating_rows=False,
        )
        outer.addWidget(scroll, 1)

        content = QWidget(scroll)
        content.setObjectName("dashContent")
        scroll.setWidget(content)

        self._content_v = QVBoxLayout(content)
        self._content_v.setContentsMargins(0, 0, 6, 14)
        self._content_v.setSpacing(12)

        # ---- Setup View (shown only when club is not configured yet) ----
        self._setup_card = QFrame(content)
        self._setup_card.setObjectName("dashCard")
        sc_v = QVBoxLayout(self._setup_card)
        sc_v.setContentsMargins(20, 18, 20, 18)
        sc_v.setSpacing(10)

        sc_title = QLabel("Configura tu Club", self._setup_card)
        sc_title.setObjectName("settingsPageTitle")
        sc_v.addWidget(sc_title)

        sc_sub = QLabel(
            "Define el nombre, los colores (principal y secundario) y los integrantes de tu club. "
            "Solo tendrás que hacerlo una vez; después podrás editarlo cuando quieras desde el botón al final de la página.",
            self._setup_card,
        )
        sc_sub.setObjectName("mutedCaption")
        sc_sub.setWordWrap(True)
        sc_v.addWidget(sc_sub)

        self._setup_form_box = QVBoxLayout()
        self._setup_form_box.setContentsMargins(0, 4, 0, 0)
        sc_v.addLayout(self._setup_form_box)
        self._content_v.addWidget(self._setup_card)

        # ---- Configured Club View ----
        self._club_wrap = QWidget(content)
        cw = QVBoxLayout(self._club_wrap)
        cw.setContentsMargins(0, 0, 0, 0)
        cw.setSpacing(12)

        # Row 0: Club Hero Banner + Playlist Filter
        self._hero_card = QFrame(self._club_wrap)
        self._hero_card.setObjectName("clubHeroCard")
        hero_h = QHBoxLayout(self._hero_card)
        hero_h.setContentsMargins(18, 14, 16, 14)
        hero_h.setSpacing(14)

        self._hero_swatch = QFrame(self._hero_card)
        self._hero_swatch.setFixedSize(12, 42)
        hero_h.addWidget(self._hero_swatch)

        hero_info = QVBoxLayout()
        hero_info.setSpacing(2)
        name_row = QHBoxLayout()
        name_row.setSpacing(10)
        self._club_name_lbl = QLabel("", self._hero_card)
        self._club_name_lbl.setStyleSheet(
            f"color: {TEXT_PRIMARY}; font-size: 16pt; font-weight: 700; border: none;"
        )
        name_row.addWidget(self._club_name_lbl)

        self._club_badge_lbl = QLabel("CLUB", self._hero_card)
        name_row.addWidget(self._club_badge_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
        name_row.addStretch(1)
        hero_info.addLayout(name_row)

        self._club_meta_lbl = QLabel("", self._hero_card)
        self._club_meta_lbl.setObjectName("mutedCaption")
        hero_info.addWidget(self._club_meta_lbl)
        hero_h.addLayout(hero_info, 1)

        # Playlist segmented filter
        pl_bar = QFrame(self._hero_card)
        pl_bar.setObjectName("segmentedBar")
        pl_lay = QHBoxLayout(pl_bar)
        pl_lay.setContentsMargins(3, 3, 3, 3)
        pl_lay.setSpacing(3)
        for pid_val, label in (
            (None, "Todas"),
            (11, PLAYLISTS[11].short_name),
            (13, PLAYLISTS[13].short_name),
        ):
            btn = QPushButton(label, pl_bar)
            btn.setObjectName("rangeBtn")
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _c=False, p=pid_val: self.set_playlist_filter(p))
            pl_lay.addWidget(btn)
            self._pl_buttons[pid_val] = btn

        self._extra_pl_btn = QPushButton("Extras ▾", pl_bar)
        self._extra_pl_btn.setObjectName("rangeBtn")
        self._extra_pl_btn.setCheckable(True)
        self._extra_pl_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._extra_pl_menu = QMenu(self._extra_pl_btn)
        self._extra_pl_menu.setObjectName("dashMenu")
        for pid in EXTRA_PLAYLIST_IDS:
            act = QAction(PLAYLISTS[pid].display_name, self._extra_pl_menu)
            act.setCheckable(True)
            act.triggered.connect(lambda _c=False, p=pid: self.set_playlist_filter(p))
            self._extra_pl_menu.addAction(act)
            self._extra_pl_actions[pid] = act
        self._extra_pl_btn.setMenu(self._extra_pl_menu)
        pl_lay.addWidget(self._extra_pl_btn)
        hero_h.addWidget(pl_bar, 0, Qt.AlignmentFlag.AlignVCenter)

        cw.addWidget(self._hero_card)

        # Row 1: Lineup Multi-Selector Card
        lineup_card = QFrame(self._club_wrap)
        lineup_card.setObjectName("dashCard")
        lc_v = QVBoxLayout(lineup_card)
        lc_v.setContentsMargins(16, 12, 16, 12)
        lc_v.setSpacing(8)

        lc_hdr = QHBoxLayout()
        lc_title = QLabel("ALINEACIÓN", lineup_card)
        lc_title.setObjectName("cardEyebrow")
        lc_hdr.addWidget(lc_title)

        self._lineup_summary_lbl = QLabel("", lineup_card)
        self._lineup_summary_lbl.setObjectName("mutedCaption")
        lc_hdr.addWidget(self._lineup_summary_lbl, 1)

        self._exact_btn = QPushButton("Alineación exacta", lineup_card)
        self._exact_btn.setObjectName("rangeBtn")
        self._exact_btn.setCheckable(True)
        self._exact_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._exact_btn.setToolTip(
            "Si está activo, muestra solo los partidos donde tus compañeros fueron únicamente los seleccionados."
        )
        self._exact_btn.clicked.connect(self._on_exact_toggled)
        lc_hdr.addWidget(self._exact_btn)
        lc_v.addLayout(lc_hdr)

        self._lineup_pills_row = QHBoxLayout()
        self._lineup_pills_row.setContentsMargins(0, 0, 0, 0)
        self._lineup_pills_row.setSpacing(6)
        lc_v.addLayout(self._lineup_pills_row)
        cw.addWidget(lineup_card)

        # Empty matches banner (inside configured view)
        self._no_matches_card = QFrame(self._club_wrap)
        self._no_matches_card.setObjectName("dashCard")
        nm_v = QVBoxLayout(self._no_matches_card)
        nm_v.setContentsMargins(24, 28, 24, 28)
        nm_v.setSpacing(6)
        self._no_matches_title = QLabel("Sin partidos del club con este filtro", self._no_matches_card)
        self._no_matches_title.setObjectName("sectionTitle")
        self._no_matches_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        nm_v.addWidget(self._no_matches_title)
        self._no_matches_sub = QLabel(
            "Juega un partido donde todos tus compañeros sean miembros del club para ver aquí las estadísticas.",
            self._no_matches_card,
        )
        self._no_matches_sub.setObjectName("mutedCaption")
        self._no_matches_sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._no_matches_sub.setWordWrap(True)
        nm_v.addWidget(self._no_matches_sub)
        cw.addWidget(self._no_matches_card)

        # Data Container (KPIs + Records + Match History)
        self._data_wrap = QWidget(self._club_wrap)
        dw = QVBoxLayout(self._data_wrap)
        dw.setContentsMargins(0, 0, 0, 0)
        dw.setSpacing(12)

        # Row 2: 2x3 Club KPI Grid
        self._kpi_grid = QGridLayout()
        self._kpi_grid.setSpacing(10)
        dw.addLayout(self._kpi_grid)

        # Row 3: Collective Records (4x2)
        records_card = QFrame(self._data_wrap)
        records_card.setObjectName("dashCard")
        rc_v = QVBoxLayout(records_card)
        rc_v.setContentsMargins(16, 14, 16, 14)
        rc_v.setSpacing(10)

        rc_hdr = QHBoxLayout()
        rc_title = QLabel("Récords colectivos", records_card)
        rc_title.setObjectName("sectionTitle")
        rc_hdr.addWidget(rc_title)
        rc_hdr.addStretch(1)
        rc_hint = QLabel("Clic en un récord para inspeccionar el partido", records_card)
        rc_hint.setObjectName("mutedCaption")
        rc_hdr.addWidget(rc_hint)
        rc_v.addLayout(rc_hdr)

        self._records_grid = QGridLayout()
        self._records_grid.setSpacing(10)
        rc_v.addLayout(self._records_grid)
        dw.addWidget(records_card)

        # Row 4: Club Match History Table
        hist_card = QFrame(self._data_wrap)
        hist_card.setObjectName("dashCard")
        hc_v = QVBoxLayout(hist_card)
        hc_v.setContentsMargins(16, 14, 16, 14)
        hc_v.setSpacing(10)

        hc_hdr = QHBoxLayout()
        self._hist_title = QLabel("Historial de partidos del club", hist_card)
        self._hist_title.setObjectName("sectionTitle")
        hc_hdr.addWidget(self._hist_title)
        hc_hdr.addStretch(1)
        hc_hint = QLabel("Clic en un partido con telemetría para abrir el inspector", hist_card)
        hc_hint.setObjectName("mutedCaption")
        hc_hdr.addWidget(hc_hint)
        hc_v.addLayout(hc_hdr)

        self._matches_table = QTableWidget(0, 7, hist_card)
        self._matches_table.setObjectName("matchesTable")
        self._matches_table.setHorizontalHeaderLabels(
            ["Fecha", "Modo", "Alineación", "Res.", "Marcador", "MMR", "Estadio"]
        )
        self._matches_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._matches_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._matches_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._matches_table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._matches_table.setShowGrid(False)
        self._matches_table.setWordWrap(False)
        self._matches_table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._matches_table.verticalHeader().setVisible(False)
        self._matches_table.verticalHeader().setDefaultSectionSize(34)
        self._matches_table.setMinimumHeight(240)
        self._matches_table.setCursor(Qt.CursorShape.PointingHandCursor)
        self._matches_table.cellClicked.connect(self._on_match_row_clicked)

        configure_fast_table_headers(
            self._matches_table,
            stretch_cols=(2,),
            stretch_last=True,
        )
        install_smooth_scroll(self._matches_table, rows_per_notch=1.25, duration_ms=200)
        hc_v.addWidget(self._matches_table, 1)

        dw.addWidget(hist_card)
        cw.addWidget(self._data_wrap)

        # Row 5 (Bottom of page): Discreet Edit Club button
        footer = QHBoxLayout()
        footer.setContentsMargins(0, 4, 0, 0)
        footer.addStretch(1)
        self._edit_club_btn = QPushButton("Editar club", self._club_wrap)
        self._edit_club_btn.setObjectName("ghostBtn")
        self._edit_club_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._edit_club_btn.setToolTip("Cambiar nombre, colores o integrantes del club")
        self._edit_club_btn.clicked.connect(self.open_edit_dialog)
        footer.addWidget(self._edit_club_btn)
        cw.addLayout(footer)

        self._content_v.addWidget(self._club_wrap)
        self._content_v.addStretch(1)

    def set_playlist_filter(self, playlist_id: int | None) -> None:
        self._playlist_filter = playlist_id
        self.refresh_data()

    def toggle_member_selection(self, member_key: str) -> None:
        if member_key in self._selected_member_keys:
            self._selected_member_keys.remove(member_key)
        else:
            self._selected_member_keys.add(member_key)
        self.refresh_data()

    def clear_member_selection(self) -> None:
        self._selected_member_keys.clear()
        self.refresh_data()

    def set_exact_lineup(self, exact: bool) -> None:
        self._exact_lineup = bool(exact)
        self.refresh_data()

    def _on_exact_toggled(self, checked: bool) -> None:
        self.set_exact_lineup(checked)

    def _ensure_setup_form(self) -> None:
        if self._setup_form is None:
            self._setup_form = _ClubConfigForm(
                self._db,
                self._club,
                show_cancel=False,
                parent=self._setup_card,
            )
            self._setup_form.saved.connect(self._on_club_saved)
            self._setup_form_box.addWidget(self._setup_form)
        else:
            self._setup_form.reload_candidates()

    def _on_club_saved(self, club_cfg: object) -> None:
        if isinstance(club_cfg, ClubConfig):
            self.set_club_config(club_cfg, emit=True)

    def open_edit_dialog(self) -> None:
        dlg = ClubEditorDialog(self._db, self._club, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.result_club is not None:
            self.set_club_config(dlg.result_club, emit=True)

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
        self._exact_btn.blockSignals(True)
        self._exact_btn.setChecked(self._exact_lineup)
        self._exact_btn.setVisible(bool(self._selected_member_keys))
        self._exact_btn.blockSignals(False)

    def refresh_data(self) -> None:
        if not self._club.is_configured:
            self._setup_card.setVisible(True)
            self._club_wrap.setVisible(False)
            self._ensure_setup_form()
            return

        self._setup_card.setVisible(False)
        self._club_wrap.setVisible(True)
        self._sync_filter_checks()

        ds = build_club_dataset(
            self._db,
            self._telemetry_db,
            self._club,
            selected_member_keys=self._selected_member_keys,
            exact_lineup=self._exact_lineup,
            playlist_id=self._playlist_filter,
        )
        self._dataset = ds

        self._render_header(ds)
        self._render_lineup_selector(ds)

        if ds.kpis.matches == 0:
            self._no_matches_card.setVisible(True)
            self._data_wrap.setVisible(False)
            return

        self._no_matches_card.setVisible(False)
        self._data_wrap.setVisible(True)
        self._render_kpis(ds)
        self._render_records(ds)
        self._render_matches_table(ds)

    def _render_header(self, ds: ClubDataset) -> None:
        pri = self._club.effective_primary_color
        sec = self._club.effective_secondary_color
        sec_text = readable_accent_hex(sec, DEFAULT_CLUB_SECONDARY_HEX)

        self._hero_card.setStyleSheet(
            f"""
            QFrame#clubHeroCard {{
                background-color: {BG_CARD};
                border: 1px solid {color_rgba_css(pri, 0.34)};
                border-left: 4px solid {pri};
                border-radius: 12px;
            }}
            """
        )
        self._hero_swatch.setStyleSheet(
            f"background-color: {pri}; border: 2px solid {sec}; border-radius: 5px;"
        )
        self._club_name_lbl.setText(self._club.name or "Mi Club")
        self._club_badge_lbl.setStyleSheet(
            f"""
            color: {sec_text};
            background-color: {color_rgba_css(sec, 0.14)};
            border: 1px solid {color_rgba_css(sec, 0.42)};
            border-radius: 5px;
            padding: 2px 7px;
            font-family: "Cascadia Mono";
            font-size: 7.4pt;
            font-weight: 700;
            letter-spacing: 0.7px;
            """
        )

        member_count = len(self._club.members) + 1  # + local player
        k = ds.kpis
        if k.matches > 0:
            self._club_meta_lbl.setText(
                f"{member_count} integrantes  ·  {k.matches} partidos analizados  ·  "
                f"{k.wins}W - {k.losses}L ({k.winrate:.0f}%)"
            )
        else:
            self._club_meta_lbl.setText(
                f"{member_count} integrantes  ·  {ds.all_club_matches_count} partidos de club registrados"
            )

    def _render_lineup_selector(self, ds: ClubDataset) -> None:
        _clear_layout(self._lineup_pills_row)
        pri = self._club.effective_primary_color
        pri_txt = readable_accent_hex(pri, DEFAULT_CLUB_PRIMARY_HEX)

        pill_qss = (
            f"""
            QPushButton {{
                background-color: {BG_ELEVATED};
                color: {TEXT_SECONDARY};
                border: 1px solid {BORDER_SUBTLE};
                border-radius: 7px;
                padding: 5px 11px;
                font-size: 8.4pt;
                font-weight: 600;
            }}
            QPushButton:hover {{
                background-color: {BG_HOVER};
                color: {TEXT_PRIMARY};
                border-color: {BORDER_STRONG};
            }}
            QPushButton:checked {{
                background-color: {color_rgba_css(pri, 0.22)};
                color: {pri_txt};
                border: 1px solid {color_rgba_css(pri, 0.65)};
            }}
            """
        )

        all_btn = QPushButton("Todos", self._club_wrap)
        all_btn.setCheckable(True)
        all_btn.setChecked(not self._selected_member_keys)
        all_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        all_btn.setStyleSheet(pill_qss)
        all_btn.clicked.connect(lambda _c=False: self.clear_member_selection())
        self._lineup_pills_row.addWidget(all_btn)

        for ms in ds.member_stats:
            label = f"{ms.member.display_name} · {ms.matches}"
            btn = QPushButton(label, self._club_wrap)
            btn.setCheckable(True)
            btn.setChecked(ms.member.key in self._selected_member_keys)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setStyleSheet(pill_qss)
            btn.clicked.connect(
                lambda _c=False, k=ms.member.key: self.toggle_member_selection(k)
            )
            self._lineup_pills_row.addWidget(btn)

        self._lineup_pills_row.addStretch(1)

        if not self._selected_member_keys:
            self._lineup_summary_lbl.setText(
                "Todos los partidos de club (selecciona 1 o más miembros para filtrar combinaciones)"
            )
        else:
            sel_names = [
                m.display_name
                for m in self._club.members
                if m.key in self._selected_member_keys
            ]
            mode_txt = "exactamente con" if self._exact_lineup else "con"
            self._lineup_summary_lbl.setText(
                f"Partidos {mode_txt}: Tú + {' + '.join(sel_names)}  ·  {ds.kpis.matches} partidos"
            )

    def _render_kpis(self, ds: ClubDataset) -> None:
        _clear_layout(self._kpi_grid)
        k = ds.kpis

        if k.mmr_matches_count > 0:
            mmr_val = format_mmr_delta(k.net_mmr_delta)
            mmr_col = (
                COLOR_POS
                if k.net_mmr_delta > 0
                else (COLOR_NEG if k.net_mmr_delta < 0 else TEXT_PRIMARY)
            )
            mmr_sub = f"{k.avg_mmr_delta:+.1f} / partido ({k.mmr_matches_count} reg.)"
        else:
            mmr_val = "—"
            mmr_col = TEXT_MUTED
            mmr_sub = "Sin MMR reconciliado"

        if k.current_streak_count > 0:
            streak_val = f"{k.current_streak_count}{k.current_streak_result}"
            streak_col = COLOR_POS if k.current_streak_result == "W" else COLOR_NEG
            streak_sub = f"Mejor racha: {k.best_win_streak}W"
        else:
            streak_val = "—"
            streak_col = TEXT_MUTED
            streak_sub = "Sin datos"

        diff_sign = "+" if k.goal_diff > 0 else ""
        diff_col = (
            COLOR_POS if k.goal_diff > 0 else (COLOR_NEG if k.goal_diff < 0 else TEXT_PRIMARY)
        )
        cs_unit = "portería" if k.clean_sheets == 1 else "porterías"

        cards = (
            ("% DE VICTORIAS", f"{k.winrate:.0f}%", f"{k.wins}W - {k.losses}L · {k.matches}p", COLOR_MVP),
            ("BALANCE MMR", mmr_val, mmr_sub, mmr_col),
            ("RACHA ACTUAL", streak_val, streak_sub, streak_col),
            ("GOLES A FAVOR / P", f"{k.avg_goals_for:.2f}", f"{k.goals_for} goles totales", COLOR_POS),
            ("GOLES EN CONTRA / P", f"{k.avg_goals_against:.2f}", f"{k.goals_against} encajados", COLOR_OPP),
            (
                "DIFERENCIA GOLES",
                f"{diff_sign}{k.goal_diff}",
                f"{k.avg_goal_diff:+.2f}/p · {k.clean_sheets} {cs_unit} a 0",
                diff_col,
            ),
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

            self._kpi_grid.addWidget(card, idx // 3, idx % 3)

    def _render_records(self, ds: ClubDataset) -> None:
        _clear_layout(self._records_grid)
        for idx, rec in enumerate(ds.records):
            card = _ClickableClubRecordCard(rec, self._data_wrap)
            card.clicked.connect(self.open_match_inspector)
            self._records_grid.addWidget(card, idx // 4, idx % 4)

    def _render_matches_table(self, ds: ClubDataset) -> None:
        rows = ds.matches
        self._hist_title.setText(f"Historial de partidos del club ({len(rows)})")
        self._matches_table.setUpdatesEnabled(False)
        try:
            self._matches_table.setRowCount(len(rows))

            mono = QFont("Cascadia Mono", 8.4)
            mono_bold = QFont("Cascadia Mono", 8.6, QFont.Weight.Bold)
            ui_font = QFont("Segoe UI", 8.5)
            ui_bold = QFont("Segoe UI", 8.5, QFont.Weight.DemiBold)

            for r_idx, m in enumerate(rows):
                dt_item = QTableWidgetItem(_fmt_local_dt(m.played_at))
                dt_item.setFont(mono)
                dt_item.setForeground(QColor(TEXT_SECONDARY))
                dt_item.setData(Qt.ItemDataRole.UserRole, m.match_guid if m.has_telemetry else "")
                self._matches_table.setItem(r_idx, 0, dt_item)

                pl_item = QTableWidgetItem(playlist_short_name(m.playlist_id))
                pl_item.setFont(mono)
                pl_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                pl_item.setForeground(QColor(TEXT_SECONDARY))
                self._matches_table.setItem(r_idx, 1, pl_item)

                lineup_txt = " + ".join(m.teammate_names) if m.teammate_names else "—"
                lu_item = QTableWidgetItem(lineup_txt)
                lu_item.setFont(ui_bold)
                lu_item.setForeground(QColor(TEXT_PRIMARY))
                self._matches_table.setItem(r_idx, 2, lu_item)

                res_item = QTableWidgetItem(m.result)
                res_item.setFont(mono_bold)
                res_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                res_item.setForeground(QColor(COLOR_POS if m.result == "W" else COLOR_NEG))
                self._matches_table.setItem(r_idx, 3, res_item)

                score_txt = f"{m.score_for} - {m.score_against}" + (" OT" if m.went_overtime else "")
                sc_item = QTableWidgetItem(score_txt)
                sc_item.setFont(mono_bold)
                sc_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                sc_item.setForeground(QColor(TEXT_PRIMARY))
                self._matches_table.setItem(r_idx, 4, sc_item)

                if m.mmr_delta is not None:
                    mmr_txt = format_mmr_delta(m.mmr_delta)
                    mmr_col = (
                        COLOR_POS
                        if m.mmr_delta > 0
                        else (COLOR_NEG if m.mmr_delta < 0 else TEXT_SECONDARY)
                    )
                else:
                    mmr_txt = "—"
                    mmr_col = TEXT_MUTED
                mmr_item = QTableWidgetItem(mmr_txt)
                mmr_item.setFont(mono_bold)
                mmr_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                mmr_item.setForeground(QColor(mmr_col))
                self._matches_table.setItem(r_idx, 5, mmr_item)

                arena_txt = format_arena_name(m.arena) if m.arena else "—"
                ar_item = QTableWidgetItem(arena_txt)
                ar_item.setFont(ui_font)
                ar_item.setForeground(QColor(TEXT_MUTED))
                self._matches_table.setItem(r_idx, 6, ar_item)

            if rows:
                resize_table_columns_once(self._matches_table, stretch_cols=(2,))
            # Keep table height comfortable inside the outer scroll area
            visible_rows = min(max(len(rows), 4), 12)
            self._matches_table.setFixedHeight(36 + visible_rows * 34 + 6)
        finally:
            self._matches_table.setUpdatesEnabled(True)

    def _on_match_row_clicked(self, row: int, _col: int) -> None:
        item = self._matches_table.item(row, 0)
        if item is None:
            return
        guid = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(guid, str) and guid:
            self.open_match_inspector(guid)

    def open_match_inspector(self, match_guid: str) -> None:
        data = build_match_inspector_data(self._db, self._telemetry_db, match_guid)
        if data is None:
            return
        dlg = MatchDetailDialog(data, parent=self)
        dlg.exec()
