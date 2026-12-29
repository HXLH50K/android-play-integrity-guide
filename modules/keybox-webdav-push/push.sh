#!/system/bin/sh
# Upload local keybox.xml as keybox-<device_id>.xml to WebDAV only when content or target changes.
# Usage: sh push.sh [--force | --device-id]

set -u

MODDIR="${0%/*}"
CONF="${KB_CONF:-/data/adb/keybox_webdav_push.conf}"
STATE_FILE="${KB_STATE_FILE:-/data/adb/.keybox_webdav_push.sha256}"
ID_FILE="${KB_ID_FILE:-/data/adb/.keybox_webdav_push.id}"
LOG_FILE="${KB_LOG_FILE:-/data/local/tmp/keybox_webdav_push.log}"
LOCK_DIR="${KB_LOCK_DIR:-/dev/.keybox_webdav_push.lock}"
PROP_FILE="${KB_PROP_FILE:-$MODDIR/module.prop}"
CONFLICT_DIR="${KB_CONFLICT_DIR:-/data/adb/modules/keybox_webdav_pull}"
TMP_DIR="${KB_TMP_DIR:-/data/local/tmp}"

FORCE=0
PRINT_ID=0
case "${1:-}" in
    --force) FORCE=1 ;;
    --device-id) PRINT_ID=1 ;;
esac

now_short() { date '+%m-%d %H:%M' 2>/dev/null || echo "unknown"; }

get_prop() {
    if [ -x /system/bin/getprop ]; then
        /system/bin/getprop "$1" 2>/dev/null || true
    elif command -v getprop >/dev/null 2>&1; then
        getprop "$1" 2>/dev/null || true
    fi
}

sanitize_id() {
    printf '%s' "$1" \
        | tr 'A-Z' 'a-z' \
        | sed 's/[^a-z0-9_-]/-/g; s/--*/-/g; s/^[-_]*//; s/[-_]*$//' \
        | cut -c1-32
}

DEVICE_ID=""
resolve_device_id() {
    if [ -n "$DEVICE_ID" ]; then
        clean=$(sanitize_id "$DEVICE_ID")
        if [ -n "$clean" ]; then
            DEVICE_ID="$clean"
            return 0
        fi
    fi

    dev_raw=$(get_prop ro.product.device)
    [ -z "$dev_raw" ] && dev_raw=$(get_prop ro.product.model)
    [ -z "$dev_raw" ] && dev_raw=$(get_prop ro.build.product)
    dev_part=$(sanitize_id "$dev_raw" | cut -c1-20 | sed 's/[-_]*$//')
    [ -z "$dev_part" ] && dev_part="device"

    seed=$(get_prop ro.serialno)
    case "$seed" in ''|unknown|UNKNOWN|0123456789ABCDEF) seed=$(get_prop ro.boot.serialno) ;; esac
    case "$seed" in ''|unknown|UNKNOWN|0123456789ABCDEF) seed="" ;; esac

    hash_part=""
    if [ -n "$seed" ]; then
        set -- $(printf '%s' "kb-v1:${seed}" | sha256sum)
        hash_part=$(printf '%s' "$1" | cut -c1-6)
    else
        if [ -f "$ID_FILE" ]; then
            hash_part=$(tr -dc 'a-f0-9' < "$ID_FILE" 2>/dev/null | cut -c1-6 || true)
        fi
        if [ "${#hash_part}" -lt 6 ]; then
            if [ -r /dev/urandom ]; then
                set -- $(dd if=/dev/urandom bs=32 count=1 2>/dev/null | sha256sum)
                hash_part=$(printf '%s' "$1" | cut -c1-6)
            fi
            if [ "${#hash_part}" -lt 6 ]; then
                set -- $(printf '%s' "kb-fallback-$(uname -a)-$(date +%s 2>/dev/null)-$$" | sha256sum)
                hash_part=$(printf '%s' "$1" | cut -c1-6)
            fi
            mkdir -p "$(dirname "$ID_FILE")" 2>/dev/null || true
            printf '%s\n' "$hash_part" > "$ID_FILE" 2>/dev/null || true
            chmod 600 "$ID_FILE" 2>/dev/null || true
        fi
    fi

    DEVICE_ID="${dev_part}-${hash_part}"
}

