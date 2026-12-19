#!/system/bin/sh
# Core Keybox WebDAV Sync runner for Magisk / KernelSU / APatch module.
# Usage: sh sync.sh [--force] [--reload]

set -u

MODDIR="${0%/*}"
CONF="/data/adb/keybox_sync.conf"
DUCKCTL="/data/adb/modules/duck-toolbox-lite/bin/duckctl.sh"
STATE_FILE="/data/adb/keybox_webdav_sync.last_issue"
LOG_FILE="/data/local/tmp/keybox_webdav_sync.log"
LOCK_DIR="/dev/.keybox_webdav_sync.lock"
PROP_FILE="$MODDIR/module.prop"

FORCE=0
DO_RELOAD=0
for arg in "$@"; do
    case "$arg" in
        --force) FORCE=1 ;;
        --reload) DO_RELOAD=1 ;;
    esac
done

now_short() {
    date '+%m-%d %H:%M' 2>/dev/null || echo "unknown"
}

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
            description=*)
                printf 'description=%s\n' "$msg"
                found=1
                ;;
            *)
                printf '%s\n' "$line"
                ;;
        esac
    done < "$PROP_FILE" > "$tmp"
    [ "$found" -eq 1 ] || printf 'description=%s\n' "$msg" >> "$tmp"
    chmod 644 "$tmp" 2>/dev/null || true
    mv -f "$tmp" "$PROP_FILE"
}

# Reclaim stale lock if holder PID died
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
    log_msg "Another sync instance is already running (PID ${oldpid:-unknown}); skipping."
    return 1
}

TMP_XML="/data/local/tmp/.keybox_sync_$$.xml"
cleanup() {
    rm -f "$TMP_XML"
    rm -rf "$LOCK_DIR"
    trim_log
}

acquire_lock || exit 0
trap cleanup EXIT

find_curl() {
    for c in /system/bin/curl /data/adb/ksu/bin/curl /data/adb/ap/bin/curl /data/adb/magisk/curl; do
        if [ -x "$c" ]; then
            echo "$c"
            return 0
        fi
    done
    command -v curl 2>/dev/null || return 1
}

# Safe KEY=VALUE parser: never executes shell expansions inside passwords
ROLE="consumer"
WEBDAV_URL=""
WEBDAV_USER=""
WEBDAV_PASS=""
KEYBOX_TARGET=""
RENEW_INTERVAL_DAYS="11"
CHECK_INTERVAL_HOURS="6"
AUTO_RELOAD_GMS="0"

load_config() {
    if [ ! -f "$CONF" ]; then
        log_msg "Missing $CONF. Open WebUI or run PC deploy."
        update_desc "[WARN $(now_short)] Not configured yet. Open WebUI to set WebDAV."
        return 1
    fi
    while IFS= read -r raw || [ -n "$raw" ]; do
        raw=$(printf '%s' "$raw" | tr -d '\r')
        case "$raw" in
            ''|'#'*) continue ;;
            *'='*)
                k=${raw%%=*}
                v=${raw#*=}
                # Trim leading/trailing spaces on key
                k=$(printf '%s' "$k" | tr -d ' \t')
                # Strip one matching outer quote pair if present
                case "$v" in
                    \"*\") v=${v#\"}; v=${v%\"} ;;
                    \'*\') v=${v#\'}; v=${v%\'} ;;
                esac
                case "$k" in
                    ROLE) ROLE="$v" ;;
                    WEBDAV_URL) WEBDAV_URL="$v" ;;
                    WEBDAV_USER) WEBDAV_USER="$v" ;;
                    WEBDAV_PASS) WEBDAV_PASS="$v" ;;
                    KEYBOX_TARGET) KEYBOX_TARGET="$v" ;;
                    RENEW_INTERVAL_DAYS) RENEW_INTERVAL_DAYS="$v" ;;
                    CHECK_INTERVAL_HOURS) CHECK_INTERVAL_HOURS="$v" ;;
                    AUTO_RELOAD_GMS) AUTO_RELOAD_GMS="$v" ;;
                esac
                ;;
        esac
    done < "$CONF"

    case "$WEBDAV_URL" in
        ''|*dav.example.com*)
            log_msg "WEBDAV_URL is not configured in $CONF."
            update_desc "[WARN $(now_short)] WEBDAV_URL not configured. Open WebUI."
            return 1
            ;;
    esac
    if [ -z "$WEBDAV_USER" ] || [ -z "$WEBDAV_PASS" ]; then
        log_msg "WEBDAV_USER or WEBDAV_PASS is empty in $CONF."
        update_desc "[WARN $(now_short)] Missing WebDAV credentials. Open WebUI."
        return 1
    fi
    case "$RENEW_INTERVAL_DAYS" in
        ''|*[!0-9]*) RENEW_INTERVAL_DAYS="11" ;;
    esac
    [ "$AUTO_RELOAD_GMS" = "1" ] && DO_RELOAD=1
    return 0
}

detect_keybox_target() {
    if [ -n "$KEYBOX_TARGET" ]; then
        echo "$KEYBOX_TARGET"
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
    file="$1"
    [ -s "$file" ] && \
    grep -q "<AndroidAttestation>" "$file" && \
    grep -q "</AndroidAttestation>" "$file" && \
    grep -q "BEGIN CERTIFICATE" "$file" && \
    grep -q "PRIVATE KEY" "$file"
}

