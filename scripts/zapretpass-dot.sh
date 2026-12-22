#!/bin/bash
# zapretpass-dot.sh v2 — управление собственным резолвером ZapretPass
# НЕ трогает: systemd-resolved, системный dnscrypt-proxy.service
set -e

UNIT="dnscrypt-proxy-zapretpass"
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

active_iface() {
    nmcli -t -f DEVICE,TYPE connection show --active 2>/dev/null \
        | grep -E ':(802-3-ethernet|802-11-wireless)$' | head -1 | cut -d: -f1
}

nm_current_dns() { nmcli -t -f ipv4.dns connection show "$1" 2>/dev/null | cut -d: -f2-; }

port_ready() { ss -ltnu 2>/dev/null | grep -qE '127\.0\.0\.1:53\b'; }

wait_port() {
    local i=0
    while [ "$i" -lt 10 ]; do port_ready && return 0; sleep 1; i=$((i+1)); done
    return 1
}

backup_nm() {
    local conn="$1"
    [ -f "$NM_BACKUP" ] && { log_info "Бэкап NM уже существует, не перезаписываю"; return 0; }
    mkdir -p "$STATE_DIR"
    local dns auto
    dns=$(nm_current_dns "$conn")
    auto=$(nmcli -t -f ipv4.ignore-auto-dns connection show "$conn" | cut -d: -f2-)
    if echo "$dns" | grep -q "127.0.0.1"; then
        local gw
        gw=$(nmcli -t -f IP4.GATEWAY device show "$(active_iface)" 2>/dev/null | head -1 | cut -d: -f2-)
        if [ -n "$gw" ]; then
            log_warn "Оригинал DNS неизвестен (вмешательство вне скрипта) — реконструкция: шлюз $gw"
            dns="$gw"; auto="no"
        else
            log_warn "Оригинал DNS неизвестен, шлюз не определён — откат вернёт авто-DNS"
            dns=""; auto="no"
        fi
    fi
    CONN="$conn" DNS="$dns" AUTO="$auto" python3 - "$NM_BACKUP" << 'PY'
import json, os, sys
json.dump({"connection": os.environ["CONN"],
           "ipv4_dns": os.environ["DNS"],
           "ipv4_ignore_auto_dns": os.environ["AUTO"]},
          open(sys.argv[1], "w"), ensure_ascii=False, indent=2)
PY
    log_info "Бэкап NM сохранён: $NM_BACKUP"
}

restore_nm() {
    local conn="$1"
    if [ -f "$NM_BACKUP" ]; then
        local dns auto
        dns=$(python3 -c "import json;print(json.load(open('$NM_BACKUP'))['ipv4_dns'])")
        auto=$(python3 -c "import json;print(json.load(open('$NM_BACKUP'))['ipv4_ignore_auto_dns'])")
        nmcli connection modify "$conn" ipv4.dns "$dns" ipv4.ignore-auto-dns "$auto"
        rm -f "$NM_BACKUP"
        log_info "NM восстановлен из бэкапа (dns='$dns', ignore-auto=$auto)"
    else
        nmcli connection modify "$conn" ipv4.dns "" ipv4.ignore-auto-dns no
        log_warn "Бэкапа нет — возвращаю авто-DNS (DHCP)"
    fi
    nmcli connection up "$conn" >/dev/null
}

cmd_start() {
    check_root; require_systemd
    [ -f "$CONFIG" ] || { log_error "Нет конфига $CONFIG — запустите install.sh"; exit 1; }
    if systemctl is-active --quiet "$UNIT"; then
        log_info "Юнит уже активен"
    else
        if port_ready; then
            log_error "Порт 53 занят другим резолвером — остановите его вручную"
            exit 1
        fi
        systemctl start "$UNIT"
    fi
    wait_port || { log_error "Порт 53 не поднялся за 10с: journalctl -u $UNIT"; exit 1; }
    log_info "✅ $UNIT активен, 127.0.0.1:53 слушается"
}

cmd_stop() {
    check_root; require_systemd
    local conn; conn=$(active_conn)
    if [ -n "$conn" ] && nm_current_dns "$conn" | grep -q "127.0.0.1"; then
        log_step "NM указывает на нас — сначала возвращаю системный DNS"
        restore_nm "$conn"
    fi
    systemctl stop "$UNIT" 2>/dev/null || true
    log_info "✅ $UNIT остановлен"
}

cmd_enable_nm() {
    check_root; require_systemd
    systemctl is-active --quiet "$UNIT" || { log_error "Юнит не активен — сначала start"; exit 1; }
    port_ready || { log_error "Порт 53 не слушается — NM НЕ переключаю"; exit 1; }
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
    log_info "✅ Системный DNS восстановлен"
}

cmd_rollback() {
    check_root; require_systemd
    cmd_disable_nm
    systemctl stop "$UNIT" 2>/dev/null || true
    systemctl disable "$UNIT" 2>/dev/null || true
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

case "${1:-}" in
    start)      cmd_start ;;
    stop)       cmd_stop ;;
    restart)    cmd_stop; cmd_start ;;
    enable-nm)  cmd_enable_nm ;;
    disable-nm) cmd_disable_nm ;;
    rollback)   cmd_rollback ;;
    enable)     cmd_start; cmd_enable_nm ;;
    disable)    cmd_disable_nm; cmd_stop ;;
    status)     cmd_status ;;
    *) echo "Использование: $0 {start|stop|restart|status|enable-nm|disable-nm|rollback|enable|disable}"; exit 1 ;;
esac
