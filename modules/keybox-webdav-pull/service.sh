#!/system/bin/sh
# Gently polls WebDAV (default 24h) using ETag 304 to minimize bandwidth and rate-limit impact.

MODDIR="${0%/*}"
GETPROP=/system/bin/getprop
PIDFILE=/dev/.keybox_webdav_pull.pid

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
        if [ -f "$MODDIR/disable" ] || [ -f "$MODDIR/remove" ] || [ ! -f "$MODDIR/pull.sh" ]; then
            rm -f "$PIDFILE"
            exit 0
        fi

        if ! /system/bin/sh "$MODDIR/pull.sh"; then
            sleep 180
            if [ ! -f "$MODDIR/disable" ] && [ ! -f "$MODDIR/remove" ] && [ -f "$MODDIR/pull.sh" ]; then
                /system/bin/sh "$MODDIR/pull.sh" || true
            fi
        fi

        HOURS=24
        if [ -r /data/adb/keybox_webdav_pull.conf ]; then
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
            done < /data/adb/keybox_webdav_pull.conf
        fi
        sleep $((HOURS * 3600))
    done
) &
echo $! > "$PIDFILE"
