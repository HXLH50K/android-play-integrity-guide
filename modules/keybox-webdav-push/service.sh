#!/system/bin/sh
# Periodically checks local keybox.xml hash (0 WebDAV traffic unless file changed).

MODDIR="${0%/*}"
GETPROP=/system/bin/getprop
PIDFILE=/dev/.keybox_webdav_push.pid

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
        sleep 3
    done
    sleep 25

    while true; do
        if [ -f "$MODDIR/disable" ] || [ -f "$MODDIR/remove" ] || [ ! -f "$MODDIR/push.sh" ]; then
            rm -f "$PIDFILE"
            exit 0
        fi

        if ! /system/bin/sh "$MODDIR/push.sh"; then
            sleep 180
            if [ ! -f "$MODDIR/disable" ] && [ ! -f "$MODDIR/remove" ] && [ -f "$MODDIR/push.sh" ]; then
                /system/bin/sh "$MODDIR/push.sh" || true
            fi
        fi

        HOURS=6
        if [ -r /data/adb/keybox_webdav_push.conf ]; then
            while IFS= read -r line || [ -n "$line" ]; do
                line=$(printf '%s' "$line" | tr -d '\r')
                case "$line" in
                    CHECK_INTERVAL_HOURS=*)
                        val=${line#*=}
                        case "$val" in
                            \"*\") val=${val#\"}; val=${val%\"} ;;
                            \'*\') val=${val#\'}; val=${val%\'} ;;
                        esac
                        case "$val" in
                            ''|*[!0-9]*) ;;
                            *) [ "$val" -ge 1 ] && HOURS="$val" ;;
                        esac
                        ;;
                esac
            done < /data/adb/keybox_webdav_push.conf
        fi
        sleep $((HOURS * 3600))
    done
) &
echo $! > "$PIDFILE"
