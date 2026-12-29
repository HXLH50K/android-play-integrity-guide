#!/system/bin/sh
PIDFILE=/dev/.keybox_webdav_pull.pid
if [ -f "$PIDFILE" ]; then
    oldpid=$(cat "$PIDFILE" 2>/dev/null || true)
    if [ -n "$oldpid" ] && kill -0 "$oldpid" 2>/dev/null; then
        children=$(pgrep -P "$oldpid" 2>/dev/null || true)
        [ -n "$children" ] && kill $children 2>/dev/null || true
        kill "$oldpid" 2>/dev/null || true
    fi
    rm -f "$PIDFILE"
fi
rm -rf /dev/.keybox_webdav_pull.lock /data/local/tmp/keybox_webdav_pull.log /data/adb/.keybox_webdav_pull.etag /data/adb/.keybox_webdav_pull.state
