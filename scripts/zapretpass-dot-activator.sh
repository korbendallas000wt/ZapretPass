#!/bin/bash
# ZapretPass DoT Activator v3 (Experimental Standalone)
# Назначение: предотвращение блокировки сети при старте системы,
# когда NM настроен на 127.0.0.1, но dnscrypt-proxy ещё не готов.

LOG="/tmp/zapretpass-dot-activator.log"
RESOLVER="127.0.0.1"
READY_TIMEOUT=60
CHECK_DOMAIN="dns.google"

log() { echo "[$(date '+%Y-%m-%d %H:%M:%S')] $*" >> "$LOG"; }

timer_start() { date +%s%N; }

timer_elapsed_ms() {
    local start="$1"
    local now
    now=$(date +%s%N)
    echo $(( (now - start) / 1000000 ))
}

get_active_conn() {
    nmcli -g NAME connection show --active 2>/dev/null | head -n1
}

get_nm_dns() {
    local conn="$1"
    [[ -z "$conn" ]] && return
    nmcli connection show "$conn" 2>/dev/null | \
        awk '/^ipv4\.dns:/ {gsub(/^[ \t]+|[ \t]+$/, "", $2); print $2; exit}'
}

set_nm_dns() {
    local dns="$1"
    local conn="$2"
    if [[ -z "$conn" ]]; then
        log "ERROR: нет активного соединения NM"
        return 1
    fi
    local t
    t=$(timer_start)
    nmcli connection modify "$conn" ipv4.dns "$dns" && \
    nmcli connection up "$conn" >/dev/null 2>&1
    local rc=$?
    log "TIMER: set_nm_dns($dns) = $(timer_elapsed_ms "$t")ms (rc=$rc)"
    return $rc
}

check_resolver() {
    dig +short +time=2 +tries=1 "$CHECK_DOMAIN" "@$1" >/dev/null 2>&1
}

wait_for_resolver() {
    local target="$1" timeout="$2" elapsed=0
    local t
    t=$(timer_start)
    while (( elapsed < timeout )); do
        if check_resolver "$target"; then
            log "TIMER: wait_for_resolver($target) = $(timer_elapsed_ms "$t")ms (успех на ${elapsed}с)"
            return 0
        fi
        sleep 1
        ((elapsed++))
    done
    log "TIMER: wait_for_resolver($target) = $(timer_elapsed_ms "$t")ms (таймаут ${timeout}с)"
    return 1
}

main() {
    local total_start
    total_start=$(timer_start)
    log "=== Запуск активатора DoT v3 ==="
    
    local conn current_dns
    local t_conn
    t_conn=$(timer_start)
    conn=$(get_active_conn)
    log "TIMER: get_active_conn = $(timer_elapsed_ms "$t_conn")ms"
    log "Активное соединение NM: '$conn'"
    
    if [[ -z "$conn" ]]; then
        log "ERROR: нет активного соединения NM"
        exit 1
    fi
    
    local t_dns
    t_dns=$(timer_start)
    current_dns=$(get_nm_dns "$conn")
    log "TIMER: get_nm_dns = $(timer_elapsed_ms "$t_dns")ms"
    log "Текущий DNS в NM: '$current_dns'"
    
    if [[ "$current_dns" != "$RESOLVER" ]]; then
        log "INFO: NM не использует $RESOLVER, активация не требуется"
        log "TIMER: TOTAL = $(timer_elapsed_ms "$total_start")ms (exit: skip)"
        exit 0
    fi
    
    local t_check
    t_check=$(timer_start)
    if check_resolver "$RESOLVER"; then
        log "TIMER: initial check_resolver = $(timer_elapsed_ms "$t_check")ms"
        log "OK: dnscrypt-proxy уже готов, сеть должна работать"
        log "TIMER: TOTAL = $(timer_elapsed_ms "$total_start")ms (exit: ready)"
        exit 0
    fi
    log "TIMER: initial check_resolver = $(timer_elapsed_ms "$t_check")ms (не отвечает)"
    
    log "WARN: NM на $RESOLVER, но резолвер не отвечает — запускаем fallback"
    
    local gateway
    gateway=$(ip route | awk '/default/ {print $3; exit}')
    if [[ -z "$gateway" ]]; then
        log "ERROR: не удалось определить шлюз, fallback невозможен"
        log "TIMER: TOTAL = $(timer_elapsed_ms "$total_start")ms (exit: no-gateway)"
        exit 1
    fi
    log "Fallback шлюз: $gateway"
    
    if ! set_nm_dns "$gateway" "$conn"; then
        log "ERROR: не удалось переключить NM на fallback"
        log "TIMER: TOTAL = $(timer_elapsed_ms "$total_start")ms (exit: fallback-fail)"
        exit 1
    fi
    log "NM переключён на fallback $gateway"
    
    if wait_for_resolver "$RESOLVER" "$READY_TIMEOUT"; then
        log "Переключаем NM обратно на $RESOLVER"
        if set_nm_dns "$RESOLVER" "$conn"; then
            log "SUCCESS: сеть восстановлена через DoT"
        else
            log "ERROR: не удалось вернуть NM на $RESOLVER, оставлен fallback"
        fi
    else
        log "FAIL: dnscrypt-proxy не поднялся, сеть осталась на fallback $gateway"
    fi
    
    log "TIMER: TOTAL = $(timer_elapsed_ms "$total_start")ms"
}

main "$@"
