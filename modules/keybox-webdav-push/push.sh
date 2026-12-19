#!/system/bin/sh
# Upload local keybox.xml to WebDAV only when its SHA-256 changes (0 network traffic when unchanged).
# Usage: sh push.sh [--force]

set -u

MODDIR="${0%/*}"
CONF="/data/adb/keybox_webdav_push.conf"
STATE_FILE="/data/adb/.keybox_webdav_push.sha256"
LOG_FILE="/data/local/tmp/keybox_webdav_push.log"
LOCK_DIR="/dev/.keybox_webdav_push.lock"
PROP_FILE="$MODDIR/module.prop"

FORCE=0
[ "${1:-}" = "--force" ] && FORCE=1

now_short() { date '+%m-%d %H:%M' 2>/dev/null || echo "unknown"; }

log_msg() {
    ts=$(date '+%Y-%m-%d %H:%M:%S' 2>/dev/null || echo "now")
    echo "$1"
    printf '[%s] %s\n' "$ts" "$1" >> "$LOG_FILE" 2>/dev/null || true
}

trim_log() {
    [ -f "$LOG_FILE" ] || return 0
    lines=$(wc -l < "$LOG_FILE" 2>/dev/null || echo 0)
    if [ "${lines:-0}" -gt 200 ]; then
        tail -n 100 "$LOG_FILE" > "${LOG_FILE}.tmp" 2>/dev/null && mv -f "${LOG_FILE}.tmp" "$LOG_FILE" || true
    fi
}

update_desc() {
    [ -f "$PROP_FILE" ] || return 0
    msg="$1"
    tmp="${PROP_FILE}.tmp.$$"
    found=0
    while IFS= read -r line || [ -n "$line" ]; do
        case "$line" in
            description=*) printf 'description=%s\n' "$msg"; found=1 ;;
            *) printf '%s\n' "$line" ;;
        esac
    done < "$PROP_FILE" > "$tmp"
    [ "$found" -eq 1 ] || printf 'description=%s\n' "$msg" >> "$tmp"
    chmod 644 "$tmp" 2>/dev/null || true
    mv -f "$tmp" "$PROP_FILE"
}

acquire_lock() {
    if mkdir "$LOCK_DIR" 2>/dev/null; then
        echo "$$" > "$LOCK_DIR/pid"
        return 0
    fi
    oldpid=$(cat "$LOCK_DIR/pid" 2>/dev/null || true)
    if [ -z "$oldpid" ] || ! kill -0 "$oldpid" 2>/dev/null; then
        rm -rf "$LOCK_DIR"
        if mkdir "$LOCK_DIR" 2>/dev/null; then
            echo "$$" > "$LOCK_DIR/pid"
            return 0
        fi
    fi
    log_msg "Another push is already running; skipping."
    return 1
}

RESP_TMP="/data/local/tmp/.kb_push_resp_$$"
cleanup() {
    rm -f "$RESP_TMP"
    rm -rf "$LOCK_DIR"
    trim_log
}

acquire_lock || exit 0
trap cleanup EXIT

find_curl() {
    for c in /system/bin/curl /data/adb/ksu/bin/curl /data/adb/ap/bin/curl /data/adb/magisk/curl; do
        [ -x "$c" ] && { echo "$c"; return 0; }
    done
    command -v curl 2>/dev/null || return 1
}

WEBDAV_URL=""
WEBDAV_USER=""
WEBDAV_PASS=""
KEYBOX_PATH=""

load_config() {
    if [ ! -f "$CONF" ]; then
        log_msg "Not configured yet ($CONF missing). Open WebUI to configure."
        update_desc "[WARN $(now_short)] Not configured. Open WebUI to set WebDAV."
        return 1
    fi
    while IFS= read -r raw || [ -n "$raw" ]; do
        raw=$(printf '%s' "$raw" | tr -d '\r')
        case "$raw" in
            ''|'#'*) continue ;;
            *'='*)
                k=$(printf '%s' "${raw%%=*}" | tr -d ' \t')
                v=${raw#*=}
                case "$v" in
                    \"*\") v=${v#\"}; v=${v%\"} ;;
                    \'*\') v=${v#\'}; v=${v%\'} ;;
                esac
                case "$k" in
                    WEBDAV_URL) WEBDAV_URL="$v" ;;
                    WEBDAV_USER) WEBDAV_USER="$v" ;;
                    WEBDAV_PASS) WEBDAV_PASS="$v" ;;
                    KEYBOX_PATH) KEYBOX_PATH="$v" ;;
                esac
                ;;
        esac
    done < "$CONF"

    if [ -z "$WEBDAV_URL" ] || [ -z "$WEBDAV_USER" ] || [ -z "$WEBDAV_PASS" ]; then
        log_msg "Incomplete WebDAV config in $CONF."
        update_desc "[WARN $(now_short)] Incomplete WebDAV config. Open WebUI."
        return 1
    fi
    return 0
}

