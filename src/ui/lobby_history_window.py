"""Pre-kickoff Lobby History overlay (teammates & opponents H2H with smooth fade-out)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timezone
import time

from PySide6.QtCore import QEasingCurve, QPoint, QPropertyAnimation, QRect, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QMouseEvent, QShowEvent, QWheelEvent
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

from src.config import MAX_UI_SCALE, MIN_UI_SCALE, clamp_ui_scale
from src.models import PlayerRoleStats
from src.ui.overlay_controls import (
    OverlayEyeButton,
    compute_overlay_f9_placement,
    f9_card_border_css,
    f9_drawer_stylesheet,
    sync_f9_drawer_dock,
)
from src.ui.overlay_window import (
    COLOR_ACCENT,
    COLOR_BG,
    COLOR_NEGATIVE,
    COLOR_POSITIVE,
    COLOR_TEXT_MUTED,
    COLOR_TEXT_PRIMARY,
    COLOR_TEXT_SECONDARY,
    _apply_win32_click_through,
)

COLOR_TEAM_ALLY = "#38BDF8"
COLOR_TEAM_OPP = "#FB7185"
RECENT_ENCOUNTER_MATCH_THRESHOLD = 5


def compute_lobby_window_placement(
    *,
    card_x: int,
    card_y: int,
    card_w: int,
    card_h: int,
    menu_h: int,
    gap: int,
    screen_geo: QRect,
    locked: bool,
) -> tuple[int, int, str, int, int]:
    """Delegate to the shared F9 overlay placement engine."""
    return compute_overlay_f9_placement(
        card_x=card_x,
        card_y=card_y,
        card_w=card_w,
        card_h=card_h,
        menu_h=menu_h,
        gap=gap,
        screen_geo=screen_geo,
        locked=locked,
    )


def format_last_seen_label(stats: PlayerRoleStats) -> tuple[str | None, bool]:
    """Return (text, is_recent_matches) describing how recently a known player was encountered.

    - 1..5 matches ago -> ("Hace 1 partido" / "Hace N partidos", True)
    - > 5 matches ago (or count unavailable) -> ("last seen: DD/MM/AAAA", False)
    """
    ago = stats.last_seen_matches_ago
    if ago is not None and 1 <= ago <= RECENT_ENCOUNTER_MATCH_THRESHOLD:
        unit = "partido" if ago == 1 else "partidos"
        return f"Hace {ago} {unit}", True

    seen_dt = stats.last_seen_at or stats.last_played_at
    if seen_dt is None:
        return None, False
    local_dt = seen_dt.astimezone() if seen_dt.tzinfo is not None else seen_dt
    return f"last seen: {local_dt.strftime('%d/%m/%Y')}", False


def _sample_preview_roster() -> tuple[list[PlayerRoleStats], list[PlayerRoleStats]]:
    """Sample lobby shown only in F9 edit mode when no live match is active."""
    ally_dt = datetime(2026, 12, 22, 18, 0, tzinfo=timezone.utc)
    opp_dt = datetime(2026, 12, 10, 20, 0, tzinfo=timezone.utc)
    teammates = [
        PlayerRoleStats(
            player_id="sample_ally",
            nickname="CompañeroRL",
            relation="teammate",
            encounters=4,
            wins=3,
            losses=1,
            last_result="W",
            last_score_for=3,
            last_score_against=1,
            last_played_at=ally_dt,
            last_seen_at=ally_dt,
            last_seen_matches_ago=2,
        )
    ]
    opponents = [
        PlayerRoleStats(
            player_id="sample_opp1",
            nickname="RivalFrecuente",
            relation="opponent",
            encounters=6,
            wins=2,
            losses=4,
            last_result="L",
            last_score_for=2,
            last_score_against=3,
            last_played_at=opp_dt,
            last_seen_at=opp_dt,
            last_seen_matches_ago=8,
        ),
        PlayerRoleStats(
            player_id="sample_opp2",
            nickname="JugadorNuevo",
            relation="opponent",
            encounters=0,
            wins=0,
            losses=0,
        ),
    ]
    return teammates, opponents


class LobbyHistoryWindow(QWidget):
    """Compact dark pre-kickoff HUD showing H2H stats for current teammates & opponents."""

    position_changed = Signal(int, int)
    scale_changed = Signal(float)
    visibility_toggled = Signal(bool)
    only_if_known_changed = Signal(bool)

    SCALE_STEP = 0.05
    HIDDEN_EDIT_OPACITY = 0.45
    FADE_IN_DURATION_MS = 160
    FADE_OUT_DURATION_MS = 200
    HOLD_MIN_VISIBLE_MS = 300
    SAFETY_HIDE_MS = 18_000

    def __init__(
        self,
        *,
        x: int = 24,
        y: int = 120,
        ui_scale: float = 1.0,
        locked: bool = True,
        user_visible: bool = True,
        only_if_known: bool = False,
        simulate_mode: bool = False,
    ) -> None:
        super().__init__(None)
        self._scale = clamp_ui_scale(ui_scale)
        self._locked = locked
        self._user_visible = user_visible
        self._only_if_known = only_if_known
        self._simulate_mode = simulate_mode
        self._game_active = False
        self._game_minimized = False
        self._lobby_active = False
        self._hold_showing = False
        self._hold_shown_at: float = 0.0
        self._active_match_guid: str = ""
        self._teammates: list[PlayerRoleStats] = []
        self._opponents: list[PlayerRoleStats] = []
        self._ally_team_name: str | None = None
        self._ally_team_color: str | None = None
        self._unlock_dock: str = "bottom"
        self._drag_card_offset: QPoint | None = None
        self._preferred_pos = QPoint(x, y)
        self._on_shown_callback: Callable[[], None] | None = None

        self._fade_anim = QPropertyAnimation(self, b"windowOpacity", self)
        self._fade_anim.setDuration(self.FADE_OUT_DURATION_MS)
        self._fade_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._fade_anim.finished.connect(self._on_fade_finished)
        self._fading_out = False

        self._hold_release_timer = QTimer(self)
        self._hold_release_timer.setSingleShot(True)
        self._hold_release_timer.setInterval(self.HOLD_MIN_VISIBLE_MS)
        self._hold_release_timer.timeout.connect(self._on_hold_release_timeout)

        self._safety_timer = QTimer(self)
        self._safety_timer.setSingleShot(True)
        self._safety_timer.timeout.connect(self.fade_out_and_hide)

        self._setup_window_flags()
        self._build_ui()
        self._apply_styles()
        self._rebuild_rows()
        self._sync_window_geometry()

    def _px(self, base: float, *, minimum: int = 1) -> int:
        return max(minimum, round(base * self._scale))

    def _ui_font(self, base_pt: float, *, bold: bool = False) -> QFont:
        f = QFont("Segoe UI")
        f.setPointSizeF(max(5.5, base_pt * self._scale))
        f.setBold(bold)
        return f

    def _mono_font(self, base_pt: float, *, bold: bool = False) -> QFont:
        f = QFont("Cascadia Mono")
        f.setPointSizeF(max(5.5, base_pt * self._scale))
        f.setBold(bold)
        return f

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
        self._outer_layout = QVBoxLayout(self)
        self._outer_layout.setContentsMargins(0, 0, 0, 0)
        self._outer_layout.setSpacing(4)
        self._outer_layout.setSizeConstraint(QLayout.SizeConstraint.SetFixedSize)

        self._card = QFrame(self)
        self._card.setObjectName("lobbyCard")
        self._outer_layout.addWidget(self._card)

        self._card_layout = QVBoxLayout(self._card)
        self._card_layout.setContentsMargins(12, 10, 12, 10)
        self._card_layout.setSpacing(8)

        # Header
        hdr = QHBoxLayout()
        hdr.setSpacing(8)
        self._header_lbl = QLabel("LOBBY · HISTORIAL", self._card)
        self._header_lbl.setObjectName("lobbyHeader")
        hdr.addWidget(self._header_lbl)
        hdr.addStretch(1)
        self._playlist_lbl = QLabel("", self._card)
        self._playlist_lbl.setObjectName("lobbyPlaylist")
        hdr.addWidget(self._playlist_lbl)
        self._card_layout.addLayout(hdr)

        # Team 1 section: Teammate(s)
        self._ally_section = QFrame(self._card)
        self._ally_section.setObjectName("allySection")
        ally_v = QVBoxLayout(self._ally_section)
        ally_v.setContentsMargins(8, 5, 6, 5)
        ally_v.setSpacing(4)
        self._ally_title = QLabel("TU EQUIPO", self._ally_section)
        self._ally_title.setObjectName("allySectionTitle")
        ally_v.addWidget(self._ally_title)
        self._ally_rows_container = QVBoxLayout()
        self._ally_rows_container.setContentsMargins(0, 0, 0, 0)
        self._ally_rows_container.setSpacing(3)
        ally_v.addLayout(self._ally_rows_container)
        self._card_layout.addWidget(self._ally_section)

        # Team 2 section: Opponents
        self._opp_section = QFrame(self._card)
        self._opp_section.setObjectName("oppSection")
        opp_v = QVBoxLayout(self._opp_section)
        opp_v.setContentsMargins(8, 5, 6, 5)
        opp_v.setSpacing(4)
        self._opp_title = QLabel("RIVALES", self._opp_section)
        self._opp_title.setObjectName("oppSectionTitle")
        opp_v.addWidget(self._opp_title)
        self._opp_rows_container = QVBoxLayout()
        self._opp_rows_container.setContentsMargins(0, 0, 0, 0)
        self._opp_rows_container.setSpacing(3)
        opp_v.addLayout(self._opp_rows_container)
        self._card_layout.addWidget(self._opp_section)

        # External F9 Edit Drawer (separate darker frame docked below or above `_card`
        # so `_card` always shows the true locked overlay dimensions and snaps flush to edges).
        self._unlock_frame = QFrame(self)
        self._unlock_frame.setObjectName("lobbyUnlockFrame")
        unlock_v = QVBoxLayout(self._unlock_frame)
        unlock_v.setContentsMargins(8, 6, 8, 6)
        unlock_v.setSpacing(5)

        top_row = QHBoxLayout()
        top_row.setContentsMargins(0, 0, 0, 0)
        top_row.setSpacing(4)

        self._unlock_badge = QLabel("F9 · LOBBY", self._unlock_frame)
        self._unlock_badge.setObjectName("unlockBadge")
        top_row.addWidget(self._unlock_badge)
        top_row.addStretch(1)

        self._eye_btn = OverlayEyeButton(visible=self._user_visible, parent=self._unlock_frame)
        self._eye_btn.clicked.connect(self._on_eye_clicked)
        top_row.addWidget(self._eye_btn)

        self._scale_down_btn = QPushButton("−", self._unlock_frame)
        self._scale_down_btn.setObjectName("scaleBtn")
        self._scale_down_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._scale_down_btn.clicked.connect(lambda: self.adjust_scale(-self.SCALE_STEP))
        top_row.addWidget(self._scale_down_btn)

        self._scale_reset_btn = QPushButton("100%", self._unlock_frame)
        self._scale_reset_btn.setObjectName("scaleValueBtn")
        self._scale_reset_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._scale_reset_btn.clicked.connect(lambda: self.set_scale(1.0, emit=True))
        top_row.addWidget(self._scale_reset_btn)

        self._scale_up_btn = QPushButton("+", self._unlock_frame)
        self._scale_up_btn.setObjectName("scaleBtn")
        self._scale_up_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._scale_up_btn.clicked.connect(lambda: self.adjust_scale(self.SCALE_STEP))
        top_row.addWidget(self._scale_up_btn)
        unlock_v.addLayout(top_row)

        self._cb_only_known = QCheckBox("Solo si conozco a alguien del lobby", self._unlock_frame)
        self._cb_only_known.setObjectName("lobbyRuleCheck")
        self._cb_only_known.setChecked(self._only_if_known)
        self._cb_only_known.setCursor(Qt.CursorShape.PointingHandCursor)
        self._cb_only_known.toggled.connect(self._on_only_known_toggled)
        unlock_v.addWidget(self._cb_only_known)

        self._outer_layout.addWidget(self._unlock_frame)

    @property
    def is_locked(self) -> bool:
        return self._locked

    @property
    def is_user_visible(self) -> bool:
        return self._user_visible

    @property
    def only_if_known(self) -> bool:
        return self._only_if_known

    @property
    def ui_scale(self) -> float:
        return self._scale

    @property
    def unlock_dock(self) -> str:
        return self._unlock_dock

    def set_on_shown_callback(self, callback: Callable[[], None] | None) -> None:
        self._on_shown_callback = callback

    def set_game_active(self, active: bool) -> None:
        self._game_active = bool(active)
        if not self._game_active:
            self._lobby_active = False
            self._hold_showing = False
            self._hold_release_timer.stop()
            self._safety_timer.stop()
        self._apply_visibility(animate=False)

    def set_game_minimized(self, minimized: bool) -> None:
        new_val = bool(minimized)
        if self._game_minimized == new_val:
            return
        self._game_minimized = new_val
        self._apply_visibility(animate=False)

    def set_user_visible(self, visible: bool, *, emit: bool = False) -> None:
        val = bool(visible)
        if self._user_visible == val:
            return
        self._user_visible = val
        self._apply_styles()
        self._apply_visibility(animate=False)
        if emit:
            self.visibility_toggled.emit(val)

    def set_only_if_known(self, enabled: bool, *, emit: bool = False) -> None:
        val = bool(enabled)
        self._only_if_known = val
        self._cb_only_known.blockSignals(True)
        self._cb_only_known.setChecked(val)
        self._cb_only_known.blockSignals(False)
        self._apply_visibility(animate=False)
        if emit:
            self.only_if_known_changed.emit(val)

    def set_scale(self, scale: float, *, emit: bool = False) -> None:
        new_scale = clamp_ui_scale(scale)
        if abs(new_scale - self._scale) < 0.005:
            return
        self._scale = new_scale
        self._apply_styles()
        self._rebuild_rows()
        if emit:
            self.scale_changed.emit(self._scale)

    def adjust_scale(self, delta: float, *, emit: bool = True) -> None:
        self.set_scale(self._scale + delta, emit=emit)

    def set_locked(self, locked: bool) -> None:
        if self._locked == locked:
            return
        self._locked = locked
        self._drag_card_offset = None
        self._hold_release_timer.stop()
        self._cancel_fade()
        self.setWindowFlag(Qt.WindowType.WindowTransparentForInput, locked)
        self._apply_styles()
        self._rebuild_rows()
        self._apply_visibility(animate=False)
        if self.isVisible():
            _apply_win32_click_through(int(self.winId()), locked)

    def show_lobby(
        self,
        *,
        match_guid: str,
        playlist_label: str,
        teammates: list[PlayerRoleStats],
        opponents: list[PlayerRoleStats],
        ally_team_name: str | None = None,
        ally_team_color: str | None = None,
    ) -> None:
        """Display pre-kickoff lobby stats split by team with a quick fade-in."""
        self._hold_release_timer.stop()
        self._active_match_guid = match_guid
        self._playlist_lbl.setText(playlist_label)
        self._teammates = list(teammates)
        self._opponents = list(opponents)
        self._ally_team_name = ally_team_name.strip() if ally_team_name and ally_team_name.strip() else None
        self._ally_team_color = ally_team_color.strip() if ally_team_color and ally_team_color.strip() else None
        self._lobby_active = bool(self._teammates or self._opponents)
        self._apply_styles()
        self._rebuild_rows()
        if self._lobby_active:
            self._safety_timer.start(self.SAFETY_HIDE_MS)
        self._apply_visibility(animate=True)

    def set_ally_club_style(
        self,
        *,
        ally_team_name: str | None = None,
        ally_team_color: str | None = None,
    ) -> None:
        """Update club team title/color dynamically (e.g. after editing club settings)."""
        self._ally_team_name = ally_team_name.strip() if ally_team_name and ally_team_name.strip() else None
        self._ally_team_color = ally_team_color.strip() if ally_team_color and ally_team_color.strip() else None
        self._apply_styles()

    def set_hold_showing(self, holding: bool) -> None:
        """Fade in on press with a 0.3s minimum visible time; fade out immediately if held >= 0.3s."""
        new_val = bool(holding)
        if new_val:
            was_showing = self._hold_showing and self.isVisible() and not self._fading_out
            self._hold_release_timer.stop()
            if not was_showing:
                self._hold_shown_at = time.monotonic()
            self._hold_showing = True
            self._apply_visibility(animate=True)
            return

        # Button released: guarantee at least HOLD_MIN_VISIBLE_MS (0.3s) total visible time;
        # if already held >= 0.3s, start fade-out immediately on release.
        if not self._hold_showing:
            return
        if self._locked and self.isVisible() and not self._lobby_active:
            elapsed_ms = (time.monotonic() - self._hold_shown_at) * 1000.0
            remaining_ms = round(self.HOLD_MIN_VISIBLE_MS - elapsed_ms)
            if remaining_ms > 0:
                self._hold_release_timer.start(remaining_ms)
                return
        self._hold_release_timer.stop()
        self._hold_showing = False
        self._apply_visibility(animate=True)

    def _on_hold_release_timeout(self) -> None:
        self._hold_showing = False
        self._apply_visibility(animate=True)

    def clear_lobby(self) -> None:
        """Hide immediately without animation (e.g. on MatchDestroyed / sleep)."""
        self._hold_release_timer.stop()
        self._cancel_fade()
        self._safety_timer.stop()
        self._lobby_active = False
        self._hold_showing = False
        self._active_match_guid = ""
        self._teammates = []
        self._opponents = []
        self._ally_team_name = None
        self._ally_team_color = None
        self._apply_styles()
        self._rebuild_rows()
        self._apply_visibility(animate=False)

    def fade_out_and_hide(self, match_guid: str = "") -> None:
        """Smoothly fade out the pre-kickoff overlay when the kickoff countdown ends."""
        if match_guid and self._active_match_guid and match_guid != self._active_match_guid:
            return
        self._safety_timer.stop()
        self._lobby_active = False
        if not self._locked or self._hold_showing:
            # Stay visible while positioning in F9 mode or while user holds scoreboard button.
            return
        self._start_fade_out()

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

    def _has_any_known_player(self) -> bool:
        return any(p.encounters > 0 for p in (*self._teammates, *self._opponents))

    def _has_lobby_roster(self) -> bool:
        return bool(self._teammates or self._opponents)

    def _should_show_when_locked(self) -> bool:
        if not self._game_active or self._game_minimized or not self._user_visible:
            return False
        if self._hold_showing and self._has_lobby_roster():
            return True
        if not self._lobby_active:
            return False
        if self._only_if_known and not self._has_any_known_player():
            return False
        return True

    def _apply_visibility(self, *, animate: bool = False) -> None:
        if not self._game_active or self._game_minimized:
            self._hold_release_timer.stop()
            self._cancel_fade()
            if self.isVisible():
                self.hide()
            return

        if not self._locked:
            self._cancel_fade()
            if not self.isVisible():
                self.show()
            _apply_win32_click_through(int(self.winId()), False)
            return

        if not self._should_show_when_locked():
            if animate and self.isVisible():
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

    @staticmethod
    def _clear_layout(layout: QVBoxLayout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

    def _make_player_row(self, stats: PlayerRoleStats, parent: QWidget) -> QWidget:
        row_widget = QWidget(parent)
        wrapper = QVBoxLayout(row_widget)
        wrapper.setContentsMargins(0, 1, 0, 1)
        wrapper.setSpacing(self._px(1, minimum=1))

        top_row = QHBoxLayout()
        top_row.setContentsMargins(0, 0, 0, 0)
        top_row.setSpacing(self._px(8, minimum=5))

        nick = stats.nickname
        if len(nick) > 18:
            nick = nick[:17] + "…"
        name_lbl = QLabel(nick, row_widget)
        name_lbl.setFont(self._ui_font(8.8, bold=True))
        name_lbl.setStyleSheet(f"color: {COLOR_TEXT_PRIMARY};")
        top_row.addWidget(name_lbl, 1)

        if stats.encounters <= 0:
            stat_lbl = QLabel("Nuevo", row_widget)
            stat_lbl.setFont(self._mono_font(8.2))
            stat_lbl.setStyleSheet(f"color: {COLOR_TEXT_MUTED};")
            top_row.addWidget(stat_lbl, 0)
            wrapper.addLayout(top_row)
            return row_widget

        wr = stats.win_rate
        wr_txt = f" ({wr:.0f}%)" if wr is not None else ""
        if wr is not None and wr > 50.0:
            color = COLOR_POSITIVE
        elif wr is not None and wr < 50.0:
            color = COLOR_NEGATIVE
        else:
            color = COLOR_TEXT_SECONDARY

        record_lbl = QLabel(
            f"{stats.encounters}x · {stats.wins}W-{stats.losses}L{wr_txt}",
            row_widget,
        )
        record_lbl.setFont(self._mono_font(8.2, bold=True))
        record_lbl.setStyleSheet(f"color: {color};")
        top_row.addWidget(record_lbl, 0)

        if (
            stats.last_result is not None
            and stats.last_score_for is not None
            and stats.last_score_against is not None
        ):
            last_lbl = QLabel(
                f"{stats.last_result} {stats.last_score_for}-{stats.last_score_against}",
                row_widget,
            )
            last_lbl.setFont(self._mono_font(7.6))
            last_lbl.setStyleSheet(f"color: {COLOR_TEXT_MUTED};")
            top_row.addWidget(last_lbl, 0)

        wrapper.addLayout(top_row)

        recency_text, is_recent = format_last_seen_label(stats)
        if recency_text:
            recency_row = QHBoxLayout()
            recency_row.setContentsMargins(0, 0, 0, 0)
            recency_row.setSpacing(0)
            recency_row.addStretch(1)
            recency_lbl = QLabel(recency_text, row_widget)
            recency_lbl.setObjectName("lastSeenLabel")
            recency_lbl.setFont(self._mono_font(7.4))
            recency_color = COLOR_TEXT_SECONDARY if is_recent else COLOR_TEXT_MUTED
            recency_lbl.setStyleSheet(f"color: {recency_color};")
            recency_row.addWidget(recency_lbl, 0)
            wrapper.addLayout(recency_row)

        return row_widget

    def _rebuild_rows(self) -> None:
        self._clear_layout(self._ally_rows_container)
        self._clear_layout(self._opp_rows_container)

        if not self._locked and not self._lobby_active:
            allies, opps = _sample_preview_roster()
            if not self._playlist_lbl.text():
                self._playlist_lbl.setText("2v2 · vista previa")
        else:
            allies, opps = self._teammates, self._opponents

        self._ally_section.setVisible(bool(allies))
        for p in allies:
            self._ally_rows_container.addWidget(self._make_player_row(p, self._ally_section))

        self._opp_section.setVisible(bool(opps))
        for p in opps:
            self._opp_rows_container.addWidget(self._make_player_row(p, self._opp_section))

        self._sync_window_geometry()

    def _apply_styles(self) -> None:
        pad_x = self._px(12, minimum=8)
        pad_y = self._px(9, minimum=6)
        self._card_layout.setContentsMargins(pad_x, pad_y, pad_x, pad_y)
        self._card_layout.setSpacing(self._px(7, minimum=4))
        self._card.setMinimumWidth(self._px(292, minimum=210))

        self._header_lbl.setFont(self._ui_font(7.6, bold=True))
        self._playlist_lbl.setFont(self._mono_font(7.4))
        self._ally_title.setFont(self._ui_font(7.2, bold=True))
        self._ally_title.setText(
            self._ally_team_name.upper() if self._ally_team_name else "TU EQUIPO"
        )
        self._opp_title.setFont(self._ui_font(7.2, bold=True))

        btn_sz = self._px(18, minimum=14)
        self._scale_down_btn.setFixedSize(btn_sz, btn_sz)
        self._scale_up_btn.setFixedSize(btn_sz, btn_sz)
        self._eye_btn.set_scaled_size(btn_sz)
        self._eye_btn.set_overlay_visible(self._user_visible)
        self._scale_reset_btn.setFixedHeight(btn_sz)
        self._unlock_badge.setFixedHeight(btn_sz)
        self._scale_reset_btn.setText(f"{round(self._scale * 100)}%")
        self._scale_down_btn.setEnabled(self._scale > MIN_UI_SCALE + 0.005)
        self._scale_up_btn.setEnabled(self._scale < MAX_UI_SCALE - 0.005)

        self._scale_down_btn.setFont(self._ui_font(8.0, bold=True))
        self._scale_up_btn.setFont(self._ui_font(8.0, bold=True))
        self._scale_reset_btn.setFont(self._mono_font(7.4, bold=True))
        self._unlock_badge.setFont(self._ui_font(7.0, bold=True))
        self._cb_only_known.setFont(self._ui_font(7.4))

        card_border_style = f9_card_border_css(
            locked=self._locked, user_visible=self._user_visible
        )
        radius = self._px(10, minimum=6)
        sec_radius = self._px(6, minimum=4)
        badge_radius = self._px(4, minimum=3)
        drawer_qss = f9_drawer_stylesheet(
            "lobbyUnlockFrame",
            user_visible=self._user_visible,
            drawer_radius=self._px(8, minimum=5),
            badge_radius=badge_radius,
            badge_pad_x=self._px(5, minimum=3),
            scale_val_pad_x=self._px(4, minimum=3),
            checkbox_object_name="lobbyRuleCheck",
            checkbox_size=self._px(12, minimum=9),
            checkbox_spacing=self._px(5, minimum=3),
        )

        ally_qc = QColor(self._ally_team_color) if self._ally_team_color else QColor(COLOR_TEAM_ALLY)
        if not ally_qc.isValid():
            ally_qc = QColor(COLOR_TEAM_ALLY)
        ally_hex = ally_qc.name().upper()
        ally_bg_rgba = f"rgba({ally_qc.red()}, {ally_qc.green()}, {ally_qc.blue()}, 24)"
        ally_bd_rgba = f"rgba({ally_qc.red()}, {ally_qc.green()}, {ally_qc.blue()}, 78)"
        ally_lum = 0.2126 * ally_qc.redF() + 0.7152 * ally_qc.greenF() + 0.0722 * ally_qc.blueF()
        if ally_lum < 0.22:
            lifted = ally_qc.lighter(195)
            ally_title_hex = (
                "#CBD5E1"
                if (lifted.red() == ally_qc.red() and lifted.green() == ally_qc.green() and lifted.blue() == ally_qc.blue())
                else lifted.name().upper()
            )
        else:
            ally_title_hex = ally_hex

        self.setStyleSheet(
            f"""
            QFrame#lobbyCard {{
                background-color: {COLOR_BG};
                border: {card_border_style};
                border-radius: {radius}px;
            }}
            QLabel#lobbyHeader {{
                color: {COLOR_TEXT_SECONDARY};
                letter-spacing: 0.7px;
            }}
            QLabel#lobbyPlaylist {{
                color: {COLOR_TEXT_MUTED};
            }}
            QFrame#allySection {{
                background-color: {ally_bg_rgba};
                border: 1px solid {ally_bd_rgba};
                border-left: 3px solid {ally_hex};
                border-radius: {sec_radius}px;
            }}
            QLabel#allySectionTitle {{
                color: {ally_title_hex};
                letter-spacing: 0.6px;
            }}
            QFrame#oppSection {{
                background-color: rgba(251, 113, 133, 14);
                border: 1px solid rgba(251, 113, 133, 36);
                border-left: 3px solid {COLOR_TEAM_OPP};
                border-radius: {sec_radius}px;
            }}
            QLabel#oppSectionTitle {{
                color: {COLOR_TEAM_OPP};
                letter-spacing: 0.6px;
            }}
            {drawer_qss}
            """
        )

        self._unlock_frame.setVisible(not self._locked)
        self._outer_layout.setSpacing(0 if self._locked else self._px(4, minimum=3))
        if not self._fading_out:
            self.setWindowOpacity(
                self.HIDDEN_EDIT_OPACITY if (not self._locked and not self._user_visible) else 1.0
            )
        self._sync_window_geometry()

    def _on_eye_clicked(self) -> None:
        self.set_user_visible(not self._user_visible, emit=True)

    def _on_only_known_toggled(self, checked: bool) -> None:
        self._only_if_known = bool(checked)
        self.only_if_known_changed.emit(self._only_if_known)

    def _set_unlock_dock(self, dock: str) -> None:
        self._unlock_dock = sync_f9_drawer_dock(
            self._outer_layout,
            self._card,
            self._unlock_frame,
            self._unlock_dock,
            dock,
        )

    def _current_card_global_top_left(self) -> QPoint:
        """Return the real `_card` top-left corner in global screen coordinates."""
        return self.frameGeometry().topLeft() + self._card.pos()

    def _sync_window_geometry(self, *, update_preferred: bool = False) -> None:
        """Clamp `_card` to screen bounds, flip F9 drawer if needed, and keep `_card` anchored."""
        self._card.updateGeometry()
        self._outer_layout.activate()
        card_hint = self._card.sizeHint()
        card_w = max(self._card.minimumWidth(), card_hint.width())
        card_h = (
            max(1, self._card.heightForWidth(card_w))
            if self._card.hasHeightForWidth()
            else max(1, card_hint.height())
        )

        # Match external F9 drawer width to `_card` so F9 mode never inflates horizontal bounds.
        self._unlock_frame.setMaximumWidth(card_w)
        self._unlock_frame.setMinimumWidth(card_w)
        menu_h = self._unlock_frame.sizeHint().height() if not self._locked else 0
        gap = self._outer_layout.spacing() if not self._locked else 0

        screen = self.screen()
        if screen is None:
            self._set_unlock_dock("bottom")
            self._outer_layout.activate()
            self.adjustSize()
            if self.pos() != self._preferred_pos:
                self.move(self._preferred_pos)
            return

        clamped_x, clamped_y, dock, win_x, win_y = compute_lobby_window_placement(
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
        self._set_unlock_dock(dock)
        self._outer_layout.activate()
        self.adjustSize()
        if self.x() != win_x or self.y() != win_y:
            self.move(win_x, win_y)

    def _ensure_within_screen_bounds(self) -> None:
        self._sync_window_geometry(update_preferred=False)

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        _apply_win32_click_through(int(self.winId()), self._locked)
        self._sync_window_geometry()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if not self._locked and event.button() == Qt.MouseButton.LeftButton:
            self._drag_card_offset = (
                event.globalPosition().toPoint() - self._current_card_global_top_left()
            )
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if not self._locked and self._drag_card_offset is not None:
            desired_card_pos = event.globalPosition().toPoint() - self._drag_card_offset
            self._preferred_pos = desired_card_pos
            self._sync_window_geometry(update_preferred=True)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if not self._locked and self._drag_card_offset is not None:
            self._drag_card_offset = None
            self._sync_window_geometry(update_preferred=True)
            self.position_changed.emit(self._preferred_pos.x(), self._preferred_pos.y())
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def wheelEvent(self, event: QWheelEvent) -> None:
        if not self._locked:
            delta_y = event.angleDelta().y()
            if delta_y > 0:
                self.adjust_scale(self.SCALE_STEP)
                event.accept()
                return
            if delta_y < 0:
                self.adjust_scale(-self.SCALE_STEP)
                event.accept()
                return
        super().wheelEvent(event)
