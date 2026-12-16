"""Zero-terminal first-run setup dialog for standalone RocketStats.exe users."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
)

from src.ui.tray import create_tray_icon


class FirstRunSetupDialog(QDialog):
    """Minimal dark setup wizard shown once so friends need zero terminal steps."""

    def __init__(
        self,
        *,
        stats_api_already_enabled: bool,
        autostart_default: bool = True,
        player_name: str = "",
        parent: object | None = None,
    ) -> None:
        super().__init__(parent)  # type: ignore[arg-type]
        self.setWindowTitle("RocketStats — Configuración inicial")
        self.setWindowIcon(create_tray_icon(active=True))
        self.setFixedWidth(440)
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
            }
            QLabel#title {
                color: #F8FAFC;
                font-size: 16px;
                font-weight: bold;
            }
            QLabel#subtitle {
                color: #94A3B8;
                font-size: 11px;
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
            QLineEdit {
                background-color: #161B22;
                color: #F8FAFC;
                border: 1px solid #30363D;
                border-radius: 6px;
                padding: 6px 10px;
                font-size: 12px;
            }
            QLineEdit:focus {
                border: 1px solid #38BDF8;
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
                color: #94A3B8;
                border: 1px solid #30363D;
                border-radius: 7px;
                padding: 8px 14px;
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

        title = QLabel("Bienvenido a RocketStats", self)
        title.setObjectName("title")
        layout.addWidget(title)

        subtitle = QLabel(
            "Overlay 100 % EAC-Safe • Juega en modo Ventana sin bordes (Borderless)",
            self,
        )
        subtitle.setObjectName("subtitle")
        layout.addWidget(subtitle)

        stats_label = (
            "Stats API de Rocket League ya está activa (TAStatsAPI.ini)"
            if stats_api_already_enabled
            else "Activar Stats API oficial de Rocket League (TAStatsAPI.ini)"
        )
        self._stats_cb = QCheckBox(stats_label, self)
        self._stats_cb.setChecked(True)
        layout.addWidget(self._stats_cb)

        self._autostart_cb = QCheckBox(
            "Iniciar automáticamente con Windows (en reposo, ~0 % CPU)",
            self,
        )
        self._autostart_cb.setChecked(autostart_default)
        layout.addWidget(self._autostart_cb)

        name_label = QLabel("Tu nombre visible en Rocket League (opcional, para MVP):", self)
        name_label.setFont(QFont("Segoe UI", 9))
        layout.addWidget(name_label)

        self._name_input = QLineEdit(self)
        self._name_input.setPlaceholderText("Ej: TuNickDeEpicOSteam")
        self._name_input.setText(player_name)
        layout.addWidget(self._name_input)

        hint = QLabel(
            "<b>Cómo funciona:</b> RocketStats se queda dormido en la bandeja del sistema y "
            "aparece solo cuando abres Rocket League.<br/>"
            "<b>Atajos en juego:</b> <b>F8</b> gráfica/historial • <b>F9</b> mover posición • "
            "<b>F10</b> restaurar última sesión (antes del 1.er partido).",
            self,
        )
        hint.setObjectName("hintBox")
        hint.setWordWrap(True)
        hint.setTextFormat(Qt.TextFormat.RichText)
        layout.addWidget(hint)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)

        skip_btn = QPushButton("Más tarde", self)
        skip_btn.setObjectName("secondaryBtn")
        skip_btn.clicked.connect(self.reject)
        btn_row.addWidget(skip_btn)

        save_btn = QPushButton("Guardar y empezar", self)
        save_btn.setObjectName("primaryBtn")
        save_btn.setDefault(True)
        save_btn.clicked.connect(self.accept)
        btn_row.addWidget(save_btn)

        layout.addLayout(btn_row)

    @property
    def enable_stats_api(self) -> bool:
        return self._stats_cb.isChecked()

    @property
    def enable_autostart(self) -> bool:
        return self._autostart_cb.isChecked()

    @property
    def player_name(self) -> str:
        return self._name_input.text().strip()
