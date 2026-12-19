#!/system/bin/sh
# Poll WebDAV using If-None-Match (ETag -> HTTP 304, 0 body bytes when unchanged).
# Atomically updates local keybox.xml only when valid XML and content changed.
# Usage: sh pull.sh [--force]

set -u

MODDIR="${0%/*}"
CONF="/data/adb/keybox_webdav_pull.conf"
ETAG_FILE="/data/adb/.keybox_webdav_pull.etag"
LOG_FILE="/data/local/tmp/keybox_webdav_pull.log"
LOCK_DIR="/dev/.keybox_webdav_pull.lock"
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
    log_msg "Another pull is already running; skipping."
    return 1
}

TMP_XML="/data/local/tmp/.kb_pull_$$.xml"
HDR_TMP="/data/local/tmp/.kb_pull_$$.hdr"
ERR_TMP="/data/local/tmp/.kb_pull_$$.err"
cleanup() {
    rm -f "$TMP_XML" "$HDR_TMP" "$ERR_TMP"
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

find_busybox() {
    for b in /data/adb/ksu/bin/busybox /data/adb/ap/bin/busybox /data/adb/magisk/busybox; do
        [ -x "$b" ] && { echo "$b"; return 0; }
    done
    command -v busybox 2>/dev/null || return 1
}

WEBDAV_BASE_URL=""
WEBDAV_DIR=""
WEBDAV_URL=""
WEBDAV_USER=""
WEBDAV_PASS=""
KEYBOX_PATH=""
AUTO_RELOAD_GMS="0"
NETWORK_MODE="direct"
PROXY_URL=""

build_webdav_url() {
    if [ -n "$WEBDAV_BASE_URL" ]; then
        base="${WEBDAV_BASE_URL%/}"
        dir=$(printf '%s' "$WEBDAV_DIR" | sed 's|^/*||; s|/*$||')
        if [ -n "$dir" ]; then
            WEBDAV_URL="${base}/${dir}/keybox.xml"
        else
            WEBDAV_URL="${base}/keybox.xml"
        fi
    elif [ -n "$WEBDAV_URL" ]; then
        case "$WEBDAV_URL" in
            *.xml) ;;
            *) WEBDAV_URL="${WEBDAV_URL%/}/keybox.xml" ;;
        esac
    fi
}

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
                    WEBDAV_BASE_URL) WEBDAV_BASE_URL="$v" ;;
                    WEBDAV_DIR) WEBDAV_DIR="$v" ;;
                    WEBDAV_URL) WEBDAV_URL="$v" ;;
                    WEBDAV_USER) WEBDAV_USER="$v" ;;
                    WEBDAV_PASS) WEBDAV_PASS="$v" ;;
                    KEYBOX_PATH) KEYBOX_PATH="$v" ;;
                    AUTO_RELOAD_GMS) AUTO_RELOAD_GMS="$v" ;;
                    NETWORK_MODE) NETWORK_MODE="$v" ;;
                    PROXY_URL) PROXY_URL="$v" ;;
                esac
                ;;
        esac
    done < "$CONF"

    build_webdav_url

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

atomic_install() {
    src="$1"
    dst="$2"
    dst_dir=$(dirname "$dst")
    mkdir -p "$dst_dir"
    stage="$dst_dir/.keybox.xml.tmp.$$"
    cp -f "$src" "$stage"
    if [ -f "$dst" ]; then
        chmod --reference="$dst" "$stage" 2>/dev/null || chmod 644 "$stage"
        chown --reference="$dst" "$stage" 2>/dev/null || true
        chcon --reference="$dst" "$stage" 2>/dev/null || true
    else
        chmod 644 "$stage"
    fi
    mv -f "$stage" "$dst"
}