atomic_install_keybox() {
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

CURL=$(find_curl) || {
    log_msg "curl binary not found on device."
    update_desc "[ERR $(now_short)] curl binary not found on device."
    exit 1
}

load_config || exit 1
TARGET=$(detect_keybox_target)

run_issuer() {
    if [ ! -f "$DUCKCTL" ]; then
        log_msg "Missing Duck ToolBox Lite ($DUCKCTL)."
        update_desc "[ERR $(now_short)] issuer: Duck ToolBox Lite not installed."
        return 1
    fi

    NOW=$(date +%s)
    INTERVAL_SECS=$((RENEW_INTERVAL_DAYS * 86400))
    if [ "$FORCE" -ne 1 ] && [ -f "$STATE_FILE" ]; then
        LAST=$(cat "$STATE_FILE" 2>/dev/null || echo 0)
        case "$LAST" in
            ''|*[!0-9]*) LAST=0 ;;
        esac
        AGE_SECS=$((NOW - LAST))
        if [ "$AGE_SECS" -lt "$INTERVAL_SECS" ]; then
            AGE_DAYS=$((AGE_SECS / 86400))
            log_msg "Issuer keybox still fresh (${AGE_DAYS}d < ${RENEW_INTERVAL_DAYS}d); skipping."
            update_desc "[OK $(now_short)] issuer: fresh (${AGE_DAYS}d/${RENEW_INTERVAL_DAYS}d), skipped."
            return 0
        fi
    fi

    log_msg "Provisioning fresh Device RKP keybox via Duck ToolBox Lite..."
    ERR_OUT=$(/system/bin/sh "$DUCKCTL" rkp-device provision \
        --protocol auto --acknowledge-limitations --output "$TMP_XML" 2>&1) || {
        SHORT_ERR=$(printf '%s' "$ERR_OUT" | tail -n 3 | tr '\n' ' ')
        log_msg "RKP provision failed: $SHORT_ERR"
        update_desc "[ERR $(now_short)] issuer: RKP provision failed (see WebUI log)."
        return 1
    }

    if ! validate_xml "$TMP_XML"; then
        log_msg "Issued keybox failed XML validation; keeping existing."
        update_desc "[ERR $(now_short)] issuer: invalid keybox XML."
        return 1
    fi

    atomic_install_keybox "$TMP_XML" "$TARGET"
    set -- $(sha256sum "$TARGET")
    SHORT_HASH=$(printf '%s' "$1" | cut -c1-8)

    CURL_ERR=$("$CURL" -fsS --connect-timeout 10 -m 30 \
        -u "${WEBDAV_USER}:${WEBDAV_PASS}" \
        -T "$TARGET" \
        "$WEBDAV_URL" 2>&1) || {
        SHORT_ERR=$(printf '%s' "$CURL_ERR" | tail -n 2 | tr '\n' ' ')
        log_msg "Installed locally ($SHORT_HASH), but WebDAV upload failed: $SHORT_ERR"
        update_desc "[ERR $(now_short)] issuer: local OK, WebDAV PUT failed."
        return 1
    }

    echo "$NOW" > "$STATE_FILE"
    [ "$DO_RELOAD" -eq 1 ] && reload_gms_cache
    log_msg "Issuer succeeded: installed to $TARGET and uploaded ($SHORT_HASH)."
    update_desc "[OK $(now_short)] issuer: provisioned & uploaded ($SHORT_HASH)."
    return 0
}

run_consumer() {
    CURL_ERR=$("$CURL" -fsS --connect-timeout 10 -m 30 \
        -u "${WEBDAV_USER}:${WEBDAV_PASS}" \
        -o "$TMP_XML" \
        "$WEBDAV_URL" 2>&1) || {
        SHORT_ERR=$(printf '%s' "$CURL_ERR" | tail -n 2 | tr '\n' ' ')
        log_msg "WebDAV download failed (keeping existing): $SHORT_ERR"
        update_desc "[ERR $(now_short)] consumer: WebDAV GET failed (will retry)."
        return 1
    }

    if ! validate_xml "$TMP_XML"; then
        log_msg "Downloaded file is not a valid keybox XML; keeping existing."
        update_desc "[ERR $(now_short)] consumer: invalid XML from WebDAV."
        return 1
    fi

    set -- $(sha256sum "$TMP_XML")
    NEW_HASH="$1"
    SHORT_HASH=$(printf '%s' "$NEW_HASH" | cut -c1-8)
    OLD_HASH=""
    if [ -f "$TARGET" ]; then
        set -- $(sha256sum "$TARGET")
        OLD_HASH="$1"
    fi

    if [ "$FORCE" -ne 1 ] && [ "$NEW_HASH" = "$OLD_HASH" ]; then
        log_msg "Keybox unchanged ($SHORT_HASH)."
        update_desc "[OK $(now_short)] consumer: unchanged ($SHORT_HASH)."
        return 0
    fi

    atomic_install_keybox "$TMP_XML" "$TARGET"
    [ "$DO_RELOAD" -eq 1 ] && reload_gms_cache
    log_msg "Updated $TARGET ($SHORT_HASH). Backend will hot-reload automatically."
    update_desc "[OK $(now_short)] consumer: updated ($SHORT_HASH)."
    return 0
}

case "$ROLE" in
    issuer)
        run_issuer
        ;;
    consumer)
        run_consumer
        ;;
    *)
        log_msg "Unknown ROLE='$ROLE' (expected consumer or issuer)."
        update_desc "[ERR $(now_short)] invalid ROLE=$ROLE in config."
        exit 1
        ;;
esac