if [ "$PRINT_ID" -eq 1 ]; then
    if [ -r "$CONF" ]; then
        while IFS= read -r raw || [ -n "$raw" ]; do
            raw=$(printf '%s' "$raw" | tr -d '\r')
            case "$raw" in
                DEVICE_ID=*)
                    v=${raw#*=}
                    case "$v" in
                        \"*\") v=${v#\"}; v=${v%\"} ;;
                        \'*\') v=${v#\'}; v=${v%\'} ;;
                    esac
                    DEVICE_ID="$v"
                    ;;
            esac
        done < "$CONF"
    fi
    resolve_device_id
    printf '%s\n' "$DEVICE_ID"
    exit 0
fi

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

RESP_TMP="$TMP_DIR/.kb_push_resp_$$"
ERR_TMP="$TMP_DIR/.kb_push_err_$$"
SRC_TMP="$TMP_DIR/.kb_push_src_$$"
cleanup() {
    rm -f "$RESP_TMP" "$ERR_TMP" "$SRC_TMP"
    rm -rf "$LOCK_DIR"
    trim_log
}

acquire_lock || exit 0
trap cleanup EXIT

if [ -d "$CONFLICT_DIR" ] && [ ! -f "$CONFLICT_DIR/disable" ] && [ ! -f "$CONFLICT_DIR/remove" ]; then
    log_msg "Conflict: keybox_webdav_pull is also active on this device; refusing to push. Uninstall one."
    update_desc "[ERR $(now_short)] Conflict: keybox_webdav_pull installed; uninstall one."
    exit 1
fi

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
NETWORK_MODE="direct"
PROXY_URL=""
REMOTE_FILENAME=""

build_webdav_url() {
    resolve_device_id
    REMOTE_FILENAME="keybox-${DEVICE_ID}.xml"
    if [ -n "$WEBDAV_BASE_URL" ]; then
        base="${WEBDAV_BASE_URL%/}"
        dir=$(printf '%s' "$WEBDAV_DIR" | sed 's|^/*||; s|/*$||')
        if [ -n "$dir" ]; then
            WEBDAV_URL="${base}/${dir}/${REMOTE_FILENAME}"
        else
            WEBDAV_URL="${base}/${REMOTE_FILENAME}"
        fi
    elif [ -n "$WEBDAV_URL" ]; then
        case "$WEBDAV_URL" in
            */keybox.xml) WEBDAV_URL="${WEBDAV_URL%/keybox.xml}/${REMOTE_FILENAME}" ;;
            *.xml) REMOTE_FILENAME="${WEBDAV_URL##*/}" ;;
            *) WEBDAV_URL="${WEBDAV_URL%/}/${REMOTE_FILENAME}" ;;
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
                    NETWORK_MODE) NETWORK_MODE="$v" ;;
                    PROXY_URL) PROXY_URL="$v" ;;
                    DEVICE_ID) DEVICE_ID="$v" ;;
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
CUR_STATE="${CUR_HASH} ${WEBDAV_URL}"
LAST_STATE=""
[ -f "$STATE_FILE" ] && LAST_STATE=$(head -n 1 "$STATE_FILE" 2>/dev/null | tr -d '\r' || true)

if [ "$FORCE" -ne 1 ] && [ "$CUR_STATE" = "$LAST_STATE" ]; then
    log_msg "Local keybox unchanged ($REMOTE_FILENAME, $SHORT_HASH); skipped upload (0 bytes sent)."
    update_desc "[OK $(now_short)] unchanged ($REMOTE_FILENAME, $SHORT_HASH), 0 traffic."
    exit 0
fi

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
        # Drop uid to 2000 (gid 3003=inet) to bypass uid 0 root_tun_route (tun0)
        "$BUSYBOX" setuidgid 2000:3003 "$CURL" "$@"
    else
        "$CURL" "$@"
    fi
}

