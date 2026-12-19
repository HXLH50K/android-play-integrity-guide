#!/system/bin/sh
# Place at: /data/adb/service.d/keybox_sync_service.sh (chmod 755)
# Deployed automatically via PC tool: run.bat webdav --action deploy-issuer / deploy-consumer
# Waits for boot completion and network readiness, then runs configured WebDAV sync scripts once.

GETPROP=/system/bin/getprop
LOG=/data/local/tmp/keybox_sync.log

(
    until [ "$("$GETPROP" sys.boot_completed)" = "1" ]; do
        sleep 3
    done

    # Give Wi-Fi / mobile data / root_tun_route time to settle after boot
    sleep 20

    {
        echo "=== $(date) ==="
        if [ -x /data/adb/rkp_issuer_webdav.sh ]; then
            /system/bin/sh /data/adb/rkp_issuer_webdav.sh || echo "rkp_issuer_webdav.sh exited with $?"
        fi
        if [ -x /data/adb/keybox_pull_webdav.sh ]; then
            /system/bin/sh /data/adb/keybox_pull_webdav.sh || echo "keybox_pull_webdav.sh exited with $?"
        fi
    } >> "$LOG" 2>&1
) </dev/null >/dev/null 2>&1 &
