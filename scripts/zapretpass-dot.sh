#!/bin/bash
# zapretpass-dot.sh v2.2 — управление собственным резолвером ZapretPass
# Принцип: бэкап настроек пользователя КАК ЕСТЬ, откат КАК ЕСТЬ, без инъекций.
# НЕ трогает systemd-resolved; штатный dnscrypt-proxy.service гасит только при конфликте порта 53.
set -e

UNIT="dnscrypt-proxy-zapretpass"
ACTIVATOR_UNIT="zapretpass-dot-activator.service"
CONFIG="/etc/dnscrypt-proxy/zapretpass.toml"
STATE_DIR="/var/lib/zapretpass"
NM_BACKUP="$STATE_DIR/nm-backup.json"
DNS_ADDR="127.0.0.1"

log_info()  { echo -e "\e[32m[INFO]\e[0m $1"; }
log_warn()  { echo -e "\e[33m[WARN]\e[0m $1"; }
log_error() { echo -e "\e[31m[ERROR]\e[0m $1"; }
log_step()  { echo -e "\e[34m[STEP]\e[0m $1"; }

check_root() { [ "$(id -u)" -eq 0 ] || { log_error "Нужен root (sudo)"; exit 1; }; }
require_systemd() { command -v systemctl >/dev/null 2>&1 || { log_error "Требуется systemd"; exit 1; }; }

active_conn() {
    nmcli -t -f NAME,TYPE connection show --active 2>/dev/null \
        | grep -E ':(802-3-ethernet|802-11-wireless)$' | head -1 | cut -d: -f1
}
nm_current_dns() { nmcli -t -f ipv4.dns connection show "$1" 2>/dev/null | cut -d: -f2-; }

port_ready() { ss -ltnu 2>/dev/null | grep -qE '127\.0\.0\.1:53\b'; }
wait_port() {
    local i=0
    while [ "$i" -lt 10 ]; do port_ready && return 0; sleep 1; i=$((i+1)); done
    return 1
}
# Ждём, пока НАШ резолвер реально начнёт отвечать на DNS-запросы
# После старта порта даём 3с на внутреннюю инициализацию, потом проверяем с ретраями
wait_dns_ready() {
    local max_wait="${1:-60}" i=0
    log_step "Жду готовности резолвера (инициализация + upstream, до ${max_wait}с)..."
    # Пауза на внутреннюю инициализацию dnscrypt-proxy после открытия порта
    sleep 3
    while [ "$i" -lt "$max_wait" ]; do
        if dig @127.0.0.1 "probe$RANDOM.example.com" +time=2 +tries=1 2>/dev/null | grep -qE 'status: (NOERROR|NXDOMAIN)'; then
            log_info "✅ Резолвер готов (через $((i+3))с после старта порта)"
            return 0
        fi
        sleep 1; i=$((i+1))
    done
    log_error "Резолвер не отвечает за $((max_wait+3))с"
    return 1
}

# Снимаем настройки пользователя КАК ЕСТЬ. Никакой реконструкции.
backup_nm() {
    local conn="$1"
    [ -f "$NM_BACKUP" ] && { log_info "Бэкап NM уже существует, не перезаписываю"; return 0; }
    mkdir -p "$STATE_DIR"
    local dns auto
    dns=$(nm_current_dns "$conn")
    auto=$(nmcli -t -f ipv4.ignore-auto-dns connection show "$conn" | cut -d: -f2-)
    CONN="$conn" DNS="$dns" AUTO="$auto" python3 - "$NM_BACKUP" << 'PY'
import json, os, sys
json.dump({"connection": os.environ["CONN"],
           "ipv4_dns": os.environ["DNS"],
           "ipv4_ignore_auto_dns": os.environ["AUTO"]},
          open(sys.argv[1], "w"), ensure_ascii=False, indent=2)
PY
    log_info "Бэкап NM сохранён как есть: dns='$dns', ignore-auto=$auto"
}

