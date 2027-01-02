"""Settings dialog for configuring the private Go PsyNet MMR bridge."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
)

from src.collectors.mmr_bridge_client import (
    DEFAULT_BRIDGE_URL,
    BridgeAuthError,
    BridgeUnavailableError,
    check_bridge_health,
    fetch_player_mmr,
)
from src.models import PLAYLIST_DISPLAY_ORDER, playlist_display_name
from src.ui.tray import create_tray_icon


class BridgeSettingsDialog(QDialog):
    """Dark-themed settings dialog so friends can paste their bridge key without editing JSON."""

    def __init__(
        self,
        *,
        enabled: bool,
        bridge_url: str,
        api_key: str,
        platform: str,
        player_id: str,
        parent: object | None = None,
    ) -> None:
        super().__init__(parent)  # type: ignore[arg-type]
        self.setWindowTitle("RocketStats — Servidor MMR privado (PsyNet)")
        self.setWindowIcon(create_tray_icon(active=True))
        self.setFixedWidth(480)
        self.setWindowFlags(
            self.windowFlags() & ~Qt.WindowType.WindowContextHelpButtonHint
        )

        self.setStyleSheet(
            """
            QDialog {
                background-color: #0D1117;
                color: #F8FAFC;
            }
            QLabel {
                color: #E2E8F0;
                font-size: 12px;
            }
            QLabel#title {
                color: #F8FAFC;
                font-size: 15px;
                font-weight: bold;
            }
            QLabel#hintBox {
                background-color: #161B22;
                border: 1px solid #30363D;
                border-radius: 8px;
                color: #94A3B8;
                padding: 8px 10px;
                font-size: 11px;
            }
            QCheckBox {
                color: #F8FAFC;
                spacing: 8px;
                font-size: 12px;
            }
            QLineEdit, QComboBox {
                background-color: #161B22;
                color: #F8FAFC;
                border: 1px solid #30363D;
                border-radius: 6px;
                padding: 6px 8px;
                font-size: 12px;
            }
            QLineEdit:focus, QComboBox:focus {
                border-color: #38BDF8;
            }
            QPushButton#primaryBtn {
                background-color: #10B981;
                color: #052E16;
                border: none;
                border-radius: 7px;
                padding: 8px 16px;
                font-weight: bold;
                font-size: 12px;
            }
            QPushButton#primaryBtn:hover {
                background-color: #34D399;
            }
            QPushButton#secondaryBtn {
                background-color: transparent;
                color: #CBD5E1;
                border: 1px solid #30363D;
                border-radius: 7px;
                padding: 7px 12px;
                font-size: 12px;
            }
            QPushButton#secondaryBtn:hover {
                color: #F8FAFC;
                border-color: #64748B;
            }
            """
        )

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(12)

        title = QLabel("Servidor MMR privado (PsyNet Bridge)", self)
        title.setObjectName("title")
        layout.addWidget(title)

        self._enabled_cb = QCheckBox(
            "Activar consulta al servidor MMR al abrir RL y como respaldo post-partido",
            self,
        )
        self._enabled_cb.setChecked(enabled)
        layout.addWidget(self._enabled_cb)

        form = QFormLayout()
        form.setSpacing(8)

        self._url_input = QLineEdit(bridge_url or DEFAULT_BRIDGE_URL, self)
        self._url_input.setPlaceholderText(DEFAULT_BRIDGE_URL)
        form.addRow("URL del servidor:", self._url_input)

        key_row = QHBoxLayout()
        self._key_input = QLineEdit(api_key, self)
        self._key_input.setEchoMode(QLineEdit.EchoMode.Password)
        self._key_input.setPlaceholderText("Pega aquí tu clave personal")
        key_row.addWidget(self._key_input, 1)

        self._show_key_btn = QPushButton("Ver", self)
        self._show_key_btn.setObjectName("secondaryBtn")
        self._show_key_btn.setCheckable(True)
        self._show_key_btn.toggled.connect(self._toggle_key_visibility)
        key_row.addWidget(self._show_key_btn)
        form.addRow("Clave (API Key):", key_row)

        self._platform_combo = QComboBox(self)
        self._platform_combo.addItems(["", "steam", "epic", "ps4", "xbox", "switch"])
        idx = self._platform_combo.findText(platform.strip().lower())
        if idx >= 0:
            self._platform_combo.setCurrentIndex(idx)
        form.addRow("Plataforma (auto):", self._platform_combo)

        self._player_id_input = QLineEdit(player_id, self)
        self._player_id_input.setPlaceholderText("Se detecta automáticamente al abrir Rocket League")
        form.addRow("ID jugador (auto):", self._player_id_input)

        layout.addLayout(form)

        hint = QLabel(
            "<b>Solo consulta en 2 momentos:</b> 1) Al abrir Rocket League para mostrar "
            "tu MMR real del último modo jugado; 2) Tras acabar un partido únicamente si "
            "logs, Stats API y OCR no lograron obtener el MMR tras esperar unos segundos.<br/>"
            "Si dejas plataforma e ID vacíos, se rellenarán solos al abrir Rocket League.",
            self,
        )
        hint.setObjectName("hintBox")
        hint.setWordWrap(True)
        hint.setTextFormat(Qt.TextFormat.RichText)
        layout.addWidget(hint)

        btn_row = QHBoxLayout()
        test_btn = QPushButton("Probar conexión", self)
        test_btn.setObjectName("secondaryBtn")
        test_btn.clicked.connect(self._on_test_clicked)
        btn_row.addWidget(test_btn)

        btn_row.addStretch(1)

        cancel_btn = QPushButton("Cancelar", self)
        cancel_btn.setObjectName("secondaryBtn")
        cancel_btn.clicked.connect(self.reject)
        btn_row.addWidget(cancel_btn)

        save_btn = QPushButton("Guardar", self)
        save_btn.setObjectName("primaryBtn")
        save_btn.setDefault(True)
        save_btn.clicked.connect(self.accept)
        btn_row.addWidget(save_btn)

        layout.addLayout(btn_row)

    def _toggle_key_visibility(self, visible: bool) -> None:
        self._key_input.setEchoMode(
            QLineEdit.EchoMode.Normal if visible else QLineEdit.EchoMode.Password
        )
        self._show_key_btn.setText("Ocultar" if visible else "Ver")

    def _on_test_clicked(self) -> None:
        url = self.bridge_url
        key = self.bridge_api_key
        plat = self.player_platform
        pid = self.player_id

        try:
            health = check_bridge_health(url, timeout=8.0)
        except BridgeUnavailableError as exc:
            QMessageBox.warning(self, "Error de conexión", str(exc))
            return

        if key and plat and pid:
            try:
                res = fetch_player_mmr(url, key, plat, pid, timeout=15.0, reason="gui_test")
            except (BridgeAuthError, BridgeUnavailableError) as exc:
                QMessageBox.warning(self, "Error consultando /v1/mmr", str(exc))
                return
            lines = [
                f"Conexión HTTPS correcta con {url}",
                f"Estado /health: {health.get('status', 'ok')} (en pausa: {health.get('in_cooldown', False)})",
                f"Playlists recibidas: {len(res.playlists)} (caché: {res.cached})",
            ]
            for pl_id in PLAYLIST_DISPLAY_ORDER:
                pl = res.playlists.get(pl_id)
                if pl is not None:
                    pl_label = playlist_display_name(pl_id)
                    lines.append(f"  • {pl_label}: {pl.skill_rating} MMR ({pl.tier_name})")
            QMessageBox.information(self, "Servidor MMR conectado", "\n".join(lines))
            return

        QMessageBox.information(
            self,
            "Servidor MMR accesible",
            (
                f"Conexión HTTPS correcta con {url}\n"
                f"Estado /health: {health.get('status', 'ok')}\n\n"
                "Pega tu clave personal (y abre Rocket League para autodetectar tu ID) "
                "para probar la lectura de MMR."
            ),
        )

    @property
    def bridge_enabled(self) -> bool:
        return self._enabled_cb.isChecked()

    @property
    def bridge_url(self) -> str:
        return self._url_input.text().strip().rstrip("/")

    @property
    def bridge_api_key(self) -> str:
        return self._key_input.text().strip()

    @property
    def player_platform(self) -> str:
        return self._platform_combo.currentText().strip().lower()

    @property
    def player_id(self) -> str:
        return self._player_id_input.text().strip()
