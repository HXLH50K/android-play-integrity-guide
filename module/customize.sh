#!/system/bin/sh
# Runs inside Magisk / KernelSU / APatch module installer.

CONF="/data/adb/keybox_sync.conf"

chmod 755 "$MODPATH/sync.sh" "$MODPATH/service.sh" "$MODPATH/action.sh" "$MODPATH/uninstall.sh" 2>/dev/null || true

# 1. Optional embedded config built locally via PC tool (--embed-config)
if [ -f "$MODPATH/keybox_sync.conf" ]; then
    cp -f "$MODPATH/keybox_sync.conf" "$CONF"
    chmod 600 "$CONF"
    rm -f "$MODPATH/keybox_sync.conf"
    ui_print "- Imported embedded WebDAV config to $CONF (chmod 600)"
elif [ ! -f "$CONF" ] && [ -f /sdcard/Download/keybox_sync.conf ]; then
    # 2. Optional auto-import from /sdcard/Download/keybox_sync.conf if user dropped it there
    cp -f /sdcard/Download/keybox_sync.conf "$CONF"
    chmod 600 "$CONF"
    ui_print "- Imported /sdcard/Download/keybox_sync.conf to $CONF (chmod 600)"
    ui_print "! Remember to delete the plaintext copy in /sdcard/Download/"
fi

if [ -f "$CONF" ]; then
    ui_print "- Config ready: $CONF"
    ui_print "- Reboot once to start background sync (or use PC deploy for zero-reboot)."
else
    ui_print "- Installed without credentials."
    ui_print "- Open this module's WebUI in KernelSU/APatch to enter WebDAV settings."
fi
