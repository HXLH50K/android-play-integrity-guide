#!/system/bin/sh
chmod 755 "$MODPATH/push.sh" "$MODPATH/service.sh" "$MODPATH/action.sh" "$MODPATH/uninstall.sh" 2>/dev/null || true
ui_print "- Keybox WebDAV Push installed."
ui_print "- Open this module's WebUI in KernelSU/APatch to configure WebDAV."