UPLOAD_FILE="$TARGET"
if [ "$NETWORK_MODE" = "direct" ] && [ -n "$BUSYBOX" ]; then
    cp -f "$TARGET" "$SRC_TMP"
    chown 2000:2000 "$SRC_TMP"
    chmod 600 "$SRC_TMP"
    UPLOAD_FILE="$SRC_TMP"
fi

do_put() {
    : > "$RESP_TMP"
    : > "$ERR_TMP"
    if [ "$NETWORK_MODE" = "direct" ] && [ -n "$BUSYBOX" ]; then
        chown 2000:2000 "$RESP_TMP" "$ERR_TMP"
        chmod 600 "$RESP_TMP" "$ERR_TMP"
    fi
    run_curl -sS --connect-timeout 10 -m 30 \
        -u "${WEBDAV_USER}:${WEBDAV_PASS}" \
        -T "$UPLOAD_FILE" \
        -o "$RESP_TMP" \
        -w '%{http_code}' \
        "$WEBDAV_URL" 2>"$ERR_TMP"
}

HTTP_CODE=$(do_put)
CURL_RC=$?

if [ "$CURL_RC" -ne 0 ]; then
    ERR_MSG=$(tail -n 2 "$ERR_TMP" 2>/dev/null | tr '\n' ' ')
    log_msg "WebDAV PUT network error ($NETWORK_MODE): $ERR_MSG"
    update_desc "[ERR $(now_short)] PUT network error (will retry)."
    exit 1
fi

# Auto-create missing parent folder(s) via MKCOL if server returns 404/409
if [ "$HTTP_CODE" = "404" ] || [ "$HTTP_CODE" = "409" ]; then
    if [ -n "$WEBDAV_BASE_URL" ] && [ -n "$WEBDAV_DIR" ]; then
        cur="${WEBDAV_BASE_URL%/}"
        dir_clean=$(printf '%s' "$WEBDAV_DIR" | sed 's|^/*||; s|/*$||')
        old_ifs="$IFS"
        IFS="/"
        for seg in $dir_clean; do
            [ -n "$seg" ] || continue
            cur="${cur}/${seg}"
            run_curl -sS --connect-timeout 10 -m 20 -u "${WEBDAV_USER}:${WEBDAV_PASS}" -X MKCOL "${cur}/" >/dev/null 2>&1 || true
        done
        IFS="$old_ifs"
        HTTP_CODE=$(do_put)
    else
        PARENT_URL="${WEBDAV_URL%/*}/"
        if [ "$PARENT_URL" != "$WEBDAV_URL" ]; then
            run_curl -sS --connect-timeout 10 -m 20 -u "${WEBDAV_USER}:${WEBDAV_PASS}" -X MKCOL "$PARENT_URL" >/dev/null 2>&1 || true
            HTTP_CODE=$(do_put)
        fi
    fi
fi

case "$HTTP_CODE" in
    200|201|204)
        printf '%s\n' "$CUR_STATE" > "$STATE_FILE"
        log_msg "Uploaded $TARGET -> $REMOTE_FILENAME ($SHORT_HASH) via $NETWORK_MODE -> HTTP $HTTP_CODE."
        update_desc "[OK $(now_short)] uploaded $REMOTE_FILENAME ($SHORT_HASH)."
        exit 0
        ;;
    *)
        DETAIL=$(tr '\r\n' '  ' < "$RESP_TMP" 2>/dev/null | cut -c1-180)
        HINT=""
        case "$DETAIL" in
            *OperationNotAllowed*)
                HINT=" (Hint: Jianguoyun forbids uploading directly to /dav/ root; use a subfolder like /dav/keybox/)"
                ;;
        esac
        log_msg "WebDAV PUT failed ($NETWORK_MODE): HTTP $HTTP_CODE ${DETAIL}${HINT}"
        update_desc "[ERR $(now_short)] PUT HTTP $HTTP_CODE (see WebUI log)."
        exit 1
        ;;
esac
