#!/system/bin/sh
PIDFILE=/dev/.keybox_webdav_push.pid
if [ -f "$PIDFILE" ]; then
    oldpid=$(cat "$PIDFILE" 2>/dev/null || true)
    if [ -n "$oldpid" ] && kill -0 "$oldpid" 2>/dev/null; then
        children=$(pgrep -P "$oldpid" 2>/dev/null || true)
        [ -n "$children" ] && kill $children 2>/dev/null || true
        kill "$oldpid" 2>/dev/null || true
    fi
    rm -f "$PIDFILE"
fi
rm -rf /dev/.keybox_webdav_push.lock /data/local/tmp/keybox_webdav_push.log /data/adb/.keybox_webdav_push.sha256 /data/adb/.keybox_webdav_push.id
