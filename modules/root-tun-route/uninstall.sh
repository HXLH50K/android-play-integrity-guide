#!/system/bin/sh
IP=/system/bin/ip
PRIO=13001
PIDFILE=/dev/.root_tun_route.pid

if [ -f "$PIDFILE" ]; then
    oldpid=$(cat "$PIDFILE" 2>/dev/null || true)
    if [ -n "$oldpid" ] && kill -0 "$oldpid" 2>/dev/null; then
        children=$(pgrep -P "$oldpid" 2>/dev/null || true)
        [ -n "$children" ] && kill $children 2>/dev/null || true
        kill "$oldpid" 2>/dev/null || true
    fi
    rm -f "$PIDFILE"
fi

"$IP" rule del priority "$PRIO" 2>/dev/null || true
"$IP" -6 rule del priority "$PRIO" 2>/dev/null || true
rm -f /data/adb/.root_tun_route.paused
