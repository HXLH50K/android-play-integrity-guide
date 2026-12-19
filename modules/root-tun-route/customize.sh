#!/system/bin/sh
chmod 755 "$MODPATH/route.sh" "$MODPATH/service.sh" "$MODPATH/action.sh" "$MODPATH/uninstall.sh" 2>/dev/null || true

# Clean up legacy standalone service.d copy to avoid duplicate daemons
if [ -f /data/adb/service.d/root_tun_route.sh ]; then
    rm -f /data/adb/service.d/root_tun_route.sh
    ui_print "- Removed legacy /data/adb/service.d/root_tun_route.sh"
fi

ui_print "- Root TUN Route installed (zero-config)."
ui_print "- Tap Action in manager anytime to pause/resume or inspect uid 0 route."
