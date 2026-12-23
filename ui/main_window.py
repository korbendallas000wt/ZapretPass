#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ZapretPass UI - Главное окно
Каркас: вкладки сверху, панель управления (статус + индикатор + кнопки) снизу в GroupBox.
"""
from pathlib import Path

from PyQt6.QtWidgets import (
    QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QPushButton, QLabel, QTabWidget, QGroupBox, QSizePolicy,
    QMessageBox
)
from PyQt6.QtCore import Qt, pyqtSignal, QThread, QTimer
from PyQt6.QtGui import QFont
from PyQt6.QtGui import QIcon
from PyQt6.QtGui import QAction
from .update_indicator import UpdateIndicator
from .about_dialog import AboutDialog, UpdateCheckerWorker
from .settings_dialog import SettingsDialog
from .system_info_dialog import SystemInfoDialog
from .install_manager_dialog import LifecycleManagerDialog
from core.updater import check_for_updates, UpdateInfo

# Импорты ядра
import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core import service, sudo

# Импорты виджетов вкладок
from .site_passport import SitePassportWidget




from PyQt6.QtCore import QThread, pyqtSignal
from PyQt6.QtWidgets import QMessageBox


class RestoreBaselineWorker(QThread):
    """Minimal worker for baseline restore action."""
    result_ready = pyqtSignal(bool, str)

    def run(self):
        try:
            from core.zapret_config import ZapretConfigManager
            ok, msg = ZapretConfigManager.restore_baseline(restart=True)
        except Exception as e:
            ok, msg = False, str(e)
        self.result_ready.emit(ok, msg)

class ServiceWorker(QThread):
    """Фоновый поток для операций с сервисом (старт/стоп/рестарт).
    
    Пароль передаётся как параметр конструктора (запрашивается в главном потоке).
    """
    
    operation_finished = pyqtSignal(bool, str)  # (успех, сообщение)
    
    def __init__(self, operation: str, password: str, parent=None):
        super().__init__(parent)
        self.operation = operation
        self._password = password
    
    def run(self):
        try:
            # Выполняем операцию с переданным паролем
            if self.operation == "start":
                ok, msg = service.start(self._password)
            elif self.operation == "stop":
                ok, msg = service.stop(self._password)
            elif self.operation == "restart":
                ok, msg = service.restart(self._password)
            else:
                ok, msg = False, f"Неизвестная операция: {self.operation}"
            
            self.operation_finished.emit(ok, msg)
        
        except Exception as e:
            self.operation_finished.emit(False, f"Ошибка: {str(e)}")


class DotToggleWorker(QThread):
    """Фоновый поток для команд zapretpass-dot.sh через sudo."""
    finished_signal = pyqtSignal(bool, str)
    
    def __init__(self, args, password: str, parent=None):
        super().__init__(parent)
        # Совместимость: если пришёл строкой (старые вызовы) — оборачиваем в список
        self.args = [args] if isinstance(args, str) else list(args)
        self.password = password

    def run(self):
        import subprocess
        script_path = "/opt/zapret/scripts/zapretpass-dot.sh"
        try:
            if not Path(script_path).exists():
                self.finished_signal.emit(False, f"Скрипт не найден: {script_path}\nЗапустите install.sh")
                return
            process = subprocess.Popen(
                ['sudo', '-S', script_path] + self.args,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
            )
            stdout, stderr = process.communicate(input=self.password + "\n", timeout=30)
            if process.returncode == 0:
                self.finished_signal.emit(True, "Успешно")
            else:
                err_lines = [l for l in (stderr or "").splitlines() if "[sudo]" not in l and "password" not in l.lower()]
                self.finished_signal.emit(False, "\n".join(err_lines).strip() or "Ошибка")
        except subprocess.TimeoutExpired:
            self.finished_signal.emit(False, "Таймаут выполнения")
        except Exception as e:
            self.finished_signal.emit(False, str(e))

class MainWindow(QMainWindow):
    """Главное окно приложения ZapretPass."""
    
    service_start_clicked = pyqtSignal()
    service_stop_clicked = pyqtSignal()
    service_restart_clicked = pyqtSignal()
    service_state_changed = pyqtSignal()
    
    # Семантические цвета индикатора (светофор — не зависит от темы)
    COLOR_STOPPED = "#e74c3c"   # красный
    COLOR_GLOBAL = "#2ecc71"    # зелёный
    COLOR_WHITELIST = "#3498db" # синий
    
    def __init__(self):
        super().__init__()
        
        self.setWindowTitle("ZapretPass")
        
        # Устанавливаем иконку окна
        import os as _os
        _icon_path = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), "..", "assets", "icons", "png", "zapretpass-icon-64.png")
        if _os.path.exists(_icon_path):
            self.setWindowIcon(QIcon(_icon_path))
        self.resize(900, 700)
        
        central = QWidget()
        self.setCentralWidget(central)
        main_layout = QVBoxLayout(central)
        main_layout.setContentsMargins(8, 8, 8, 8)
        main_layout.setSpacing(6)
        
        # 1. Вкладки сверху (рамка вокруг содержимого — по умолчанию в стилях)
        self.tabs = QTabWidget()
        main_layout.addWidget(self.tabs, stretch=1)
        self._create_tabs()
        # ActivityGuard для обновлений
        self._update_check_in_progress = False
        self._update_apply_in_progress = False
        self._about_dialog = None
        self._update_checker_worker = None

        # Меню и статусбар
        self.setup_menu()
        
        # 2. Нижняя панель в GroupBox
        bottom_box = QGroupBox()
        bottom_layout = QVBoxLayout(bottom_box)
        bottom_layout.setContentsMargins(10, 10, 10, 10)
        bottom_layout.setSpacing(8)
        
        # 2a. Строка статуса (статус слева, версия справа)
        status_row = QHBoxLayout()
        self.status_label = QLabel("Готов к работе")
        self.status_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        status_row.addWidget(self.status_label, stretch=1)
        
        # Индикатор версии (справа в той же строке)
        self.update_indicator = UpdateIndicator()
        from core.updater import get_version
        self.update_indicator.show_version(get_version())
        self.update_indicator.set_clicked_callback(self.show_about_dialog)
        status_row.addWidget(self.update_indicator)
        # Фоновая проверка обновлений после создания индикатора
        self._start_update_check(background=True)
        
        bottom_layout.addLayout(status_row)
        # 2b. Ряд: круглый индикатор + кнопки
        controls_layout = QHBoxLayout()
        controls_layout.setSpacing(10)
        
        self.indicator = QLabel()
        self.indicator.setFixedSize(18, 18)
        self.indicator.setToolTip("Состояние сервиса")
        controls_layout.addWidget(self.indicator)
        
        self.btn_start = QPushButton("▶  Старт")
        self.btn_stop = QPushButton("⏹  Стоп")
        self.btn_restart = QPushButton("↻  Рестарт")
        
        for btn in (self.btn_start, self.btn_stop, self.btn_restart):
            btn_font = QFont()
            btn_font.setPointSize(11)
            btn_font.setBold(True)
            btn.setFont(btn_font)
            btn.setMinimumHeight(40)
            btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            controls_layout.addWidget(btn)
        
        bottom_layout.addLayout(controls_layout)
        main_layout.addWidget(bottom_box)
        
        # Подключение сигналов к внутренним слотам
        self.btn_start.clicked.connect(self._on_start_clicked)
        self.btn_stop.clicked.connect(self._on_stop_clicked)
        self.btn_restart.clicked.connect(self._on_restart_clicked)
        
        # Активный воркер (для предотвращения одновременных операций)
        self._worker = None
        
        # Таймер независимой проверки статуса сервиса (каждые 2 сек)
        self._status_timer = QTimer(self)
        self._status_timer.timeout.connect(self._on_status_timer)
        self._status_timer.start(2000)

        # Начальное состояние — читаем реальный статус
        self.refresh_service_status()
    

    def _on_start_clicked(self):
        """Обработчик кнопки Старт."""
        self._run_service_operation("start")
    
    def _on_stop_clicked(self):
        """Обработчик кнопки Стоп."""
        self._run_service_operation("stop")
    
    def _on_restart_clicked(self):
        """Обработчик кнопки Рестарт."""
        self._run_service_operation("restart")
    
    def _run_service_operation(self, operation: str):
        """Запускает фоновую операцию с сервисом.
        
        Пароль запрашивается здесь (в главном потоке), чтобы диалог
        создавался в правильном потоке.
        """
        if self._worker is not None and self._worker.isRunning():
            self.set_status_message("⚠️ Операция уже выполняется...", is_system=True)
            return
        
        # Запрашиваем пароль в главном потоке (покажет QInputDialog если нужно)
        password = sudo.manager.get_password()
        if password is None:
            self.set_status_message("❌ Пароль не предоставлен — операция отменена", is_system=True)
            return
        
        self.set_status_message(f"Выполняется: {operation}...", is_system=True)
        self._set_buttons_enabled(False)
        
        self._worker = ServiceWorker(operation, password)
        self._worker.operation_finished.connect(self._on_operation_finished)
        self._worker.start()
    
    def _on_operation_finished(self, ok: bool, msg: str):
        """Вызывается после завершения фоновой операции."""
        self._set_buttons_enabled(True)
        
        if ok:
            self.set_status_message(f"✅ {msg}", is_system=True)
        else:
            self.set_status_message(f"❌ {msg}", is_system=True)
        
        # Обновляем статус после операции
        self.refresh_service_status()
        
        # Уведомляем UI, что состояние сервиса изменилось (для обновления браузера)
        self.service_state_changed.emit()
    
    def _on_service_worker_thread_finished(self):
        """Вызывается по сигналу QThread.finished после полного завершения потока."""
        QTimer.singleShot(0, self._cleanup_finished_service_worker)
    
    def _cleanup_finished_service_worker(self):
        """Безопасно очищает завершившийся сервисный воркер."""
        worker = self._worker
        
        if worker is None:
            return
        
        if worker.isRunning():
            return
        
        self._worker = None
        worker.deleteLater()
    
    def _set_buttons_enabled(self, enabled: bool):
        """Включает/выключает все кнопки управления."""
        self.btn_start.setEnabled(enabled)
        self.btn_stop.setEnabled(enabled)
        self.btn_restart.setEnabled(enabled)
    
    def _on_status_timer(self):
        """Периодическая проверка статуса. Пропускается во время фоновых операций."""
        if self._worker is not None and self._worker.isRunning():
            return
        self.refresh_service_status()


    def refresh_service_status(self):
        """Читает текущий статус сервиса и обновляет индикатор."""
        try:
            status = service.get_status()
            
            if not status.installed:
                self._set_indicator_color("#95a5a6")  # серый
                self.indicator.setToolTip("Сервис не установлен")
                self.btn_start.setEnabled(False)
                self.btn_stop.setEnabled(False)
                self.btn_restart.setEnabled(False)
                return
            
            tooltip_parts = []
            if status.pid:
                tooltip_parts.append(f"PID: {status.pid}")
            if status.uptime:
                tooltip_parts.append(f"Запущен: {status.uptime}")
            
            tooltip_extra = "\n".join(tooltip_parts)
            
            self.set_service_status(
                stopped=not status.active,
                mode=status.mode,
                tooltip_extra=tooltip_extra
            )
        except Exception as e:
            self.set_status_message(f"⚠️ Не удалось прочитать статус: {e}", is_system=True)

    def _create_tabs(self):
        """Создаёт вкладки приложения."""
        
        # Вкладка 1: 📋 Паспорт сайта (реальный виджет)
        self.passport_tab = SitePassportWidget()
        # Подключаем сигнал изменения состояния сервиса для обновления браузера
        self.service_state_changed.connect(self.passport_tab._on_service_state_changed)
        self.passport_tab.status_message_requested.connect(self.set_status_message)
        self.tabs.addTab(self.passport_tab, "📋 Паспорт сайта")
        
        # Вкладка 2: 🌐 Мои сайты (заглушка + минимальный экшн возврата эталона)
        sites_tab = QWidget()
        sites_layout = QVBoxLayout(sites_tab)

        sites_placeholder = QLabel("Здесь будет: 🌐 Мои сайты")
        sites_placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        font = sites_placeholder.font()
        font.setPointSize(font.pointSize() + 4)
        sites_placeholder.setFont(font)
        sites_layout.addWidget(sites_placeholder)

        sites_layout.addStretch(1)

        baseline_box = QGroupBox("Эталонный конфиг")
        baseline_layout = QVBoxLayout(baseline_box)

        baseline_info = QLabel(
            "Восстановит нормализованный рабочий конфиг из data/baseline/config, "
            "сделает резервную копию текущего /opt/zapret/config, проверит синтаксис "
            "и перезапустит сервис zapret."
        )
        baseline_info.setWordWrap(True)
        baseline_layout.addWidget(baseline_info)

        baseline_btn = QPushButton("↩ Вернуть эталон")
        baseline_btn.setMinimumHeight(36)
        baseline_layout.addWidget(baseline_btn)

        baseline_status = QLabel("")
        baseline_status.setWordWrap(True)
        baseline_layout.addWidget(baseline_status)

        sites_layout.addWidget(baseline_box)

        def on_restore_finished(ok, msg):
            baseline_btn.setEnabled(True)

            worker = getattr(self, "_baseline_restore_worker", None)
            self._baseline_restore_worker = None
            if worker is not None:
                try:
                    worker.deleteLater()
                except Exception:
                    pass

            if ok:
                baseline_status.setText(f"✅ {msg}")
                baseline_status.setStyleSheet("color: #2ecc71; font-weight: bold;")
                if hasattr(self, "set_status_message"):
                    self.set_status_message(f"✅ {msg}", True)
                QMessageBox.information(self, "Эталон восстановлен", msg)
            else:
                baseline_status.setText(f"❌ {msg}")
                baseline_status.setStyleSheet("color: #e74c3c; font-weight: bold;")
                if hasattr(self, "set_status_message"):
                    self.set_status_message(f"❌ Ошибка восстановления эталона: {msg}", True)
                QMessageBox.warning(self, "Ошибка восстановления эталона", msg)

        def on_restore_clicked():
            from core.zapret_config import ZapretConfigManager
            from core import sudo

            if not ZapretConfigManager.baseline_available():
                QMessageBox.warning(
                    self,
                    "Эталон не найден",
                    f"Baseline конфиг не найден:\n{ZapretConfigManager.BASELINE_CONFIG_PATH}"
                )
                return

            if sudo.manager.get_password() is None:
                QMessageBox.warning(
                    self,
                    "Нет пароля sudo",
                    "Для восстановления эталона нужен кэшированный пароль sudo.\n"
                    "Сначала выполните любое действие, запрашивающее пароль, или перезапустите приложение."
                )
                return

            ret = QMessageBox.question(
                self,
                "Подтверждение",
                "Будет выполнено:\n\n"
                "1. Резервное копирование текущего /opt/zapret/config\n"
                "2. Замена на data/baseline/config\n"
                "3. Проверка bash -n\n"
                "4. Перезапуск сервиса zapret\n\n"
                "Продолжить?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No
            )

            if ret != QMessageBox.StandardButton.Yes:
                return

            baseline_btn.setEnabled(False)
            baseline_status.setText("⏳ Восстанавливаю эталон...")
            baseline_status.setStyleSheet("color: #3498db;")
            if hasattr(self, "set_status_message"):
                self.set_status_message("⏳ Восстановление эталона...", False)

            worker = RestoreBaselineWorker(self)
            worker.result_ready.connect(on_restore_finished)
            self._baseline_restore_worker = worker
            worker.start()

        baseline_btn.clicked.connect(on_restore_clicked)

        self.tabs.addTab(sites_tab, "🌐 Мои сайты")

        
        # Вкладка 3: ⚙️ Дополнительно (пока заглушка)
        advanced_tab = QWidget()
        advanced_layout = QVBoxLayout(advanced_tab)
        advanced_placeholder = QLabel("Здесь будет: ⚙️ Дополнительно")
        advanced_placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        advanced_placeholder.setFont(font)
        advanced_layout.addWidget(advanced_placeholder)
        self.tabs.addTab(advanced_tab, "⚙️ Дополнительно")
    
    def _set_indicator_color(self, color: str):
        """Устанавливает цвет круглого индикатора."""
        self.indicator.setStyleSheet(
            f"background-color: {color}; border-radius: 9px; border: 1px solid #888;"
        )
    
    def set_service_status(
        self,
        stopped: bool = False,
        mode: str = "global",
        tooltip_extra: str = ""
    ):
        """Обновляет индикатор и состояние кнопок.
        
        Args:
            stopped: True если сервис остановлен.
            mode: "global" или "whitelist".
            tooltip_extra: дополнительная информация для тултипа (PID, uptime).
        """
        if stopped:
            self._set_indicator_color(self.COLOR_STOPPED)
            tooltip = "Сервис остановлен"
            self.btn_start.setEnabled(True)
            self.btn_stop.setEnabled(False)
            self.btn_restart.setEnabled(False)
        else:
            if mode == "whitelist":
                self._set_indicator_color(self.COLOR_WHITELIST)
                tooltip = "Сервис включён для выбранных сайтов"
            else:
                self._set_indicator_color(self.COLOR_GLOBAL)
                tooltip = "Сервис включён для всех сайтов"
            self.btn_start.setEnabled(False)
            self.btn_stop.setEnabled(True)
            self.btn_restart.setEnabled(True)
        
        if tooltip_extra:
            tooltip += f"\n{tooltip_extra}"
        self.indicator.setToolTip(tooltip)
    
    def set_status_message(self, message: str, is_system: bool = False):
        """Устанавливает сообщение в строку статуса.
        
        Args:
            message: текст сообщения.
            is_system: True для системных (оранжевый), False для вкладок (серый).
        """
        if is_system:
            self.status_label.setStyleSheet("color: #cc6600; font-weight: bold;")
        else:
            self.status_label.setStyleSheet("")
        self.status_label.setText(message)
    
    def clear_status(self):
        """Очищает строку статуса."""
        self.status_label.setStyleSheet("")
        self.status_label.setText("Готов к работе")
    
    # ==================== Обновления ====================
    
    def setup_menu(self):
        """Создаёт меню приложения с пунктом 'Справка'"""
        menubar = self.menuBar()
        
        # Меню "Настройки"
        settings_menu = menubar.addMenu("Настройки")
        self.settings_action = QAction("⚙️ Защищённый DNS", self)
        self.settings_action.triggered.connect(self.show_settings_dialog)
        settings_menu.addAction(self.settings_action)
        
        # Меню "Система"
        system_menu = menubar.addMenu("Система")
        self.system_info_action = QAction("ℹ️ Системная информация", self)
        self.system_info_action.triggered.connect(self.show_system_info_dialog)
        system_menu.addAction(self.system_info_action)
        
        self.update_action = QAction("🔄 Обновить ZapretPass", self)
        self.update_action.triggered.connect(self.manual_check_updates)
        system_menu.addAction(self.update_action)
        
        self.install_manager_action = QAction("⚙️ Управление установкой", self)
        self.install_manager_action.triggered.connect(self.show_install_manager_dialog)
        system_menu.addAction(self.install_manager_action)
        
        # Меню "Справка"
        help_menu = menubar.addMenu("Справка")
        
        # Пункт "Проверить обновления"
        self.check_update_action = QAction("Проверить обновления", self)
        self.check_update_action.setShortcut("F5")
        self.check_update_action.triggered.connect(self.manual_check_updates)
        help_menu.addAction(self.check_update_action)
        
        # Разделитель
        help_menu.addSeparator()
        
        # Пункт "О программе"
        self.about_action = QAction("О программе", self)
        self.about_action.triggered.connect(self.show_about_dialog)
        help_menu.addAction(self.about_action)
    
    def on_update_check_finished(self, update_info: UpdateInfo):
        """Обработчик результата фоновой проверки обновлений"""
        if update_info.error_message:
            # При ошибке показываем текущую версию (не ошибку)
            self.update_indicator.show_error(update_info.error_message)
            return
        
        if update_info.has_update:
            # Проверяем, не отложил ли пользователь эту версию
            from core.updater import load_update_state
            state = load_update_state()
            if state.get("dismissed_version") == update_info.latest_version:
                return  # Не показываем индикатор
            
            # Показываем мигающий индикатор
            self.update_indicator.show_update(
                update_info.current_version,
                update_info.latest_version
            )
            
            # Обновляем пункт меню
            self.about_action.setText(f"О программе (доступна v{update_info.latest_version})")
            
            # Сохраняем состояние
            from core.updater import save_update_state
            from datetime import datetime
            save_update_state({
                **state,
                "latest_version": update_info.latest_version,
                "current_version": update_info.current_version,
                "last_checked_at": datetime.now().isoformat(),
                "last_release_url": update_info.release_url
            })
        else:
            # Нет обновления
            self.update_indicator.show_version(update_info.current_version)
    
    def _set_update_actions_enabled(self):
        """Блокирует/разблокирует элементы UI во время обновлений."""
        check_enabled = not (self._update_check_in_progress or self._update_apply_in_progress)
        about_enabled = not self._update_apply_in_progress

        if hasattr(self, "check_update_action"):
            self.check_update_action.setEnabled(check_enabled)

        if hasattr(self, "about_action"):
            self.about_action.setEnabled(about_enabled)

        if hasattr(self, "tabs"):
            self.tabs.setEnabled(not self._update_apply_in_progress)

        if hasattr(self, "update_indicator"):
            self.update_indicator.setEnabled(not self._update_apply_in_progress)

    def _start_update_check(self, dialog=None, background=False):
        """Запускает фоновую проверку обновлений с защитой от параллельных запусков."""
        if self._update_check_in_progress or self._update_apply_in_progress:
            if not background and dialog is None:
                QMessageBox.information(
                    self,
                    "ZapretPass",
                    "Проверка или установка обновления уже выполняется."
                )
            return

        self._update_check_in_progress = True
        self._set_update_actions_enabled()

        if background:
            pass
        elif dialog is not None:
            dialog.status_label.setText("Проверка обновлений...")
        else:
            self.status_label.setText("Проверка обновлений...")

        worker = UpdateCheckerWorker()
        self._update_checker_worker = worker

        if dialog is not None:
            worker.check_finished.connect(
                lambda info, d=dialog: self._on_update_check_for_dialog(d, info)
            )
        else:
            worker.check_finished.connect(self.on_update_check_finished)

        worker.finished.connect(self._on_update_check_worker_finished)
        worker.start()

    def _on_update_check_worker_finished(self):
        """Сбрасывает флаг проверки после завершения worker'а."""
        self._update_check_in_progress = False
        self._update_checker_worker = None
        self._set_update_actions_enabled()

    def _on_update_check_for_dialog(self, dialog, update_info: UpdateInfo):
        """Обрабатывает результат проверки для конкретного диалога."""
        if dialog is not None:
            dialog.update_info = update_info
            dialog.update_display()

        self.on_update_check_finished(update_info)

    def _ensure_about_dialog(self):
        """Возвращает существующий диалог или создаёт новый."""
        if self._about_dialog is not None and self._about_dialog.isVisible():
            self._about_dialog.raise_()
            self._about_dialog.activateWindow()
            return self._about_dialog

        dialog = AboutDialog(None, self)
        dialog.apply_started.connect(self._on_update_apply_started)
        dialog.apply_finished.connect(self._on_update_apply_finished)
        dialog.finished.connect(self._on_about_dialog_finished)

        self._about_dialog = dialog
        return dialog

    def _on_about_dialog_finished(self, _result=None):
        """Сбрасывает ссылку на диалог после его закрытия."""
        self._about_dialog = None

    def _on_update_apply_started(self):
        """Главное окно узнаёт, что началась загрузка/установка обновления."""
        self._update_apply_in_progress = True
        self._set_update_actions_enabled()
        self.status_label.setText(
            "Установка обновления... Пожалуйста, не закрывайте приложение."
        )

    def _on_update_apply_finished(self, success: bool, message: str):
        """Главное окно узнаёт, что обновление завершилось или упало."""
        self._update_apply_in_progress = False
        self._set_update_actions_enabled()

        if success:
            self.status_label.setText(
                "Обновление установлено. Требуется перезапуск приложения."
            )
        else:
            self.status_label.setText(f"Ошибка обновления: {message}")

    def manual_check_updates(self):
        """Ручная проверка обновлений через меню."""
        self.show_about_dialog(force_check=True)

    def show_about_dialog(self, force_check: bool = False):
        """
        Показывает диалог 'О программе'.

        Если проверка уже идёт, подключается к существующему worker'у.
        Если force_check=True и проверка не идёт, запускает новую проверку.
        """
        if self._update_apply_in_progress:
            QMessageBox.information(
                self,
                "ZapretPass",
                "Идёт установка обновления. Дождитесь завершения."
            )
            return

        dialog = self._ensure_about_dialog()

        if dialog.isVisible():
            if force_check and not self._update_check_in_progress:
                self._start_update_check(dialog=dialog)
            return

        if self._update_check_in_progress and self._update_checker_worker is not None:
            self._update_checker_worker.check_finished.connect(
                lambda info, d=dialog: self._on_update_check_for_dialog(d, info)
            )
        else:
            self._start_update_check(dialog=dialog)

        dialog.exec()

    def show_system_info_dialog(self):
        """Открывает диалог системной информации."""
        dialog = SystemInfoDialog(self)
        dialog.exec()

    def show_install_manager_dialog(self):
        """Открывает диалог управления установкой."""
        dialog = LifecycleManagerDialog(self)
        dialog.exec()


    def show_settings_dialog(self):
        """Открывает диалог настроек."""
        self._settings_dialog = SettingsDialog(self)
        self._settings_dialog.execute_sudo.connect(self._on_settings_sudo_requested)
        self._settings_dialog.exec()

    def _on_settings_sudo_requested(self, cmd_list: list, prompt_msg: str):
        """Запрос sudo для настроек: сначала кэш core.sudo, диалог только при его отсутствии."""
        from core.sudo import manager as sudo_manager
        from .password_dialog import get_password_from_user, PasswordDialogCancelled

        password = sudo_manager.get_password()
        if password is None:
            try:
                password = get_password_from_user(prompt_msg)
            except PasswordDialogCancelled:
                password = None
            if password is None:
                if hasattr(self, '_settings_dialog'):
                    self._settings_dialog.on_sudo_result(False, "Отменено")
                return
            if not sudo_manager.verify_password(password):
                if hasattr(self, '_settings_dialog'):
                    self._settings_dialog.on_sudo_result(False, "Неверный пароль sudo")
                return

        self._dot_worker = DotToggleWorker(cmd_list[1:], password, self)
        self._dot_worker.finished_signal.connect(self._on_dot_toggle_finished)
        self._dot_worker.start()

    def _on_dot_toggle_finished(self, success: bool, message: str):
        if hasattr(self, '_settings_dialog'):
            self._settings_dialog.on_sudo_result(success, message)

    def closeEvent(self, event):
        """Запрещает закрывать главное окно во время операций обновления."""
        if self._update_apply_in_progress:
            QMessageBox.information(
                self,
                "ZapretPass",
                "Идёт установка обновления. Закрывать приложение нельзя."
            )
            event.ignore()
            return

        if self._update_check_in_progress:
            QMessageBox.information(
                self,
                "ZapretPass",
                "Идёт проверка обновлений. Подождите несколько секунд."
            )
            event.ignore()
            return
        
        self._cleanup_finished_service_worker()
        
        if self._worker is not None and self._worker.isRunning():
            QMessageBox.information(
                self,
                "ZapretPass",
                "Выполняется операция с сервисом запрета. Подождите её завершения."
            )
            event.ignore()
            return

        event.accept()