# Возвращаем КАК БЫЛО. Бэкап не удаляем (постоянный). Нет бэкапа — NM не трогаем.
restore_nm() {
    local conn="$1"
    if [ ! -f "$NM_BACKUP" ]; then
        log_warn "Бэкапа нет — NM не трогаю (нечего восстанавливать)"
        return 0
    fi
    local dns auto
    dns=$(python3 -c "import json;print(json.load(open('$NM_BACKUP'))['ipv4_dns'])")
    auto=$(python3 -c "import json;print(json.load(open('$NM_BACKUP'))['ipv4_ignore_auto_dns'])")
    nmcli connection modify "$conn" ipv4.dns "$dns" ipv4.ignore-auto-dns "$auto"
    nmcli connection up "$conn" >/dev/null
    log_info "NM восстановлен как было: dns='$dns', ignore-auto=$auto (бэкап сохранён)"
}

cmd_start() {
    check_root; require_systemd
    [ -f "$CONFIG" ] || { log_error "Нет конфига $CONFIG — запустите install.sh"; exit 1; }
    if systemctl is-active --quiet "$UNIT"; then
        log_info "Юнит уже активен"
    else
        if port_ready; then
            if systemctl is-active --quiet dnscrypt-proxy.service; then
                log_step "Порт 53 занят штатным dnscrypt-proxy.service — передаю управление нашему юниту"
                systemctl disable --now dnscrypt-proxy.service
                sleep 1
            else
                log_error "Порт 53 занят другим резолвером — остановите его вручную"
                exit 1
            fi
        fi
        systemctl start "$UNIT"
    fi
    wait_port || { log_error "Порт 53 не поднялся за 10с: journalctl -u $UNIT"; exit 1; }
    # Ждём upstream даже при start (для автозапуска после reboot)
    wait_dns_ready 60 || log_warn "⚠ Upstream не ответил за 60с — DNS может не работать до прогрева"
    log_info "✅ $UNIT активен, 127.0.0.1:53 слушается"
}

cmd_stop() {
    check_root; require_systemd
    local conn; conn=$(active_conn)
    if [ -n "$conn" ] && nm_current_dns "$conn" | grep -q "127.0.0.1"; then
        log_step "NM указывает на нас — сначала возвращаю настройки пользователя"
        restore_nm "$conn"
    fi
    systemctl stop "$UNIT" 2>/dev/null || true
    log_info "✅ $UNIT остановлен"
}

cmd_enable_nm() {
    check_root; require_systemd
    systemctl is-active --quiet "$UNIT" || { log_error "Юнит не активен — сначала start"; exit 1; }
    port_ready || { log_error "Порт 53 не слушается — NM НЕ переключаю"; exit 1; }
    wait_dns_ready 60 || { log_error "Резолвер не отвечает за 60с — NM НЕ переключаю"; exit 1; }
    local conn; conn=$(active_conn)
    [ -n "$conn" ] || { log_error "Нет активного соединения NM"; exit 1; }
    backup_nm "$conn"
    nmcli connection modify "$conn" ipv4.dns "$DNS_ADDR" ipv4.ignore-auto-dns yes
    nmcli connection up "$conn" >/dev/null
    grep -q "nameserver 127.0.0.1" /etc/resolv.conf || { log_error "resolv.conf не обновился"; exit 1; }
    log_info "✅ DNS системы направлен на 127.0.0.1 (соединение: $conn)"
}

cmd_disable_nm() {
    check_root
    local conn; conn=$(active_conn)
    [ -n "$conn" ] || { log_error "Нет активного соединения NM"; exit 1; }
    restore_nm "$conn"
    log_info "✅ Настройки пользователя восстановлены"
}

cmd_rollback() {
    check_root; require_systemd
    cmd_disable_nm
    systemctl stop "$UNIT" 2>/dev/null || true
    systemctl disable "$UNIT" 2>/dev/null || true
    systemctl disable "$ACTIVATOR_UNIT" 2>/dev/null || true
    log_info "✅ Полный откат выполнен"
}

cmd_status() {
    echo "=== Статус ZapretPass DNS ==="
    systemctl is-active --quiet "$UNIT" && echo "Юнит: ✅ active" || echo "Юнит: ❌ inactive"
    port_ready && echo "Порт 53: ✅ слушается" || echo "Порт 53: ❌ не слушается"
    local conn; conn=$(active_conn)
    [ -n "$conn" ] && echo "NM ($conn): dns=$(nm_current_dns "$conn")"
    [ -f "$NM_BACKUP" ] && echo "Бэкап NM: ✅ есть" || echo "Бэкап NM: ❌ нет"
}

active_iface() {
    nmcli -t -f DEVICE,TYPE connection show --active 2>/dev/null \
        | grep -E ':(802-3-ethernet|802-11-wireless)$' | head -1 | cut -d: -f1
}

