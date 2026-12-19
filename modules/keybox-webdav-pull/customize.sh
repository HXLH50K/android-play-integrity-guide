#!/system/bin/sh
chmod 755 "$MODPATH/pull.sh" "$MODPATH/service.sh" "$MODPATH/action.sh" "$MODPATH/uninstall.sh" 2>/dev/null || true
ui_print "- Keybox WebDAV Pull installed."
ui_print "- Open this module's WebUI in KernelSU/APatch to configure WebDAV."
