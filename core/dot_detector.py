#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ZapretPass Core - DoT Detector (ТЗ №44, расширение)
Определение статуса защищённого DNS: наш модуль / штатный / системный / обычный / отсутствует.
"""
import subprocess
import re
from dataclasses import dataclass
from typing import Optional
from pathlib import Path


@dataclass
class DotDetectionResult:
    """Результат детекции DoT/DoH."""
    status: str  # "ours", "foreign", "system", "plain", "none"
    label: str   # Человеко-читаемое описание
    process: Optional[str] = None
    listen_addr: Optional[str] = None
    version: Optional[str] = None
    error: Optional[str] = None


def _run_cmd(cmd: list[str], timeout: int = 5) -> tuple[int, str, str]:
    """Безопасный запуск команды с таймаутом."""
    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout
        )
        return result.returncode, result.stdout, result.stderr
    except subprocess.TimeoutExpired:
        return -1, "", "Timeout"
    except Exception as e:
        return -1, "", str(e)


def _check_our_unit_active() -> bool:
    """Проверяет, активен ли наш юнит (надёжно через systemctl)."""
    # 1. Проверяем наш юнит напрямую
    code, _, _ = _run_cmd(['systemctl', 'is-active', '--quiet', 'dnscrypt-proxy-zapretpass.service'])
    if code == 0:
        return True
    # 2. Fallback для не-systemd систем: ищем процесс с нашим конфигом
    code, stdout, _ = _run_cmd(['pgrep', '-f', 'dnscrypt-proxy.*zapretpass\\.toml'])
    return code == 0 and stdout.strip() != ""


def _check_foreign_dnscrypt() -> bool:
    """Проверяет, активен ли штатный/чужой сервис dnscrypt-proxy (не наш)."""
    # 1. Проверяем штатный юнит
    code, _, _ = _run_cmd(['systemctl', 'is-active', '--quiet', 'dnscrypt-proxy.service'])
    if code == 0:
        return True
    # 2. Fallback: ищем процесс с чужим конфигом (не нашим)
    code, stdout, _ = _run_cmd(['pgrep', '-af', 'dnscrypt-proxy'])
    if code == 0 and stdout.strip():
        for line in stdout.strip().split('\n'):
            if 'zapretpass.toml' not in line:
                return True
    return False


def _get_listen_process(port: int = 53) -> dict[str, str]:
    """Возвращает словарь {address: process_name} для слушателей порта."""
    result = {}
    code, stdout, _ = _run_cmd(['ss', '-tulnp'])
    
    if code != 0:
        # Fallback на netstat
        code, stdout, _ = _run_cmd(['netstat', '-tulnp'])
        if code != 0:
            return result
    
    pattern = rf'[:.]{port}\s.*users:\(\("([^"]+)"'
    for line in stdout.split('\n'):
        if f':{port}' in line:
            match = re.search(pattern, line)
            if match:
                process = match.group(1)
                # Извлекаем адрес
                addr_match = re.search(r'(\d+\.\d+\.\d+\.\d+|\[::[^\]]*\]):' + str(port), line)
                if addr_match:
                    addr = addr_match.group(1)
                    result[addr] = process
    
    return result


def _check_systemd_resolved_dot() -> bool:
    """Проверяет, включён ли DNSOverTLS в systemd-resolved."""
    code, stdout, _ = _run_cmd(['resolvectl', 'status'])
    if code != 0:
        return False
    
    # Ищем "+DNSOverTLS" (включено)
    return "+DNSOverTLS" in stdout or "DNSOverTLS=yes" in stdout


def can_manage_dot() -> bool:
    """Разрешено ли управление DoT? True если мы устанавливали пакет ИЛИ создали конфиг+юнит."""
    # 1. Проверяем лог на маркер установки пакета
    log_path = Path(__file__).resolve().parent.parent / "data" / "logs" / "install.log"
    if log_path.exists():
        try:
            content = log_path.read_text(encoding="utf-8", errors="ignore")
            if "[ACTION] package name=dnscrypt-proxy" in content or "[ACTION] package name=dnscrypt_proxy" in content:
                return True
        except Exception:
            pass
    
    # 2. Fallback: проверяем наличие нашего конфига И юнита (для систем, где пакет ставился ранее)
    config_path = Path("/etc/dnscrypt-proxy/zapretpass.toml")
    unit_path = Path("/etc/systemd/system/dnscrypt-proxy-zapretpass.service")
    return config_path.exists() and unit_path.exists()


def detect_dot_status() -> DotDetectionResult:
    """
    Определяет статус защищённого DNS.
    Возвращает структуру с результатами для UI.
    """
    # 1. Наш юнит (проверяем надёжно через юнит, а не просто по имени процесса)
    if _check_our_unit_active():
        # Получаем версию
        code, stdout, _ = _run_cmd(['dnscrypt-proxy', '-version'])
        version = stdout.strip().split('\n')[0] if code == 0 else None
        
        # Определяем адрес слушателя
        listeners = _get_listen_process(53)
        listen_addr = None
        for addr, proc in listeners.items():
            if proc == 'dnscrypt-proxy':
                listen_addr = addr
                break
        
        return DotDetectionResult(
            status="ours",
            label="🟢 ZapretPass DoT активен",
            process="dnscrypt-proxy-zapretpass",
            listen_addr=listen_addr,
            version=version
        )
    
    # 2. Штатный/чужой сервис dnscrypt-proxy (пакетный, не наш)
    if _check_foreign_dnscrypt():
        return DotDetectionResult(
            status="foreign",
            label="🔒 Сторонний dnscrypt-proxy активен (штатный сервис)",
            process="dnscrypt-proxy (штатный)",
            error="Остановите его для использования ZapretPass DoT: sudo systemctl disable --now dnscrypt-proxy.service"
        )
    
    # 3. Системный DoT (systemd-resolved с DNSOverTLS=yes)
    if _check_systemd_resolved_dot():
        return DotDetectionResult(
            status="system",
            label="🟢 Системный DoT активен",
            process="systemd-resolved",
            listen_addr="127.0.0.53:53"
        )
    
    # 4. Другой DoT (stubby, AdGuard Home)
    listeners = _get_listen_process(53)
    dot_processes = ['stubby', 'adguardhome', 'unbound']
    for addr, proc in listeners.items():
        if proc in dot_processes:
            return DotDetectionResult(
                status="system",
                label=f"🟢 Сторонний DoT активен ({proc})",
                process=proc,
                listen_addr=addr
            )
    
    # 5. Обычный резолвер без шифрования
    plain_processes = ['dnsmasq', 'connman', 'systemd-resolved']
    for addr, proc in listeners.items():
        if proc in plain_processes:
            return DotDetectionResult(
                status="plain",
                label="🟡 Резолвер без шифрования",
                process=proc,
                listen_addr=addr
            )
    
    # 6. Нет резолвера
    return DotDetectionResult(
        status="none",
        label="⚪ Нет локального резолвера",
        error="Прямые запросы к DNS провайдера"
    )


if __name__ == '__main__':
    # Тестовый запуск
    result = detect_dot_status()
    print(f"Статус: {result.status}")
    print(f"Описание: {result.label}")
    print(f"Процесс: {result.process}")
    print(f"Адрес: {result.listen_addr}")
    print(f"Версия: {result.version}")
    if result.error:
        print(f"Ошибка: {result.error}")