# Read-only инфа для UI: соединение, метод, dns, шлюз, бэкап, статус системного резолва
cmd_nm_info() {
    local conn method dns auto gateway iface
    conn=$(active_conn); method=""; dns=""; auto=""; gateway=""
    if [ -n "$conn" ]; then
        method=$(nmcli -t -f ipv4.method connection show "$conn" | cut -d: -f2-)
        dns=$(nm_current_dns "$conn")
        auto=$(nmcli -t -f ipv4.ignore-auto-dns connection show "$conn" | cut -d: -f2-)
        iface=$(active_iface)
        gateway=$(nmcli -t -f IP4.GATEWAY device show "$iface" 2>/dev/null | head -1 | cut -d: -f2-)
    fi
    local resolve="false"
    timeout 3 getent hosts example.com >/dev/null 2>&1 && resolve="true"
    CONN="$conn" METHOD="$method" DNS="$dns" AUTO="$auto" GW="$gateway" RESOLVE="$resolve" BACKUP="$NM_BACKUP" python3 - << 'PY'
import json, os
try:
    b = json.load(open(os.environ["BACKUP"]))
except Exception:
    b = None
print(json.dumps({"connection": os.environ["CONN"], "method": os.environ["METHOD"],
                  "dns": os.environ["DNS"], "ignore_auto_dns": os.environ["AUTO"],
                  "gateway": os.environ["GW"], "backup": b,
                  "system_resolve": os.environ["RESOLVE"] == "true"}, ensure_ascii=False))
PY
}

# Явный выбор DNS пользователем. --save-backup = обновить базу для отката (с согласия)
cmd_nm_set_dns() {
    check_root
    local value="${1:-}" save=0
    [ "${2:-}" = "--save-backup" ] && save=1
    local conn; conn=$(active_conn)
    [ -n "$conn" ] || { log_error "Нет активного соединения NM"; exit 1; }
    local dns auto
    case "$value" in
        auto)  dns=""; auto="no" ;;
        empty) dns=""; auto="yes" ;;
        "")    log_error "Не указано значение DNS"; exit 1 ;;
        *)     dns="$value"; auto="yes" ;;
    esac
    nmcli connection modify "$conn" ipv4.dns "$dns" ipv4.ignore-auto-dns "$auto"
    nmcli connection up "$conn" >/dev/null
    log_info "NM DNS установлен: dns='$dns', ignore-auto=$auto"
    if [ "$save" = "1" ]; then
        mkdir -p "$STATE_DIR"
        CONN="$conn" DNS="$dns" AUTO="$auto" python3 - "$NM_BACKUP" << 'PY'
import json, os, sys
json.dump({"connection": os.environ["CONN"], "ipv4_dns": os.environ["DNS"],
           "ipv4_ignore_auto_dns": os.environ["AUTO"]}, open(sys.argv[1], "w"),
          ensure_ascii=False, indent=2)
PY
        log_info "Базовое состояние для отката обновлено (с согласия пользователя)"
    fi
    if timeout 3 getent hosts example.com >/dev/null 2>&1; then
        log_info "✅ Системный резолв работает"
    else
        log_warn "⚠ Системный резолв не отвечает (пустой DNS или требуется DoH-браузер)"
    fi
}

case "${1:-}" in
    start)      cmd_start ;;
    stop)       cmd_stop ;;
    restart)    cmd_stop; cmd_start ;;
    enable-nm)  cmd_enable_nm ;;
    disable-nm) cmd_disable_nm ;;
    rollback)   cmd_rollback ;;
    enable)     cmd_start; cmd_enable_nm; systemctl enable --now "$ACTIVATOR_UNIT" 2>/dev/null; log_info "✅ Активатор включён" ;;
    disable)    cmd_disable_nm; systemctl disable --now "$ACTIVATOR_UNIT" 2>/dev/null; log_info "ℹ️ Активатор выключен"; cmd_stop ;;
    status)     cmd_status ;;
    nm-info)    cmd_nm_info ;;
    nm-set-dns) cmd_nm_set_dns "${2:-}" "${3:-}" ;;
    *) echo "Использование: $0 {start|stop|restart|status|enable-nm|disable-nm|rollback|enable|disable|nm-info|nm-set-dns <auto|empty|IP,IP> [--save-backup]}"; exit 1 ;;
esac
