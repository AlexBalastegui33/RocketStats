"""System tray icon and context menu for RocketStats Overlay."""

from __future__ import annotations

from PySide6.QtCore import QObject, QPointF, Qt, Signal
from PySide6.QtGui import QAction, QActionGroup, QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QMenu, QSystemTrayIcon

from src.models import CORE_PLAYLIST_IDS, EXTRA_PLAYLIST_IDS, PLAYLISTS


def create_tray_icon(*, active: bool = True) -> QIcon:
    """Render a crisp minimalist HUD badge icon dynamically via QPainter."""
    size = 64
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)

    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

    bg_path = QPainterPath()
    bg_path.addRoundedRect(4.0, 4.0, size - 8.0, size - 8.0, 14.0, 14.0)
    painter.fillPath(bg_path, QColor(15, 23, 42))
    border_color = QColor(56, 189, 248) if active else QColor(100, 116, 139)
    painter.setPen(QPen(border_color, 3.0))
    painter.drawPath(bg_path)

    line_path = QPainterPath()
    line_path.moveTo(QPointF(14.0, 44.0))
    line_path.lineTo(QPointF(26.0, 34.0))
    line_path.lineTo(QPointF(35.0, 39.0))
    line_path.lineTo(QPointF(50.0, 20.0))

    stroke_color = QColor(16, 185, 129) if active else QColor(148, 163, 184)
    pen = QPen(stroke_color, 5.0)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.drawPath(line_path)

    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(248, 250, 252) if active else QColor(148, 163, 184))
    painter.drawEllipse(QPointF(50.0, 20.0), 4.2, 4.2)

    painter.end()
    return QIcon(pixmap)


