#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ZapretPass UI - Диалог настроек (ТЗ №44, v2: радиокнопки)
Статусы детектора: ours / foreign / system / plain / none.
"""
from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel,
    QPushButton, QGroupBox, QMessageBox, QRadioButton,
    QButtonGroup, QProgressBar
)
from PyQt6.QtCore import pyqtSignal
from core.dot_detector import detect_dot_status, can_manage_dot


class SettingsDialog(QDialog):
    """Диалог настроек приложения."""

    execute_sudo = pyqtSignal(list, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("⚙ Настройки ZapretPass")
        self.setMinimumWidth(480)
        self.setModal(True)
        self._original_radio_id = 0
        self._setup_ui()
        self._refresh_dot_status()

    def _setup_ui(self):
        layout = QVBoxLayout(self)
        layout.setSpacing(16)
        layout.setContentsMargins(16, 16, 16, 16)

        dns_group = QGroupBox("Защищённый DNS (DoT/DoH)")
        dns_layout = QVBoxLayout(dns_group)

        self.radio_group = QButtonGroup(self)

        self.radio_off = QRadioButton("⚪ Отключено")
        self.radio_off.setToolTip("Вернуть DNS, который был до включения ZapretPass DoT")
        self.radio_group.addButton(self.radio_off, 0)
        dns_layout.addWidget(self.radio_off)

        self.radio_dot_standard = QRadioButton("🟢 DoT стандартный (защита от прослушивания)")
        self.radio_dot_standard.setToolTip("Шифрует DNS через наш dnscrypt-proxy (127.0.0.1:53)")
        self.radio_group.addButton(self.radio_dot_standard, 1)
        dns_layout.addWidget(self.radio_dot_standard)

        self.radio_dot_anticensor = QRadioButton("🛡 DoT + anti-censorship (скоро)")
        self.radio_dot_anticensor.setEnabled(False)
        self.radio_dot_anticensor.setToolTip("Заглушка: будет реализовано позже")
        self.radio_group.addButton(self.radio_dot_anticensor, 2)
        dns_layout.addWidget(self.radio_dot_anticensor)

        self.radio_doh = QRadioButton("🔒 DoH (скоро)")
        self.radio_doh.setEnabled(False)
        self.radio_doh.setToolTip("Заглушка: будет реализовано позже")
        self.radio_group.addButton(self.radio_doh, 3)
        dns_layout.addWidget(self.radio_doh)

        self.dot_status_label = QLabel("Статус: проверка...")
        self.dot_status_label.setStyleSheet("font-size: 10pt; margin: 10px 0 0 20px;")
        self.dot_status_label.setWordWrap(True)
        dns_layout.addWidget(self.dot_status_label)

        layout.addWidget(dns_group)

        self.progress_bar = QProgressBar()
        self.progress_bar.setVisible(False)
        layout.addWidget(self.progress_bar)

        layout.addStretch()

        btn_layout = QHBoxLayout()

        self.btn_rollback = QPushButton("↩ Вернуть выбор")
        self.btn_rollback.setVisible(False)
        self.btn_rollback.clicked.connect(self._on_rollback)
        btn_layout.addWidget(self.btn_rollback)

        btn_layout.addStretch()

        self.btn_apply = QPushButton("💾 Применить")
        self.btn_apply.setEnabled(False)
        self.btn_apply.clicked.connect(self._on_apply)
        btn_layout.addWidget(self.btn_apply)

        self.btn_close = QPushButton("Закрыть")
        self.btn_close.clicked.connect(self.reject)
        btn_layout.addWidget(self.btn_close)

        layout.addLayout(btn_layout)

        self.radio_group.buttonClicked.connect(self._on_radio_changed)

    def _refresh_dot_status(self):
        """Синхронизирует UI с реальным состоянием системы."""
        result = detect_dot_status()
        self._current_dot_status = result.status
        manageable = can_manage_dot()

        if result.status == "ours":
            the_text = "🟢 Активен (модуль ZapretPass)"
        elif result.status == "foreign":
            the_text = "🔒 Активен штатный dnscrypt-proxy (не управляется ZapretPass)"
            if result.error:
                the_text += "\n" + result.error
        elif result.status == "system":
            the_text = f"🟢 Активен системный DoT ({result.process})"
        elif result.status == "plain":
            the_text = f"🟡 Резолвер без шифрования ({result.process})"
        else:
            the_text = "⚪ Отсутствует"

        self.dot_status_label.setText(f"Текущее состояние: {the_text}")

        for btn in self.radio_group.buttons():
            btn.blockSignals(True)

        if result.status == "ours":
            self.radio_dot_standard.setChecked(True)
        else:
            self.radio_off.setChecked(True)

        # Управление доступно, только если наш модуль установлен
        self.radio_off.setEnabled(manageable)

        # Включить наш DoT можно: ours (уже включён), foreign (takeover), none (порт свободен)
        can_enable = manageable and result.status in ("ours", "foreign", "none")
        self.radio_dot_standard.setEnabled(can_enable)

        if not manageable:
            self.radio_dot_standard.setToolTip(
                "Наш модуль не установлен. Запустите install.sh для установки."
            )
        elif result.status == "foreign":
            self.radio_dot_standard.setToolTip(
                "Включение остановит штатный dnscrypt-proxy.service и запустит наш юнит."
            )
        elif result.status == "system":
            self.radio_dot_standard.setToolTip(
                f"🔒 Системный DoT ({result.process}).\n"
                "Управляется через NetworkManager или resolvectl — ZapretPass его не трогает."
            )
        elif result.status == "plain":
            self.radio_dot_standard.setToolTip(
                f"⚠ {result.process} занимает порт 53.\n"
                f"Остановите его вручную: sudo systemctl disable --now {result.process}"
            )
        else:
            self.radio_dot_standard.setToolTip(
                "Шифрует DNS через наш dnscrypt-proxy (127.0.0.1:53)"
            )

        for btn in self.radio_group.buttons():
            btn.blockSignals(False)

        self._original_radio_id = self.radio_group.checkedId()
        self.btn_apply.setEnabled(False)
        self.btn_rollback.setVisible(False)
        self.progress_bar.setVisible(False)

    def _on_radio_changed(self, button):
        self.btn_apply.setEnabled(self.radio_group.checkedId() != self._original_radio_id)

    def _on_apply(self):
        selected_id = self.radio_group.checkedId()

        if selected_id == 0:
            action = "disable"
            msg = ("Выключение защищённого DNS потребует прав администратора.\n"
                   "Введите пароль для выполнения настройки.")
        elif selected_id == 1:
            action = "enable"
            msg = ("Включение защищённого DNS потребует прав администратора.\n"
                   "Введите пароль для выполнения настройки.")
        else:
            QMessageBox.information(self, "Недоступно", "Этот режим ещё не реализован.")
            return

        self.progress_bar.setVisible(True)
        self.progress_bar.setRange(0, 0)  # индикатор процесса
        self.btn_apply.setEnabled(False)
        self.radio_off.setEnabled(False)
        self.radio_dot_standard.setEnabled(False)

        self.password_requested = True
        self._pending_action = action
        self.execute_sudo.emit(["/opt/zapret/scripts/zapretpass-dot.sh", action], msg)

    def _on_rollback(self):
        """Возвращает выбор радиокнопки к исходному состоянию (без системных действий)."""
        if self._original_radio_id == 1:
            self.radio_dot_standard.setChecked(True)
        else:
            self.radio_off.setChecked(True)
        self.btn_rollback.setVisible(False)
        self.progress_bar.setVisible(False)
        self.btn_apply.setEnabled(False)
        self._refresh_dot_status()

    def on_sudo_result(self, success: bool, message: str):
        self.progress_bar.setRange(0, 100)
        if success:
            self.progress_bar.setValue(100)
            self.progress_bar.setFormat("✅ Успешно применено")
            self._refresh_dot_status()
            QMessageBox.information(self, "Успех", "Настройки DoT успешно применены.")
        else:
            self.progress_bar.setValue(0)
            self.progress_bar.setFormat("❌ Ошибка")
            self.radio_off.setEnabled(True)
            self.radio_dot_standard.setEnabled(True)
            self.btn_rollback.setVisible(True)
            self.btn_apply.setEnabled(True)
            QMessageBox.critical(self, "Ошибка", f"Не удалось применить настройки:\n{message}")