reload_gms_cache() {
    [ -d /data/adb/tricky_store/persistent_keys ] && rm -rf /data/adb/tricky_store/persistent_keys/*
    killall TEESimulator 2>/dev/null || true
    am force-stop com.android.vending 2>/dev/null || true
    for p in $(pidof com.google.android.gms.unstable com.google.android.gms 2>/dev/null); do
        kill -9 "$p" 2>/dev/null || true
    done
    rm -rf /data/user/0/com.google.android.gms/app_dg_cache/* /data/user/0/com.google.android.gms/databases/dg.db*
}

load_config || exit 1
TARGET=$(detect_keybox_path)

CURL=$(find_curl) || {
    log_msg "curl binary not found on device."
    update_desc "[ERR $(now_short)] curl binary not found."
    exit 1
}

BUSYBOX=$(find_busybox || true)
run_curl() {
    if [ "$NETWORK_MODE" = "proxy" ] && [ -n "$PROXY_URL" ]; then
        "$CURL" -x "$PROXY_URL" "$@"
    elif [ "$NETWORK_MODE" = "direct" ] && [ -n "$BUSYBOX" ]; then
        "$BUSYBOX" setuidgid 2000:3003 "$CURL" "$@"
    else
        "$CURL" "$@"
    fi
}

: > "$TMP_XML"
: > "$HDR_TMP"
: > "$ERR_TMP"
if [ "$NETWORK_MODE" = "direct" ] && [ -n "$BUSYBOX" ]; then
    chown 2000:2000 "$TMP_XML" "$HDR_TMP" "$ERR_TMP"
    chmod 600 "$TMP_XML" "$HDR_TMP" "$ERR_TMP"
fi

LAST_ETAG=""
if [ "$FORCE" -ne 1 ] && [ -f "$TARGET" ] && [ -f "$ETAG_FILE" ]; then
    LAST_ETAG=$(cat "$ETAG_FILE" 2>/dev/null | tr -d '\r\n' || true)
fi

if [ -n "$LAST_ETAG" ]; then
    HTTP_CODE=$(run_curl -sS --connect-timeout 10 -m 30 \
        -u "${WEBDAV_USER}:${WEBDAV_PASS}" \
        -H "If-None-Match: $LAST_ETAG" \
        -D "$HDR_TMP" -o "$TMP_XML" -w '%{http_code}' \
        "$WEBDAV_URL" 2>"$ERR_TMP")
else
    HTTP_CODE=$(run_curl -sS --connect-timeout 10 -m 30 \
        -u "${WEBDAV_USER}:${WEBDAV_PASS}" \
        -D "$HDR_TMP" -o "$TMP_XML" -w '%{http_code}' \
        "$WEBDAV_URL" 2>"$ERR_TMP")
fi
CURL_RC=$?

if [ "$CURL_RC" -ne 0 ]; then
    ERR_MSG=$(tail -n 2 "$ERR_TMP" 2>/dev/null | tr '\n' ' ')
    log_msg "WebDAV GET network error ($NETWORK_MODE): $ERR_MSG"
    update_desc "[ERR $(now_short)] GET network error (will retry)."
    exit 1
fi

if [ "$HTTP_CODE" = "304" ]; then
    log_msg "Cloud keybox unchanged via $NETWORK_MODE (HTTP 304, 0 bytes downloaded)."
    update_desc "[OK $(now_short)] 304 unchanged (0 bytes)."
    exit 0
fi

if [ "$HTTP_CODE" != "200" ]; then
    DETAIL=$(tr '\r\n' '  ' < "$TMP_XML" 2>/dev/null | cut -c1-160)
    log_msg "WebDAV GET failed ($NETWORK_MODE): HTTP $HTTP_CODE $DETAIL"
    update_desc "[ERR $(now_short)] GET HTTP $HTTP_CODE (see WebUI log)."
    exit 1
fi

if ! validate_xml "$TMP_XML"; then
    log_msg "Downloaded file failed keybox XML validation; keeping existing."
    update_desc "[ERR $(now_short)] Invalid XML from WebDAV; kept existing."
    exit 1
fi

NEW_ETAG=$(grep -i '^etag:' "$HDR_TMP" 2>/dev/null | tail -n 1 | sed 's/^[^:]*:[[:space:]]*//' | tr -d '\r\n' || true)

set -- $(sha256sum "$TMP_XML")
NEW_HASH="$1"
SHORT_HASH=$(printf '%s' "$NEW_HASH" | cut -c1-8)
OLD_HASH=""
if [ -f "$TARGET" ]; then
    set -- $(sha256sum "$TARGET")
    OLD_HASH="$1"
fi

if [ "$FORCE" -ne 1 ] && [ "$NEW_HASH" = "$OLD_HASH" ]; then
    [ -n "$NEW_ETAG" ] && printf '%s\n' "$NEW_ETAG" > "$ETAG_FILE"
    log_msg "Keybox hash unchanged ($SHORT_HASH)."
    update_desc "[OK $(now_short)] unchanged ($SHORT_HASH)."
    exit 0
fi

atomic_install "$TMP_XML" "$TARGET"
[ -n "$NEW_ETAG" ] && printf '%s\n' "$NEW_ETAG" > "$ETAG_FILE"
[ "$AUTO_RELOAD_GMS" = "1" ] && reload_gms_cache
log_msg "Updated $TARGET ($SHORT_HASH). Backend will hot-reload automatically."
update_desc "[OK $(now_short)] updated ($SHORT_HASH)."
exit 0
