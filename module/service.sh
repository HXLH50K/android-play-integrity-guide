#!/system/bin/sh
# Background periodic sync daemon for Keybox WebDAV Sync module.
# Idle uses pure sleep (0% CPU); survives long uptimes without rebooting.

MODDIR="${0%/*}"
GETPROP=/system/bin/getprop
PIDFILE=/dev/.keybox_webdav_sync.pid

if [ -f "$PIDFILE" ]; then
    oldpid=$(cat "$PIDFILE" 2>/dev/null || true)
    if [ -n "$oldpid" ] && kill -0 "$oldpid" 2>/dev/null; then
        children=$(pgrep -P "$oldpid" 2>/dev/null || true)
        [ -n "$children" ] && kill $children 2>/dev/null || true
        kill "$oldpid" 2>/dev/null || true
    fi
fi

(
    until [ "$("$GETPROP" sys.boot_completed)" = "1" ]; do
        sleep 3
    done

    # Allow network / root_tun_route to initialize after boot
    sleep 25

    while true; do
        if [ -f "$MODDIR/disable" ] || [ -f "$MODDIR/remove" ] || [ ! -f "$MODDIR/sync.sh" ]; then
            rm -f "$PIDFILE"
            exit 0
        fi

        if ! /system/bin/sh "$MODDIR/sync.sh"; then
            # Short retry in case Wi-Fi / VPN came up late after boot
            sleep 180
            if [ ! -f "$MODDIR/disable" ] && [ ! -f "$MODDIR/remove" ] && [ -f "$MODDIR/sync.sh" ]; then
                /system/bin/sh "$MODDIR/sync.sh" || true
            fi
        fi

        HOURS=6
        if [ -r /data/adb/keybox_sync.conf ]; then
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
            done < /data/adb/keybox_sync.conf
        fi

        sleep $((HOURS * 3600))
    done
) </dev/null >/dev/null 2>&1 &
echo $! > "$PIDFILE"
