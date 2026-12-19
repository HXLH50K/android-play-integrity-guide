#!/system/bin/sh
# Place at: /data/adb/service.d/root_tun_route.sh (chmod 755)
# Deployed automatically via PC tool: run.bat tun-route
# Route unmarked uid 0 (root) traffic through v2rayNG tun0 when VPN is active.
# Leaves non-root apps (e.g. QQ/WeChat), LAN, and netd explicit/protected sockets untouched.

IP=/system/bin/ip
GETPROP=/system/bin/getprop
PRIO=13001
PIDFILE=/dev/.root_tun_route.pid

if [ -f "$PIDFILE" ]; then
    oldpid=$(cat "$PIDFILE" 2>/dev/null || true)
    if [ -n "$oldpid" ] && kill -0 "$oldpid" 2>/dev/null; then
        children=$(pgrep -P "$oldpid" 2>/dev/null || true)
        [ -n "$children" ] && kill $children 2>/dev/null || true
        kill "$oldpid" 2>/dev/null || true
    fi
fi

exec </dev/null >/dev/null 2>&1
(
    until [ "$("$GETPROP" sys.boot_completed)" = "1" ]; do
        sleep 2
    done

    sync_rule() {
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
        else
            "$IP" rule del priority "$PRIO" 2>/dev/null || true
            "$IP" -6 rule del priority "$PRIO" 2>/dev/null || true
        fi
    }

    sync_rule
    while true; do
        "$IP" monitor link 2>/dev/null | while IFS= read -r line; do
            case "$line" in
                *tun0*)
                    sleep 1
                    sync_rule
                    ;;
            esac
        done
        sleep 3
        sync_rule
    done
) &
echo $! > "$PIDFILE"
