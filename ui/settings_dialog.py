#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ZapretPass UI - Диалог настроек (ТЗ №44, v3)
Управляет:
  - модулем DoT (радиокнопки: off / DoT / заглушки)
  - DNS в NetworkManager (инструмент выбора с пресетами)
Статусы детектора: ours / foreign / system / plain / none.
"""
import json
import subprocess
from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel,
    QPushButton, QGroupBox, QMessageBox, QRadioButton,
    QButtonGroup, QProgressBar, QLineEdit, QCheckBox,
    QScrollArea, QWidget, QFormLayout
)
from PyQt6.QtCore import pyqtSignal
from core.dot_detector import detect_dot_status, can_manage_dot


SCRIPT_PATH = "/opt/zapret/scripts/zapretpass-dot.sh"

PRESETS = [
    ("Quad9 (🇨🇭 Швейцария)",         "9.9.9.9,149.112.112.112"),
    ("Cloudflare (🇺🇸 США, anycast)", "1.1.1.1,1.0.0.1"),
    ("AdGuard (🇨🇾 Кипр)",            "94.140.14.14,94.140.15.15"),
    ("OpenDNS (🇺🇸 США, Cisco)",      "208.67.222.222,208.67.220.220"),
    ("Yandex (🇷🇺 domestic fallback)", "77.88.8.8,77.88.8.1"),
]


class DNSChoiceDialog(QDialog):
    """Диалог явного выбора DNS для NetworkManager."""

    def __init__(self, gateway: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Выбор DNS")
        self.setMinimumWidth(420)
        self.setModal(True)
        self.gateway = gateway
        self.chosen_value = ""
        self._setup_ui()

    def _setup_ui(self):
        layout = QVBoxLayout(self)
        layout.setSpacing(12)
        layout.setContentsMargins(16, 16, 16, 16)

        # Пресеты
        preset_group = QGroupBox("Пресеты (независимые юрисдикции)")
        preset_layout = QVBoxLayout(preset_group)
        self.preset_radio_group = QButtonGroup(self)
        for i, (label, value) in enumerate(PRESETS):
            rb = QRadioButton(f"{label}  —  {value}")
            self.preset_radio_group.addButton(rb, i)
            preset_layout.addWidget(rb)
        layout.addWidget(preset_group)

        # Роутер
        router_group = QGroupBox(f"Роутер (шлюз: {self.gateway or 'не определён'})")
        router_layout = QVBoxLayout(router_group)
        self.radio_router = QRadioButton("Использовать роутер как DNS")
        self.radio_router.setEnabled(bool(self.gateway))
        self.preset_radio_group.addButton(self.radio_router, 100)
        router_layout.addWidget(self.radio_router)
        layout.addWidget(router_group)

        # Авто/пусто
        auto_group = QGroupBox("Авто-конфигурация")
        auto_layout = QVBoxLayout(auto_group)
        self.radio_auto = QRadioButton("Авто (DHCP)")
        self.radio_empty = QRadioButton("Пустой (без DNS — только для продвинутых)")
        self.preset_radio_group.addButton(self.radio_auto, 200)
        self.preset_radio_group.addButton(self.radio_empty, 201)
        auto_layout.addWidget(self.radio_auto)
        auto_layout.addWidget(self.radio_empty)
        layout.addWidget(auto_group)

        # Вручную
        manual_group = QGroupBox("Вручную")
        manual_layout = QVBoxLayout(manual_group)
        self.radio_manual = QRadioButton("Ввести IP вручную (через запятую)")
        self.preset_radio_group.addButton(self.radio_manual, 300)
        self.manual_edit = QLineEdit()
        self.manual_edit.setPlaceholderText("например: 9.9.9.9,1.1.1.1")
        self.manual_edit.setEnabled(False)
        manual_layout.addWidget(self.radio_manual)
        manual_layout.addWidget(self.manual_edit)
        layout.addWidget(manual_group)

        # Сохранить как базу
        self.chk_save_backup = QCheckBox(
            "💾 Сохранить как базовое состояние для отката"
        )
        self.chk_save_backup.setToolTip(
            "Обновит /var/lib/zapretpass/nm-backup.json.\n"
            "Откат (disable-nm) вернёт именно это состояние."
        )
        layout.addWidget(self.chk_save_backup)

        # Кнопки
        btn_layout = QHBoxLayout()
        btn_layout.addStretch()
        btn_apply = QPushButton("Применить")
        btn_apply.clicked.connect(self._on_apply)
        btn_cancel = QPushButton("Отмена")
        btn_cancel.clicked.connect(self.reject)
        btn_layout.addWidget(btn_apply)
        btn_layout.addWidget(btn_cancel)
        layout.addLayout(btn_layout)

    def _on_apply(self):
        checked_id = self.preset_radio_group.checkedId()
        if checked_id < 0:
            QMessageBox.warning(self, "Не выбрано", "Выберите вариант DNS.")
            return
        if 0 <= checked_id < 100:
            self.chosen_value = PRESETS[checked_id][1]
        elif checked_id == 100:
            self.chosen_value = self.gateway
        elif checked_id == 200:
            self.chosen_value = "auto"
        elif checked_id == 201:
            self.chosen_value = "empty"
        elif checked_id == 300:
            v = self.manual_edit.text().strip()
            if not v:
                QMessageBox.warning(self, "Пустое поле", "Введите хотя бы один IP.")
                return
            self.chosen_value = v
        self.accept()


class SettingsDialog(QDialog):
    """Диалог настроек приложения."""

    execute_sudo = pyqtSignal(list, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("⚙ Настройки ZapretPass")
        self.setMinimumWidth(520)
        self.setModal(True)
        self._original_radio_id = 0
        self._nm_info_cache = {}
        self._setup_ui()
        self._refresh_dot_status()
        self._refresh_nm_info()

    def _setup_ui(self):
        layout = QVBoxLayout(self)
        layout.setSpacing(12)
        layout.setContentsMargins(16, 16, 16, 16)

        # === Группа DoT ===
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
        self.radio_group.addButton(self.radio_dot_anticensor, 2)
        dns_layout.addWidget(self.radio_dot_anticensor)

        self.radio_doh = QRadioButton("🔒 DoH (скоро)")
        self.radio_doh.setEnabled(False)
        self.radio_group.addButton(self.radio_doh, 3)
        dns_layout.addWidget(self.radio_doh)

        self.dot_status_label = QLabel("Статус: проверка...")
        self.dot_status_label.setStyleSheet("font-size: 10pt; margin: 8px 0 0 20px;")
        self.dot_status_label.setWordWrap(True)
        dns_layout.addWidget(self.dot_status_label)

        layout.addWidget(dns_group)

        # === Группа NetworkManager ===
        nm_group = QGroupBox("NetworkManager (DNS)")
        nm_layout = QVBoxLayout(nm_group)

        self.nm_current_label = QLabel("Текущее: ...")
        self.nm_current_label.setWordWrap(True)
        nm_layout.addWidget(self.nm_current_label)

        self.nm_backup_label = QLabel("Бэкап для отката: ...")
        self.nm_backup_label.setWordWrap(True)
        nm_layout.addWidget(self.nm_backup_label)

        self.nm_resolve_label = QLabel("Системный резолв: ...")
        self.nm_resolve_label.setWordWrap(True)
        nm_layout.addWidget(self.nm_resolve_label)

        btn_nm_layout = QHBoxLayout()
        self.btn_choose_dns = QPushButton("🎯 Выбрать DNS...")
        self.btn_choose_dns.clicked.connect(self._on_choose_dns)
        btn_nm_layout.addWidget(self.btn_choose_dns)
        btn_nm_layout.addStretch()
        nm_layout.addLayout(btn_nm_layout)

        layout.addWidget(nm_group)

        # === Прогресс ===
        self.progress_bar = QProgressBar()
        self.progress_bar.setVisible(False)
        layout.addWidget(self.progress_bar)

        layout.addStretch()

        # === Кнопки ===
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

        self.radio_off.setEnabled(manageable)
        can_enable = manageable and result.status in ("ours", "foreign", "none")
        self.radio_dot_standard.setEnabled(can_enable)

        if not manageable:
            self.radio_dot_standard.setToolTip("Наш модуль не установлен. Запустите install.sh.")
        elif result.status == "foreign":
            self.radio_dot_standard.setToolTip(
                "Включение остановит штатный dnscrypt-proxy.service и запустит наш юнит."
            )
        elif result.status == "system":
            self.radio_dot_standard.setToolTip(
                f"🔒 Системный DoT ({result.process}). Управляется через resolvectl."
            )
        elif result.status == "plain":
            self.radio_dot_standard.setToolTip(
                f"⚠ {result.process} занимает порт 53.\n"
                f"Остановите вручную: sudo systemctl disable --now {result.process}"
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

    def _refresh_nm_info(self):
        """Читает zapretpass-dot.sh nm-info (без sudo)."""
        try:
            r = subprocess.run(
                [SCRIPT_PATH, "nm-info"],
                capture_output=True, text=True, timeout=5
            )
            if r.returncode == 0 and r.stdout.strip():
                self._nm_info_cache = json.loads(r.stdout)
        except Exception as e:
            self._nm_info_cache = {}

        info = self._nm_info_cache
        conn = info.get("connection") or "(нет активного соединения)"
        method = info.get("method") or "?"
        dns = info.get("dns") or "(пусто)"
        gateway = info.get("gateway") or ""

        self.nm_current_label.setText(
            f"<b>Соединение:</b> {conn}<br>"
            f"<b>Метод:</b> {method}  •  <b>DNS:</b> {dns}"
        )

        backup = info.get("backup")
        if backup:
            b_dns = backup.get("ipv4_dns") or "(пусто)"
            b_auto = backup.get("ipv4_ignore_auto_dns") or "?"
            self.nm_backup_label.setText(
                f"<b>Бэкап (куда вернётся откат):</b> dns={b_dns}, ignore-auto={b_auto}"
            )
        else:
            self.nm_backup_label.setText(
                "<b>Бэкап:</b> ❌ нет (откат ничего не изменит, NM не трогаем)"
            )

        sys_ok = info.get("system_resolve", False)
        if sys_ok:
            txt = "🟢 Системный резолв работает"
        else:
            txt = "⚠ Системный резолв не отвечает (работают только браузеры со своим DoH)"
        self.nm_resolve_label.setText(txt)

    def _on_radio_changed(self, button):
        self.btn_apply.setEnabled(self.radio_group.checkedId() != self._original_radio_id)

    def _on_apply(self):
        selected_id = self.radio_group.checkedId()
        if selected_id == 0:
            action = "disable"
            msg = "Выключение защищённого DNS потребует прав администратора.\nВведите пароль."
        elif selected_id == 1:
            action = "enable"
            msg = "Включение защищённого DNS потребует прав администратора.\nВведите пароль."
        else:
            QMessageBox.information(self, "Недоступно", "Этот режим ещё не реализован.")
            return

        self.progress_bar.setVisible(True)
        self.progress_bar.setRange(0, 0)
        self.btn_apply.setEnabled(False)
        self.radio_off.setEnabled(False)
        self.radio_dot_standard.setEnabled(False)

        self.password_requested = True
        self._pending_action = action
        self.execute_sudo.emit([SCRIPT_PATH, action], msg)

    def _on_rollback(self):
        if self._original_radio_id == 1:
            self.radio_dot_standard.setChecked(True)
        else:
            self.radio_off.setChecked(True)
        self.btn_rollback.setVisible(False)
        self.progress_bar.setVisible(False)
        self.btn_apply.setEnabled(False)
        self._refresh_dot_status()

    def _on_choose_dns(self):
        gateway = self._nm_info_cache.get("gateway", "")
        dlg = DNSChoiceDialog(gateway, self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        args = [SCRIPT_PATH, "nm-set-dns", dlg.chosen_value]
        if dlg.chk_save_backup.isChecked():
            args.append("--save-backup")
        msg = "Изменение DNS в NetworkManager потребует прав администратора.\nВведите пароль."
        self.progress_bar.setVisible(True)
        self.progress_bar.setRange(0, 0)
        self.btn_choose_dns.setEnabled(False)
        self.execute_sudo.emit(args, msg)

    def on_sudo_result(self, success: bool, message: str):
        self.progress_bar.setRange(0, 100)
        if success:
            self.progress_bar.setValue(100)
            self.progress_bar.setFormat("✅ Успешно применено")
            self._refresh_dot_status()
            self._refresh_nm_info()
            QMessageBox.information(self, "Успех", "Настройки применены.")
        else:
            self.progress_bar.setValue(0)
            self.progress_bar.setFormat("❌ Ошибка")
            self.radio_off.setEnabled(True)
            self.radio_dot_standard.setEnabled(True)
            self.btn_choose_dns.setEnabled(True)
            self.btn_rollback.setVisible(True)
            self.btn_apply.setEnabled(True)
            QMessageBox.critical(self, "Ошибка", f"Не удалось применить:\n{message}")