detect_keybox_path() {
    if [ -n "$KEYBOX_PATH" ]; then
        echo "$KEYBOX_PATH"
        return 0
    fi
    if [ -d /data/adb/modules/tricky_store ] && [ ! -f /data/adb/modules/tricky_store/disable ]; then
        echo "/data/adb/tricky_store/keybox.xml"
    elif [ -d /data/misc/keystore/omk ]; then
        echo "/data/misc/keystore/omk/keybox.xml"
    else
        echo "/data/adb/tricky_store/keybox.xml"
    fi
}

validate_xml() {
    [ -s "$1" ] && \
    grep -q "<AndroidAttestation>" "$1" && \
    grep -q "</AndroidAttestation>" "$1" && \
    grep -q "BEGIN CERTIFICATE" "$1" && \
    grep -q "PRIVATE KEY" "$1"
}

load_config || exit 1
TARGET=$(detect_keybox_path)

if [ ! -f "$TARGET" ]; then
    log_msg "Local keybox not found: $TARGET"
    update_desc "[WARN $(now_short)] Local keybox missing: $TARGET"
    exit 1
fi

if ! validate_xml "$TARGET"; then
    log_msg "Local keybox invalid XML ($TARGET); refusing to upload."
    update_desc "[ERR $(now_short)] Local keybox XML invalid; skipped upload."
    exit 1
fi

set -- $(sha256sum "$TARGET")
CUR_HASH="$1"
SHORT_HASH=$(printf '%s' "$CUR_HASH" | cut -c1-8)
LAST_HASH=""
[ -f "$STATE_FILE" ] && LAST_HASH=$(cat "$STATE_FILE" 2>/dev/null || true)

if [ "$FORCE" -ne 1 ] && [ "$CUR_HASH" = "$LAST_HASH" ]; then
    log_msg "Local keybox unchanged ($SHORT_HASH); skipped upload (0 bytes sent)."
    update_desc "[OK $(now_short)] unchanged ($SHORT_HASH), 0 traffic."
    exit 0
fi

CURL=$(find_curl) || {
    log_msg "curl binary not found on device."
    update_desc "[ERR $(now_short)] curl binary not found."
    exit 1
}

HTTP_CODE=$("$CURL" -sS --connect-timeout 10 -m 30 \
    -u "${WEBDAV_USER}:${WEBDAV_PASS}" \
    -T "$TARGET" \
    -o "$RESP_TMP" \
    -w '%{http_code}' \
    "$WEBDAV_URL" 2>"${RESP_TMP}.err") || {
    ERR_MSG=$(tail -n 2 "${RESP_TMP}.err" 2>/dev/null | tr '\n' ' ')
    rm -f "${RESP_TMP}.err"
    log_msg "WebDAV PUT network error: $ERR_MSG"
    update_desc "[ERR $(now_short)] PUT network error (will retry)."
    exit 1
}
rm -f "${RESP_TMP}.err"

case "$HTTP_CODE" in
    200|201|204)
        printf '%s\n' "$CUR_HASH" > "$STATE_FILE"
        log_msg "Uploaded $TARGET ($SHORT_HASH) -> HTTP $HTTP_CODE."
        update_desc "[OK $(now_short)] uploaded ($SHORT_HASH)."
        exit 0
        ;;
    *)
        log_msg "WebDAV PUT failed: HTTP $HTTP_CODE"
        update_desc "[ERR $(now_short)] PUT HTTP $HTTP_CODE (see WebUI log)."
        exit 1
        ;;
esac
