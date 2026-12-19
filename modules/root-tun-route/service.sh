#!/system/bin/sh
# Background link watcher: reacts to tun0 up/down with 0% idle CPU.

MODDIR="${0%/*}"
IP=/system/bin/ip
GETPROP=/system/bin/getprop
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

    /system/bin/sh "$MODDIR/route.sh" sync

    while true; do
        if [ -f "$MODDIR/disable" ] || [ -f "$MODDIR/remove" ] || [ ! -f "$MODDIR/route.sh" ]; then
            /system/bin/sh "$MODDIR/route.sh" clear 2>/dev/null || true
            rm -f "$PIDFILE"
            exit 0
        fi

        "$IP" monitor link 2>/dev/null | while IFS= read -r line; do
            case "$line" in
                *tun0*)
                    sleep 1
                    [ -f "$MODDIR/disable" ] || [ -f "$MODDIR/remove" ] && break
                    /system/bin/sh "$MODDIR/route.sh" sync
                    ;;
            esac
        done
        sleep 3
        [ -f "$MODDIR/disable" ] || [ -f "$MODDIR/remove" ] || /system/bin/sh "$MODDIR/route.sh" sync
    done
) &
echo $! > "$PIDFILE"
