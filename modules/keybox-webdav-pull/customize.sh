#!/system/bin/sh
if ! command -v abort >/dev/null 2>&1; then
    abort() { ui_print "! $1"; exit 1; }
fi

CONFLICT_ID="keybox_webdav_push"
MODULES_ROOT="${KB_MODULES_ROOT:-/data/adb/modules}"
UPDATE_ROOT="${KB_MODULES_UPDATE_ROOT:-/data/adb/modules_update}"

if ([ -d "$MODULES_ROOT/$CONFLICT_ID" ] && [ ! -f "$MODULES_ROOT/$CONFLICT_ID/remove" ]) || \
   [ -d "$UPDATE_ROOT/$CONFLICT_ID" ]; then
    ui_print "! 检测到本机已安装冲突模块: $CONFLICT_ID (签发机)"
    ui_print "! 同一台设备禁止同时安装 Push 与 Pull 模块，请先卸载 $CONFLICT_ID 后重试。"
    abort "Conflict: $CONFLICT_ID is already installed on this device."
fi

chmod 755 "$MODPATH/pull.sh" "$MODPATH/service.sh" "$MODPATH/action.sh" "$MODPATH/uninstall.sh" 2>/dev/null || true
ui_print "- Keybox WebDAV Pull installed."
ui_print "- Open this module's WebUI in KernelSU/APatch to configure WebDAV."