class TrackerTray(QObject):
    """System tray controller exposing overlay actions without cluttering screen."""

    open_dashboard_requested = Signal()
    toggle_expand_requested = Signal()
    toggle_lock_requested = Signal()
    toggle_auto_hide_requested = Signal(bool)
    toggle_autostart_requested = Signal(bool)
    toggle_scoreboard_ocr_requested = Signal(bool)
    toggle_debug_mode_requested = Signal(bool)
    playlist_auto_requested = Signal()
    playlist_selected = Signal(int)
    restore_session_requested = Signal()
    new_session_requested = Signal()
    configure_bridge_requested = Signal()
    setup_stats_api_requested = Signal()
    check_updates_requested = Signal()
    open_data_folder_requested = Signal()
    open_logs_requested = Signal()
    simulate_match_requested = Signal()
    simulate_restart_requested = Signal()
    quit_requested = Signal()

    def __init__(
        self,
        *,
        expanded: bool = False,
        locked: bool = True,
        auto_hide: bool = False,
        autostart_enabled: bool = False,
        scoreboard_ocr_enabled: bool = False,
        debug_mode: bool = False,
        auto_detect_playlist: bool = True,
        active_playlist_id: int = 11,
        can_restore_previous: bool = False,
        game_active: bool = False,
        simulate_mode: bool = False,
        expand_hotkey: str = "F8",
        lock_hotkey: str = "F9",
        restore_hotkey: str = "F10",
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._icon_active = create_tray_icon(active=True)
        self._icon_sleep = create_tray_icon(active=False)

        self._tray = QSystemTrayIcon(
            self._icon_active if game_active else self._icon_sleep,
            parent,
        )

        self._menu = QMenu()

        self._status_action = QAction(self._menu)
        self._status_action.setEnabled(False)
        self._menu.addAction(self._status_action)
        self._menu.addSeparator()

        self._dashboard_action = QAction("Abrir Estadísticas (App)", self._menu)
        bold_font = self._dashboard_action.font()
        bold_font.setBold(True)
        self._dashboard_action.setFont(bold_font)
        self._dashboard_action.triggered.connect(
            lambda _c: self.open_dashboard_requested.emit()
        )
        self._menu.addAction(self._dashboard_action)
        self._menu.addSeparator()

        self._expand_action = QAction(f"Expandir / Contraer ({expand_hotkey})", self._menu)
        self._expand_action.setCheckable(True)
        self._expand_action.setChecked(expanded)
        self._expand_action.triggered.connect(lambda _c: self.toggle_expand_requested.emit())
        self._menu.addAction(self._expand_action)

        self._lock_action = QAction(f"Bloquear posición y tamaño ({lock_hotkey})", self._menu)
        self._lock_action.setCheckable(True)
        self._lock_action.setChecked(locked)
        self._lock_action.triggered.connect(lambda _c: self.toggle_lock_requested.emit())
        self._menu.addAction(self._lock_action)

        self._auto_hide_action = QAction("Auto-ocultar en partido", self._menu)
        self._auto_hide_action.setCheckable(True)
        self._auto_hide_action.setChecked(auto_hide)
        self._auto_hide_action.triggered.connect(
            lambda checked: self.toggle_auto_hide_requested.emit(checked)
        )
        self._menu.addAction(self._auto_hide_action)

        self._autostart_action = QAction("Iniciar con Windows", self._menu)
        self._autostart_action.setCheckable(True)
        self._autostart_action.setChecked(autostart_enabled)
        self._autostart_action.triggered.connect(
            lambda checked: self.toggle_autostart_requested.emit(checked)
        )
        self._menu.addAction(self._autostart_action)

        # Playlist submenu
        playlist_menu = self._menu.addMenu("Playlist activa")
        self._playlist_group = QActionGroup(playlist_menu)
        self._playlist_group.setExclusive(True)

        self._auto_playlist_action = QAction("Auto (última jugada)", playlist_menu)
        self._auto_playlist_action.setCheckable(True)
        self._auto_playlist_action.setChecked(auto_detect_playlist)
        self._auto_playlist_action.triggered.connect(
            lambda _c: self.playlist_auto_requested.emit()
        )
        self._playlist_group.addAction(self._auto_playlist_action)
        playlist_menu.addAction(self._auto_playlist_action)
        playlist_menu.addSeparator()

        self._playlist_actions: dict[int, QAction] = {}
        for pid in CORE_PLAYLIST_IDS:
            info = PLAYLISTS[pid]
            act = QAction(info.display_name, playlist_menu)
            act.setCheckable(True)
            act.setChecked((not auto_detect_playlist) and pid == active_playlist_id)
            act.triggered.connect(lambda _c, p=pid: self.playlist_selected.emit(p))
            self._playlist_group.addAction(act)
            playlist_menu.addAction(act)
            self._playlist_actions[pid] = act

        playlist_menu.addSeparator()
        for pid in EXTRA_PLAYLIST_IDS:
            info = PLAYLISTS[pid]
            act = QAction(info.display_name, playlist_menu)
            act.setCheckable(True)
            act.setChecked((not auto_detect_playlist) and pid == active_playlist_id)
            act.triggered.connect(lambda _c, p=pid: self.playlist_selected.emit(p))
            self._playlist_group.addAction(act)
            playlist_menu.addAction(act)
            self._playlist_actions[pid] = act

        self._menu.addSeparator()

        self._restore_action = QAction(
            f"Restaurar última sesión ({restore_hotkey})", self._menu
        )
        self._restore_action.setEnabled(can_restore_previous)
        self._restore_action.triggered.connect(
            lambda _c: self.restore_session_requested.emit()
        )
        self._menu.addAction(self._restore_action)

        new_session_action = QAction("Nueva sesión", self._menu)
        new_session_action.triggered.connect(lambda _c: self.new_session_requested.emit())
        self._menu.addAction(new_session_action)

        # Settings submenu (zero-terminal controls for sharing the .exe)
        settings_menu = self._menu.addMenu("Configuración")

        configure_bridge_action = QAction("Servidor MMR privado (PsyNet)...", settings_menu)
        configure_bridge_action.triggered.connect(
            lambda _c: self.configure_bridge_requested.emit()
        )
        settings_menu.addAction(configure_bridge_action)

        setup_api_action = QAction("Activar / Verificar Stats API de RL", settings_menu)
        setup_api_action.triggered.connect(lambda _c: self.setup_stats_api_requested.emit())
        settings_menu.addAction(setup_api_action)

        self._scoreboard_ocr_action = QAction(
            "Confirmar MMR en marcador (OCR)", settings_menu
        )
        self._scoreboard_ocr_action.setCheckable(True)
        self._scoreboard_ocr_action.setChecked(scoreboard_ocr_enabled)
        self._scoreboard_ocr_action.triggered.connect(
            lambda checked: self.toggle_scoreboard_ocr_requested.emit(checked)
        )
        settings_menu.addAction(self._scoreboard_ocr_action)

        self._debug_mode_action = QAction(
            "Modo debug (mostrar fallos en F8)", settings_menu
        )
        self._debug_mode_action.setCheckable(True)
        self._debug_mode_action.setChecked(debug_mode)
        self._debug_mode_action.triggered.connect(
            lambda checked: self.toggle_debug_mode_requested.emit(checked)
        )
        settings_menu.addAction(self._debug_mode_action)

        check_updates_action = QAction("Comprobar actualizaciones...", settings_menu)
        check_updates_action.triggered.connect(
            lambda _c: self.check_updates_requested.emit()
        )
        settings_menu.addAction(check_updates_action)

        open_data_action = QAction("Abrir carpeta de datos (BD / config)", settings_menu)
        open_data_action.triggered.connect(
            lambda _c: self.open_data_folder_requested.emit()
        )
        settings_menu.addAction(open_data_action)

        open_logs_action = QAction("Abrir archivo de logs (diagnóstico)", settings_menu)
        open_logs_action.triggered.connect(
            lambda _c: self.open_logs_requested.emit()
        )
        settings_menu.addAction(open_logs_action)

        if simulate_mode:
            self._menu.addSeparator()
            sim_action = QAction("Simular partido (+1)", self._menu)
            sim_action.triggered.connect(lambda _c: self.simulate_match_requested.emit())
            self._menu.addAction(sim_action)

            sim_restart_action = QAction("Simular reinicio de RL (probar F10)", self._menu)
            sim_restart_action.triggered.connect(
                lambda _c: self.simulate_restart_requested.emit()
            )
            self._menu.addAction(sim_restart_action)

        self._menu.addSeparator()

        quit_action = QAction("Salir", self._menu)
        quit_action.triggered.connect(lambda _c: self.quit_requested.emit())
        self._menu.addAction(quit_action)

        self._tray.setContextMenu(self._menu)
        self._tray.activated.connect(self._on_tray_activated)
        self.set_game_active(game_active, simulate_mode=simulate_mode)

    def show(self) -> None:
        self._tray.show()

    def hide(self) -> None:
        self._tray.hide()

    def set_game_active(self, active: bool, *, simulate_mode: bool = False) -> None:
        self._tray.setIcon(self._icon_active if active else self._icon_sleep)
        if simulate_mode:
            self._status_action.setText("Estado: Modo Simulador")
            self._tray.setToolTip("RocketStats Overlay — Modo Simulador")
        elif active:
            self._status_action.setText("Estado: Activo (Rocket League detectado)")
            self._tray.setToolTip("RocketStats Overlay — Activo (Rocket League)")
        else:
            self._status_action.setText("Estado: En reposo (esperando a RL)")
            self._tray.setToolTip("RocketStats Overlay — En reposo (esperando a Rocket League)")

    def sync_state(
        self,
        *,
        expanded: bool,
        locked: bool,
        auto_hide: bool,
        autostart_enabled: bool,
        scoreboard_ocr_enabled: bool,
        debug_mode: bool = False,
        auto_detect_playlist: bool,
        active_playlist_id: int,
        can_restore_previous: bool,
    ) -> None:
        self._expand_action.setChecked(expanded)
        self._lock_action.setChecked(locked)
        self._auto_hide_action.setChecked(auto_hide)
        self._autostart_action.setChecked(autostart_enabled)
        self._scoreboard_ocr_action.setChecked(scoreboard_ocr_enabled)
        self._debug_mode_action.setChecked(debug_mode)
        self._restore_action.setEnabled(can_restore_previous)
        if auto_detect_playlist:
            self._auto_playlist_action.setChecked(True)
        elif active_playlist_id in self._playlist_actions:
            self._playlist_actions[active_playlist_id].setChecked(True)

    def show_message(self, title: str, message: str) -> None:
        if self._tray.supportsMessages():
            self._tray.showMessage(title, message, QSystemTrayIcon.MessageIcon.Information, 2500)

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason == QSystemTrayIcon.ActivationReason.DoubleClick:
            self.open_dashboard_requested.emit()
