#!/system/bin/sh
# Manage priority 13001 policy routing for uid 0 -> tun0.
# Usage: sh route.sh [sync|toggle|clear|status]

set -u

MODDIR="${0%/*}"
IP=/system/bin/ip
PRIO=13001
PAUSE_FLAG=/data/adb/.root_tun_route.paused
PROP_FILE="$MODDIR/module.prop"

update_desc() {
    [ -f "$PROP_FILE" ] || return 0
    msg="$1"
    tmp="${PROP_FILE}.tmp.$$"
    found=0
    while IFS= read -r line || [ -n "$line" ]; do
        case "$line" in
            description=*) printf 'description=%s\n' "$msg"; found=1 ;;
            *) printf '%s\n' "$line" ;;
        esac
    done < "$PROP_FILE" > "$tmp"
    [ "$found" -eq 1 ] || printf 'description=%s\n' "$msg" >> "$tmp"
    chmod 644 "$tmp" 2>/dev/null || true
    mv -f "$tmp" "$PROP_FILE"
}

clear_rules() {
    "$IP" rule del priority "$PRIO" 2>/dev/null || true
    "$IP" -6 rule del priority "$PRIO" 2>/dev/null || true
}

sync_rule() {
    if [ -f "$PAUSE_FLAG" ]; then
        clear_rules
        update_desc "[PAUSED] uid 0 direct (tap Action to resume)."
        return 0
    fi

    tbl=""
    link_info=$("$IP" link show dev tun0 2>/dev/null || true)
    case "$link_info" in
        *"UP"*)
            if [ -r /data/misc/net/rt_tables ]; then
                while read -r id name _; do
                    [ "$name" = "tun0" ] && tbl="$id"
                done < /data/misc/net/rt_tables
            fi
            [ -n "$tbl" ] || tbl="tun0"
            if [ -z "$("$IP" route show table "$tbl" 2>/dev/null)" ]; then
                tbl=""
            fi
            ;;
    esac

    if [ -n "$tbl" ]; then
        cur4="$("$IP" rule show priority "$PRIO" 2>/dev/null || true) "
        case "$cur4" in
            *"lookup $tbl "*|*"lookup tun0 "*) ;;
            *)
                "$IP" rule del priority "$PRIO" 2>/dev/null || true
                "$IP" rule add priority "$PRIO" from all fwmark 0x0/0x30000 iif lo uidrange 0-0 lookup "$tbl" 2>/dev/null || true
                ;;
        esac
        cur6="$("$IP" -6 rule show priority "$PRIO" 2>/dev/null || true) "
        case "$cur6" in
            *"lookup $tbl "*|*"lookup tun0 "*) ;;
            *)
                "$IP" -6 rule del priority "$PRIO" 2>/dev/null || true
                "$IP" -6 rule add priority "$PRIO" from all fwmark 0x0/0x30000 iif lo uidrange 0-0 lookup "$tbl" 2>/dev/null || true
                ;;
        esac
        update_desc "[ACTIVE] uid 0 -> tun0 (priority $PRIO). Tap Action to pause."
    else
        clear_rules
        update_desc "[IDLE] VPN off (no tun0); uid 0 direct."
    fi
}

print_status() {
    if [ -f "$PAUSE_FLAG" ]; then
        echo "State : PAUSED (uid 0 direct)"
    else
        echo "State : ENABLED (auto-follows tun0)"
    fi
    rule4=$("$IP" rule show priority "$PRIO" 2>/dev/null || true)
    echo "Rule  : ${rule4:-<none>}"
    route0=$("$IP" route get 1.1.1.1 uid 0 2>/dev/null | head -n 1 || true)
    echo "uid 0 : ${route0:-<unreachable>}"
}

case "${1:-sync}" in
    sync)
        sync_rule
        ;;
    clear)
        clear_rules
        ;;
    toggle)
        if [ -f "$PAUSE_FLAG" ]; then
            rm -f "$PAUSE_FLAG"
            echo "Resumed Root TUN Route."
        else
            : > "$PAUSE_FLAG"
            echo "Paused Root TUN Route (uid 0 now direct)."
        fi
        sync_rule
        print_status
        ;;
    status)
        print_status
        ;;
    *)
        echo "Usage: $0 [sync|toggle|clear|status]" >&2
        exit 1
        ;;
esac
